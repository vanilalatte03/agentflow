"""AC-10.5: 여러 지점에서 실제 프로세스를 SIGKILL로 죽인 뒤 재시작해도 AC-10.1~10.4가 성립한다.

AF-10 리뷰 1회차(A, B high): SIGKILL 시험이 에이전트 호출 중 한 지점만 다뤘다.
자식 프로세스(tests/fixtures/crash_child_points.py)가 지정한 지점에서 멈추면 부모가 DB로 그
지점에 도달했음을 확인하고 SIGKILL을 보낸다. 그 뒤 새 실행이 같은 DB로 프로젝트를 돌린다.

확인하는 것:
- AC-10.1: 죽은 시점에 외부 호출의 의도(attempt 또는 통합 마커)가 이미 커밋되어 있다
- AC-10.2: 죽은 실행의 활성 attempt가 고아로 식별되어 실패로 닫힌다
- AC-10.3: 끝난 뒤 활성 attempt가 남지 않고, 작업마다 실행 소유권이 하나였다
- AC-10.4: 통합은 작업당 한 번이고, 통합 여부를 모르면 다시 통합하지 않고 사람에게 넘긴다
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRole
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import (
    ACTIVE_ATTEMPT_STATUSES,
    Attempt,
    Event,
    Integration,
    Run,
    Task,
)
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
CHILD = Path(__file__).parents[1] / "fixtures" / "crash_child_points.py"


def _active(s: Session, role: str) -> bool:
    return (
        s.scalars(
            select(Attempt).where(Attempt.role == role, Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES))
        ).first()
        is not None
    )


def _marker(state: str) -> Callable[[Session], bool]:
    return lambda s: (
        s.scalars(select(Integration).where(Integration.state == state)).first() is not None
    )


REACHED: dict[str, Callable[[Session], bool]] = {
    "implementer": lambda s: _active(s, "implementer"),
    "review": lambda s: _active(s, "reviewer_a"),
    "check": lambda s: False,  # 상태가 아니라 표식 파일로 본다 (검사는 REVIEWING에서 돈다, K34)
    "integrating": _marker("intent"),
    "integrated": _marker("integrated"),
}


class CountingIntegrator:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        self.calls.append(commit_sha)
        return True


async def _kill_at(sf: sessionmaker[Session], tmp_path: Path, db_path: Path, pid: int,
                   point: str) -> None:  # fmt: skip
    child = subprocess.Popen(  # noqa: S603
        [PY, str(CHILD), str(db_path), str(tmp_path), str(pid), point],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            with sf() as s:
                if REACHED[point](s) or (
                    point == "check" and (tmp_path / "check-started").exists()
                ):
                    break
            if child.poll() is not None:
                pytest.fail(f"자식 프로세스가 {point} 지점 전에 끝남 (exit {child.returncode})")
            await asyncio.sleep(0.05)
        else:
            pytest.fail(f"자식 프로세스가 {point} 지점에 도달하지 못함")
    finally:
        if child.poll() is None:
            os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=10)
    assert child.returncode == -signal.SIGKILL


@pytest.mark.parametrize("point", list(REACHED))
async def test_sigkill_at_each_point_then_restart(
    sf: sessionmaker[Session], tmp_path: Path, db_path: Path, point: str
) -> None:
    """AC-10.5: 지점마다 SIGKILL 후 재시작해 AC-10.1~10.4를 확인한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    await _kill_at(sf, tmp_path, db_path, seeded.project_id, point)

    with sf() as s:  # AC-10.1: 죽은 시점에 외부 호출의 의도가 이미 커밋되어 있다
        dead_run = s.scalars(select(Run)).one()
        assert dead_run.status == "running"
        if point in ("implementer", "review"):
            role = "implementer" if point == "implementer" else "reviewer_a"
            assert _active(s, role)
        if point in ("integrating", "integrated"):
            assert s.scalars(select(Integration)).one().commit_sha == "crash-sha"

    await asyncio.sleep(1.2)  # 실행 lease(1초)를 넘긴다
    integrator = CountingIntegrator()
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e2", run_lease_sec=1.0
    )
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config, integrator).run_project(
        seeded.project_id
    )

    with sf() as s:
        task = s.get_one(Task, tid)
        runs = list(s.scalars(select(Run).order_by(Run.id)))
        attempts = list(s.scalars(select(Attempt)))
        markers = [(m.commit_sha, m.state) for m in s.scalars(select(Integration))]
        kinds = [e.event_type for e in s.scalars(select(Event).where(Event.task_id == tid))]
    assert runs[0].status == "failed"  # 죽은 실행이 기록된다
    # AC-10.2: 죽은 실행의 활성 attempt는 고아로 닫혔다. AC-10.3: 활성 attempt가 남지 않는다
    assert not [a for a in attempts if a.status in ACTIVE_ATTEMPT_STATUSES]
    dead_attempts = [a for a in attempts if a.run_id == runs[0].id]
    assert all(a.status in ("succeeded", "failed") for a in dead_attempts)
    if point in ("implementer", "review", "check"):
        if point != "check":  # 검사 단계에서는 에이전트 호출이 모두 끝나 있다
            assert any(a.error and "orphaned" in a.error for a in dead_attempts)
        assert "task_orphan_recovered" in kinds
        assert task.status == "verified"
        assert len(markers) == 1 and markers[0][1] == "verified"  # AC-10.4: 통합은 한 번
        assert integrator.calls == [task.verified_sha]
    elif point == "integrating":
        # 통합 여부를 알 수 없다: 다시 통합하지 않고 사람에게 넘긴다
        assert task.status == "blocked" and task.hold_reason is not None
        assert integrator.calls == [] and fake.calls(IMPL) == 0
        assert markers == [("crash-sha", "intent")]
    else:  # integrated
        assert task.status == "verified" and task.verified_sha == "crash-sha"
        assert integrator.calls == [] and fake.calls(IMPL) == 0 and fake.calls(A) == 0
        assert markers == [("crash-sha", "verified")]
        assert "task_integration_resumed" in kinds
    starts = [k for k in kinds if k == "task_start"]
    assert len(starts) == 2  # 죽은 실행 한 번, 새 실행 한 번. 동시에 두 소유자는 없었다
