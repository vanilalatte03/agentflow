"""AC-10.3 (v5): 작업당 실행 소유권 하나, (작업, 역할)당 활성 attempt 하나.

- 선점은 조건부 갱신이라 동시에 요청해도 한 실행만 성공한다 (스레드 동시 요청).
- 두 실행이 같은 프로젝트를 동시에 돌려도 작업마다 구현은 한 번, 통합도 한 번이다.
- 소유권을 잃은 실행은 그 작업의 상태와 기록을 바꾸지 못한다 (소유권 펜싱).
- 같은 (작업, 역할)의 활성 attempt 두 개는 DB가 거절한다. 리뷰 A, B는 동시에 활성일 수 있다.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, recover_orphans
from agentflow.persistence.db import make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Event, Integration, Run, Task, utcnow
from conftest import PASSING_CHECK, implementer_ok, requirement_specs, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def runner_for(sf: sessionmaker[Session], tmp_path: Path, fake: FakeAdapter) -> TaskRunner:
    tmp_path.mkdir(parents=True, exist_ok=True)  # 검사가 이 폴더에서 돈다
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    return TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def ok_fake() -> FakeAdapter:
    return FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})


# ------------------------------------------------------------------ 동시 선점
@pytest.mark.parametrize("trial", range(5))
def test_concurrent_claims_have_exactly_one_winner(
    sf: sessionmaker[Session], db_path: Path, tmp_path: Path, trial: int
) -> None:
    """AC-10.3: 8개 실행이 별도 연결로 같은 READY 작업을 동시에 선점하면 하나만 성공한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    n = 8
    runners: list[tuple[TaskRunner, int]] = []
    engines = [make_engine(db_path) for _ in range(n)]
    for engine in engines:
        r = runner_for(make_session_factory(engine), tmp_path, ok_fake())
        runners.append((r, r.start_run(seeded.project_id)))
    barrier = threading.Barrier(n)
    results: list[str] = []
    errors: list[BaseException] = []

    def claim(r: TaskRunner, run_id: int) -> None:
        barrier.wait()
        try:
            status, won = r._claim(run_id, tid)  # pyright: ignore[reportPrivateUsage]
            results.append("won" if won else status.value)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=claim, args=rt) for rt in runners]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    for engine in engines:
        engine.dispose()
    assert results.count("won") == 1 and len(results) == n, (results, errors)
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.status == "running" and task.owner_run_id in [rid for _, rid in runners]
        starts = s.scalars(
            select(Event).where(Event.task_id == tid, Event.event_type == "task_start")
        ).all()
    assert len(starts) == 1


async def test_two_runs_on_one_project_do_each_task_once(
    sf: sessionmaker[Session], db_path: Path, tmp_path: Path
) -> None:
    """AC-10.3, 10.4: 두 실행이 같은 프로젝트를 동시에 돌려도 작업마다 구현 1회, 통합 1회."""
    tasks = [TaskSpec(f"T-{i}", f"작업 {i}", ["R-01"]) for i in range(1, 5)]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(1))
    e1, e2 = make_engine(db_path), make_engine(db_path)
    f1, f2 = ok_fake(), ok_fake()
    try:
        await asyncio.gather(
            runner_for(make_session_factory(e1), tmp_path / "1", f1).run_project(seeded.project_id),
            runner_for(make_session_factory(e2), tmp_path / "2", f2).run_project(seeded.project_id),
        )
    finally:
        e1.dispose()
        e2.dispose()
    with sf() as s:
        assert {t.status for t in s.scalars(select(Task))} == {"verified"}
        impl = s.scalars(select(Attempt).where(Attempt.role == "implementer")).all()
        per_task = [a.task_id for a in impl]
        assert sorted(per_task) == sorted(set(per_task)) and len(per_task) == 4
        integrated = [i.task_id for i in s.scalars(select(Integration))]
    assert sorted(integrated) == sorted(seeded.task_ids.values())
    assert f1.calls(IMPL) + f2.calls(IMPL) == 4


# ------------------------------------------------------------------ 소유권 펜싱
async def test_run_that_lost_ownership_cannot_write(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3: 죽은 것으로 오판되어 소유권을 잃은 실행은 이후 그 작업을 바꾸지 못한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    runner = runner_for(sf, tmp_path, ok_fake())
    run_id = runner.start_run(seeded.project_id)

    def misjudged(req: AgentRequest) -> FakeReply:
        # 구현 호출 도중 다른 실행이 이 실행을 죽었다고 보고 작업을 회수한다
        with sf.begin() as s:
            s.get_one(Run, run_id).heartbeat_at = utcnow() - timedelta(hours=1)
            assert recover_orphans(s, seeded.project_id, 60.0) == [tid]
        return implementer_ok()(req)

    runner._adapters = {  # pyright: ignore[reportPrivateUsage]
        IMPL: FakeAdapter({IMPL: [misjudged]}),
        A: ok_fake(),
        B: ok_fake(),
    }
    status = await runner.run_task(run_id, tid)
    with sf() as s:
        task = s.get_one(Task, tid)
        assert status.value == task.status == "pending"
        assert task.snapshot_sha is None and task.owner_run_id is None
        impl = s.scalars(select(Attempt).where(Attempt.task_id == tid)).all()
        assert [(a.role, a.status) for a in impl] == [("implementer", "failed")]
        assert impl[0].error is not None and "orphaned" in impl[0].error
        # 소유권 상실 기록은 작업이 아니라 실행에 남는다. 작업 기록을 바꾸지 못한다는 기준
        # (AC-10.3 v5)을 이 기록도 지킨다 (AF-10 1회차 B5에서 시험 변경)
        assert not s.scalars(
            select(Event).where(Event.task_id == tid, Event.event_type == "ownership_lost")
        ).all()
        lost = s.scalars(
            select(Event).where(Event.run_id == run_id, Event.event_type == "ownership_lost")
        ).all()
    assert len(lost) == 1 and json.loads(lost[0].payload_json or "{}")["task_id"] == tid


async def test_reclaimed_task_is_finished_by_the_new_owner_only(
    sf: sessionmaker[Session], tmp_path: Path, db_path: Path
) -> None:
    """AC-10.3: 옛 실행이 구현 호출에 묶인 사이 새 실행(별도 스레드, 별도 연결)이 작업을 회수해
    끝까지 마친다. 옛 실행은 깨어난 뒤 그 작업에 아무것도 기록하지 못한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    old = runner_for(sf, tmp_path / "old", ok_fake())
    old_run = old.start_run(seeded.project_id)
    new_runs: list[int] = []
    errors: list[BaseException] = []

    def other_process() -> None:
        engine = make_engine(db_path)
        try:
            new = runner_for(make_session_factory(engine), tmp_path / "new", ok_fake())
            new_runs.append(asyncio.run(new.run_project(seeded.project_id)))
        except BaseException as exc:
            errors.append(exc)
        finally:
            engine.dispose()

    def slow_implementer(req: AgentRequest) -> FakeReply:
        with sf.begin() as s:  # 옛 실행의 heartbeat가 끊긴 것처럼 만든다
            s.get_one(Run, old_run).heartbeat_at = utcnow() - timedelta(hours=1)
        t = threading.Thread(target=other_process)  # 새 스레드는 소유권 표시를 물려받지 않는다
        t.start()
        t.join(timeout=60)
        return implementer_ok()(req)

    old._adapters = {  # pyright: ignore[reportPrivateUsage]
        IMPL: FakeAdapter({IMPL: [slow_implementer]}),
        A: ok_fake(),
        B: ok_fake(),
    }
    await old.run_task(old_run, tid)
    assert not errors and len(new_runs) == 1
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.status == "verified"
        old_attempts = s.scalars(select(Attempt).where(Attempt.run_id == old_run)).all()
        assert [(a.role, a.status) for a in old_attempts] == [("implementer", "failed")]
        events = s.scalars(select(Event).where(Event.task_id == tid)).all()
        old_writes = [e.event_type for e in events if e.run_id == old_run]
        assert old_writes == ["task_start"]  # 소유권 상실은 실행에만 기록 (1회차 B5)
        integrations = s.scalars(select(Integration)).all()
        assert len(integrations) == 1
        verified = [e for e in events if e.event_type == "task_integration_passed"]
        assert [e.run_id for e in verified] == new_runs


# ------------------------------------------------------------------ DB 제약
def test_two_active_attempts_for_one_task_role_are_rejected(sf: sessionmaker[Session]) -> None:
    """AC-10.3: 같은 (작업, 역할)의 활성 attempt 두 개는 DB가 거절한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        run = Run(project_id=seeded.project_id, status="running")
        s.add(run)
        s.flush()
        rid = run.id
        s.add(Attempt(attempt_key="a1", run_id=rid, task_id=tid, role="implementer"))
    with pytest.raises(IntegrityError), sf.begin() as s:
        s.add(Attempt(attempt_key="a2", run_id=rid, task_id=tid, role="implementer",
                      status="running"))  # fmt: skip
    with sf.begin() as s:  # 끝난 attempt는 제약에 걸리지 않는다
        s.scalars(select(Attempt)).one().status = "succeeded"
        s.add(Attempt(attempt_key="a3", run_id=rid, task_id=tid, role="implementer"))


def test_reviewers_a_and_b_may_be_active_together(sf: sessionmaker[Session]) -> None:
    """AC-10.3 v5: 리뷰 A와 B는 역할이 달라 동시에 활성일 수 있다 (리뷰 병렬 실행)."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        run = Run(project_id=seeded.project_id, status="running")
        s.add(run)
        s.flush()
        for role in ("reviewer_a", "reviewer_b"):
            s.add(Attempt(attempt_key=role, run_id=run.id, task_id=tid, role=role,
                          status="running"))  # fmt: skip
    with sf() as s:
        assert len(s.scalars(select(Attempt)).all()) == 2
