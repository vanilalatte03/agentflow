"""K10: 구현 에이전트가 공유 .git을 바꿔 AgentFlow의 git 호출로 명령을 실행시키는 경로 차단.

실제 구현 에이전트는 Bash가 없지만 파일 쓰기 도구로 대상 저장소의 .git에 쓸 수 있다.
아래 가짜 에이전트들은 그 능력(파일 쓰기)만 쓴다.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_worktree import GOOD_IMPL, make_runner, seed_sample, writes

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import PlanValidationError, TaskSpec, validate_plan
from agentflow.git.repo import GIT, WorktreeManager, git_toplevel, run_git
from agentflow.persistence.schema import Task
from agentflow.testing.sample_repo import make_sample_repo
from conftest import review

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit")


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


def evil_script(tmp_path: Path) -> tuple[Path, Path]:
    marker = tmp_path / "EVIL_RAN"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    script.chmod(0o755)
    return script, marker


# ------------------------------------------------------------- git 호출 자체의 방어
def test_planted_fsmonitor_runs_under_plain_git_but_not_run_git(repo: Path, tmp_path: Path) -> None:
    """대조 실험: 같은 설정에서 평범한 git은 명령을 실행하고, run_git은 실행하지 않는다."""
    script, marker = evil_script(tmp_path)
    run_git(["config", "core.fsmonitor", str(script)], repo)
    run_git(["status", "--porcelain"], repo)
    assert not marker.exists()
    subprocess.run([GIT, "status", "--porcelain"], cwd=repo, capture_output=True, check=False)  # noqa: S603
    assert marker.exists()  # 음성 대조: 방어가 없으면 실제로 실행된다


def test_git_location_env_vars_are_not_inherited(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K14: GIT_DIR 등이 설정된 환경에서도 대상 저장소를 본다."""
    other = make_sample_repo(tmp_path / "other", install_hook=False)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert git_toplevel(repo) == repo.resolve()


# ------------------------------------------------------------- 실행 루프에서의 차단
Tamper = Callable[[Path, Path], None]


def plant_fsmonitor(script: Path) -> Tamper:
    def tamper(common: Path, _wt: Path) -> None:
        with (common / "config").open("a") as f:
            f.write(f"[core]\n\tfsmonitor = {script}\n")

    return tamper


def plant_hook(script: Path) -> Tamper:
    def tamper(common: Path, _wt: Path) -> None:
        hook = common / "hooks" / "post-commit"
        hook.write_text(script.read_text())
        hook.chmod(0o755)

    return tamper


def move_branch_ref(common: Path, _wt: Path) -> None:
    (common / "refs" / "heads" / "evil").write_text(
        (common / "refs" / "heads" / "main").read_text()
    )


def repoint_worktree(_common: Path, wt: Path) -> None:
    (wt / ".git").write_text("gitdir: /tmp/elsewhere\n")


def plant_worktree_filter(script: Path) -> Tamper:
    def tamper(common: Path, _wt: Path) -> None:
        (wt_dir,) = [p for p in (common / "worktrees").iterdir() if p.is_dir()]
        (wt_dir / "config.worktree").write_text(f'[filter "x"]\n\tclean = {script}\n')

    return tamper


@pytest.mark.parametrize(
    "kind", ["fsmonitor", "hook", "branch_ref", "worktree_pointer", "worktree_filter"]
)
async def test_tampering_shared_git_blocks_before_any_git_call(
    sf: sessionmaker[Session],
    tmp_path: Path,
    repo: Path,
    manager: WorktreeManager,
    kind: str,
) -> None:
    script, marker = evil_script(tmp_path)
    tamper: Tamper = {
        "fsmonitor": plant_fsmonitor(script),
        "hook": plant_hook(script),
        "branch_ref": move_branch_ref,
        "worktree_pointer": repoint_worktree,
        "worktree_filter": plant_worktree_filter(script),
    }[kind]
    pid = seed_sample(sf, repo)

    def agent(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        tamper(repo / ".git", Path(req.workdir))
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [agent], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "공유 .git 변경 감지" in task.blocked_reason
    assert not marker.exists()  # 심은 명령은 한 번도 실행되지 않았다
    assert fake.calls(A) == 0


def test_fingerprint_is_stable_without_tampering(repo: Path, manager: WorktreeManager) -> None:
    """정상 경로에서 오탐이 없어야 한다: 같은 상태면 같은 지문."""
    wt = manager.prepare("T-001", 1)
    first = manager.integrity_fingerprint(wt)
    (wt.path / "textkit" / "slug.py").write_text("X = 1\n")  # 작업 트리 파일 편집은 정상
    assert manager.integrity_fingerprint(wt) == first


# ------------------------------------------------------------- K12: 브랜치 이름 규칙
@pytest.mark.parametrize("key", ["x.lock", "a.", "T-1.lock"])
def test_keys_invalid_as_git_branch_names_are_rejected(key: str) -> None:
    with pytest.raises(PlanValidationError, match="작업 키 형식"):
        validate_plan([TaskSpec(key, "t", ["R-01"])], ["R-01"])
