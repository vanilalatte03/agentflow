"""AF-10 교차 리뷰 3회차 대응 (D13 기준).

- B high, A medium: 오케스트레이터가 멈춰 있거나(SIGSTOP) 죽었는데 손자 프로세스가 남으면, 작업을
  넘겨받은 새 실행의 에이전트와 겹쳐 돈다. 에이전트를 띄우면 프로세스 그룹과 시작 시각을 attempt에
  남기고, 고아 복구는 작업을 회수하기 전에 그 그룹 전체를 끝낸다. PID가 재사용됐으면 두고 본다.
- A medium: 살아 있는 실행이 재시도하려고 READY로 돌린 작업을 다른 실행이 가져가지 않는다.
- 4회차: 대표가 먼저 수거된 그룹의 손자, 회수된 실행의 재시도 대기 쓰기, 남이 쥔 작업의 바쁜
  대기, 재사용한 verified 마커의 낡은 증거.
- B high: 소유자 없는 재시도 대기는 재시도를 맡은 실행이 같은 트랜잭션에서 소유자가 되고, 남의
  재시도 대기에는 아무것도 쓰지 않는다.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.agents.codex import CodexAdapter
from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.domain.states import TaskEvent
from agentflow.orchestration.planning import approve_baseline, create_baseline
from agentflow.orchestration.runner import (
    RunnerConfig,
    TaskRunner,
    apply_event,
    recover_orphans,
)
from agentflow.persistence.schema import Attempt, Event, Integration, Run, Task, utcnow
from agentflow.procguard import on_spawn, process_start, report_spawn
from agentflow.quality.checks import (
    CheckSpec,
    _tool_version,  # pyright: ignore[reportPrivateUsage]
    run_check,
)
from conftest import PASSING_CHECK, implementer_ok, requirement_specs, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
LINUX = sys.platform.startswith("linux")


def ok_fake() -> FakeAdapter:
    return FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})


def make_runner(
    sf: sessionmaker[Session], tmp_path: Path, adapters: dict[AgentRole, Any]
) -> TaskRunner:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    return TaskRunner(sf, adapters, config)


# ------------------------------------------------------------------ 고아 프로세스 그룹 종료
LEADER = textwrap.dedent(
    """
    import subprocess, sys, time
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(grandchild.pid, flush=True)
    time.sleep(60)
    """
)


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return False
    return stat[stat.rindex(")") + 2 :].split()[0] != "Z"


def _spawn_group() -> tuple[subprocess.Popen[str], int]:
    """새 세션의 대표 프로세스와 그 손자(같은 그룹). 오케스트레이터가 사라진 뒤 남은 모양."""
    leader = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", LEADER], stdout=subprocess.PIPE, text=True, start_new_session=True
    )
    assert leader.stdout is not None
    return leader, int(leader.stdout.readline())


def _orphan_attempt(sf: sessionmaker[Session], project_id: int, tid: int, pgid: int,
                    start: str | None) -> int:  # fmt: skip
    """lease가 지난 running attempt를 만든다. 그 실행은 heartbeat가 끊긴 상태다."""
    with sf.begin() as s:
        run = Run(
            project_id=project_id, status="running", heartbeat_at=utcnow() - timedelta(hours=1)
        )
        s.add(run)
        s.flush()
        apply_event(s, run.id, tid, TaskEvent.START)
        s.get_one(Task, tid).owner_run_id = run.id
        attempt = Attempt(
            attempt_key=f"k{pgid}", run_id=run.id, task_id=tid, role="implementer",
            status="running", lease_until=utcnow() - timedelta(minutes=1),
            pgid=pgid, proc_start=start,
        )  # fmt: skip
        s.add(attempt)
        s.flush()
        return attempt.id


@pytest.mark.skipif(not LINUX, reason="/proc 기반 시작 시각 대조는 Linux 전용")
def test_recovery_kills_the_orphan_process_group_before_reclaiming(
    sf: sessionmaker[Session],
) -> None:
    """AC-10.3 (3회차 B, A): 고아 복구는 attempt에 남은 프로세스 그룹 전체(손자 포함)를 끝낸 뒤
    작업을 회수한다. 그래서 새 실행의 에이전트가 옛 에이전트와 같은 작업 공간에서 겹치지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    leader, grandchild = _spawn_group()
    try:
        attempt_id = _orphan_attempt(sf, seeded.project_id, tid, leader.pid,
                                     process_start(leader.pid))  # fmt: skip
        with sf.begin() as s:
            assert recover_orphans(s, seeded.project_id) == [tid]
        leader.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(grandchild):
            time.sleep(0.05)
        assert not _alive(grandchild)  # 직계가 아닌 손자도 끝났다
        with sf() as s:
            assert s.get_one(Attempt, attempt_id).status == "failed"
            killed = s.scalars(
                select(Event).where(Event.event_type == "orphan_process_killed")
            ).all()
            assert len(killed) == 1
    finally:
        for pid in (leader.pid, grandchild):
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
        leader.wait(timeout=5)


@pytest.mark.skipif(not LINUX, reason="/proc 기반 시작 시각 대조는 Linux 전용")
def test_recovery_leaves_a_reused_pid_alone(sf: sessionmaker[Session]) -> None:
    """AC-10.3 (3회차): 시작 시각이 기록과 다르면 PID가 재사용된 것일 수 있어 끝내지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    leader, grandchild = _spawn_group()
    try:
        _orphan_attempt(sf, seeded.project_id, tid, leader.pid, "0")  # 다른 시작 시각
        with sf.begin() as s:
            assert recover_orphans(s, seeded.project_id) == [tid]
        assert _alive(leader.pid) and _alive(grandchild)
    finally:
        os.killpg(leader.pid, signal.SIGKILL)
        leader.wait(timeout=5)


async def test_adapters_report_spawned_process(tmp_path: Path) -> None:
    """AC-10.3 (3회차): Claude, Codex 어댑터는 띄운 프로세스를 알린다."""
    seen: list[int] = []
    req = AgentRequest.model_validate(
        {"run_id": 1, "task_id": "T-1", "role": AgentRole.REVIEWER_A, "prompt": "p",
         "output_schema": {}, "timeout_sec": 30}
    )  # fmt: skip
    quiet = [sys.executable, "-c", "pass"]
    with on_spawn(seen.append):
        await ClaudeCodeAdapter(executable=quiet).run(req)
        await CodexAdapter(executable=quiet, log_dir=tmp_path).run(req)
    assert len(seen) == 2 and all(pid > 0 for pid in seen)


class SpawnReporting:
    """외부 프로세스를 띄운 것처럼 알리고 성공 응답을 준다."""

    name = "spawn"
    is_fake_adapter = True

    async def run(self, request: AgentRequest) -> AgentResult:
        report_spawn(4242)
        return await FakeAdapter({IMPL: [implementer_ok()]}).run(request)


async def test_runner_records_the_process_group_on_the_attempt(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (3회차): 실행기는 어댑터가 알린 프로세스 그룹을 그 attempt에 남긴다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    runner = make_runner(sf, tmp_path, {IMPL: SpawnReporting(), A: ok_fake(), B: ok_fake()})
    await runner.run_task(runner.start_run(seeded.project_id), tid)
    with sf() as s:
        impl = s.scalars(select(Attempt).where(Attempt.role == "implementer")).one()
        assert impl.pgid == 4242


# ------------------------------------------------------------------ 재시도 중인 작업 보호
def _retry_wait(sf: sessionmaker[Session], tid: int, owner: int | None) -> None:
    with sf.begin() as s:
        apply_event(s, owner, tid, TaskEvent.START)
        apply_event(s, owner, tid, TaskEvent.IMPLEMENTATION_FAILED)
        s.get_one(Task, tid).owner_run_id = owner


def test_live_runs_ready_task_is_not_taken(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-10.3 (3회차 A): 살아 있는 실행이 재시도하려고 READY로 돌린 작업은 다른 실행이 못 가져간다.
    죽은 실행이 남긴 READY 작업(무효화 뒤 등)은 가져갈 수 있다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    a = make_runner(sf, tmp_path / "a", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    b = make_runner(sf, tmp_path / "b", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_a, run_b = a.start_run(seeded.project_id), b.start_run(seeded.project_id)
    _retry_wait(sf, tid, run_a)
    assert a._retry_or_block(run_a, tid).value == "ready"  # pyright: ignore[reportPrivateUsage]
    status, won = b._claim(run_b, tid)  # pyright: ignore[reportPrivateUsage]
    assert status.value == "ready" and not won
    with sf.begin() as s:  # A가 죽은 것으로 보이면 가져갈 수 있다
        s.get_one(Run, run_a).heartbeat_at = utcnow() - timedelta(hours=1)
    assert b._claim(run_b, tid)[1]  # pyright: ignore[reportPrivateUsage]


def test_ownerless_retry_is_owned_by_the_run_that_retries(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (3회차 B): 소유자 없는 재시도 대기를 재시도한 실행이 같은 트랜잭션에서 소유자가
    되므로, 다른 실행이 뒤이어 선점하지 못한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    x = make_runner(sf, tmp_path / "x", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    y = make_runner(sf, tmp_path / "y", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_x, run_y = x.start_run(seeded.project_id), y.start_run(seeded.project_id)
    _retry_wait(sf, tid, None)
    assert x._retry_or_block(run_x, tid).value == "ready"  # pyright: ignore[reportPrivateUsage]
    with sf() as s:
        assert s.get_one(Task, tid).owner_run_id == run_x
    assert not y._claim(run_y, tid)[1]  # pyright: ignore[reportPrivateUsage]


def test_retry_of_another_live_run_writes_nothing(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (3회차 B): 남의 재시도 대기 앞에서는 updated_at도 바꾸지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    a = make_runner(sf, tmp_path / "a", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    b = make_runner(sf, tmp_path / "b", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_a, run_b = a.start_run(seeded.project_id), b.start_run(seeded.project_id)
    _retry_wait(sf, tid, run_a)
    with sf() as s:
        before = s.get_one(Task, tid).updated_at
    assert b._retry_or_block(run_b, tid).value == "retry_wait"  # pyright: ignore[reportPrivateUsage]
    with sf() as s:
        task = s.get_one(Task, tid)
        assert task.updated_at == before and task.owner_run_id == run_a


# ------------------------------------------------------------------ 4회차 대응
ORPHANING_LEADER = textwrap.dedent(
    """
    import subprocess, sys, time
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(grandchild.pid, flush=True)
    sys.stdin.readline()  # 시작 시각을 기록할 때까지 기다렸다가 먼저 끝난다
    """
)


@pytest.mark.skipif(not LINUX, reason="/proc 기반 그룹 조회는 Linux 전용")
def test_recovery_kills_grandchildren_after_the_leader_is_gone(
    sf: sessionmaker[Session],
) -> None:
    """AC-10.3 (4회차 B): 그룹 대표가 먼저 끝나 수거됐어도 같은 그룹에 남은 손자를 끝낸다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    leader = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", ORPHANING_LEADER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True,
    )  # fmt: skip
    assert leader.stdin is not None and leader.stdout is not None
    grandchild = int(leader.stdout.readline())
    start = process_start(leader.pid)
    leader.stdin.write("\n")
    leader.stdin.flush()
    leader.wait(timeout=10)  # 대표는 수거되어 /proc에서 사라졌다
    try:
        assert process_start(leader.pid) is None and _alive(grandchild)
        _orphan_attempt(sf, seeded.project_id, tid, leader.pid, start)
        with sf.begin() as s:
            assert recover_orphans(s, seeded.project_id) == [tid]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(grandchild):
            time.sleep(0.05)
        assert not _alive(grandchild)
    finally:
        if _alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)


def test_revoked_run_does_not_touch_retry_wait(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-10.3 (4회차 A, B): 회수되어 failed가 된 실행은 재시도 대기의 상태, 카운터, 소유자,
    이벤트를 바꾸지 못한다. 펜스가 아직 없는 선점 전 경로에서도 그렇다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    x = make_runner(sf, tmp_path, {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_x = x.start_run(seeded.project_id)
    _retry_wait(sf, tid, run_x)
    with sf.begin() as s:
        s.get_one(Run, run_x).heartbeat_at = utcnow() - timedelta(hours=1)
        recover_orphans(s, seeded.project_id)  # 죽었다고 판정되어 소유권을 잃는다
    with sf() as s:
        before = (s.get_one(Task, tid).retry_count, len(s.scalars(select(Event)).all()))
    assert x._retry_or_block(run_x, tid).value == "retry_wait"  # pyright: ignore[reportPrivateUsage]
    with sf() as s:
        task = s.get_one(Task, tid)
        assert (task.retry_count, len(s.scalars(select(Event)).all())) == before
        assert task.owner_run_id is None


async def test_task_held_by_a_live_run_does_not_starve_the_others(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (4회차 A): 살아 있는 다른 실행이 쥔 READY 작업을 쉬지 않고 다시 고르지 않고,
    뒤의 작업을 처리한 뒤 끝난다."""
    reqs = requirement_specs(2)
    seeded = seed(
        sf,
        tasks=[TaskSpec("T-001", "첫 작업", [reqs[0].external_id]),
               TaskSpec("T-002", "둘째 작업", [reqs[1].external_id])],
        reqs=reqs,
    )  # fmt: skip
    t1, t2 = seeded.task_ids["T-001"], seeded.task_ids["T-002"]
    holder = make_runner(sf, tmp_path / "h", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    holder_run = holder.start_run(seeded.project_id)  # 살아 있는 실행
    with sf.begin() as s:
        s.get_one(Task, t1).owner_run_id = holder_run  # 재시도 뒤 READY로 돌아온 모양
    other = make_runner(sf, tmp_path / "o", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    await asyncio.wait_for(other.run_project(seeded.project_id), timeout=20)
    with sf() as s:
        assert s.get_one(Task, t2).status == "verified"
        first = s.get_one(Task, t1)
        assert first.status == "ready" and first.owner_run_id == holder_run


async def test_reused_verified_marker_takes_this_rounds_evidence(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.4, ADR-0008 (4회차 A): 재검증으로 같은 SHA의 verified 마커를 다시 쓰면 다시 통합하지
    않되, Fake 여부와 선행 스냅샷은 이번 회차 값으로 바꾼다. 재개가 옛 회차의 실제 증거로 이번
    Fake 결과를 기록하지 않게 한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    runner = make_runner(sf, tmp_path, {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    run_id = runner.start_run(seeded.project_id)
    with sf.begin() as s:
        s.add(Integration(task_id=tid, commit_sha="same", state="verified", run_id=None,
                          is_fake=False, dep_snapshot_json="{}"))  # fmt: skip
    ctx = runner._load_context(tid)  # pyright: ignore[reportPrivateUsage]
    ok = await runner._integrate(run_id, ctx, "same", True, {7: "sha7"})  # pyright: ignore[reportPrivateUsage]
    assert ok
    with sf() as s:
        m = s.scalars(select(Integration).where(Integration.task_id == tid)).one()
        assert (m.state, m.is_fake, m.run_id, m.dep_snapshot_json) == (
            "integrated",
            True,
            run_id,
            '{"7": "sha7"}',
        )


# ------------------------------------------------------------------ 5회차 대응
def test_expired_attempt_of_a_superseded_baseline_is_closed(sf: sessionmaker[Session]) -> None:
    """AC-10.2 (5회차 B): 실행 중 기준선이 바뀐 뒤 죽은 attempt도 고아로 닫는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    attempt_id = _orphan_attempt(sf, seeded.project_id, tid, 999999, None)
    with sf.begin() as s:
        approve_baseline(s, create_baseline(s, seeded.project_id, "v2", requirement_specs(1)).id)
    with sf.begin() as s:
        recover_orphans(s, seeded.project_id)
    with sf() as s:
        assert s.get_one(Attempt, attempt_id).status == "failed"


class SpawnAfterRecovery:
    """attempt가 복구로 닫힌 뒤에 프로세스 그룹을 띄운 모양을 만든다."""

    name = "late-spawn"
    is_fake_adapter = True

    def __init__(self, sf: sessionmaker[Session]) -> None:
        self.sf = sf
        self.leader: subprocess.Popen[bytes] | None = None

    async def run(self, request: AgentRequest) -> AgentResult:
        with self.sf.begin() as s:  # 다른 실행의 복구가 이 attempt를 닫았다
            for a in s.scalars(select(Attempt).where(Attempt.status == "running")):
                a.status, a.error = "failed", "orphaned (시험)"
        leader = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
        )
        self.leader = leader
        report_spawn(leader.pid)
        return await FakeAdapter({IMPL: [implementer_ok()]}).run(request)


@pytest.mark.skipif(not LINUX, reason="/proc 기반 시작 시각 대조는 Linux 전용")
async def test_spawn_after_the_attempt_was_closed_is_killed_by_its_own_run(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (5회차 A, B): 복구가 attempt를 닫은 뒤 띄운 프로세스는 닫힌 행에 기록하지 않고, 띄운
    실행이 곧바로 끝낸다. 복구는 닫힌 attempt를 다시 보지 않으므로 그대로 두면 계속 돈다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    late = SpawnAfterRecovery(sf)
    runner = make_runner(sf, tmp_path, {IMPL: late, A: ok_fake(), B: ok_fake()})
    try:
        await runner.run_task(runner.start_run(seeded.project_id), tid)
        assert late.leader is not None
        late.leader.wait(timeout=5)  # 끝났다
        with sf() as s:
            impl = s.scalars(select(Attempt).where(Attempt.role == "implementer")).one()
            assert impl.pgid is None  # 닫힌 행은 고치지 않았다
    finally:
        if late.leader is not None and late.leader.poll() is None:
            late.leader.kill()
            late.leader.wait(timeout=5)


async def test_every_spawn_carries_the_parent_death_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AC-10.5 (5회차 B): 버전 조회까지 포함해 에이전트와 검사가 띄우는 모든 프로세스에 부모 사망
    보호를 붙인다."""
    seen: list[dict[str, Any]] = []

    async def capture(*_argv: str, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise FileNotFoundError("시험: 실제로 띄우지 않는다")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    req = AgentRequest.model_validate(
        {"run_id": 1, "task_id": "T-1", "role": AgentRole.REVIEWER_A, "prompt": "p",
         "output_schema": {}, "timeout_sec": 10}
    )  # fmt: skip
    await ClaudeCodeAdapter(executable=["claude"]).run(req)
    await CodexAdapter(executable=["codex"], log_dir=tmp_path).run(req)
    spec = CheckSpec("pytest", ["pytest"], timeout_sec=10, version_argv=["pytest", "--version"])
    await run_check(spec, tmp_path)
    await _tool_version(spec)  # run_check는 버전을 묻지 않는다. 버전 조회는 run_checks가 부른다
    assert len(seen) >= 5  # 두 어댑터의 버전 조회와 실행, 검사의 버전 조회(와 본 실행)
    assert all((k.get("preexec_fn") is not None) == LINUX for k in seen)
