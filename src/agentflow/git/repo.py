"""Git 저장소와 작업별 worktree 관리 (AF-06).

원칙:
- git은 인자 배열로만 실행한다. 사용자 저장소에 reset, clean, checkout으로 손대지 않는다.
- 사용자 저장소에 커밋되지 않은 변경이 있으면 작업 공간을 만들지 않는다 (AC-06.2).
- 스냅샷 커밋은 오케스트레이터가 만든다. 에이전트가 보고한 SHA를 믿지 않는다 (ADR-0009).
- 스냅샷 커밋은 저장소 hook을 실행하지 않는다 (--no-verify). 저장소 내용은 신뢰할 수 없는 입력이다.

worktree는 보안 경계가 아니다. 변경 추적을 위한 분리일 뿐이다 (PRD §10).
"""

from __future__ import annotations

import fnmatch
import io
import os
import shutil
import subprocess  # nosec B404  (git을 고정 인자 배열로만 실행)
import tarfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

GIT = shutil.which("git") or "git"

# 스냅샷 커밋에만 쓰는 설정. 사용자 전역 설정(서명, hook 등)에 영향받지 않게 한다.
_COMMIT_CONFIG = [
    "-c", "user.name=AgentFlow",
    "-c", "user.email=agentflow@localhost",
    "-c", "commit.gpgsign=false",
    "-c", "core.hooksPath=/dev/null",
]  # fmt: skip

ALWAYS_FORBIDDEN = [".git/**", ".env", ".env.*", "**/.env", "**/.env.*", "**/*.pem", "**/id_rsa*"]


class GitError(Exception):
    pass


class DirtyRepositoryError(GitError):
    """사용자 저장소에 커밋되지 않은 변경이 있음. 작업을 차단한다 (AC-06.2)."""


def run_git(args: Sequence[str], cwd: Path, *, check: bool = True) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    proc = subprocess.run(  # noqa: S603  # nosec B603
        [GIT, *args], cwd=cwd, capture_output=True, text=True, env=env, timeout=120
    )
    if check and proc.returncode != 0:
        raise GitError(
            f"git {' '.join(args[:3])} 실패 (exit {proc.returncode}): {proc.stderr[-500:]}"
        )
    return proc.stdout


def git_toplevel(path: Path) -> Path | None:
    """path가 Git 작업 트리 안이면 최상위 경로, 아니면 None."""
    if not path.is_dir():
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


def path_allowed(path: str, allowed: Sequence[str]) -> bool:
    if any(fnmatch.fnmatch(path, pat) for pat in ALWAYS_FORBIDDEN):
        return False
    return any(fnmatch.fnmatch(path, pat) for pat in allowed)


def disallowed_paths(changed: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """허용 경로 밖 변경 목록 (AC-06.3)."""
    return [p for p in changed if not path_allowed(p, allowed)]


def changed_paths(cwd: Path, base: str, sha: str) -> list[str]:
    """base와 sha 사이에 바뀐 모든 경로.

    --no-renames: 이름 변경을 '삭제 + 추가'로 보고하게 해 원래 경로가 빠지지 않게 한다.
    기본 rename 감지를 쓰면 허용 경로 밖 파일을 안으로 옮겨도 원래 경로가 보이지 않는다
    (v2 리뷰 1회차 high). -z: 공백이나 비ASCII 경로가 따옴표나 이스케이프로 바뀌지 않게 한다.
    """
    out = run_git(["diff", "--name-only", "--no-renames", "-z", base, sha], cwd)
    return sorted(p for p in out.split("\0") if p)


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


class WorktreeManager:
    """작업별 브랜치와 worktree를 만든다. worktree는 대상 저장소 밖(runtime)에 둔다."""

    def __init__(self, repo: Path, root: Path) -> None:
        self.repo = repo.resolve()
        self.root = root.resolve()

    def prepare(self, task_key: str, baseline_version: int) -> Worktree:
        """작업 worktree를 만든다. 이미 있으면 재사용한다 (재시도는 이전 변경 위에서 이어간다).

        기준 SHA는 worktree 밖의 메타 파일에 기록한다. 대상 저장소 설정을 바꾸지 않기 위함이다.
        """
        name = f"v{baseline_version}-{task_key}"
        branch = f"agentflow/v{baseline_version}/{task_key}"
        path = self.root / name
        meta = self.root / f"{name}.base"
        if path.exists():
            if not meta.exists():
                raise GitError(f"기존 worktree에 기준 SHA 기록이 없음: {path}")
            return Worktree(path, branch, meta.read_text().strip())
        if is_dirty(self.repo):
            raise DirtyRepositoryError(
                "대상 저장소에 커밋되지 않은 변경이 있어 작업을 시작하지 않음 (사용자 파일 보호)"
            )
        base = head_sha(self.repo)
        self.root.mkdir(parents=True, exist_ok=True)
        run_git(["worktree", "add", "-q", "-b", branch, str(path), base], self.repo)
        meta.write_text(base)
        return Worktree(path, branch, base)

    def snapshot(self, wt: Worktree, message: str) -> Snapshot:
        """worktree의 현재 상태를 오케스트레이터 이름으로 커밋하고 SHA를 돌려준다."""
        run_git(["add", "-A"], wt.path)
        staged = run_git(["diff", "--cached", "--name-only"], wt.path).strip()
        if staged:
            run_git([*_COMMIT_CONFIG, "commit", "--no-verify", "-q", "-m", message], wt.path)
        sha = head_sha(wt.path)
        return Snapshot(sha=sha, changed_files=changed_paths(wt.path, wt.base_sha, sha))

    def export(self, sha: str) -> Path:
        """스냅샷 SHA의 내용을 별도 디렉터리에 풀어 돌려준다 (읽기 전용 검증용 복사본).

        검사와 리뷰는 이 복사본에서 실행한다. 작업 worktree에서 돌리면 검사 부산물
        (__pycache__ 등)이 다음 스냅샷에 섞이고, 검사 대상이 정확히 그 SHA라는 보장도 없다.
        같은 SHA는 한 번만 푼다 (내용이 같으므로).
        """
        dest = self.root / "exports" / sha
        if dest.exists():
            return dest
        try:
            data = subprocess.run(  # noqa: S603  # nosec B603
                [GIT, "archive", "--format=tar", sha],
                cwd=self.repo,
                capture_output=True,
                check=True,
                timeout=120,
            ).stdout
            tmp = dest.with_name(f"{sha}.partial")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(tmp, filter="data")  # 경로 탈출, 링크 공격 차단
            tmp.rename(dest)  # 다 풀린 뒤에만 보이게 한다
        except (subprocess.SubprocessError, OSError, tarfile.TarError) as exc:
            raise GitError(f"스냅샷 {sha[:12]} 내보내기 실패: {exc}") from exc
        return dest

    def remove(self, wt: Worktree) -> None:
        """AgentFlow가 만든 worktree만 지운다. 사용자 작업 트리는 건드리지 않는다."""
        if self.root not in wt.path.resolve().parents:
            raise GitError("AgentFlow 작업 공간 밖의 경로는 지우지 않음")
        run_git(["worktree", "remove", "--force", str(wt.path)], self.repo)
