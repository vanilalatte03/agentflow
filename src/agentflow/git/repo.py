"""Git 저장소와 작업별 worktree 관리 (AF-06).

원칙:
- git은 인자 배열로만 실행한다. 사용자 저장소에 reset, clean, checkout으로 손대지 않는다.
- 사용자 저장소에 커밋되지 않은 변경이 있으면 작업 공간을 만들지 않는다 (AC-06.2).
- 스냅샷 커밋은 오케스트레이터가 만든다. 에이전트가 보고한 SHA를 믿지 않는다 (ADR-0009).
- 스냅샷 커밋은 저장소 hook을 실행하지 않는다 (--no-verify). 저장소 내용은 신뢰할 수 없는 입력이다.

worktree는 보안 경계가 아니다. 변경 추적을 위한 분리일 뿐이다 (PRD §10).
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
import shutil
import stat
import subprocess  # nosec B404  (git을 고정 인자 배열로만 실행)
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

GIT = shutil.which("git") or "git"

# 스냅샷 커밋에만 쓰는 설정. 사용자 전역 설정(서명, hook 등)에 영향받지 않게 한다.
_COMMIT_CONFIG = [
    "-c",
    "user.name=AgentFlow",
    "-c",
    "user.email=agentflow@localhost",
    "-c",
    "commit.gpgsign=false",
]  # fmt: skip  (hook 차단은 run_git이 모든 호출에 적용한다)

# 허용 경로와 무관하게 항상 바꿀 수 없는 경로. '**/'는 0개 이상의 디렉터리를 뜻한다.
ALWAYS_FORBIDDEN = [
    "**/.git/**", "**/.git", "**/.gitattributes", "**/.gitmodules",
    "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/id_rsa*", "**/id_ed25519*",
    # 게이트 도구의 설정과 pytest 훅. 구현 에이전트가 게이트를 약하게 만들지 못하게 한다.
    # 바꿔야 하면 사람이 직접 한다 (M3 교차 리뷰 4회차 A, K26)
    "**/conftest.py", "**/pyproject.toml", "**/setup.cfg", "**/tox.ini", "**/pytest.ini",
    # pytest 9는 pytest.toml, .pytest.toml, .pytest.ini도 읽는다 (6회차 A, 9.2.0에서 직접 확인)
    "**/pytest.toml", "**/.pytest.toml", "**/.pytest.ini",
    "**/ruff.toml", "**/.ruff.toml", "**/pyrightconfig.json", "**/.bandit",
    "**/sitecustomize.py", "**/usercustomize.py", "**/*.pth",
    # 에이전트 CLI 설정. 훅과 MCP 서버로 명령을 실행시킬 수 있다 (K29, 18회차 A).
    # 어댑터도 이 설정을 읽지 않게 막지만(--setting-sources), 수정본은 게이트에서 실패시킨다
    "**/.claude/**", "**/.claude", "**/.mcp.json", "**/.codex/**", "**/.codex",
]  # fmt: skip


class GitError(Exception):
    pass


class WorkspaceTamperedError(GitError):
    """작업 공간 메타데이터가 기록과 다름. 보안 사유이므로 사람 확인이 필요하다."""


class DirtyRepositoryError(GitError):
    """사용자 저장소에 커밋되지 않은 변경이 있음. 작업을 차단한다 (AC-06.2)."""


# git이 다른 저장소를 보게 만드는 환경 변수. 물려받지 않는다 (K14).
_GIT_LOCATION_VARS = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
    "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_EXEC_PATH",
})  # fmt: skip

# 모든 git 호출에 덮어쓰는 설정. 저장소 설정으로 명령을 실행시키는 경로를 끊는다.
# core.fsmonitor: 설정만 심으면 평범한 git status가 그 명령을 실행한다 (2026-12-09 재현, K10).
_SAFE_CONFIG = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


def run_git(args: Sequence[str], cwd: Path, *, check: bool = True) -> str:
    """AgentFlow의 모든 git 호출. 저장소 hook을 실행하지 않는다 (worktree add의 post-checkout 포함).

    저장소 내용과 hook은 신뢰할 수 없는 입력이다 (v2 리뷰 2회차 지적).
    """
    try:
        proc = _run(args, cwd, _git_env())
    except (subprocess.SubprocessError, OSError) as exc:
        raise GitError(f"git {' '.join(args[:3])} 실행 실패: {exc}") from exc
    if check and proc.returncode != 0:
        raise GitError(
            f"git {' '.join(args[:3])} 실패 (exit {proc.returncode}): {proc.stderr[-500:]}"
        )
    return proc.stdout


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
        # 저장소 밖 설정(~/.gitconfig, /etc/gitconfig)을 읽지 않는다. 에이전트가 전역 설정에
        # filter 등을 심어 오케스트레이터의 git 호출로 실행시키는 경로를 끊는다 (K19 재리뷰 A).
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    })  # fmt: skip
    return env


def run_git_bytes(args: Sequence[str], cwd: Path, stdin: bytes | None = None) -> bytes:
    """바이트 출력용 git 호출. run_git과 같은 안전 설정과 환경 정리를 쓴다 (K18)."""
    try:
        proc = subprocess.run(  # noqa: S603  # nosec B603
            [GIT, *_SAFE_CONFIG, *args],
            cwd=cwd, input=stdin, capture_output=True, env=_git_env(), timeout=300,
        )  # fmt: skip
    except (subprocess.SubprocessError, OSError) as exc:
        raise GitError(f"git {' '.join(args[:2])} 실행 실패: {exc}") from exc
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:2])} 실패 (exit {proc.returncode})")
    return proc.stdout


def _run(args: Sequence[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # nosec B603
        [GIT, *_SAFE_CONFIG, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="surrogateescape",  # UTF-8이 아닌 파일 이름에도 예외 없이 (K19 재리뷰 A)
        env=env,
        timeout=120,
    )


def git_toplevel(path: Path) -> Path | None:
    """path가 Git 작업 트리 안이면 최상위 경로, 아니면 None."""
    try:
        if not path.is_dir():
            return None
    except OSError:
        return None
    try:
        out = run_git(["rev-parse", "--show-toplevel"], path)
    except GitError:
        return None
    return Path(out.strip()).resolve()


def is_dirty(repo: Path) -> bool:
    return bool(run_git(["status", "--porcelain", "--untracked-files=all"], repo).strip())


def head_sha(repo: Path) -> str:
    return run_git(["rev-parse", "HEAD"], repo).strip()


@functools.cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """경로 glob을 정규식으로. '*'와 '?'는 '/'를 넘지 않고, '**'만 디렉터리를 넘는다.

    fnmatch는 '*'가 '/'까지 매치해 'src/*'가 'src/a/b.py'도 허용한다 (v2 리뷰 2회차 지적).
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def glob_match(path: str, pattern: str) -> bool:
    return _glob_regex(pattern).fullmatch(path) is not None


def path_allowed(path: str, allowed: Sequence[str]) -> bool:
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False  # UTF-8이 아닌 파일 이름은 허용하지 않는다
    if any(glob_match(path, pat) for pat in ALWAYS_FORBIDDEN):
        return False
    return any(glob_match(path, pat) for pat in allowed)


def disallowed_paths(changed: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """허용 경로 밖 변경 목록 (AC-06.3)."""
    return [p for p in changed if not path_allowed(p, allowed)]


def changed_paths(cwd: Path, base: str, sha: str) -> list[str]:
    """base와 sha 사이에 바뀐 모든 경로.

    --no-renames: 이름 변경을 '삭제 + 추가'로 보고하게 해 원래 경로가 빠지지 않게 한다.
    기본 rename 감지를 쓰면 허용 경로 밖 파일을 안으로 옮겨도 원래 경로가 보이지 않는다
    (v2 리뷰 1회차 high). -z: 공백이나 비ASCII 경로가 따옴표나 이스케이프로 바뀌지 않게 한다.
    """
    out = run_git_bytes(["diff", "--name-only", "--no-renames", "-z", base, sha], cwd)
    return sorted(p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p)


def added_python_lines(cwd: Path, base: str, sha: str) -> str:
    """base 대비 sha에서 바뀐 Python 파일의 `--unified=0` diff (추가 줄 분석용, D9 Q3)."""
    out = run_git_bytes(
        ["-c", "core.quotepath=false", "diff", "--no-renames", "--no-color", "--no-ext-diff",
         "--unified=0", base, sha, "--", "*.py", "*.pyi"],
        cwd,
    )  # fmt: skip
    return out.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str
    base_sha: str


@dataclass(frozen=True)
class Snapshot:
    sha: str
    changed_files: list[str]
    """기준(base) 대비 바뀐 파일 전체. 누적 변경이다."""


TOOL_CONFIG_NAMES = (
    "pyproject.toml", "setup.cfg", "tox.ini", "pytest.ini", "pytest.toml", ".pytest.toml",
    ".pytest.ini", "ruff.toml", ".ruff.toml", "pyrightconfig.json", ".bandit", "conftest.py",
)  # fmt: skip
"""검사 도구가 상위 디렉터리에서 찾아 읽는 설정 파일."""


def _read_or_marker(path: Path) -> bytes:
    try:
        return path.read_bytes() if path.is_file() else b"<missing>"
    except OSError as exc:
        return b"<unreadable:" + str(exc.errno).encode() + b">"


def config_in_ancestors(path: Path) -> list[Path]:
    """path의 상위 디렉터리에 있는 검사 도구 설정 파일 (path 자신은 제외)."""
    found: list[Path] = []
    for parent in path.resolve().parents:
        found += [parent / n for n in TOOL_CONFIG_NAMES if (parent / n).is_file()]
    return found


class WorktreeManager:
    """작업별 브랜치와 worktree를 만든다. worktree는 대상 저장소 밖(runtime)에 둔다."""

    def __init__(self, repo: Path, root: Path, export_root: Path | None = None) -> None:
        self.repo = repo.resolve()
        self.root = root.resolve()
        if self.root == self.repo or self.root.is_relative_to(self.repo):
            # 작업 공간을 사용자 저장소 안에 두면 사용자 작업 트리를 오염시킨다 (v2 리뷰 3회차)
            raise GitError(f"작업 공간 루트는 대상 저장소 밖이어야 함: {self.root}")
        # 리뷰와 검사용 복사본은 어떤 프로젝트에도 속하지 않는 곳에 둔다. 검사 도구는 상위
        # 디렉터리의 pyproject.toml 등을 찾아 읽으므로, 작업 공간이 다른 프로젝트 안에 있으면
        # 그 설정이 검사 결과를 바꾼다 (M3 교차 리뷰 5회차 A)
        self.export_root = (
            export_root.resolve()
            if export_root is not None
            else Path(tempfile.mkdtemp(prefix="agentflow-exports-")).resolve()
        )
        if leaked := config_in_ancestors(self.export_root / "x"):
            raise GitError(f"복사본 위치의 상위에 검사 도구 설정이 있음: {leaked[:3]}")
        # 공유 .git 디렉터리. 에이전트가 손대기 전에 한 번만 구한다.
        common = run_git(["rev-parse", "--git-common-dir"], self.repo).strip()
        self.common_dir = (self.repo / common).resolve()

    def integrity_fingerprint(self, wt: Worktree) -> str:
        """공유 .git과 worktree의 .git 포인터 파일의 내용 지문 (K10).

        git을 부르지 않고 파이썬 파일 읽기로만 계산한다. 에이전트 호출 뒤 git을 한 번이라도
        부르기 전에 비교해야, 에이전트가 심은 설정(core.fsmonitor, filter, hooks)이 실행될
        기회가 없다. objects/와 logs/는 제외한다 (내용 추가만 하고 실행 경로가 아니다).
        포함: config, hooks, info(attributes, exclude), refs, packed-refs, HEAD, index,
        worktrees/*/ (config.worktree, gitdir, HEAD, index).
        """
        h = hashlib.sha256()
        skip_top = {"objects", "logs"}
        for p in sorted(self.common_dir.rglob("*")):
            rel = p.relative_to(self.common_dir)
            parts = list(rel.parts)
            top = parts[0]
            in_wt_logs = top == "worktrees" and parts[2:3] == ["logs"]
            if top in skip_top or in_wt_logs or p.name.endswith(".lock"):
                # logs는 최상위와 worktrees/*/logs만 제외한다. 'logs'라는 이름의 작업 브랜치
                # (refs/heads/agentflow/v1/logs)까지 빠지던 문제 (K19 재리뷰 2회차 B).
                # *.lock: git 작업 중 잠깐 생기는 잠금 파일. 실행 경로가 아니고, 사용자의
                # 동시 git 작업 때문에 생겼다 사라지면 오탐이 난다 (K17).
                continue
            try:
                if p.is_symlink():
                    body = b"L" + os.readlink(p).encode()
                elif p.is_file():
                    body = hashlib.sha256(p.read_bytes()).digest()
                else:
                    body = b"D"
            except FileNotFoundError:
                continue  # 읽는 사이 사라진 파일 (K17)
            except OSError as exc:
                # 읽을 수 없는 파일(권한 000 등)이 생기면 예외로 죽지 않고 지문을 바꾼다. 죽으면
                # 고아 복구 뒤 다음 실행이 변조된 .git에서 git을 부르게 된다 (6회차 A high)
                body = b"E" + str(exc.errno).encode()
            h.update(str(rel).encode() + b"\0" + body)
        h.update(b"POINTER" + _read_or_marker(wt.path / ".git"))
        # 기준 SHA 메타 파일도 에이전트가 쓸 수 있는 위치에 있다 (K19 재리뷰 A high).
        h.update(b"META" + _read_or_marker(self.root / f"{wt.path.name}.base"))
        return h.hexdigest()

    def prepare(self, task_key: str, baseline_version: int) -> Worktree:
        """작업 worktree를 만든다. 이미 있으면 재사용한다 (재시도는 이전 변경 위에서 이어간다).

        기준 SHA는 worktree 밖의 메타 파일에 기록한다. 대상 저장소 설정을 바꾸지 않기 위함이다.
        """
        name = f"v{baseline_version}-{task_key}"
        branch = f"agentflow/v{baseline_version}/{task_key}"
        path = self.root / name
        meta = self.root / f"{name}.base"
        if is_dirty(self.repo):
            # 새로 만들 때뿐 아니라 재사용, 재연결 때도 같은 정책 (K19 재리뷰 A, B)
            raise DirtyRepositoryError(
                "대상 저장소에 커밋되지 않은 변경이 있어 작업을 시작하지 않음 (사용자 파일 보호)"
            )
        if path.exists():
            if not meta.exists():
                raise GitError(f"기존 worktree에 기준 SHA 기록이 없음: {path}")
            # 재사용 전에 정말 이 작업의 worktree인지 확인한다 (K19): 등록된 worktree이고
            # 기대한 브랜치에 있어야 한다. 아니면 쓰지 않는다.
            registered = self._registered_worktrees()
            if path.resolve() not in registered:
                raise GitError(f"등록되지 않은 worktree 디렉터리: {path}")
            if registered[path.resolve()] != f"refs/heads/{branch}":
                raise GitError(f"worktree가 기대한 브랜치({branch})에 있지 않음: {path}")
            return Worktree(path, branch, meta.read_text().strip())
        run_git(["worktree", "prune"], self.repo)  # 디렉터리가 지워진 등록 정보를 정리한다
        branch_exists = bool(
            run_git(["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], self.repo, check=False)
        )
        if branch_exists:
            # 디렉터리만 사라지고 브랜치가 남은 경우: 이전 작업을 이어가도록 다시 연결한다 (K19).
            # 기준 SHA를 모르면 이어갈 수 없으므로 차단한다.
            if not meta.exists():
                raise GitError(f"브랜치 {branch}는 있으나 기준 SHA 기록이 없음")
            self.root.mkdir(parents=True, exist_ok=True)
            run_git(["worktree", "add", "-q", str(path), branch], self.repo)
            return Worktree(path, branch, meta.read_text().strip())
        base = head_sha(self.repo)
        self.root.mkdir(parents=True, exist_ok=True)
        # 기준 SHA를 먼저 기록한다. worktree 생성 뒤에 기록하면 그 사이에 죽었을 때
        # 이후 prepare가 '기준 SHA 기록 없음'으로 영구히 막힌다 (v2 리뷰 2회차 지적).
        meta.write_text(base)
        try:
            run_git(["worktree", "add", "-q", "-b", branch, str(path), base], self.repo)
        except GitError:
            meta.unlink(missing_ok=True)
            raise
        return Worktree(path, branch, base)

    def _registered_worktrees(self) -> dict[Path, str]:
        """등록된 worktree 경로와 그 브랜치 (detached면 빈 문자열)."""
        out = run_git(["worktree", "list", "--porcelain"], self.repo)
        found: dict[Path, str] = {}
        current: Path | None = None
        for line in out.splitlines():
            if line.startswith("worktree "):
                current = Path(line[len("worktree ") :]).resolve()
                found[current] = ""
            elif line.startswith("branch ") and current is not None:
                found[current] = line[len("branch ") :]
        return found

    def snapshot(self, wt: Worktree, message: str) -> Snapshot:
        """worktree의 현재 상태를 오케스트레이터 이름으로 커밋하고 SHA를 돌려준다."""
        run_git(["add", "-A"], wt.path)
        staged = run_git(["diff", "--cached", "--name-only"], wt.path).strip()
        if staged:
            run_git([*_COMMIT_CONFIG, "commit", "--no-verify", "-q", "-m", message], wt.path)
        sha = head_sha(wt.path)
        return Snapshot(sha=sha, changed_files=changed_paths(wt.path, wt.base_sha, sha))

    def export(self, sha: str) -> Path:
        """스냅샷 SHA의 blob을 그대로 새 디렉터리에 써서 돌려준다 (검증용 복사본).

        - git archive를 쓰지 않는다. archive는 트리 안의 .gitattributes(export-ignore,
          export-subst)를 따르므로, 에이전트가 속성 파일로 테스트를 빼거나 내용을 바꿀 수 있다
          (v2 리뷰 2회차 지적). ls-tree와 cat-file로 객체를 그대로 쓴다.
        - 부를 때마다 새 디렉터리를 만든다. 이전 리뷰나 검사가 남긴 쓰기가 섞이지 않게 한다.
        - 저장소 밖을 가리키는 심볼릭 링크와 하위 모듈은 거절한다.
        """
        dest = self.export_root / f"{sha[:12]}-{uuid.uuid4().hex[:8]}"
        if leaked := config_in_ancestors(dest / "x"):
            # 생성 때만 보면, 앞 검사(pytest)가 실행한 구현 코드가 복사본의 부모에 설정을
            # 심어 다음 복사본의 도구를 바꿀 수 있다. 복사본마다 다시 본다 (10회차 A)
            raise GitError(f"복사본 위치의 상위에 검사 도구 설정이 생김: {leaked[:3]}")
        try:
            listing = run_git_bytes(["ls-tree", "-r", "-z", "--full-tree", sha], self.repo).decode(
                "utf-8", errors="surrogateescape"
            )
            entries: list[tuple[str, str, str]] = []
            for item in filter(None, listing.split("\0")):
                meta_part, rel = item.split("\t", 1)
                mode, kind, oid = meta_part.split()
                if kind != "blob":
                    raise GitError(f"하위 모듈 등 blob이 아닌 항목은 지원하지 않음: {rel}")
                entries.append((mode, oid, rel))
            dest.mkdir(parents=True)
            batch = "".join(f"{oid}\n" for _m, oid, _r in entries).encode()
            raw = run_git_bytes(["cat-file", "--batch"], self.repo, stdin=batch)
            pos = 0
            for mode, oid, rel in entries:
                header_end = raw.index(b"\n", pos)
                size = int(raw[pos:header_end].split()[2])
                body = raw[header_end + 1 : header_end + 1 + size]
                pos = header_end + 1 + size + 1
                _write_entry(dest, rel, mode, body, oid)
            # 링크는 쓰는 순간에만 확인하면, 나중에 쓴 링크와 엮여 밖을 가리킬 수 있다
            # (예: q/b -> d/../.. 를 먼저, q/d -> .. 를 나중에). 다 쓴 뒤 실제 경로로 다시 본다
            # (9회차 A)
            root = dest.resolve()
            for mode, _oid, rel in entries:
                if mode == "120000" and not Path(os.path.realpath(dest / rel)).is_relative_to(root):
                    raise GitError(f"복사본 밖을 가리키는 심볼릭 링크 조합: {rel}")
        except (subprocess.SubprocessError, OSError, ValueError, IndexError, RuntimeError) as exc:
            # RuntimeError: Python 3.12의 Path.resolve()는 순환 링크(a -> b, b -> a)에서 이것을
            # 던진다. 복사본 준비 실패로 바꿔 리뷰와 검사가 역할별, 검사별로 기록한다 (10회차 B)
            raise GitError(f"스냅샷 {sha[:12]} 내보내기 실패: {exc}") from exc
        return dest

    def user_repo_state(self) -> tuple[str, str]:
        """사용자 저장소의 (HEAD, 상태). 에이전트 호출 전후 비교에 쓴다.

        git이 무시하는 파일도 본다 (5회차 B). 무시된 파일은 내용 대신 크기, 수정 시각, 권한으로
        본다. 큰 가상환경도 감시 대상이 되므로 내용을 읽지 않는다. 수정 시각까지 되돌리는
        변경은 잡지 못한다 (기록된 한계).
        """
        status = run_git_bytes(
            ["status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching"],
            self.repo,
        ).decode("utf-8", errors="surrogateescape")
        h = hashlib.sha256(status.encode("utf-8", "surrogateescape"))
        for entry in filter(None, status.split("\0")):
            if not entry.startswith("!! "):
                continue
            path = self.repo / entry[3:]
            try:
                st = path.lstat()
            except OSError:
                h.update(b"E" + entry.encode("utf-8", "surrogateescape"))
                continue
            h.update(f"{entry}|{st.st_size}|{st.st_mtime_ns}|{st.st_mode}".encode(
                "utf-8", "surrogateescape"))  # fmt: skip
        return head_sha(self.repo), h.hexdigest()

    def remove(self, wt: Worktree) -> None:
        """AgentFlow가 만든 worktree만 지운다. 사용자 작업 트리는 건드리지 않는다."""
        if self.root not in wt.path.resolve().parents:
            raise GitError("AgentFlow 작업 공간 밖의 경로는 지우지 않음")
        run_git(["worktree", "remove", "--force", str(wt.path)], self.repo)


def _write_entry(dest: Path, rel: str, mode: str, body: bytes, oid: str) -> None:
    target = (dest / rel).resolve()
    if not target.is_relative_to(dest.resolve()):
        raise GitError(f"작업 공간 밖을 가리키는 경로: {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode == "120000":  # 심볼릭 링크: 목적지가 복사본 안일 때만 만든다
        link = body.decode("utf-8", errors="strict")
        if os.path.isabs(link) or not (target.parent / link).resolve().is_relative_to(
            dest.resolve()
        ):
            raise GitError(f"복사본 밖을 가리키는 심볼릭 링크: {rel} -> {link}")
        target.symlink_to(link)
        return
    target.write_bytes(body)
    if mode == "100755":
        target.chmod(0o755)
    algo = hashlib.sha256 if len(oid) == 64 else hashlib.sha1  # SHA-256 형식 저장소도 지원
    if algo(b"blob %d\0" % len(body) + body, usedforsecurity=False).hexdigest() != oid:
        raise GitError(f"객체 내용 불일치: {rel}")


def tree_hash(root: Path) -> str:
    """디렉터리 내용의 해시. 리뷰 전후 복사본 변경 감지에 쓴다 (AC-07.4 일부).

    - 루트와 하위 디렉터리의 권한도 넣는다 (M3 교차 리뷰 B2).
    - 링크를 따라가지 않는다. 일반 파일만 읽고, FIFO 같은 특수 파일은 종류만 넣는다.
      읽다 막히거나 멈추지 않게 하기 위함이다 (A3).
    - 읽을 수 없는 항목은 오류 표시를 넣는다. 리뷰 전에는 모두 읽혔으므로 지문이 달라져
      그 리뷰만 무효가 된다. 예외로 실행 전체가 죽지 않는다.
    """
    h = hashlib.sha256()

    def entry(p: Path, rel: bytes) -> None:
        try:
            st = p.lstat()
        except OSError as exc:
            h.update(b"E" + rel + str(exc.errno).encode() + b"\0")
            return
        perm = oct(stat.S_IMODE(st.st_mode)).encode()
        if stat.S_ISLNK(st.st_mode):
            h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
        elif stat.S_ISREG(st.st_mode):
            try:
                digest = hashlib.sha256(p.read_bytes()).digest()
            except OSError as exc:
                h.update(b"E" + rel + str(exc.errno).encode() + b"\0")
                return
            h.update(b"F" + rel + b"\0" + perm + digest)
        elif stat.S_ISDIR(st.st_mode):
            h.update(b"D" + rel + b"\0" + perm)
        else:
            h.update(b"S" + rel + b"\0" + oct(stat.S_IFMT(st.st_mode)).encode() + perm)

    entry(root, b".")
    for dirpath, dirnames, filenames in os.walk(
        root, onerror=lambda e: h.update(b"W" + str(e).encode())
    ):
        dirnames.sort()
        base = Path(dirpath)
        for name in sorted([*dirnames, *filenames]):
            p = base / name
            entry(p, str(p.relative_to(root)).encode("utf-8", "surrogateescape"))
    return h.hexdigest()
