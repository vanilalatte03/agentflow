"""K16~K19 수정 후 재리뷰(docs/reviews/v2-K19-AF-03-06/round1) 지적 회귀 테스트."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_worktree import GOOD_IMPL, make_runner, seed_sample, writes

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.git.repo import GIT, DirtyRepositoryError, WorktreeManager, run_git
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, invalidate_task
from agentflow.persistence.schema import Requirement, Task
from agentflow.testing.sample_repo import make_sample_repo
from conftest import PASSING_CHECK, implementer_ok, requirement_specs, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
ACCEPTANCE = "tests/acceptance/test_slugify_acceptance.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit")


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


# ------------------------------------------------- high (A): 기준 SHA 메타 파일 조작
async def test_rewriting_base_meta_to_hide_out_of_scope_change_is_blocked(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """공격 순서 재현: (1) 허용 경로 밖 변경으로 실패
    (2) 메타 파일의 기준 SHA를 실패한 스냅샷으로 바꿈.

    바꾸지 않았다면 (3)에서 밖의 변경이 비교 범위에서 빠져 통과할 수 있었다.
    """
    pid = seed_sample(sf, repo)
    cheat = {**GOOD_IMPL, ACCEPTANCE: "def test_x():\n    pass\n"}

    def rewrite_meta(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        wd = Path(req.workdir)
        head = run_git(["rev-parse", "HEAD"], wd).strip()  # 1회차의 실패한 스냅샷
        (wd.parent / f"{wd.name}.base").write_text(head)
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [writes(cheat), rewrite_meta], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "변경 감지" in task.blocked_reason


async def test_base_meta_changed_between_runs_is_detected_by_db(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """에이전트 호출 밖에서 메타 파일이 바뀌어도 DB 기록과 대조해 차단한다."""
    pid = seed_sample(sf, repo)
    wrong = {"textkit/slug.py": "def slugify(text: str) -> str:\n    return text\n"}
    fake = FakeAdapter({IMPL: [writes(wrong)], A: [review()], B: [review()]})
    runner = make_runner(sf, tmp_path, manager, fake)
    run_id = runner.start_run(pid)
    with sf() as s:
        tid = s.scalars(select(Task.id)).one()
    config = runner._config  # pyright: ignore[reportPrivateUsage]
    config.max_fix_retries = 0
    await runner.run_task(run_id, tid)  # 한 번 실행 (실패해 blocked)
    meta = manager.root / "v1-T-001.base"
    meta.write_text("0" * 40)
    from agentflow.orchestration.planning import unblock_task

    with sf.begin() as s:
        unblock_task(s, tid, "재시도")
    await runner.run_task(run_id, tid)
    with sf() as s:
        task = s.get_one(Task, tid)
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "기준 SHA 기록 불일치" in task.blocked_reason


# ------------------------------------------------- medium (A): UTF-8이 아닌 파일 이름
async def test_non_utf8_filename_fails_snapshot_instead_of_crashing(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    pid = seed_sample(sf, repo)

    def weird_name(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        name = os.path.join(os.fsencode(req.workdir), b"textkit", b"\xff.py")
        fd = os.open(name, os.O_CREAT | os.O_WRONLY, 0o644)
        os.close(fd)
        return writes(GOOD_IMPL)(req)

    def cleanup(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        os.unlink(os.path.join(os.fsencode(req.workdir), b"textkit", b"\xff.py"))
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [weird_name, cleanup], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert "허용 경로 밖 변경" in impl_prompts[1]
    with sf() as s:
        assert s.scalars(select(Task)).one().status == "verified"


# ------------------------------------------------- medium (A): 전역 git 설정의 filter
def test_global_git_config_filter_is_not_executed(
    repo: Path, manager: WorktreeManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "FILTER_RAN"
    script = tmp_path / "filter.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat\n")
    script.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f'[filter "x"]\n\tclean = {script}\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    wt = manager.prepare("T-001", 1)
    (wt.path / ".gitattributes").write_text("* filter=x\n")
    (wt.path / "textkit" / "a.py").write_text("A = 1\n")
    manager.snapshot(wt, "s")
    assert not marker.exists()
    # 대조 실험: 방어 없이 같은 HOME으로 git add를 하면 filter가 실행된다
    (wt.path / "textkit" / "b.py").write_text("B = 1\n")
    subprocess.run([GIT, "add", "-A"], cwd=wt.path, capture_output=True, check=False)  # noqa: S603
    assert marker.exists()


# ------------------------------------------------- low (A, B): 재사용 경로의 dirty 검사
def test_dirty_repo_blocks_reuse_too(repo: Path, manager: WorktreeManager) -> None:
    manager.prepare("T-001", 1)
    (repo / "wip.txt").write_text("사용자 작업 중\n")
    with pytest.raises(DirtyRepositoryError):
        manager.prepare("T-001", 1)
    assert (repo / "wip.txt").read_text() == "사용자 작업 중\n"


# ------------------------------------------------- low (A): 통합 직전 pending 시 요구사항 상태
async def test_requirement_status_synced_when_pending_before_integration(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    chain = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"])]
    seeded = seed(sf, tasks=chain, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]

    def invalidate_during_t2(req: AgentRequest) -> FakeReply:
        if req.task_id == "T-2":
            with sf.begin() as s:
                invalidate_task(s, t1, "동시 무효화")
        return implementer_ok()(req)

    fake = FakeAdapter({IMPL: [invalidate_during_t2], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)
    run_id = runner.start_run(seeded.project_id)
    await runner.run_task(run_id, t1)
    assert (await runner.run_task(run_id, t2)).value == "pending"
    with sf() as s:
        r2 = s.scalars(select(Requirement).where(Requirement.external_id == "R-02")).one()
    assert r2.status == "pending"
