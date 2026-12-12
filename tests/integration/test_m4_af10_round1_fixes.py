"""AF-10 교차 리뷰 1회차 대응 (D11 기준으로 고친 지적).

- A1, B4: 소유권을 잃은 실행은 진행 중인 외부 호출을 끊고, 다른 작업도 더 선점하지 않는다.
  회수로 기록된 failed 상태를 덮어쓰지 않는다.
- A2: 리뷰 중 소유권을 잃으면 리뷰 오류로 바꿔 검사까지 돌리지 않는다.
- A4: 선행이 바뀌어 superseded가 된 같은 SHA는 표시만 바꿔 되살리지 않고 다시 통합한다.
- B6: 리뷰 A와 B는 실제로 겹쳐 실행되고, 그동안 두 역할의 활성 attempt가 함께 있다.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, recover_orphans
from agentflow.persistence.db import make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Event, Integration, Run, Task
from agentflow.quality.checks import CheckSpec
from conftest import PASSING_CHECK, implementer_ok, requirement_specs, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def ok_fake() -> FakeAdapter:
    return FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})


def make_runner(
    sf: sessionmaker[Session],
    tmp_path: Path,
    adapters: dict[AgentRole, object],
    checks: list[CheckSpec] | None = None,
    heartbeat_sec: float = 15.0,
) -> TaskRunner:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = RunnerConfig(
        checks=checks or [PASSING_CHECK],
        workdir=tmp_path,
        evidence_dir=tmp_path / "e",
        heartbeat_sec=heartbeat_sec,
    )
    return TaskRunner(sf, adapters, config)  # pyright: ignore[reportArgumentType]


@dataclass
class BlockingImplementer:
    """구현 호출이 취소될 때까지 붙잡고 있는다. 취소되었는지 기록한다."""

    entered: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    name: str = "blocking"
    is_fake_adapter: bool = True

    calls: int = 0

    async def run(self, request: AgentRequest) -> AgentResult:
        self.calls += 1
        if self.calls > 1:  # 회수된 실행이 다른 작업을 선점했다. 시험이 멈추지 않게 바로 끝낸다
            return await FakeAdapter({IMPL: [implementer_ok()]}).run(request)
        self.entered.set()
        try:
            await asyncio.sleep(5)  # heartbeat(0.05초)가 이 안에 끊어야 한다
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return await FakeAdapter({IMPL: [implementer_ok()]}).run(request)


async def test_revoked_run_cancels_in_flight_call_and_claims_nothing_more(
    sf: sessionmaker[Session], tmp_path: Path, db_path: Path
) -> None:
    """AC-10.3 (1회차 A1, B4): 다른 실행이 이 실행을 죽었다고 보고 회수하면, 진행 중인 구현
    호출이 취소되고 남은 READY 작업도 선점하지 않는다. 회수된 failed 기록은 그대로 남는다."""
    reqs = requirement_specs(2)
    seeded = seed(
        sf,
        tasks=[
            TaskSpec("T-001", "첫 작업", [reqs[0].external_id]),
            TaskSpec("T-002", "둘째 작업", [reqs[1].external_id]),
        ],
        reqs=reqs,
    )
    blocking = BlockingImplementer()
    old = make_runner(
        sf, tmp_path, {IMPL: blocking, A: ok_fake(), B: ok_fake()}, heartbeat_sec=0.05
    )
    errors: list[BaseException] = []

    def other_process() -> None:  # 별도 연결에서 이 실행을 죽었다고 오판해 회수한다
        blocking.entered.wait(timeout=30)
        engine = make_engine(db_path)
        try:
            with make_session_factory(engine).begin() as s:
                recovered = recover_orphans(s, seeded.project_id, 0.0)
                assert recovered == [seeded.task_ids["T-001"]]
        except BaseException as exc:
            errors.append(exc)
        finally:
            engine.dispose()

    t = threading.Thread(target=other_process)
    t.start()
    run_id = await asyncio.wait_for(old.run_project(seeded.project_id), timeout=30)
    t.join(timeout=30)
    assert not errors
    assert blocking.cancelled.is_set() and blocking.calls == 1  # 호출이 끊겼고 더 없다
    with sf() as s:
        assert s.get_one(Run, run_id).status == "failed"  # 회수 기록을 덮어쓰지 않는다
        starts = s.scalars(
            select(Event.task_id).where(Event.run_id == run_id, Event.event_type == "task_start")
        ).all()
        assert starts == [seeded.task_ids["T-001"]]  # T-002는 선점하지 않았다
        t2 = s.get_one(Task, seeded.task_ids["T-002"])
        assert t2.status == "ready" and t2.owner_run_id is None
        lost = s.scalars(
            select(Event).where(Event.run_id == run_id, Event.event_type == "ownership_lost")
        ).all()
        assert len(lost) == 1 and lost[0].task_id is None


async def test_revoked_run_claim_writes_nothing(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-10.3 (1회차 A1, B3): 회수된 실행의 선점 요청은 작업 행을 건드리지 않고 진다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    runner = make_runner(sf, tmp_path, {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_id = runner.start_run(seeded.project_id)
    with sf.begin() as s:
        s.get_one(Run, run_id).status = "failed"
    with sf() as s:
        before = s.get_one(Task, tid).updated_at
    status, won = runner._claim(run_id, tid)  # pyright: ignore[reportPrivateUsage]
    assert status.value == "ready" and not won
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.updated_at == before and task.owner_run_id is None


async def test_ownership_lost_during_review_runs_no_checks(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (1회차 A2): 리뷰 중 소유권을 잃으면 그 작업의 검사(외부 실행)를 돌리지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    marker = tmp_path / "check-ran"
    check = CheckSpec(
        "pytest", [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"], timeout_sec=30
    )
    run_holder: list[int] = []

    def reclaim(req: AgentRequest) -> FakeReply:
        with sf.begin() as s:
            assert recover_orphans(s, seeded.project_id, 0.0) == [tid]
        return review()(req)

    runner = make_runner(
        sf,
        tmp_path / "w",
        {IMPL: ok_fake(), A: FakeAdapter({A: [reclaim]}), B: ok_fake()},
        checks=[check],
    )
    run_holder.append(runner.start_run(seeded.project_id))
    await runner.run_task(run_holder[0], tid)
    assert not marker.exists()
    with sf() as s:
        assert s.get_one(Task, tid).status == "pending"
        lost = s.scalars(
            select(Event).where(Event.run_id == run_holder[0], Event.event_type == "ownership_lost")
        ).all()
        assert len(lost) == 1


class CountingIntegrator:
    def __init__(self) -> None:
        self.calls = 0

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        self.calls += 1
        return True


async def test_superseded_marker_with_same_sha_is_integrated_again(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.4 (1회차 A4): 선행이 바뀌어 superseded가 된 같은 SHA는 다시 통합한다.
    integrated나 verified로 남은 같은 SHA는 다시 통합하지 않는다 (기존 시험이 확인)."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    integrator = CountingIntegrator()
    runner = make_runner(sf, tmp_path, {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    runner._integrator = integrator  # pyright: ignore[reportPrivateUsage]
    run_id = runner.start_run(seeded.project_id)
    with sf.begin() as s:
        s.add(Integration(task_id=tid, commit_sha="same", state="superseded", run_id=run_id))
    ctx = runner._load_context(tid)  # pyright: ignore[reportPrivateUsage]
    ok = await runner._integrate(run_id, ctx, "same", True, {})  # pyright: ignore[reportPrivateUsage]
    assert ok and integrator.calls == 1
    with sf() as s:
        markers = s.scalars(select(Integration).where(Integration.task_id == tid)).all()
        assert [(m.commit_sha, m.state) for m in markers] == [("same", "integrated")]


@dataclass
class OverlapReviewer:
    """두 리뷰어가 모두 들어올 때까지 기다리고, 그 순간 DB의 활성 attempt를 본다."""

    role: AgentRole
    both: asyncio.Event
    entered: set[AgentRole]
    seen: list[list[tuple[str, str]]]
    sf: sessionmaker[Session]
    name: str = "overlap"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        self.entered.add(self.role)
        if len(self.entered) == 2:
            # 둘째로 들어온 쪽이, 둘 다 어댑터 안에 있는 순간의 DB를 보고 나서 풀어 준다
            with self.sf() as s:  # 오케스트레이터와 다른 세션
                rows = s.execute(
                    select(Attempt.role, Attempt.status).where(Attempt.status == "running")
                ).all()
            self.seen.append(sorted((r, st) for r, st in rows))
            self.both.set()
        await asyncio.wait_for(self.both.wait(), timeout=10)
        return await FakeAdapter({self.role: [review()]}).run(request)


async def test_reviewers_a_and_b_actually_overlap(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 v5 (1회차 B6): 리뷰 A와 B가 동시에 어댑터 안에 있고, 그동안 두 역할의 활성
    attempt가 DB에 함께 있다. 같은 역할 둘은 DB가 거절한다 (기존 시험)."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    both = asyncio.Event()
    entered: set[AgentRole] = set()
    seen: list[list[tuple[str, str]]] = []
    adapters = {
        IMPL: ok_fake(),
        A: OverlapReviewer(A, both, entered, seen, sf),
        B: OverlapReviewer(B, both, entered, seen, sf),
    }
    runner = make_runner(sf, tmp_path, adapters)  # pyright: ignore[reportArgumentType]
    await runner.run_task(runner.start_run(seeded.project_id), tid)
    expected = [("reviewer_a", "running"), ("reviewer_b", "running")]
    assert seen == [expected]
    with sf() as s:
        assert s.get_one(Task, tid).status == "verified"
