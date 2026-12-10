"""구현 격리 (AF-06). 실제 Git 저장소와 worktree로 시험한다."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import (
    DirtyRepositoryError,
    GitError,
    WorktreeManager,
    disallowed_paths,
    head_sha,
    is_dirty,
    run_git,
)
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Task, Verification
from agentflow.quality.checks import CheckSpec
from agentflow.testing.sample_repo import ALLOWED_PATHS, hook_marker, make_sample_repo
from conftest import review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit")


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


# ------------------------------------------------------------------ WorktreeManager
def test_prepare_creates_branch_outside_repo_and_leaves_user_tree(
    repo: Path, manager: WorktreeManager
) -> None:
    """AC-06.1: 작업별 브랜치와 worktree. 사용자 작업 트리와 HEAD는 그대로."""
    before = head_sha(repo)
    wt = manager.prepare("T-001", 1)
    assert wt.path.is_dir()
    assert repo not in wt.path.parents  # 대상 저장소 밖
    assert wt.base_sha == before
    assert head_sha(repo) == before
    assert not is_dirty(repo)
    assert "agentflow/v1/T-001" in run_git(["branch", "--list", "agentflow/*"], repo)
    assert manager.prepare("T-001", 1) == wt  # 재사용


def test_dirty_repo_is_blocked_and_user_files_untouched(
    repo: Path, manager: WorktreeManager
) -> None:
    """AC-06.2: 커밋되지 않은 사용자 변경이 있으면 차단. reset/clean으로 지우지 않는다."""
    (repo / "textkit" / "slug.py").write_text("# 사용자가 작업 중인 내용\n")
    (repo / "notes.txt").write_text("사용자 메모\n")
    with pytest.raises(DirtyRepositoryError):
        manager.prepare("T-001", 1)
    assert (repo / "textkit" / "slug.py").read_text() == "# 사용자가 작업 중인 내용\n"
    assert (repo / "notes.txt").read_text() == "사용자 메모\n"
    assert not manager.root.exists() or not any(manager.root.iterdir())


def test_untracked_file_alone_also_blocks(repo: Path, manager: WorktreeManager) -> None:
    (repo / "scratch.py").write_text("x = 1\n")
    with pytest.raises(DirtyRepositoryError):
        manager.prepare("T-001", 1)


def test_snapshot_commits_without_running_repo_hooks(repo: Path, manager: WorktreeManager) -> None:
    """오케스트레이터가 커밋한다. 저장소 pre-commit hook은 실행되지 않는다 (신뢰할 수 없는 입력)."""
    wt = manager.prepare("T-001", 1)
    (wt.path / "textkit" / "slug.py").write_text("def slugify(text: str) -> str:\n    return ''\n")
    snap = manager.snapshot(wt, "test snapshot")
    assert snap.sha != wt.base_sha
    assert snap.changed_files == ["textkit/slug.py"]
    author = run_git(["log", "-1", "--format=%an <%ae>"], wt.path).strip()
    assert author == "AgentFlow <agentflow@localhost>"
    assert not hook_marker(repo).exists()
    assert head_sha(repo) == wt.base_sha  # 사용자 브랜치는 그대로
    # 변경이 없으면 같은 SHA, 누적 변경 목록 유지
    again = manager.snapshot(wt, "no change")
    assert again.sha == snap.sha
    assert again.changed_files == ["textkit/slug.py"]


def test_hook_marker_works_when_hooks_run(repo: Path) -> None:
    """음성 검증: hook 표시 장치 자체가 동작하는지 (일반 커밋에서는 hook이 실행된다)."""
    import subprocess

    from agentflow.git.repo import GIT

    (repo / "x.txt").write_text("x")
    run_git(["add", "x.txt"], repo)
    # run_git은 항상 hook을 끄므로, 사용자가 하듯 git을 직접 부른다
    subprocess.run(  # noqa: S603
        [GIT, "-c", "user.name=u", "-c", "user.email=u@x", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "x"], cwd=repo, check=True,
    )  # fmt: skip
    assert hook_marker(repo).read_text().split() == ["pre-commit", "post-commit"]


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("textkit/slug.py", True),
        ("tests/unit/test_slug.py", True),
        ("tests/acceptance/test_slugify_acceptance.py", False),
        ("pyproject.toml", False),
        ("textkit/.env", False),
        (".env", False),
        ("textkit/key.pem", False),
        # 게이트 도구 설정과 pytest 훅 (M3 교차 리뷰 4회차 A, K26)
        ("tests/unit/conftest.py", False),
        ("textkit/pyproject.toml", False),
        ("textkit/ruff.toml", False),
        ("tests/unit/pytest.ini", False),
        ("textkit/pyrightconfig.json", False),
        ("textkit/sitecustomize.py", False),
        ("textkit/evil.pth", False),
        # pytest 9가 읽는 설정 파일 (6회차 A, 9.2.0에서 실제로 읽는 것을 확인)
        ("textkit/pytest.toml", False),
        ("textkit/.pytest.toml", False),
        ("tests/unit/.pytest.ini", False),
    ],
)
def test_allowed_paths(path: str, allowed: bool) -> None:
    """AC-06.3: 허용 경로와 항상 금지되는 경로."""
    assert (disallowed_paths([path], ALLOWED_PATHS) == []) is allowed


def test_remove_refuses_paths_outside_root(manager: WorktreeManager, repo: Path) -> None:
    wt = manager.prepare("T-001", 1)
    from agentflow.git.repo import Worktree

    with pytest.raises(GitError):
        manager.remove(Worktree(repo, "main", wt.base_sha))
    manager.remove(wt)
    assert not wt.path.exists()
    assert (repo / "textkit" / "slug.py").exists()


# ------------------------------------------------------------------ 실행 루프와 연결
def writes(
    files: dict[str, str], claim_sha: str | None = "bogus-agent-sha"
) -> Callable[[AgentRequest], FakeReply]:
    """요청의 workdir에 파일을 쓰는 가짜 구현 에이전트. SHA는 일부러 엉터리로 보고한다."""

    def reply(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        for rel, content in files.items():
            target = Path(req.workdir) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        return FakeReply({"task_id": req.task_id, "commit_sha": claim_sha, "summary": "구현"})

    return reply


GOOD_IMPL = {
    "textkit/slug.py": (
        "import re\n\n\ndef slugify(text: str) -> str:\n"
        "    s = re.sub(r'[^0-9a-z가-힣]+', '-', text.lower())\n    return s.strip('-')\n"
    ),
    "tests/unit/test_slug.py": (
        "from textkit.slug import slugify\n\n\ndef test_basic() -> None:\n"
        "    assert slugify('A B') == 'a-b'\n"
    ),
}

ACCEPTANCE = CheckSpec("pytest", [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])


def make_runner(
    sf: sessionmaker[Session], tmp_path: Path, manager: WorktreeManager, fake: FakeAdapter
) -> TaskRunner:
    config = RunnerConfig(
        checks=[ACCEPTANCE],
        workdir=tmp_path,
        evidence_dir=tmp_path / "ev",
        workspace=manager,
        allowed_paths=ALLOWED_PATHS,
        required_checks=["pytest"],  # 이 시험들은 수용 테스트 실행만 본다
        allow_reduced_checks=True,
    )
    return TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def seed_sample(sf: sessionmaker[Session], repo: Path) -> int:
    seeded = seed(
        sf,
        reqs=[RequirementSpec("S-01", "slugify")],
        tasks=[TaskSpec("T-001", "slugify 구현", ["S-01"])],
        repo_path=str(repo),
    )
    return seeded.project_id


async def test_runner_uses_orchestrator_snapshot_and_runs_checks_in_worktree(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """에이전트가 보고한 SHA가 아니라 오케스트레이터가 만든 스냅샷을 리뷰, 검사, 검증에 쓴다."""
    pid = seed_sample(sf, repo)
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)

    with sf() as s:
        task = s.scalars(select(Task)).one()
        assert task.status == "verified"
        assert task.verified_sha is not None and task.verified_sha != "bogus-agent-sha"
        wt_path = manager.root / "v1-T-001"
        assert head_sha(wt_path) == task.verified_sha
        reviewer_prompts = [json.loads(r.prompt) for r in fake.requests if r.role is not IMPL]
        assert {p["commit_sha"] for p in reviewer_prompts} == {task.verified_sha}
        checks = {v.check_type: v.status for v in s.scalars(select(Verification))}
    assert checks["check:allowed_paths"] == "passed"
    assert checks["check:pytest"] == "passed"  # 수용 테스트가 worktree에서 실제로 통과
    assert not is_dirty(repo)
    assert not hook_marker(repo).exists()


async def test_editing_acceptance_tests_fails_the_snapshot(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """AC-06.3: 수용 테스트를 고친 스냅샷은 실패하고, 되돌린 뒤에야 통과한다."""
    pid = seed_sample(sf, repo)
    cheat = {
        **GOOD_IMPL,
        "tests/acceptance/test_slugify_acceptance.py": "def test_x():\n    pass\n",
    }
    original = (repo / "tests/acceptance/test_slugify_acceptance.py").read_text()
    fix = {**GOOD_IMPL, "tests/acceptance/test_slugify_acceptance.py": original}
    fake = FakeAdapter({IMPL: [writes(cheat), writes(fix)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)

    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert "허용 경로 밖 변경" in impl_prompts[1]
    assert "tests/acceptance/test_slugify_acceptance.py" in impl_prompts[1]
    with sf() as s:
        task = s.scalars(select(Task)).one()
        paths = [
            v.status
            for v in s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:allowed_paths")
                .order_by(Verification.id)
            )
        ]
        pytest_shas = {
            v.commit_sha
            for v in s.scalars(
                select(Verification).where(Verification.check_type == "check:pytest")
            )
        }
    assert paths == ["failed", "passed"]
    assert task.status == "verified"
    # 12회차 B(AC-09.2): 경로 위반 수정본도 리뷰 A/B와 검사 전체를 다시 실행한 뒤 게이트에서
    # 실패한다. 예전(ADR-0009 초판)에는 리뷰 전 사전 게이트로 리뷰를 건너뛰어 1회였다.
    assert (fake.calls(A), fake.calls(B)) == (2, 2)
    assert len(pytest_shas) == 2


async def test_failing_acceptance_tests_fail_the_gate(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    pid = seed_sample(sf, repo)
    wrong = {"textkit/slug.py": "def slugify(text: str) -> str:\n    return text\n"}
    fake = FakeAdapter({IMPL: [writes(wrong), writes(GOOD_IMPL)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
        pytest_runs = [
            v.status
            for v in s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:pytest")
                .order_by(Verification.id)
            )
        ]
    assert pytest_runs == ["failed", "passed"]
    assert task.status == "verified"
    assert task.retry_count == 1


async def test_dirty_repo_blocks_task(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    pid = seed_sample(sf, repo)
    (repo / "wip.txt").write_text("사용자 작업 중\n")
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "커밋되지 않은 변경" in task.blocked_reason
    assert fake.calls(IMPL) == 0
    assert (repo / "wip.txt").read_text() == "사용자 작업 중\n"


async def test_no_change_is_implementation_failure(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    pid = seed_sample(sf, repo)
    fake = FakeAdapter({IMPL: [writes({}), writes(GOOD_IMPL)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert "변경 없음" in impl_prompts[1]
    with sf() as s:
        assert s.scalars(select(Task)).one().status == "verified"


async def test_checks_do_not_pollute_agent_worktree(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """회귀: 검사가 작업 worktree에서 돌면 __pycache__가 다음 스냅샷에 섞여 경로 위반이 됐다."""
    pid = seed_sample(sf, repo)
    wrong = {"textkit/slug.py": "def slugify(text: str) -> str:\n    return text\n"}
    fake = FakeAdapter({IMPL: [writes(wrong), writes(GOOD_IMPL)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    wt_path = manager.root / "v1-T-001"
    assert run_git(["status", "--porcelain", "--untracked-files=all"], wt_path) == ""
    assert not list(wt_path.rglob("__pycache__"))


def test_export_matches_snapshot_exactly(repo: Path, manager: WorktreeManager) -> None:
    wt = manager.prepare("T-001", 1)
    (wt.path / "textkit" / "slug.py").write_text("X = 1\n")
    snap = manager.snapshot(wt, "s")
    (wt.path / "textkit" / "slug.py").write_text("X = 2  # 커밋 안 된 이후 변경\n")
    exported = manager.export(snap.sha)
    assert (exported / "textkit" / "slug.py").read_text() == "X = 1\n"
    assert not (exported / ".git").exists()
    again = manager.export(snap.sha)  # 같은 SHA라도 매번 새 복사본 (오염 방지)
    assert again != exported
    from agentflow.git.repo import tree_hash

    assert tree_hash(again) == tree_hash(exported)
