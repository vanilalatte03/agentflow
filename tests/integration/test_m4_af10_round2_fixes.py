"""AF-10 교차 리뷰 2회차 대응 (D13 기준, 실제 중복 실행으로 이어지는 지적).

- A high, B high: 복구는 첫 문장에서 쓰기 잠금을 잡는다. 동시에 재시작한 두 실행 중 하나가
  오래된 읽기로 다른 실행이 방금 선점한 작업을 빼앗지 않는다.
- B high: 회수 직후 옛 실행의 외부 호출이 새 실행과 겹치지 않게, heartbeat 갱신에 실패한 채
  lease의 절반이 지나면 실행이 스스로 멈춘다 (lease 자기 차단).
- B high: 오케스트레이터가 SIGKILL로 죽으면 새 세션으로 띄운 에이전트와 검사 프로세스도 끝난다.
- B high: 같은 SHA의 superseded 마커는 되살리지도 다시 통합하지도 않는다 (1회차 A4와 충돌 해소).
- B high: 재시도 대기 중 죽은 실행의 작업을 다음 실행이 이어서 처리하고, 살아 있는 다른
  실행의 재시도 대기는 건드리지 않는다.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from dataclasses import dataclass, field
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
from agentflow.domain.states import TaskEvent
from agentflow.orchestration.runner import (
    RunnerConfig,
    TaskRunner,
    apply_event,
    recover_orphans,
)
from agentflow.persistence.schema import Event, Integration, Run, Task, utcnow
from agentflow.quality.checks import CheckSpec, run_check
from conftest import PASSING_CHECK, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def ok_fake() -> FakeAdapter:
    return FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})


def make_runner(
    sf: sessionmaker[Session], tmp_path: Path, adapters: dict[AgentRole, Any], **cfg: Any
) -> TaskRunner:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e", **cfg
    )
    return TaskRunner(sf, adapters, config)


# ------------------------------------------------------------------ 복구의 쓰기 잠금
def test_recovery_takes_the_write_lock_before_reading(
    sf: sessionmaker[Session], db_path: Path
) -> None:
    """AC-10.3 (2회차 A, B): 복구 트랜잭션이 열려 있는 동안 다른 연결은 쓸 수 없다.
    읽기만 먼저 하면 그 사이 다른 실행이 선점하고, 복구가 낡은 값으로 그것을 빼앗는다."""
    seeded = seed(sf)
    with sf.begin() as s:
        recover_orphans(s, seeded.project_id)  # 복구할 것이 없어도 잠금은 잡는다
        other = sqlite3.connect(db_path, timeout=0.2)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("UPDATE tasks SET updated_at = updated_at")
        finally:
            other.close()


# ------------------------------------------------------------------ lease 자기 차단
@dataclass
class BlockingImplementer:
    entered: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    name: str = "blocking"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        self.entered.set()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return await FakeAdapter({IMPL: [implementer_ok()]}).run(request)


async def test_run_stops_itself_when_heartbeat_cannot_renew(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (2회차 B): heartbeat가 갱신에 계속 실패하면 lease의 절반이 지나기 전에 실행이
    스스로 외부 호출을 끊는다. 다른 실행은 lease 전체가 지나야 회수하므로 둘이 겹치지 않는다."""
    seeded = seed(sf)
    blocking = BlockingImplementer()
    runner = make_runner(
        sf,
        tmp_path,
        {IMPL: blocking, A: ok_fake(), B: ok_fake()},
        heartbeat_sec=0.02,
        run_lease_sec=0.4,
    )

    def broken(_s: Session, _run_id: int) -> str | None:
        if blocking.entered.is_set():
            raise RuntimeError("DB 잠금 경합이 이어진다고 가정")
        return None

    runner._lost_reason = broken  # type: ignore[method-assign]  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage]
    started = time.monotonic()
    run_id = await asyncio.wait_for(runner.run_project(seeded.project_id), timeout=10)
    assert blocking.cancelled.is_set() and time.monotonic() - started < 4
    with sf() as s:
        lost = s.scalars(
            select(Event).where(Event.run_id == run_id, Event.event_type == "ownership_lost")
        ).all()
        assert len(lost) == 1 and "lease" in (lost[0].payload_json or "")
        assert s.get_one(Run, run_id).status == "failed"


# ------------------------------------------------------------------ 부모 사망 시 자식 종료
PARENT = textwrap.dedent(
    """
    import asyncio, sys, time
    from agentflow.procguard import die_with_parent_hook

    async def main(guard: bool) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(60)",
            start_new_session=True,
            preexec_fn=die_with_parent_hook() if guard else None,
        )
        print(proc.pid, flush=True)
        time.sleep(60)

    asyncio.run(main(sys.argv[1] == "guard"))
    """
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    with open(f"/proc/{pid}/stat") as f:  # 좀비는 죽은 것으로 본다
        return f.read().split()[2] != "Z"


def _child_after_parent_sigkill(mode: str) -> tuple[int, bool]:
    parent = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", PARENT, mode], stdout=subprocess.PIPE, text=True
    )
    assert parent.stdout is not None
    child = int(parent.stdout.readline())
    parent.send_signal(signal.SIGKILL)
    parent.wait(timeout=10)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(child):
        time.sleep(0.05)
    return child, _alive(child)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG는 Linux 전용")
def test_child_in_new_session_dies_with_sigkilled_parent() -> None:
    """AC-10.5 (2회차 B): 새 세션으로 띄운 자식도 부모가 SIGKILL되면 끝난다.
    대조군: 보호 없이 띄우면 자식이 살아남는다 (그래서 재시작 뒤 두 에이전트가 겹쳤다)."""
    child, alive = _child_after_parent_sigkill("plain")
    try:
        assert alive  # 대조군
    finally:
        if alive:
            os.kill(child, signal.SIGKILL)
    _, alive = _child_after_parent_sigkill("guard")
    assert not alive


async def test_agents_and_checks_spawn_with_the_parent_death_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AC-10.5 (2회차 B): 에이전트 CLI와 검사는 부모 사망 보호를 붙여 띄운다."""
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
    await run_check(CheckSpec("pytest", ["pytest"], timeout_sec=10), tmp_path)
    spawned = [k for k in seen if k.get("start_new_session")]
    assert len(spawned) == 3
    expected_guard = sys.platform.startswith("linux")
    assert all((k.get("preexec_fn") is not None) == expected_guard for k in spawned)


# ------------------------------------------------------------------ superseded 마커
class CountingIntegrator:
    def __init__(self) -> None:
        self.calls = 0

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        self.calls += 1
        return True


async def test_superseded_marker_with_same_sha_is_neither_revived_nor_reintegrated(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.4 (1회차 A4, 2회차 B): 선행이 바뀌어 superseded가 된 같은 SHA는 integrated로 되살리지
    않고(잘못된 통과), 다시 통합하지도 않는다(중복 통합). 통합 실패로 돌려 새 수정본을 요구한다."""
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
    assert not ok and integrator.calls == 0
    with sf() as s:
        markers = s.scalars(select(Integration).where(Integration.task_id == tid)).all()
        assert [(m.commit_sha, m.state) for m in markers] == [("same", "superseded")]


# ------------------------------------------------------------------ 재시도 대기 중 중단
def _to_retry_wait(sf: sessionmaker[Session], tid: int, owner: int) -> None:
    with sf.begin() as s:
        apply_event(s, owner, tid, TaskEvent.START)
        apply_event(s, owner, tid, TaskEvent.IMPLEMENTATION_FAILED)
        s.get_one(Task, tid).owner_run_id = owner


async def test_retry_wait_of_a_dead_run_is_resumed_by_the_next_run(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.2, 10.5 (2회차 B): 재시도 대기를 커밋한 직후 실행이 죽어도, 다음 실행이 소유권을
    거두고 이어서 재시도해 끝낸다. 예전에는 READY만 골라 작업이 영원히 남았다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        dead = Run(project_id=seeded.project_id, status="running",
                   heartbeat_at=utcnow() - timedelta(hours=1))  # fmt: skip
        s.add(dead)
        s.flush()
        dead_id = dead.id
    _to_retry_wait(sf, tid, dead_id)
    runner = make_runner(sf, tmp_path, {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    await asyncio.wait_for(runner.run_project(seeded.project_id), timeout=30)
    with sf() as s:
        assert s.get_one(Task, tid).status == "verified"
        assert s.get_one(Run, dead_id).status == "failed"


async def test_retry_wait_of_a_live_run_is_left_alone(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.3 (2회차 B): 살아 있는 다른 실행의 재시도 대기는 선점 전 경로에서도 바꾸지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    owner = make_runner(sf, tmp_path / "o", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    owner_run = owner.start_run(seeded.project_id)  # heartbeat가 방금 찍힌 살아 있는 실행
    _to_retry_wait(sf, tid, owner_run)
    other = make_runner(sf, tmp_path / "x", {IMPL: ok_fake(), A: ok_fake(), B: ok_fake()})
    other_run = other.start_run(seeded.project_id)
    with sf() as s:
        before = (s.get_one(Task, tid).retry_count, len(s.scalars(select(Event)).all()))
    status = await other.run_task(other_run, tid)
    assert status.value == "retry_wait"
    with sf() as s:
        task = s.get_one(Task, tid)
        assert (task.retry_count, len(s.scalars(select(Event)).all())) == before
        assert task.owner_run_id == owner_run
