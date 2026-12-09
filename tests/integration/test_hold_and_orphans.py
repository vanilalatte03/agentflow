"""보안 hold 유지, 고아 작업 복구(AF-10), 선행 ABA, worktree 분리 (K19 재리뷰 2회차 지적)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.domain.states import TaskEvent
from agentflow.git.repo import WorktreeManager, run_git
from agentflow.orchestration.planning import refresh_readiness, release_hold
from agentflow.orchestration.runner import (
    RunnerConfig,
    TaskRunner,
    apply_event,
    invalidate_task,
    recover_orphans,
)
from agentflow.persistence.schema import Attempt, Event, Run, Task, utcnow
from agentflow.testing.sample_repo import make_sample_repo
from conftest import (
    PASSING_CHECK,
    PY,
    drive_to_verified,
    implementer_ok,
    requirement_specs,
    review,
    seed,
)

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
CHAIN = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"])]


def runner_for(
    sf: sessionmaker[Session], tmp_path: Path, fake: FakeAdapter, run_lease_sec: float = 120.0
) -> TaskRunner:
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
        run_lease_sec=run_lease_sec,
    )  # fmt: skip
    return TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def statuses(sf: sessionmaker[Session]) -> dict[str, str]:
    with sf() as s:
        return {t.key: t.status for t in s.scalars(select(Task).order_by(Task.id))}


# ------------------------------------------------- high (A): 보안 차단은 무효화로 풀리지 않는다
def test_security_hold_survives_invalidation_until_released(sf: sessionmaker[Session]) -> None:
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
        apply_event(s, None, t2, TaskEvent.START)
        apply_event(s, None, t2, TaskEvent.ENVIRONMENT_ERROR)
        task = s.get_one(Task, t2)
        task.blocked_reason = task.hold_reason = "공유 .git 변경 감지 (보안)"
        invalidate_task(s, t1, "선행 무효")
    assert statuses(sf)["T-2"] == "pending"  # AC-03.4: pending으로는 간다
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
    assert statuses(sf)["T-2"] == "pending"  # 그러나 hold 때문에 ready가 되지 않는다
    with sf.begin() as s:
        assert s.get_one(Task, t2).hold_reason is not None
        release_hold(s, t2, "사람이 .git 확인")
    assert statuses(sf)["T-2"] == "ready"


async def test_tamper_block_sets_hold(sf: sessionmaker[Session], tmp_path: Path) -> None:
    from test_worktree import GOOD_IMPL, seed_sample, writes

    repo = make_sample_repo(tmp_path / "textkit")
    manager = WorktreeManager(repo, tmp_path / "wt")
    pid = seed_sample(sf, repo)

    def tamper(req: AgentRequest) -> FakeReply:
        (repo / ".git" / "hooks" / "post-commit").write_text("#!/bin/sh\n")
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [tamper], A: [review()], B: [review()]})
    from test_worktree import make_runner

    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
    assert task.status == "blocked"
    assert task.hold_reason is not None and "공유 .git" in task.hold_reason


# ------------------------------------------------- AC-03.4 / AF-10: 죽은 실행의 작업 복구
def _stale_claim(sf: sessionmaker[Session], project_id: int, task_id: int) -> int:
    """다른 프로세스가 선점한 뒤 죽은 상황을 만든다: running 상태, heartbeat는 오래 전."""
    with sf.begin() as s:
        run = Run(
            project_id=project_id, status="running", heartbeat_at=utcnow() - timedelta(hours=1)
        )
        s.add(run)
        s.flush()
        apply_event(s, run.id, task_id, TaskEvent.START)
        s.get_one(Task, task_id).owner_run_id = run.id
        s.add(
            Attempt(
                attempt_key="dead",
                run_id=run.id,
                task_id=task_id,
                role="implementer",
                status="running",
            )
        )
        return run.id


async def test_run_project_recovers_orphan_and_finishes(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    dead_run = _stale_claim(sf, seeded.project_id, tid)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    await runner_for(sf, tmp_path, fake).run_project(seeded.project_id)
    with sf() as s:
        assert s.get_one(Task, tid).status == "verified"
        assert s.get_one(Run, dead_run).status == "failed"
        dead = s.scalars(select(Attempt).where(Attempt.attempt_key == "dead")).one()
        assert dead.status == "failed" and dead.error is not None and "orphaned" in dead.error


def test_live_owner_is_not_recovered(sf: sessionmaker[Session]) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    run_id = _stale_claim(sf, seeded.project_id, tid)
    with sf.begin() as s:
        s.get_one(Run, run_id).heartbeat_at = utcnow()  # 살아 있음
        assert recover_orphans(s, seeded.project_id) == []
    assert statuses(sf)["T-001"] == "running"


def test_invalidation_recovers_inflight_descendant_of_dead_run(sf: sessionmaker[Session]) -> None:
    """실행 루프가 죽어 확인할 주체가 없는 후속 작업은 무효화 시점에 바로 pending (AC-03.4)."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
    _stale_claim(sf, seeded.project_id, t2)
    with sf.begin() as s:
        assert t2 in invalidate_task(s, t1, "선행 무효")
    assert statuses(sf)["T-2"] == "pending"


async def test_sigkill_mid_agent_call_is_recovered_by_next_run(
    sf: sessionmaker[Session], tmp_path: Path, db_path: Path
) -> None:
    """AC-10.5 일부: 실제 프로세스를 에이전트 호출 도중 SIGKILL로 죽이고,
    다음 실행이 그 작업을 복구해 끝낸다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    child = subprocess.Popen(  # noqa: S603
        [PY, str(Path(__file__).parents[1] / "fixtures" / "crash_child.py"), str(db_path),
         str(tmp_path), str(seeded.project_id)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with sf() as s:
            if s.scalars(select(Attempt).where(Attempt.status == "running")).first():
                break
        await asyncio.sleep(0.1)
    else:
        child.kill()
        pytest.fail("자식 프로세스가 에이전트 호출 단계에 도달하지 못함")
    os.kill(child.pid, signal.SIGKILL)
    child.wait(timeout=10)
    assert statuses(sf)["T-001"] == "running"  # 죽은 채로 남은 상태

    await asyncio.sleep(1.2)  # lease(1초)를 넘긴다
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    await runner_for(sf, tmp_path, fake, run_lease_sec=1.0).run_project(seeded.project_id)
    with sf() as s:
        assert s.get_one(Task, tid).status == "verified"
        events = [e.event_type for e in s.scalars(select(Event).where(Event.task_id == tid))]
        assert "task_orphan_recovered" in events
        runs = list(s.scalars(select(Run).order_by(Run.id)))
    assert [r.status for r in runs] == ["failed", "completed"]
    with sf() as s:
        from agentflow.persistence.schema import Integration

        assert len(list(s.scalars(select(Integration)))) == 1  # AC-10.5: 중복 통합 없음


# ------------------------------------------------- low (A): 선행 ABA
async def test_predecessor_reverified_with_new_sha_forces_redo(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    swapped: list[bool] = []

    def swap_predecessor(req: AgentRequest) -> FakeReply:
        if req.task_id == "T-2" and not swapped:
            swapped.append(True)
            with sf.begin() as s:  # 무효화 후 다른 SHA로 다시 검증 (A -> B -> A)
                invalidate_task(s, t1, "교체")
                drive_to_verified(s, t1, "new-sha")
        return implementer_ok()(req)

    fake = FakeAdapter({IMPL: [swap_predecessor], A: [review()], B: [review()]})
    runner = runner_for(sf, tmp_path, fake)
    run_id = runner.start_run(seeded.project_id)
    await runner.run_task(run_id, t1)
    assert (await runner.run_task(run_id, t2)).value == "pending"
    with sf() as s:
        ev = s.scalars(
            select(Event).where(
                Event.task_id == t2, Event.event_type == "task_dependency_invalidated"
            )
        ).one()
    assert "선행 작업 검증 상실" in json.loads(ev.payload_json)["reason"]


# ------------------------------------------------- low (B): logs 이름 브랜치, worktree 분리
def test_branch_named_logs_is_in_fingerprint(tmp_path: Path) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    manager = WorktreeManager(repo, tmp_path / "wt")
    wt = manager.prepare("logs", 1)
    before = manager.integrity_fingerprint(wt)
    ref = repo / ".git" / "refs" / "heads" / "agentflow" / "v1" / "logs"
    ref.write_text("0" * 40 + "\n")
    assert manager.integrity_fingerprint(wt) != before


def test_two_tasks_get_separate_branches_and_worktrees(tmp_path: Path) -> None:
    """AC-06.1: 작업마다 별도 브랜치와 worktree. 한쪽 변경이 다른 쪽에 보이지 않는다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    manager = WorktreeManager(repo, tmp_path / "wt")
    a, b = manager.prepare("T-1", 1), manager.prepare("T-2", 1)
    a2 = manager.prepare("T-1", 2)  # 같은 키라도 기준선 버전이 다르면 분리
    assert len({a.path, b.path, a2.path}) == 3 and len({a.branch, b.branch, a2.branch}) == 3
    (a.path / "textkit" / "only_a.py").write_text("A = 1\n")
    manager.snapshot(a, "a")
    assert not (b.path / "textkit" / "only_a.py").exists()
    assert "only_a.py" not in run_git(["ls-tree", "-r", "--name-only", "HEAD"], b.path)
