"""AC-10.4: 통합 마커가 있는 작업은 재시작 후 다시 통합되지 않는다.

AF-10 리뷰 1회차(A, B high): 통합 마커를 쓴 뒤 VERIFIED 기록 전에 죽으면, 복구가 마커를 보지 않고
구현부터 다시 해 다른 SHA로 다시 통합할 수 있었다. B low: 통합 호출과 마커 기록 사이 원자성.

여기서는 프로세스 종료를 예외로 흉내 낸다. 실제 SIGKILL은 test_m4_af10_sigkill.py에서 본다.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRole
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Event, Integration, Run, Task, utcnow
from conftest import PASSING_CHECK, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


class Crash(BaseException):
    """프로세스 종료 흉내. Exception이 아니므로 중간의 except Exception에 잡히지 않는다."""


class CountingIntegrator:
    def __init__(self, crash_after: bool = False, crash_during: bool = False, ok: bool = True):
        self.calls: list[str] = []
        self.crash_after = crash_after
        self.crash_during = crash_during
        self.ok = ok

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        self.calls.append(commit_sha)
        if self.crash_during:
            raise Crash("통합 호출 도중 종료")
        return self.ok


def make(
    sf: sessionmaker[Session], tmp_path: Path, integrator: CountingIntegrator
) -> tuple[TaskRunner, FakeAdapter]:
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    return TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config, integrator), fake


def kill_heartbeats(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        for run in s.scalars(select(Run).where(Run.status == "running")):
            run.heartbeat_at = utcnow() - timedelta(hours=1)


def markers(sf: sessionmaker[Session]) -> list[tuple[str, str]]:
    with sf() as s:
        return [
            (m.commit_sha, m.state) for m in s.scalars(select(Integration).order_by(Integration.id))
        ]


async def test_crash_after_integration_resumes_without_reintegrating(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-10.4: 통합 뒤 VERIFIED 기록 전에 죽으면, 재시작한 실행은 다시 구현하거나 통합하지 않고
    같은 SHA로 기록만 마친다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    first_int = CountingIntegrator()
    first, first_fake = make(sf, tmp_path, first_int)

    def die(*_a: object, **_k: object) -> object:
        raise Crash("VERIFIED 기록 직전 종료")

    monkeypatch.setattr(first, "_mark_verified", die)
    with pytest.raises(Crash):
        await first.run_project(seeded.project_id)
    [(sha, state)] = markers(sf)
    assert state == "integrated" and first_int.calls == [sha]
    kill_heartbeats(sf)

    second_int = CountingIntegrator()
    second, second_fake = make(sf, tmp_path, second_int)
    await second.run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.status == "verified" and task.verified_sha == sha
        kinds = [e.event_type for e in s.scalars(select(Event).where(Event.task_id == tid))]
    assert "task_integration_resumed" in kinds
    assert second_int.calls == []  # 다시 통합하지 않았다
    assert second_fake.calls(IMPL) == 0 and second_fake.calls(A) == 0  # 다시 구현, 리뷰하지 않음
    assert markers(sf) == [(sha, "verified")]
    assert first_fake.calls(IMPL) == 1


async def test_crash_during_integration_call_is_held_for_a_person(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.4, 10.1: 통합 호출 도중 죽으면 통합 여부를 알 수 없다. 재시작한 실행은 다시 통합하지
    않고 사람 확인(hold)으로 넘긴다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    first, _ = make(sf, tmp_path, CountingIntegrator(crash_during=True))
    with pytest.raises(Crash):
        await first.run_project(seeded.project_id)
    [(sha, state)] = markers(sf)
    assert state == "intent"  # 외부 호출 전에 의도가 커밋되어 있다 (AC-10.1)
    kill_heartbeats(sf)

    second_int = CountingIntegrator()
    second, second_fake = make(sf, tmp_path, second_int)
    await second.run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.status == "blocked"
        assert task.hold_reason is not None and sha in task.hold_reason
    assert second_int.calls == [] and second_fake.calls(IMPL) == 0
    assert markers(sf) == [(sha, "intent")]


async def test_failed_integration_leaves_no_marker_and_can_retry(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """통합이 실패하면 마커를 지운다. 재시도한 수정본은 새로 통합되고 VERIFIED와 함께 완료된다."""
    seeded = seed(sf)

    class FailOnce(CountingIntegrator):
        async def integrate(self, task_key: str, commit_sha: str) -> bool:
            self.calls.append(commit_sha)
            return len(self.calls) > 1

    integrator = FailOnce()
    runner, _ = make(sf, tmp_path, integrator)
    await runner.run_project(seeded.project_id)
    assert len(integrator.calls) == 2
    assert markers(sf) == [(integrator.calls[1], "verified")]


async def test_marker_state_is_committed_with_verified(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """정상 경로: 마커는 VERIFIED와 같은 트랜잭션에서 verified가 되고 통합은 한 번이다."""
    seeded = seed(sf)
    integrator = CountingIntegrator()
    runner, _ = make(sf, tmp_path, integrator)
    await runner.run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, seeded.task_ids["T-001"])
        assert task.status == "verified"
    assert markers(sf) == [(task.verified_sha, "verified")]
    assert integrator.calls == [task.verified_sha]


async def test_resumed_integration_on_changed_dependency_is_superseded_and_redone(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-10.4, 03.4: 통합 뒤 죽은 사이 선행 작업이 다른 SHA로 다시 검증되면, 재개는 옛 수정본으로
    끝내지 않는다. 마커를 superseded로 바꾸고 새 수정본을 만들어 그것만 통합한다."""
    from agentflow.domain.plan import TaskSpec
    from agentflow.orchestration.runner import invalidate_task
    from conftest import drive_to_verified, requirement_specs

    chain = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"])]
    seeded = seed(sf, tasks=chain, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    first_int = CountingIntegrator()
    first, _ = make(sf, tmp_path, first_int)
    real_mark = first._mark_verified  # pyright: ignore[reportPrivateUsage]

    def die_on_t2(run_id: int, ctx: object, *a: object, **k: object) -> object:
        if getattr(ctx, "task_id", None) == t2:
            raise Crash("T-2 VERIFIED 기록 직전 종료")
        return real_mark(run_id, ctx, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(first, "_mark_verified", die_on_t2)
    with pytest.raises(Crash):
        await first.run_project(seeded.project_id)
    old_sha = first_int.calls[-1]
    assert markers(sf)[-1] == (old_sha, "integrated")
    kill_heartbeats(sf)
    with sf.begin() as s:  # 그 사이 사람이 T-1을 다른 SHA로 다시 검증했다
        invalidate_task(s, t1, "선행 교체")
        drive_to_verified(s, t1, "t1-new-sha")

    second_int = CountingIntegrator()
    second, second_fake = make(sf, tmp_path, second_int)
    # 마커를 superseded로 바꾸지 않으면 재개가 같은 마커를 계속 다시 집어 끝나지 않는다.
    # await가 없는 동기 반복이라 wait_for로 끊을 수 없다. 변형 점검은 시간 초과로 잡는다
    await second.run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, t2)
        assert task.status == "verified" and task.verified_sha not in (None, old_sha)
    states = dict(markers(sf))
    assert states[old_sha] == "superseded" and states[task.verified_sha] == "verified"
    assert second_int.calls == [task.verified_sha] and second_fake.calls(IMPL) == 1
