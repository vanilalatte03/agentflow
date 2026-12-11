"""AC-10.2: lease가 만료된 attempt를 고아로 식별한다. K30: heartbeat 루프가 DB 예외로 멈추지 않는다.

AF-10 리뷰 1회차(A, B medium): 고아 판정이 attempt의 lease_until이 아니라 실행 heartbeat만
보고 있어, 기록(lease_until)과 판정 기준이 따로 놀았다.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.states import TaskEvent
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, apply_event, recover_orphans
from agentflow.persistence.schema import Attempt, Event, Run, Task, utcnow
from conftest import PASSING_CHECK, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def _claimed_by_live_run(sf: sessionmaker[Session], project_id: int, task_id: int) -> int:
    with sf.begin() as s:
        run = Run(project_id=project_id, status="running", heartbeat_at=utcnow())
        s.add(run)
        s.flush()
        apply_event(s, run.id, task_id, TaskEvent.START)
        s.get_one(Task, task_id).owner_run_id = run.id
        return run.id


def _attempt(s: Session, run_id: int, task_id: int, key: str, lease: timedelta | None) -> None:
    s.add(
        Attempt(
            attempt_key=key,
            run_id=run_id,
            task_id=task_id,
            role="implementer",
            status="running",
            lease_until=None if lease is None else utcnow() + lease,
        )
    )


def test_expired_attempt_lease_marks_orphan_even_if_run_heartbeat_is_fresh(
    sf: sessionmaker[Session],
) -> None:
    """AC-10.2: 실행 heartbeat는 최근이지만 attempt lease가 지났으면 고아로 식별한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    run_id = _claimed_by_live_run(sf, seeded.project_id, tid)
    with sf.begin() as s:
        _attempt(s, run_id, tid, "expired", timedelta(seconds=-1))
    with sf.begin() as s:
        assert recover_orphans(s, seeded.project_id) == [tid]
    with sf() as s:
        att = s.scalars(select(Attempt)).one()
        assert att.status == "failed" and att.error == "orphaned (attempt lease 만료)"
        assert s.get_one(Task, tid).status == "pending"
        kinds = [e.event_type for e in s.scalars(select(Event).where(Event.task_id == tid))]
        assert "attempt_orphaned" in kinds


def test_live_lease_and_live_run_are_left_alone(sf: sessionmaker[Session]) -> None:
    """AC-10.2: lease가 남은 attempt와 살아 있는 실행은 건드리지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    run_id = _claimed_by_live_run(sf, seeded.project_id, tid)
    with sf.begin() as s:
        _attempt(s, run_id, tid, "live", timedelta(minutes=10))
    with sf.begin() as s:
        assert recover_orphans(s, seeded.project_id) == []
    with sf() as s:
        assert s.scalars(select(Attempt)).one().status == "running"
        assert s.get_one(Task, tid).status == "running"


def test_expired_attempt_on_settled_task_is_closed_so_role_can_run_again(
    sf: sessionmaker[Session],
) -> None:
    """AC-10.2, 10.3: 진행 중이 아닌 작업에 남은 만료 attempt도 닫는다. 남겨 두면 (작업, 역할)
    고유 제약 때문에 같은 역할의 새 attempt를 만들 수 없다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        run = Run(project_id=seeded.project_id, status="failed")
        s.add(run)
        s.flush()
        rid = run.id
        _attempt(s, rid, tid, "left-over", timedelta(seconds=-1))
    with sf.begin() as s:
        assert recover_orphans(s, seeded.project_id) == []  # 작업은 ready 그대로
        _attempt(s, rid, tid, "next", timedelta(minutes=10))  # 같은 역할의 새 attempt 가능
    with sf() as s:
        rows = {a.attempt_key: a.status for a in s.scalars(select(Attempt))}
    assert rows == {"left-over": "failed", "next": "running"}


async def test_intent_attempt_has_a_lease(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-10.1, 10.2: 외부 호출 전 의도 기록에도 lease가 있어, 그 단계에서 죽어도 식별된다."""
    seeded = seed(sf)
    leases: list[object] = []

    def look(req: AgentRequest) -> FakeReply:
        with sf() as s:
            leases.extend(a.lease_until for a in s.scalars(select(Attempt)))
        return implementer_ok()(req)

    fake = FakeAdapter({IMPL: [look], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)
    real_begin = runner._sf.begin  # pyright: ignore[reportPrivateUsage]
    seen_intent: list[object] = []

    @contextlib.contextmanager
    def spy() -> Generator[Session]:
        with real_begin() as s:
            yield s
            for obj in list(s.identity_map.values()):
                if isinstance(obj, Attempt) and obj.status == "intent":
                    seen_intent.append(obj.lease_until)

    runner._sf.begin = spy  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    await runner.run_project(seeded.project_id)
    assert seen_intent and all(v is not None for v in seen_intent)
    assert leases and all(v is not None for v in leases)


# ------------------------------------------------------------------ K30
async def test_heartbeat_survives_a_db_error_and_run_finishes(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """K30: heartbeat 기록이 한 번 실패해도 루프가 계속 돌고 실행 종료 기록도 남는다."""
    seeded = seed(sf)
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e", heartbeat_sec=0.05
    )
    fake = FakeAdapter({A: [review()], B: [review()]})

    async def slow_impl(req: AgentRequest) -> Any:
        await asyncio.sleep(0.4)  # heartbeat가 여러 번 돌 시간
        return await FakeAdapter({IMPL: [implementer_ok()]}).run(req)

    class Slow:
        name = "fake"
        is_fake_adapter = True

        async def run(self, req: AgentRequest) -> Any:
            return await slow_impl(req)

    runner = TaskRunner(sf, {IMPL: Slow(), A: fake, B: fake}, config)  # type: ignore[dict-item]
    real_begin = runner._sf.begin  # pyright: ignore[reportPrivateUsage]
    failed_once: list[bool] = []

    @contextlib.contextmanager
    def flaky() -> Generator[Session]:
        task = asyncio.current_task()
        if (
            task is not None
            and "TaskRunner._heartbeat" in repr(task.get_coro())
            and not failed_once
        ):
            failed_once.append(True)
            raise RuntimeError("database is locked (시험용)")
        with real_begin() as s:
            yield s

    runner._sf.begin = flaky  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    run_id = await runner.run_project(seeded.project_id)
    assert failed_once and runner.heartbeat_failures == 1
    with sf() as s:
        run = s.get_one(Run, run_id)
        assert run.status == "completed" and run.stopped_at is not None
        assert run.heartbeat_at is not None and run.heartbeat_at > run.started_at
