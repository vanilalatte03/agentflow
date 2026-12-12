"""단일 작업 실행 루프 (M1 수직 슬라이스).

흐름: READY → 구현 → 리뷰 A/B(병렬, 서로 독립) → 자동 검증 → 통합 → VERIFIED.
결함이 있으면 RETRY_WAIT를 거쳐 재시도하고, 한도를 넘으면 BLOCKED.

설계 원칙:
- 상태 변경은 transition()만 거친다. 전이마다 즉시 커밋하고 Event를 남긴다.
- 외부 호출(에이전트) 전에 attempt 의도를 먼저 커밋하고,
  결과는 별도 트랜잭션으로 기록한다 (AC-10.1).
- 성공 판정은 오케스트레이터의 규칙(gate.py)이 한다. 에이전트의 자기 평가는 쓰지 않는다.

M1 한계 (M2 이후 해결): Git worktree 없음, 통합은 마커만 기록, 동시성 1, lease 만료 처리 없음.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess  # nosec B404  (고정 인자 배열로만 실행)
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel
from sqlalchemy import false, select, update
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.base import AgentAdapter, OutputValidationError, validate_output
from agentflow.agents.redact import bounded, redact
from agentflow.domain.gate import (
    GateDecision,
    InvalidReview,
    check_review_identity,
    evaluate_reviews,
)
from agentflow.domain.models import (
    REVIEWER_ROLES,
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
    Finding,
    ImplementationOutput,
    ReviewOutput,
    Severity,
)
from agentflow.domain.states import TaskEvent, TaskStatus, transition
from agentflow.git.repo import (
    GitError,
    WorkspaceTamperedError,
    Worktree,
    WorktreeManager,
    added_python_lines,
    disallowed_paths,
    tree_hash,
)
from agentflow.orchestration.planning import (
    approved_baseline_id,
    dependencies_verified,
    refresh_readiness,
)
from agentflow.persistence.schema import (
    ACTIVE_ATTEMPT_STATUSES,
    Attempt,
    Baseline,
    Event,
    Integration,
    Requirement,
    Review,
    Run,
    Task,
    TaskDependency,
    TaskRequirement,
    Verification,
    utcnow,
)
from agentflow.procguard import kill_group_if_same, on_spawn, process_start
from agentflow.quality.checks import (
    CHECK_NAME_RE,
    CheckResult,
    CheckSpec,
    is_standard_tool_check,
    run_checks,
)
from agentflow.quality.suppressions import Suppressions, parse_unified_zero, scan

DEFAULT_RUN_LEASE_SEC = 120.0
IN_FLIGHT = (
    TaskStatus.RUNNING,
    TaskStatus.REVIEWING,
    TaskStatus.VALIDATING,
    TaskStatus.INTEGRATING,
)


class OwnershipLostError(Exception):
    """이 실행이 작업 소유권을 잃었다. 그 작업의 상태와 기록을 더 바꾸지 않는다 (AC-10.3 v5)."""


_FENCE: ContextVar[tuple[int, int] | None] = ContextVar("agentflow_task_fence", default=None)
"""(run_id, task_id). run_task 안에서만 설정된다. 그 안에서 만든 asyncio 작업(리뷰 병렬 실행,
to_thread)은 값을 물려받고, 그 전에 만든 heartbeat 작업은 물려받지 않는다."""


class _FencedSessions:
    """쓰기 트랜잭션마다 작업 소유권을 확인하는 세션 팩토리 (AC-10.3 v5, 소유권 펜싱).

    첫 문장이 작업 행을 갱신해 쓰기 잠금을 잡은 뒤 소유자를 읽으므로, 확인과 쓰기 사이에
    다른 실행이 소유자를 바꿀 수 없다. 소유자가 다르면 트랜잭션 전체를 되돌린다.
    """

    def __init__(self, sf: sessionmaker[Session]) -> None:
        self._sf = sf

    def __call__(self) -> Session:
        return self._sf()

    def unfenced_begin(self) -> contextlib.AbstractContextManager[Session]:
        """작업 소유권과 무관한 이 실행 자신의 기록(attempt의 프로세스 정보)에만 쓴다."""
        return self._sf.begin()

    @contextlib.contextmanager
    def begin(self) -> Generator[Session]:
        with self._sf.begin() as s:
            fence = _FENCE.get()
            if fence is not None:
                run_id, task_id = fence
                s.execute(update(Task).where(Task.id == task_id).values(updated_at=utcnow()))
                owner = s.scalar(select(Task.owner_run_id).where(Task.id == task_id))
                if owner != run_id:
                    raise OwnershipLostError(f"작업 {task_id}의 소유자가 실행 {owner}로 바뀜")
            yield s


class Integrator(Protocol):
    async def integrate(self, task_key: str, commit_sha: str) -> bool: ...


class MarkerOnlyIntegrator:
    """M1용: 실제 Git 병합 없이 성공을 돌려준다. 통합 마커 기록은 runner가 한다."""

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        return True


REQUIRED_CHECKS = ("pytest", "ruff", "pyright", "bandit")
"""작업 공간 실행의 필수 검사 하한 (AC-08.1, PRD §3.1)."""


@dataclass
class RunnerConfig:
    checks: list[CheckSpec]
    workdir: Path
    evidence_dir: Path
    max_fix_retries: int = 3
    agent_timeout_sec: float = 1200.0
    lease_sec: float = 1500.0
    heartbeat_sec: float = 15.0
    """실행 루프 heartbeat 주기."""
    run_lease_sec: float = DEFAULT_RUN_LEASE_SEC
    """heartbeat가 이 시간 넘게 끊긴 실행은 죽은 것으로 보고 그 작업을 고아로 복구한다."""
    models: dict[AgentRole, str | None] = field(
        default_factory=lambda: dict[AgentRole, str | None]()
    )
    workspace: WorktreeManager | None = None
    """설정하면 작업마다 Git worktree에서 구현하고, 스냅샷 SHA를 오케스트레이터가 만든다 (AF-06)."""
    allowed_paths: list[str] = field(default_factory=lambda: list[str]())
    """구현 에이전트가 바꿀 수 있는 경로 (glob). 밖을 바꾸면 그 스냅샷은 실패한다 (AC-06.3).
    기본값은 빈 목록(아무것도 허용 안 함). 명시해야만 열린다 (fail-closed, v2 리뷰 4회차)."""
    required_checks: list[str] = field(default_factory=lambda: list(REQUIRED_CHECKS))
    """작업 공간을 쓰는 실행에서 반드시 있어야 하는 검사 이름 (AC-08.1). E2E 등을 더할 수 있다.
    REQUIRED_CHECKS보다 줄이려면 allow_reduced_checks가 필요하다 (M3 교차 리뷰 2회차 B)."""
    allow_reduced_checks: bool = False
    """필수 검사 하한(네 도구)과 버전 명령 의무를 끈다. 시험 전용. 실행 설정 기록에 남는다."""
    allow_unisolated: bool = False
    """작업 공간 없이 실제(non-fake) 어댑터를 쓰는 것을 허용할지. 테스트 스텁 전용."""

    def snapshot(self) -> dict[str, Any]:
        return {
            "checks": [{"name": c.name, "argv": c.argv} for c in self.checks],
            "max_fix_retries": self.max_fix_retries,
            "agent_timeout_sec": self.agent_timeout_sec,
            "workspace": str(self.workspace.root) if self.workspace else None,
            "allowed_paths": self.allowed_paths,
            "required_checks": self.required_checks,
            "allow_reduced_checks": self.allow_reduced_checks,
            "allow_unisolated": self.allow_unisolated,
            "check_versions": {c.name: c.version_argv for c in self.checks},
        }


@dataclass(frozen=True)
class _EnvError:
    """검사 환경 오류 (도구 없음, 복사본 준비 실패). 그 회차에 찾은 검사 결함도 함께 담는다."""

    reason: str
    findings: list[Finding]


@dataclass(frozen=True)
class _Hold:
    """보안 보류 사유. git을 더 부르지 않고 멈춘다."""

    reason: str


@dataclass(frozen=True)
class _Snap:
    sha: str
    # 허용 경로 밖 변경이 있으면 그 사유. 게이트에서 실패시키되 리뷰와 검사 전체는
    # 그대로 실행한다 (AC-06.3, AC-09.2, 12회차 B)
    path_violation: str | None = None
    # 구현 응답이 스키마에 맞지 않아도 파일을 실제로 바꿨으면 그 수정본을 리뷰와 검사 전체로
    # 검증한 뒤 게이트에서 실패시킨다 (AC-09.2, 15회차 B)
    output_error: str | None = None


@dataclass(frozen=True)
class _TaskContext:
    task_id: int
    key: str
    baseline_version: int
    title: str
    requirements: list[dict[str, Any]]


def _numbers_only(value: object) -> dict[str, object] | None:
    """usage에서 숫자 값만 남긴다. 중첩 사전은 따라가고, 문자열과 목록은 버린다."""
    if not isinstance(value, dict):
        return None
    out: dict[str, object] = {}
    for key, item in value.items():  # pyright: ignore[reportUnknownVariableType]
        if isinstance(item, bool):
            continue
        if isinstance(item, int | float):
            out[str(key)] = item  # pyright: ignore[reportUnknownArgumentType]
        elif (nested := _numbers_only(item)) is not None and nested:  # pyright: ignore[reportUnknownArgumentType]
            out[str(key)] = nested  # pyright: ignore[reportUnknownArgumentType]
    return out


def _usage_json(result: AgentResult) -> str | None:
    """외부 출력이므로 숫자만 남기고, 마스킹하고 크기를 제한한다 (AC-05.4, 11회차 B)."""
    usage = _numbers_only(result.usage) if result.usage else None
    return bounded(redact(json.dumps(usage, ensure_ascii=False)), 8192) if usage else None


class TaskRunner:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        adapters: Mapping[AgentRole, AgentAdapter],
        config: RunnerConfig,
        integrator: Integrator | None = None,
    ) -> None:
        self._sf = _FencedSessions(session_factory)
        self.heartbeat_failures = 0
        # 소유권을 잃은 실행. 더 선점하지 않고 진행 중인 작업도 멈춘다 (AF-10 1회차 A1, B4)
        self._revoked: set[int] = set()
        # 실행마다 선점에 진 작업. 같은 실행 안에서 다시 고르지 않는다 (AF-10 4회차 A, 바쁜 대기)
        self._passed_over: dict[int, set[int]] = {}
        # 실행마다 지금 돌고 있는 작업 (작업 ID, 선점 여부를 담은 상자, asyncio 작업)
        self._active: dict[int, tuple[int, list[bool], asyncio.Task[TaskStatus]]] = {}
        """heartbeat 기록 실패 횟수. 실패해도 루프는 계속 돈다 (K30)."""
        self._adapters = adapters
        self._config = config
        real = sorted(
            {a.name for a in adapters.values() if not getattr(a, "is_fake_adapter", False)}
        )  # 이름이 아니라 명시적 표시로 판정한다 (M3 리뷰 지적)
        if real and config.workspace is None and not config.allow_unisolated:
            # 실제 에이전트를 격리 없이(현재 디렉터리에서) 돌리지 않는다 (fail-closed)
            raise ValueError(f"실제 어댑터 {real}는 작업 공간(workspace) 없이 실행할 수 없음")
        if not config.checks:
            # 검사 없이 통과시키지 않는다. 검사 루프가 한 번도 돌지 않으면 통과로 끝난다 (11회차 B)
            raise ValueError("검사 목록이 비어 있음")
        empty_argv = sorted(c.name for c in config.checks if not c.argv)
        if empty_argv:
            # 빈 명령은 실행 단계에서 예외가 되어 나머지 검사와 기록을 건너뛴다 (11회차 B, AC-09.2)
            raise ValueError(f"실행 명령이 빈 검사: {empty_argv}")
        bad_names = sorted(c.name for c in config.checks if CHECK_NAME_RE.fullmatch(c.name) is None)
        if bad_names:
            # 이름이 로그 파일 이름이 된다. `./ruff`가 `ruff` 로그를 덮지 못하게 한다 (10회차 B)
            raise ValueError(f"검사 이름 형식 오류 (영문 소문자, 숫자, -, _): {bad_names}")
        dupes = sorted(
            {c.name for c in config.checks if [x.name for x in config.checks].count(c.name) > 1}
        )
        if dupes:
            # 같은 이름이면 로그 파일과 증거가 서로 덮인다 (4회차 B)
            raise ValueError(f"검사 이름 중복: {dupes}")
        if config.allow_reduced_checks and real:
            # 축소 검사는 시험 전용이다. 실제 에이전트의 결과를 검증하는 데 쓰지 않는다 (5회차 B)
            raise ValueError(f"실제 어댑터 {real}와 allow_reduced_checks는 함께 쓸 수 없음")
        if config.workspace is not None:
            names = {c.name for c in config.checks}
            required = set(config.required_checks)
            if not config.allow_reduced_checks:
                required |= set(REQUIRED_CHECKS)  # 설정으로 하한을 낮추지 못한다
            missing = sorted(required - names)
            if missing:
                # 필수 검사가 빠진 설정으로 게이트를 통과시키지 않는다 (AC-08.1, 08.3)
                raise ValueError(f"필수 검사 누락: {missing}")
            no_version = sorted(c.name for c in config.checks if not c.version_argv)
            if no_version and not config.allow_reduced_checks:
                # 버전 증거 없이 통과하는 검사를 받지 않는다 (AC-08.1)
                raise ValueError(f"버전 명령 없는 검사: {no_version}")
            spoofed = sorted(
                c.name for c in config.checks
                if c.name in REQUIRED_CHECKS and not is_standard_tool_check(c)
            )  # fmt: skip
            if spoofed and not config.allow_reduced_checks:
                # 필수 이름에 다른 명령을 붙여 하한을 우회하지 못한다 (3회차 B, K24)
                raise ValueError(f"표준 도구 명령이 아닌 필수 검사: {spoofed}")
            if not config.allow_reduced_checks:
                for c in config.checks:
                    if c.name in REQUIRED_CHECKS:
                        _check_interpreter(c.argv[0], config.workspace)
        self._integrator: Integrator = integrator or MarkerOnlyIntegrator()

    # ------------------------------------------------------------------ run
    def start_run(self, project_id: int) -> int:
        with self._sf.begin() as s:
            run = Run(
                project_id=project_id,
                status="running",
                heartbeat_at=utcnow(),
                config_snapshot_json=json.dumps(self._config.snapshot()),
            )
            s.add(run)
            s.flush()
            s.add(Event(run_id=run.id, event_type="run_started"))
            return run.id

    async def run_project(self, project_id: int) -> int:
        """ready 작업을 하나씩(동시성 1) 끝까지 실행한다. 더 이상 ready가 없으면 멈춘다."""
        run_id = self.start_run(project_id)
        with self._sf.begin() as s:
            # 죽은 실행이 붙잡고 있던 작업을 먼저 복구한다 (AF-10).
            recover_orphans(s, project_id, self._config.run_lease_sec)
            # 이전 실행이 중간에 멈췄어도 준비 상태를 다시 계산하고 시작한다 (리뷰 1회차 지적).
            refresh_readiness(s, project_id)
        beat = asyncio.create_task(self._heartbeat(run_id))
        try:
            # 보안 보류의 원인(공유 .git, 사용자 저장소 변경)은 저장소 전체에 걸친다.
            # 보류가 하나라도 있으면 다른 작업도 git을 부르지 않게 실행을 멈춘다.
            # 사람이 풀어야 다시 돈다 (7회차 B)
            while (
                run_id not in self._revoked
                and not self._halt_on_hold(run_id, project_id)
                and (task_id := self._next_ready(project_id, self._passed_over.get(run_id)))
                is not None
            ):
                await self._run_watched(run_id, task_id)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
        self._finish_run(run_id, project_id)
        return run_id

    def _halt_on_hold(self, run_id: int, project_id: int) -> bool:
        with self._sf.begin() as s:
            held = s.scalars(
                select(Task.key).where(Task.project_id == project_id, Task.hold_reason.is_not(None))
            ).all()
            if held:
                payload = json.dumps({"tasks": list(held)}, ensure_ascii=False)
                s.add(Event(run_id=run_id, event_type="run_halted_by_hold", payload_json=payload))
        return bool(held)

    async def _run_watched(self, run_id: int, task_id: int) -> None:
        """작업을 별도 asyncio 작업으로 돌려, 소유권을 잃으면 heartbeat가 취소할 수 있게 한다.

        취소하면 어댑터와 검사가 하위 프로세스 그룹을 끝낸다. 그래서 회수된 작업의 외부 호출이
        새 소유자의 호출과 겹쳐 돌지 않는다 (AF-10 1회차 B4).
        """
        task = asyncio.create_task(self.run_task(run_id, task_id))
        self._active[run_id] = (task_id, [False], task)
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if run_id not in self._revoked or (current is not None and current.cancelling()):
                raise  # 바깥에서 실행 자체를 취소했다
        finally:
            self._active.pop(run_id, None)

    def _revoke(self, run_id: int, reason: str, task_id: int | None = None) -> None:
        """이 실행을 멈춘다. 기록은 작업이 아니라 실행에만 남긴다 (AF-10 1회차 B5)."""
        if run_id in self._revoked:
            return
        self._revoked.add(run_id)
        active = self._active.get(run_id)
        if task_id is None and active is not None:
            task_id = active[0]
        try:
            # DB가 실패해서 멈추는 경우에도 취소는 해야 한다. 기록 실패는 멈춤을 막지 않는다
            if active is not None:
                active[2].cancel()
            with self._sf.begin() as s:
                payload = {"reason": reason, "task_id": task_id}
                s.add(
                    Event(
                        run_id=run_id,
                        event_type="ownership_lost",
                        payload_json=json.dumps(payload, ensure_ascii=False),
                    )
                )
        except Exception:
            self.heartbeat_failures += 1

    def _lost_reason(self, s: Session, run_id: int) -> str | None:
        """이 실행이 소유권을 잃었으면 그 사유. 회수되어 실패로 표시됐거나, 선점한 작업의
        소유자가 바뀌었으면 잃은 것이다."""
        run = s.get_one(Run, run_id)
        if run.status != "running":
            return f"실행이 {run.status}로 회수됨"
        active = self._active.get(run_id)
        if active is not None and active[1][0]:
            if s.get_one(Task, active[0]).owner_run_id != run_id:
                return f"작업 {active[0]}의 소유자가 바뀜"
        return None

    async def _heartbeat(self, run_id: int) -> None:
        """실행이 살아 있음을 기록한다. 에이전트 호출 중에도 이벤트 루프에서 계속 돈다.

        회수되어 실행이 실패로 표시됐거나, 선점한 작업의 소유자가 바뀌었으면 이 실행을
        멈춘다. 펜싱은 DB 쓰기만 막으므로 외부 호출은 여기서 끊는다 (AF-10 1회차 A1, B4).
        """
        loop = asyncio.get_running_loop()
        last_ok = loop.time()
        while run_id not in self._revoked:
            lost: str | None = None
            try:
                with self._sf.begin() as s:
                    lost = self._lost_reason(s, run_id)
                    if lost is None:  # 잃었으면 아무것도 쓰지 않는다
                        now = utcnow()
                        s.get_one(Run, run_id).heartbeat_at = now
                        s.execute(
                            update(Attempt)
                            .where(Attempt.run_id == run_id,
                                   Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES))
                            .values(heartbeat_at=now,
                                    lease_until=now + timedelta(seconds=self._config.lease_sec))
                        )  # fmt: skip
                        last_ok = loop.time()
            except Exception:
                # DB 잠금 경합 등으로 한 번 실패해도 루프를 끝내지 않는다. 조용히 멈추면 살아 있는
                # 실행이 고아로 판정되고, 끝날 때 그 예외가 _finish_run을 건너뛴다 (K30).
                # 실패가 lease를 넘게 이어지면 고아 판정과 소유권 회수가 이 실행을 멈춘다.
                self.heartbeat_failures += 1
                if loop.time() - last_ok > self._config.run_lease_sec / 2:
                    # 갱신을 못 한 채 lease의 절반이 지났다. 다른 실행이 이 실행을 죽었다고
                    # 보고 회수하기 전에 스스로 멈춘다. 회수 뒤 두 실행의 외부 호출이 겹치지
                    # 않게 하는 쪽은 이 실행이다 (AF-10 2회차 B, lease 자기 차단)
                    lost = "heartbeat 갱신 실패로 lease 절반 경과, 스스로 멈춤"
            if lost is not None:
                self._revoke(run_id, lost)
                return
            await asyncio.sleep(self._config.heartbeat_sec)

    def _next_ready(self, project_id: int, exclude: set[int] | None = None) -> int | None:
        """승인된 기준선의 READY(와 소유자 없는 재시도 대기) 작업을 고른다. 대체된 기준선의
        작업은 실행하지 않는다."""
        with self._sf() as s:
            baseline_id = approved_baseline_id(s, project_id)
            return s.scalars(
                select(Task.id)
                .where(
                    Task.baseline_id == baseline_id,
                    (Task.status == TaskStatus.READY.value)
                    # 죽은 실행이 남긴 재시도 대기도 이어서 처리한다 (AF-10 2회차 B)
                    | ((Task.status == TaskStatus.RETRY_WAIT.value) & Task.owner_run_id.is_(None)),
                    Task.id.not_in(exclude or set()),
                )
                .order_by(Task.id)
            ).first()

    def _finish_run(self, run_id: int, project_id: int) -> None:
        with self._sf.begin() as s:
            baseline_id = approved_baseline_id(s, project_id)
            statuses = set(s.scalars(select(Task.status).where(Task.baseline_id == baseline_id)))
            run = s.get_one(Run, run_id)
            if run.status == "running" and run_id not in self._revoked:
                run.status = "completed" if statuses == {TaskStatus.VERIFIED.value} else "blocked"
            elif run.status == "running":
                run.status = "failed"  # 소유권을 잃고 멈췄다
            # 회수로 이미 failed인 기록은 덮어쓰지 않는다 (AF-10 1회차 A1)
            run.stopped_at = run.stopped_at or utcnow()
            s.add(
                Event(
                    run_id=run_id,
                    event_type="run_finished",
                    payload_json=json.dumps({"status": run.status}),
                )
            )

    # ----------------------------------------------------------------- task
    async def run_task(self, run_id: int, task_id: int) -> TaskStatus:
        """작업 하나를 끝까지 실행한다. 선점 뒤의 모든 쓰기는 소유권을 확인한다 (AC-10.3 v5)."""
        token = _FENCE.set(None)
        try:
            return await self._run_task(run_id, task_id)
        except OwnershipLostError as exc:
            _FENCE.set(None)
            self._revoke(run_id, str(exc), task_id)  # 다른 작업도 더 선점하지 않는다
            return self._status(task_id)
        finally:
            _FENCE.reset(token)

    async def _run_task(self, run_id: int, task_id: int) -> TaskStatus:
        ctx = self._load_context(task_id)
        feedback: list[Finding] = self._load_feedback(task_id)
        while True:
            status = self._status(task_id)
            if status is TaskStatus.RETRY_WAIT:
                status = self._retry_or_block(run_id, task_id)
            if status is not TaskStatus.READY:
                return status
            claimed, won = self._claim(run_id, task_id)
            if not won:
                # 다른 실행이 맡은 작업이다. 그 실행이 끝낸다. 다시 고르면 같은 작업을 쉬지 않고
                # 선점하려 들며 뒤의 작업을 굶긴다 (AF-10 4회차 A)
                self._passed_over.setdefault(run_id, set()).add(task_id)
                return claimed  # 다른 실행이 먼저 선점했거나 다른 세션이 상태를 바꿨다
            _FENCE.set((run_id, task_id))  # 이제부터 이 작업의 쓰기는 소유권을 확인한다
            if (active := self._active.get(run_id)) is not None and active[0] == task_id:
                active[1][0] = True  # heartbeat가 이 작업의 소유자를 확인하기 시작한다
            resumed = self._resume_integration(run_id, ctx)
            if resumed is not None:
                return resumed  # 통합 마커가 남은 작업은 다시 구현, 통합하지 않는다 (AC-10.4)
            # 선점 시점의 선행 작업 검증 SHA. 기록 직전에 같은지 다시 본다 (ABA 방지).
            dep_snapshot = self._dependency_shas(task_id)
            try:
                wt = self._prepare_workspace(ctx)
            except WorkspaceTamperedError as exc:
                return self._block(run_id, task_id, f"작업 공간 변조 의심: {exc}", hold=True)
            except GitError as exc:
                return self._block(run_id, task_id, f"작업 공간 준비 실패: {exc}")
            workdir = str(wt.path) if wt else None
            user_before = self._user_repo_state()
            git_before = self._integrity(wt)
            impl_result, impl_attempt = await self._call_agent(
                run_id,
                ctx,
                AgentRole.IMPLEMENTER,
                self._implementer_prompt(ctx, feedback),
                workdir=workdir,
            )
            if git_before is not None and self._integrity_changed(wt, git_before):
                # 공유 .git(config, hooks, refs 등)이 바뀌었다. 심어진 설정이 실행되지 않도록
                # git을 한 번도 부르지 않고 차단한다. 되돌리지도 않는다 (사람 확인 필요, K10).
                return self._block(
                    run_id,
                    task_id,
                    "구현 에이전트 실행 중 공유 .git 변경 감지 (작업 공간 메타 포함, 보안)",
                    hold=True,
                )
            if user_before is not None and self._user_repo_state() != user_before:
                # 에이전트가 작업 공간 밖(사용자 저장소)을 바꿨거나 사용자가 동시에 작업했다.
                # 어느 쪽이든 사용자 파일을 되돌리지 않고 사람에게 넘긴다 (AC-06.2).
                return self._block(
                    run_id,
                    task_id,
                    "구현 에이전트 실행 중 사용자 저장소 변경 감지 (에이전트 또는 사용자)",
                    hold=True,
                )
            if impl_result.status is AgentResultStatus.BLOCKED:
                return self._block(run_id, task_id, f"구현 에이전트 차단: {impl_result.error}")
            snapshot = self._take_snapshot(run_id, ctx, wt, impl_result)
            if isinstance(snapshot, str):
                feedback = [Finding(severity=Severity.HIGH, description=snapshot)]
                self._save_feedback(task_id, feedback)
                if snapshot.startswith("구현 출력 오류"):
                    with self._sf.begin() as s:
                        _mark_attempt_invalid(s, impl_attempt, snapshot)
                self._move(run_id, task_id, TaskEvent.IMPLEMENTATION_FAILED, {"reason": snapshot})
                continue
            if snapshot.output_error is not None:
                with self._sf.begin() as s:
                    _mark_attempt_invalid(s, impl_attempt, snapshot.output_error)
            sha = snapshot.sha
            self._set_snapshot(task_id, sha)
            self._move(run_id, task_id, TaskEvent.SNAPSHOT_CREATED, {"sha": sha})
            # 구현 무결성 확인 직후(신뢰할 수 있는 시점)에 새로 넣은 검사 억제를 찾는다 (D9 Q3)
            try:
                supp = self._scan_suppressions(wt, sha)
            except GitError as exc:
                # 억제 여부를 모르면 통과시킬 수 없다. 하지만 리뷰와 검사 전체는 그대로 실행해
                # 이 수정본의 증거를 남긴다 (AC-09.2, 8회차 B). 억제 검사는 실패로 기록된다.
                supp = Suppressions(file_level=[f"검사 억제를 확인하지 못함: {exc}"])
            # 리뷰는 리뷰어마다 따로 푼 복사본에서, 검사는 또 다른 새 복사본에서 한다.
            # 리뷰어도 외부 프로세스이므로 공유 .git과 사용자 저장소를 리뷰 전후로 본다.
            # 스냅샷 커밋이 refs를 바꿨으므로 기준 지문은 여기서 새로 잡는다 (M3 교차 리뷰 A1).
            try:
                guard = self._tamper_guard(wt)
            except Exception as exc:
                # 감시 기준을 못 잡으면 변조 여부를 알 수 없다. 감시 실패를 변조로 보는
                # 원칙(6회차)에 따라 보안 보류로 멈추고 git을 더 부르지 않는다.
                # AC-09.2 v3 예외에 해당한다 (9회차 B)
                reason = f"감시 기준 준비 실패 {type(exc).__name__} (변조 의심, 보안)"
                return self._block(run_id, task_id, reason, hold=True)
            review_failure: str | None = None
            hold = False
            review_attempts: list[int] = []
            decision, env_error, reviews_fake = GateDecision(passed=False), None, False
            lost: OwnershipLostError | None = None
            try:
                decision, env_error, reviews_fake = await self._review(
                    run_id, ctx, sha, guard, review_attempts, supp
                )
            except* OwnershipLostError as eg:
                # 리뷰 중 소유권을 잃었다. 리뷰 오류로 바꿔 검사까지 돌리지 않는다 (1회차 A2)
                lost = eg.exceptions[0]  # pyright: ignore[reportAssignmentType]
            except* WorkspaceTamperedError as eg:
                review_failure, hold = f"리뷰 중 {eg.exceptions[0]} (보안)", True
            except* GitError as eg:  # 변조 사유가 이미 있으면 그쪽을 남긴다
                review_failure = review_failure or f"스냅샷 복사본 준비 실패: {eg.exceptions[0]}"
            except* Exception as eg:
                # 그 밖의 예외도 실행 루프를 죽이지 않고 사유를 남긴다. 검사는 실행한 뒤 멈춘다
                # (5회차 A)
                exc0 = eg.exceptions[0]
                review_failure = review_failure or bounded(
                    redact(f"리뷰 단계 오류: {type(exc0).__name__}: {exc0}"), 1000
                )
            if lost is not None:
                raise lost
            if not hold and (tamper := guard()) is not None:  # 리뷰 오류가 있어도 본다 (6회차 B)
                review_failure, hold = f"리뷰 중 {tamper} (보안)", True
            if hold and review_failure is not None:
                # 이미 끝난 이 수정본의 리뷰 호출과 저장된 리뷰도 무효다 (AC-07.4, 2, 3회차 B).
                # 변조가 의심되면 git을 더 부르지 않고 멈춘다 (K10과 같은 원칙)
                self._invalidate_reviews(ctx.task_id, sha, review_failure, review_attempts)
                return self._block(run_id, task_id, review_failure, hold=True)
            if review_failure is not None:
                # 복사본 준비 실패 같은 환경 오류여도 이 수정본의 검사는 실행한 뒤 멈춘다
                # (AC-09.2, 3회차 B)
                env_error = review_failure

            # 증거가 Fake인지는 구현과 리뷰 중 하나라도 Fake면 Fake다 (ADR-0008).
            is_fake = impl_result.is_fake or reviews_fake or self._config.workspace is None
            # 리뷰 결과와 관계없이 모든 수정본에 자동 검증 전체를 실행한다 (AC-09.2).
            # 리뷰에서 결함이 나와도 검사 결과를 함께 피드백으로 준다.
            gate = await self._validate(run_id, ctx, sha, is_fake, guard)
            # 검사(pytest)는 구현 코드를 실행한다. 그 코드가 복사본 밖을 바꿨는지 본다.
            # 다음 반복의 git 호출 전에 확인해야 기준선에 흡수되지 않는다 (3회차 A)
            if isinstance(gate, _Hold):
                reason: str | None = gate.reason
            else:
                tamper = guard()
                reason = f"검사 중 {tamper} (보안)" if tamper is not None else None
            if reason is not None:
                self._invalidate_reviews(ctx.task_id, sha, reason, review_attempts)
                return self._block(run_id, task_id, reason, hold=True)
            gate_findings = (
                gate
                if isinstance(gate, list)
                else gate.findings
                if isinstance(gate, _EnvError)
                else []
            )
            gate_findings += self._record_suppressions(ctx, sha, is_fake, supp)
            if snapshot.path_violation is not None:
                # 경로 위반 수정본도 리뷰와 검사 전체를 마친 뒤 게이트에서 실패한다
                gate_findings.append(
                    Finding(severity=Severity.HIGH, description=snapshot.path_violation)
                )
            if snapshot.output_error is not None:
                # 출력 오류 수정본도 리뷰와 검사 전체를 마친 뒤 게이트에서 실패한다 (15회차 B)
                gate_findings.append(
                    Finding(severity=Severity.HIGH, description=snapshot.output_error)
                )
            if env_error is not None or isinstance(gate, _EnvError):
                # 환경 문제로 멈추더라도 이 회차의 결함은 저장한다. 사람이 차단을 풀고 다시
                # 실행할 때 구현 에이전트가 받아야 한다 (AC-09.1, 8회차 B)
                pending = [*decision.feedback, *gate_findings]
                if decision.passed:
                    # 리뷰는 통과했어도 환경 오류로 멈추면 차단을 푼 뒤 수정 회차가 될 수 있다.
                    # 다른 결함이 없어도(예: 필수 도구 미설치만) 비차단 결함을 넘긴다
                    # (14, 15회차 B, AC-09.1)
                    pending += decision.advisory
                if pending:
                    self._save_feedback(task_id, pending)
                # 리뷰어가 차단을 알렸어도 이 수정본의 검사 결과는 남긴 뒤 멈춘다 (B8, AC-09.2)
                if env_error is not None:
                    reason = env_error
                elif isinstance(gate, _EnvError):
                    reason = gate.reason
                else:
                    reason = "검사 환경 오류"  # 조건상 도달하지 않는다
                return self._block(run_id, task_id, reason)
            if not decision.passed:
                feedback = [*decision.feedback, *gate_findings]
                self._save_feedback(task_id, feedback)
                self._move(
                    run_id,
                    task_id,
                    TaskEvent.CHANGES_REQUESTED,
                    {"reasons": decision.reasons,
                     "gate_failed": [f.description for f in gate_findings]},
                )  # fmt: skip
                continue
            self._move(run_id, task_id, TaskEvent.REVIEWS_PASSED)
            if gate_findings:
                # 검사만 실패해도 두 리뷰의 비차단 결함을 함께 넘긴다 (14회차 B, AC-09.1)
                feedback = [*gate_findings, *decision.advisory]
                self._save_feedback(task_id, feedback)
                self._move(
                    run_id,
                    task_id,
                    TaskEvent.GATE_FAILED,
                    {"failed": [f.description for f in gate_findings]},
                )
                continue
            self._move(run_id, task_id, TaskEvent.GATE_PASSED)

            if not self._dependencies_still_verified(task_id):
                # 실행 중에 선행 작업 검증이 무효화되었다. 이 작업의 결함이 아니므로 재시도 예산을
                # 쓰지 않고 곧바로 PENDING으로 돌린다 (기준선 v2 AC-03.4).
                with self._sf.begin() as s:
                    apply_event(
                        s, run_id, task_id, TaskEvent.DEPENDENCY_INVALIDATED,
                        {"reason": "선행 작업 검증 상실"},
                    )  # fmt: skip
                    sync_requirement_statuses(s, task_id)  # 요구사항 상태도 갱신 (K19 재리뷰 A)
                return TaskStatus.PENDING
            if not await self._integrate(run_id, ctx, sha, is_fake, dep_snapshot):
                feedback = [Finding(severity=Severity.HIGH, description="통합 실패")]
                self._save_feedback(task_id, feedback)  # 다른 실패 경로와 같이 저장 (A8)
                self._move(run_id, task_id, TaskEvent.INTEGRATION_FAILED)
                continue
            return self._mark_verified(run_id, ctx, sha, is_fake, dep_snapshot)

    def _integrity_changed(self, wt: Worktree | None, before: str) -> bool:
        """지문이 달라졌거나 계산할 수 없으면 참. 예외로 실행 루프가 죽으면 고아 복구 뒤
        다음 실행이 변조된 .git에서 git을 부르게 되므로 예외도 변조로 본다 (6회차 A high)."""
        try:
            return self._integrity(wt) != before
        except Exception:
            return True

    def _tamper_guard(self, wt: Worktree | None) -> Callable[[], str | None]:
        """지금 상태를 기준으로 잡고, 호출하면 그 뒤 변경 사유를 돌려주는 함수를 만든다."""
        git_before = self._integrity(wt)
        user_before = self._user_repo_state()
        wt_before = tree_hash(wt.path) if wt is not None else None

        def check() -> str | None:
            if git_before is not None and self._integrity_changed(wt, git_before):
                return "공유 .git 변경 감지"
            try:
                if user_before is not None and self._user_repo_state() != user_before:
                    return "사용자 저장소 변경 감지"
                # 리뷰어가 구현 worktree에 쓰면 다음 스냅샷에 섞인다 (2회차 A)
                if wt is not None and tree_hash(wt.path) != wt_before:
                    return "구현 worktree 변경 감지"
            except Exception as exc:  # 감시가 실패하면 변조로 본다 (6회차 A)
                return f"감시 중 오류 {type(exc).__name__} (변조 의심)"
            return None

        return check

    async def _export_async(self, sha: str) -> Path | None:
        """스레드에서 내보낸다. 기다리는 쪽이 취소되어도 만들어진 복사본은 지운다 (4회차 A)."""
        fut = asyncio.ensure_future(asyncio.to_thread(self._export, sha))
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                made = await fut
                if made is not None:
                    await asyncio.to_thread(shutil.rmtree, made, True)
            raise

    def _invalidate_reviews(
        self, task_id: int, sha: str, reason: str, attempt_ids: Sequence[int] = ()
    ) -> None:
        with self._sf.begin() as s:
            for aid in attempt_ids:  # 리뷰 행이 저장되기 전에 멈춘 호출도 무효로 남긴다
                _mark_attempt_invalid(s, aid, reason)
            rows = s.scalars(
                select(Review).where(
                    Review.task_id == task_id, Review.expected_sha == sha, Review.valid.is_(True)
                )
            ).all()
            for r in rows:
                r.valid, r.invalid_reason = False, reason
                _mark_attempt_invalid(s, r.attempt_id, reason)
            # 무효가 된 리뷰 쌍으로는 교차 리뷰가 수행된 것이 아니다. 이 수정본의 교차 모델
            # 기록도 거둬들이고 원래 판정은 따로 남긴다 (16회차 B, AC-07.5, D11)
            events = s.scalars(
                select(Event).where(
                    Event.task_id == task_id, Event.event_type == "reviews_recorded"
                )
            ).all()
            for ev in events:
                payload = json.loads(ev.payload_json)
                if payload.get("sha") != sha or not payload.get("cross_model"):
                    continue
                payload["cross_model_before_invalidation"] = True
                payload["cross_model"] = False
                payload["cross_model_basis"] = "reviews_invalidated"
                ev.payload_json = json.dumps(payload, ensure_ascii=False)

    def _integrity(self, wt: Worktree | None) -> str | None:
        if self._config.workspace is None or wt is None:
            return None
        return self._config.workspace.integrity_fingerprint(wt)

    def _user_repo_state(self) -> tuple[str, str] | None:
        if self._config.workspace is None:
            return None
        return self._config.workspace.user_repo_state()

    def _export(self, sha: str) -> Path | None:
        if self._config.workspace is None:
            return None
        return self._config.workspace.export(sha)

    def _prepare_workspace(self, ctx: _TaskContext) -> Worktree | None:
        """작업 공간을 준비하고 기준 SHA를 DB 기록과 대조한다.

        처음 만들 때 DB에 기준 SHA를 남기고, 이후에는 메타 파일 값이 DB와 같아야 한다.
        다르면 누군가(에이전트 포함) 메타 파일을 바꾼 것이다 (K19 재리뷰 A high).
        """
        if self._config.workspace is None:
            return None
        wt = self._config.workspace.prepare(ctx.key, ctx.baseline_version)
        with self._sf.begin() as s:
            task = s.get_one(Task, ctx.task_id)
            if task.base_sha is None:
                task.base_sha = wt.base_sha
            elif task.base_sha != wt.base_sha:
                raise WorkspaceTamperedError(
                    f"기준 SHA 기록 불일치 (DB {task.base_sha[:12]}, 메타 {wt.base_sha[:12]})"
                )
        return wt

    def _take_snapshot(
        self, run_id: int, ctx: _TaskContext, wt: Worktree | None, impl_result: AgentResult
    ) -> _Snap | str:
        """검증할 스냅샷을 정한다. 실패하면 구현 에이전트에게 돌려줄 사유 문자열을 돌려준다.

        작업 공간이 있으면 에이전트가 보고한 SHA를 쓰지 않고 오케스트레이터가 직접 커밋한다.
        """
        parsed = self._parse(impl_result, ImplementationOutput)
        impl: ImplementationOutput | None = None
        output_error: str | None = None
        if isinstance(parsed, str):
            output_error = f"구현 출력 오류: {parsed}"
        elif parsed.task_id != ctx.key:
            output_error = f"구현 출력 오류: 작업 불일치 {parsed.task_id}"
        else:
            impl = parsed
        workspace = self._config.workspace
        if wt is None or workspace is None:
            if impl is None:
                return output_error or "구현 출력 오류"
            if not impl.commit_sha:
                return "구현 출력 오류: 스냅샷 SHA 없음"
            return _Snap(impl.commit_sha)
        summary = impl.summary[:72] if impl is not None else "구현 출력 오류"
        try:
            snap = workspace.snapshot(wt, f"AgentFlow {ctx.key} run {run_id}: {summary}")
        except GitError as exc:
            return f"스냅샷 실패: {exc}"
        if not snap.changed_files:
            # 바뀐 파일이 없으면 검증할 수정본도 없다. 출력 오류가 있으면 그 사유를 우선한다
            return output_error or "변경 없음: 기준 커밋 대비 바뀐 파일이 없다"
        bad = disallowed_paths(snap.changed_files, self._config.allowed_paths)
        with self._sf.begin() as s:
            s.add(
                Verification(
                    task_id=ctx.task_id,
                    requirement_id=None,
                    baseline_id=s.get_one(Task, ctx.task_id).baseline_id,
                    commit_sha=snap.sha,
                    check_type="check:allowed_paths",
                    status="failed" if bad else "passed",
                    is_fake=impl_result.is_fake,
                )
            )
        violation = (
            f"허용 경로 밖 변경 (AC-06.3): {bad}. 이 파일들의 변경을 되돌려라. "
            f"허용 경로: {self._config.allowed_paths}"
            if bad
            else None
        )
        return _Snap(snap.sha, violation, output_error)

    # ------------------------------------------------------------- helpers
    def _load_context(self, task_id: int) -> _TaskContext:
        with self._sf() as s:
            task = s.get_one(Task, task_id)
            reqs = s.scalars(
                select(Requirement)
                .join(TaskRequirement, TaskRequirement.requirement_id == Requirement.id)
                .where(TaskRequirement.task_id == task_id)
                .order_by(Requirement.external_id)
            )
            return _TaskContext(
                task_id=task_id,
                key=task.key,
                baseline_version=s.get_one(Baseline, task.baseline_id).version,
                title=task.title,
                requirements=[
                    {
                        "id": r.external_id,
                        "description": r.description,
                        "acceptance_criteria": json.loads(r.acceptance_criteria_json),
                    }
                    for r in reqs
                ],
            )

    def _status(self, task_id: int) -> TaskStatus:
        with self._sf() as s:
            return TaskStatus(s.get_one(Task, task_id).status)

    def _move(
        self, run_id: int, task_id: int, event: TaskEvent, payload: dict[str, Any] | None = None
    ) -> TaskStatus:
        """상태 전이 1회 = 트랜잭션 1회. 표에 없는 전이면 예외로 아무것도 바뀌지 않는다."""
        with self._sf.begin() as s:
            return apply_event(s, run_id, task_id, event, payload)

    def _claim(self, run_id: int, task_id: int) -> tuple[TaskStatus, bool]:
        """READY인 작업을 같은 트랜잭션 안에서 다시 확인하고 RUNNING으로 바꾼다.

        상태를 읽은 뒤 다른 세션이 바꿨으면 예외 대신 현재 상태와 False를 돌려준다
        (v2 리뷰 3회차). 상태만 보면 다른 실행이 먼저 선점한 경우도 RUNNING이라, 선점에
        성공했는지는 따로 돌려준다 (AC-10.3 v5, 동시 선점 시험에서 발견).
        """
        with self._sf.begin() as s:
            # 쓰기 잠금은 이 실행 자신의 행으로 잡는다. 회수된 실행이면 갱신되는 행이 없고,
            # 작업 행은 건드리지 않은 채 물러난다 (AF-10 1회차 A1, B3)
            alive = s.scalars(
                update(Run)
                .where(Run.id == run_id, Run.status == "running")
                .values(heartbeat_at=utcnow())
                .returning(Run.id)
            ).first()
            if alive is None:  # 갱신한 행이 없으니 쓴 것도 없다
                self._revoked.add(run_id)
                return TaskStatus(s.get_one(Task, task_id).status), False
            holder = s.get_one(Task, task_id)
            if holder.owner_run_id not in (None, run_id) and _owner_alive(
                s, holder, self._config.run_lease_sec
            ):
                # 살아 있는 다른 실행이 재시도하려고 READY로 돌린 작업이다. 가져가면 그 실행이
                # 소유권을 잃고 멈춘다 (AF-10 3회차 A)
                return TaskStatus(holder.status), False
            # 작업 행의 조건부 갱신으로 선점한다 (AC-10.3 v5 문구, 2회차 B)
            won = s.scalars(
                update(Task)
                .where(Task.id == task_id, Task.status == TaskStatus.READY.value)
                .values(owner_run_id=run_id)
                .returning(Task.id)
            ).first()
            s.expire_all()
            if won is None:
                return TaskStatus(s.get_one(Task, task_id).status), False
            return apply_event(s, run_id, task_id, TaskEvent.START), True

    def _save_feedback(self, task_id: int, feedback: Sequence[Finding]) -> None:
        with self._sf.begin() as s:
            s.get_one(Task, task_id).last_feedback_json = json.dumps(
                [_masked(f).model_dump(mode="json") for f in feedback], ensure_ascii=False
            )

    def _load_feedback(self, task_id: int) -> list[Finding]:
        """재개된 실행에서도 마지막 결함 피드백을 이어 준다 (AC-09.1, M3 리뷰 지적)."""
        with self._sf() as s:
            raw = s.get_one(Task, task_id).last_feedback_json
        if not raw:
            return []
        return [Finding.model_validate(f) for f in json.loads(raw)]

    def _dependency_shas(self, task_id: int) -> dict[int, str | None]:
        with self._sf() as s:
            return dependency_shas(s, task_id)

    def _dependencies_still_verified(self, task_id: int) -> bool:
        with self._sf() as s:
            return dependencies_verified(s, task_id)

    def _retry_or_block(self, run_id: int, task_id: int) -> TaskStatus:
        """재시도 또는 차단. READY로 돌아갈 때는 선행 작업을 다시 확인한다 (AC-03.3).

        선행 확인, 카운터, 상태 전이, 요구사항 상태를 한 트랜잭션으로 묶는다.
        """
        with self._sf.begin() as s:
            # 잠금만 잡고 작업 행은 아직 쓰지 않는다. 남의 재시도 대기면 아무것도 남기지 않고
            # 물러난다 (AF-10 3회차 B)
            take_write_lock(s)
            task = s.get_one(Task, task_id)
            if s.get_one(Run, run_id).status != "running":
                # 회수된 실행이다. 재시도 대기에 아무것도 쓰지 않는다 (AF-10 4회차 A, B)
                self._revoked.add(run_id)
                return TaskStatus(task.status)
            if task.status != TaskStatus.RETRY_WAIT.value:
                return TaskStatus(task.status)  # 그 사이 다른 세션이 바꿨다 (v2 리뷰 3회차)
            if task.owner_run_id not in (None, run_id) and _owner_alive(
                s, task, self._config.run_lease_sec
            ):
                # 살아 있는 다른 실행의 재시도 대기다. 상태와 카운터를 건드리지 않는다 (2회차 B)
                return TaskStatus.RETRY_WAIT
            # 재시도를 이 실행이 맡는다. 같은 트랜잭션에서 소유자를 정하므로 다른 실행이
            # 뒤이어 선점하지 못한다 (3회차 A, B)
            task.owner_run_id = run_id
            if not dependencies_verified(s, task_id):
                # 선행 작업이 무효화되었다. 재시도 예산을 쓰지 않고 PENDING으로 (AC-03.4 v2).
                apply_event(
                    s,
                    run_id,
                    task_id,
                    TaskEvent.DEPENDENCY_INVALIDATED,
                    {"reason": "선행 작업 검증 상실"},
                )
                sync_requirement_statuses(s, task_id)
                return TaskStatus.PENDING
            if task.retry_count >= self._config.max_fix_retries:
                task.blocked_reason = f"수정 재시도 한도({self._config.max_fix_retries}회) 초과"
                apply_event(s, run_id, task_id, TaskEvent.RETRY_EXHAUSTED)
                sync_requirement_statuses(s, task_id)
            else:
                task.retry_count += 1
                apply_event(s, run_id, task_id, TaskEvent.RETRY)
            return TaskStatus(task.status)

    def _block(self, run_id: int, task_id: int, reason: str, *, hold: bool = False) -> TaskStatus:
        """환경 문제로 차단한다. 단, 그 사이 선행 작업이 무효화되었으면 PENDING으로 보낸다.

        기준선 v2 AC-03.4: 실행 중이던 후속 작업이 무효화 뒤 환경 오류로 끝나도
        BLOCKED에 머물지 않고 pending으로 간다 (v2 리뷰 2회차 지적).
        """
        with self._sf.begin() as s:
            task = s.get_one(Task, task_id)
            task.blocked_reason = reason
            if hold:
                # 보안 차단은 연쇄 무효화로 pending이 되어도 사람이 풀 때까지 유지한다
                # (K19 재리뷰 2회차 A high)
                task.hold_reason = reason
            apply_event(
                s, run_id, task_id, TaskEvent.ENVIRONMENT_ERROR, {"reason": reason, "hold": hold}
            )
            if not dependencies_verified(s, task_id):
                apply_event(
                    s,
                    run_id,
                    task_id,
                    TaskEvent.DEPENDENCY_INVALIDATED,
                    {"reason": "선행 작업 검증 상실", "previous_blocked_reason": reason},
                )
                task.blocked_reason = None
            sync_requirement_statuses(s, task_id)
            return TaskStatus(task.status)

    def _set_snapshot(self, task_id: int, sha: str) -> None:
        with self._sf.begin() as s:
            s.get_one(Task, task_id).snapshot_sha = sha

    @staticmethod
    def _parse[M: BaseModel](result: AgentResult, model: type[M]) -> M | str:
        try:
            return validate_output(result, model)
        except OutputValidationError as exc:
            return str(exc)

    async def _call_agent(
        self,
        run_id: int,
        ctx: _TaskContext,
        role: AgentRole,
        prompt: str,
        *,
        workdir: str | None = None,
    ) -> tuple[AgentResult, int]:
        """에이전트 1회 호출. (결과, attempt ID)를 돌려준다."""
        adapter = self._adapters[role]
        schema = ReviewOutput if role in REVIEWER_ROLES else ImplementationOutput
        # 1) 의도 기록 후 커밋 (외부 호출 전)
        with self._sf.begin() as s:
            attempt = Attempt(
                attempt_key=uuid.uuid4().hex,
                run_id=run_id,
                task_id=ctx.task_id,
                role=role.value,
                status="intent",
                adapter=adapter.name,
                # 의도 단계에서 죽어도 lease로 고아를 식별한다 (AC-10.2)
                lease_until=utcnow() + timedelta(seconds=self._config.lease_sec),
            )
            s.add(attempt)
            s.flush()
            attempt_id = attempt.id
        # 2) 실행 시작 기록
        with self._sf.begin() as s:
            a = s.get_one(Attempt, attempt_id)
            now = utcnow()
            a.status = "running"
            a.heartbeat_at = now
            a.lease_until = now + timedelta(seconds=self._config.lease_sec)
        request = AgentRequest(
            run_id=run_id,
            task_id=ctx.key,
            role=role,
            prompt=prompt,
            output_schema=schema.model_json_schema(),
            timeout_sec=self._config.agent_timeout_sec,
            model=self._config.models.get(role),
            workdir=workdir,
            allowed_paths=self._config.allowed_paths if role is AgentRole.IMPLEMENTER else [],
            defer_log=role in REVIEWER_ROLES,  # 리뷰 출력은 회차가 끝난 뒤에 쓴다 (D9 Q1)
        )
        try:

            def record_spawn(pid: int) -> None:
                # 고아 복구가 이 프로세스 그룹을 끝낼 수 있게 남긴다 (AF-10 3회차). 그 사이
                # 복구가 이 attempt를 이미 닫았으면 닫힌 행을 고치지 않고, 방금 띄운 그룹을
                # 이 실행이 직접 끝낸다. 복구는 닫힌 attempt를 다시 보지 않는다 (5회차 A, B)
                start = process_start(pid)
                with self._sf.unfenced_begin() as s:
                    recorded = s.scalars(
                        update(Attempt)
                        .where(Attempt.id == attempt_id,
                               Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES))
                        .values(pgid=pid, proc_start=start)
                        .returning(Attempt.id)
                    ).first()  # fmt: skip
                if recorded is None:
                    kill_group_if_same(pid, start)

            with on_spawn(record_spawn):
                result = await asyncio.wait_for(
                    adapter.run(request), timeout=self._config.agent_timeout_sec
                )
        except asyncio.CancelledError:
            # 다른 리뷰어의 예외로 TaskGroup이 이 호출을 취소했다. running으로 남으면
            # 하트비트가 임대를 계속 늘리므로 결과를 남기고 취소를 그대로 전한다 (A2).
            with self._sf.begin() as s:
                a = s.get_one(Attempt, attempt_id)
                a.status, a.ended_at, a.error = "failed", utcnow(), "취소됨 (다른 호출 실패)"
            raise
        except TimeoutError:
            result = AgentResult(
                status=AgentResultStatus.ERROR,
                raw_output=None,
                error="에이전트 호출 타임아웃",
                adapter=adapter.name,
                is_fake=bool(getattr(adapter, "is_fake_adapter", False)),  # 3회차 A
            )
        except Exception as exc:
            # 어댑터의 예상 못 한 예외(실행 권한 오류 등)가 실행 전체를 죽이지 않게
            # 실행 오류 결과로 바꾼다. 리뷰어라면 재시도와 환경 오류 경로를 탄다 (2회차 A, B).
            result = AgentResult(
                status=AgentResultStatus.ERROR,
                raw_output=None,
                error=bounded(redact(f"어댑터 예외: {type(exc).__name__}: {exc}"), 2000),
                adapter=adapter.name,
                is_fake=bool(getattr(adapter, "is_fake_adapter", False)),
            )
        # 3) 결과 기록 (별도 트랜잭션)
        with self._sf.begin() as s:
            a = s.get_one(Attempt, attempt_id)
            a.status = "succeeded" if result.status is AgentResultStatus.COMPLETED else "failed"
            a.ended_at = utcnow()
            a.exit_code = result.exit_code
            # 리뷰어 오류 본문에는 CLI 출력 일부가 들어 있다. 회차가 끝난 뒤에 쓴다 (6회차 B)
            a.error = (
                "실행 실패 (상세는 리뷰 회차 종료 후 기록)"
                if request.defer_log and result.error
                else result.error
            )
            a.is_fake = result.is_fake
            # 리뷰어의 usage와 모델 값도 CLI 응답에서 온다. 키 이름과 모델 문자열에 임의 문구가
            # 들어갈 수 있으므로 로그처럼 회차가 끝난 뒤에 쓴다 (11회차 B, 14회차 B, AC-07.2)
            if not request.defer_log:
                a.usage_json = _usage_json(result)
                a.model = result.model
            a.log_path = result.log_path
            s.add(
                Event(
                    run_id=run_id,
                    task_id=ctx.task_id,
                    event_type="agent_call_finished",
                    payload_json=json.dumps(
                        {
                            "role": role.value,
                            "attempt_id": attempt_id,
                            "status": result.status.value,
                            "is_fake": result.is_fake,
                        }
                    ),
                )
            )
        return result, attempt_id

    async def _review(
        self,
        run_id: int,
        ctx: _TaskContext,
        sha: str,
        guard: Callable[[], str | None] = lambda: None,
        attempt_log: list[int] | None = None,
        supp: Suppressions | None = None,
    ) -> tuple[GateDecision, str | None, bool]:
        """두 리뷰를 같은 입력으로 병렬 실행한다. 서로의 결과는 입력에 들어가지 않는다 (AC-07.2).

        - 리뷰어마다 따로 푼 복사본을 쓰고 전후 해시를 비교한다. 바뀌었으면 그 리뷰만 무효다
          (AC-07.4). 두 리뷰어가 같은 복사본을 동시에 쓰지 않는다 (M3 리뷰 지적).
        - 리뷰어의 실행 오류나 복사본 변경은 리뷰어만 한 번 다시 실행한다. 다시 실패하면
          환경 오류로 멈춘다. 어느 쪽이든 구현 에이전트의 재시도 예산을 쓰지 않는다.
        - TaskGroup: 한 리뷰어가 예외로 끝나면 다른 리뷰어도 정리된다.
        (판정, 환경 오류 사유, Fake 리뷰 포함 여부)를 돌려준다.
        """
        prompt = self._reviewer_prompt(ctx, sha, supp)
        records: list[tuple[AgentRole, AgentResult, int, str | None]] = []

        async def one(role: AgentRole) -> tuple[AgentRole, AgentResult, int, str | None]:
            result: AgentResult | None = None
            attempt_id = 0
            tampered: str | None = None
            for round_no in (1, 2):
                if round_no == 2 and (reason := await asyncio.to_thread(guard)) is not None:
                    # 다시 내보내기 전에(git 호출 전에) 공유 .git과 사용자 저장소를 본다 (A1)
                    raise WorkspaceTamperedError(reason)
                # git과 전체 해시는 동기 작업이라 스레드에서 돌린다. 다른 리뷰어의 파이프
                # 읽기와 하트비트를 막지 않기 위함이다 (2회차 A).
                try:
                    copy_dir = await self._export_async(sha)
                except WorkspaceTamperedError:
                    raise
                except GitError as exc:
                    # 이 리뷰어만 실패로 끝낸다. 상대 리뷰어를 취소하지 않아야 이미 진행 중인
                    # 리뷰가 끝까지 돌고 역할별로 저장된다 (AC-07.3, AC-09.2, 6회차 B)
                    adapter = self._adapters[role]
                    result = AgentResult(
                        status=AgentResultStatus.ERROR, raw_output=None,
                        error=f"리뷰 복사본 준비 실패: {exc}", adapter=adapter.name,
                        is_fake=bool(getattr(adapter, "is_fake_adapter", False)),
                    )  # fmt: skip
                    attempt_id, tampered = 0, None
                    break
                try:
                    before = await asyncio.to_thread(tree_hash, copy_dir) if copy_dir else None
                    result, attempt_id = await self._call_agent(
                        run_id, ctx, role, prompt, workdir=str(copy_dir) if copy_dir else None
                    )
                    if attempt_log is not None:
                        attempt_log.append(attempt_id)
                    pending_logs.append((role, attempt_id, result))
                    try:
                        changed = copy_dir is not None and (
                            await asyncio.to_thread(tree_hash, copy_dir) != before
                        )
                    except Exception:  # 복사본을 읽지 못하면 변경으로 본다 (A3)
                        changed = True
                finally:
                    # 다 쓴 복사본은 지운다. 취소되어도 남기지 않는다 (2, 3회차 A)
                    if copy_dir is not None:
                        await asyncio.to_thread(shutil.rmtree, copy_dir, True)
                tampered = "리뷰 중 스냅샷 복사본 변경 감지 (AC-07.4)" if changed else None
                # 출력 형식 오류나 신원 불일치도 리뷰어의 실패다. 리뷰어만 다시 실행한다 (4회차 A)
                bad_output = (
                    result.status is AgentResultStatus.COMPLETED
                    and tampered is None
                    and self._review_problem(result, role, ctx.key, sha) is not None
                )
                retryable = (
                    result.status is AgentResultStatus.ERROR or tampered is not None or bad_output
                )
                if round_no == 1 and retryable:
                    records.append((role, result, attempt_id, tampered))  # 감사 기록용
                    continue
                break
            if result is None:  # 반복문이 최소 1회 실행되므로 도달하지 않는다
                raise RuntimeError("리뷰어 호출 결과가 없다")
            return role, result, attempt_id, tampered

        pending_logs: list[tuple[AgentRole, int, AgentResult]] = []
        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [tg.create_task(one(r)) for r in REVIEWER_ROLES]
        except BaseException:
            # 원래 예외(예: 변조 감지)를 가리지 않게 기록 실패는 삼킨다 (6회차 A)
            with contextlib.suppress(Exception):
                self._flush_review_logs(ctx, pending_logs)
            raise
        # 두 리뷰어가 모두 끝난 뒤에만 리뷰 출력과 오류 본문을 기록한다 (D9 Q1, 6회차 B)
        self._flush_review_logs(ctx, pending_logs)
        outcomes = [t.result() for t in tasks]
        parsed: dict[AgentRole, ReviewOutput | InvalidReview] = {}
        env_error: str | None = None
        with self._sf.begin() as s:
            for role, result, attempt_id, tampered in [*records, *outcomes]:
                final = (role, result, attempt_id, tampered) in outcomes
                if attempt_id == 0:  # 호출 전에 복사본 준비가 실패했다. 기록할 호출이 없다
                    parsed[role] = InvalidReview(result.error or "리뷰 복사본 준비 실패")
                    env_error = env_error or f"{role.value} {result.error}"
                    continue
                review = self._parse(result, ReviewOutput)
                item: ReviewOutput | InvalidReview
                if tampered is not None:
                    item = InvalidReview(tampered)
                elif isinstance(review, str):
                    item = InvalidReview(review)
                else:
                    item = check_review_identity(review, role, ctx.key, sha) or review
                if final and result.status is AgentResultStatus.BLOCKED:
                    env_error = f"{role.value} 차단: {result.error}"
                elif final and isinstance(item, InvalidReview):
                    # 다시 실행해도 유효한 리뷰를 얻지 못했다 (실행 오류, 변조, 출력 오류).
                    # 구현의 결함이 아니므로 구현 재시도 예산을 쓰지 않고 리뷰어 실패로
                    # 멈춘다 (2, 4회차 A). 차단 전에 검사는 실행된다.
                    cause = tampered or (
                        result.error if result.status is AgentResultStatus.ERROR else item.reason
                    )
                    env_error = env_error or f"{role.value} 리뷰 2회 실패: {cause}"
                if final:
                    parsed[role] = item
                if isinstance(item, InvalidReview):
                    _mark_attempt_invalid(s, attempt_id, item.reason)
                s.add(
                    Review(
                        attempt_id=attempt_id,
                        task_id=ctx.task_id,
                        role=role.value,
                        expected_sha=sha,
                        commit_sha=None if isinstance(review, str) else review.commit_sha,
                        verdict=None if isinstance(review, str) else review.verdict.value,
                        findings_json="[]"
                        if isinstance(review, str)
                        else json.dumps(
                            [_masked(f).model_dump(mode="json") for f in review.findings],
                            ensure_ascii=False,
                        ),
                        valid=isinstance(item, ReviewOutput),
                        invalid_reason=None if isinstance(item, ReviewOutput) else item.reason,
                        is_fake=result.is_fake,
                        adapter=result.adapter,
                        model=result.model,
                    )
                )
            # AC-07.5: 교차 모델 여부를 기록한다. 어댑터(공급자)가 다르거나, 같은 어댑터라도
            # 두 모델 ID가 모두 확인되고 서로 다르면 교차 모델이다 (M3 교차 리뷰 B3).
            # Codex처럼 모델 이름을 내지 않으면 모델로는 판정하지 않는다.
            # 실제로 호출되지 않은 리뷰어(복사본 준비 실패)는 교차 모델 판정에 넣지 않는다 (8회차 B)
            called = [(r, res) for r, res, aid, _t in outcomes if aid != 0]
            adapters = {r.value: res.adapter for r, res in called}
            models = {r.value: res.model for r, res in called}
            known = [m for m in models.values() if m and m != "unknown"]
            reviewed = all(isinstance(parsed.get(r), ReviewOutput) for r, *_ in outcomes)
            if len(called) < len(outcomes):
                cross, basis = False, "reviewer_not_called"
            elif not reviewed:
                # 호출은 됐어도 유효한 리뷰를 내지 못한 리뷰어가 있으면 교차 리뷰가 수행된
                # 것이 아니다 (15회차 B, AC-07.5)
                cross, basis = False, "reviewer_without_valid_review"
            elif len(set(adapters.values())) > 1:
                cross, basis = True, "adapter"
            elif len(known) == len(models) and len(set(known)) > 1:
                cross, basis = True, "model"
            else:
                cross, basis = False, "same_adapter_and_model_or_unknown"
            s.add(
                Event(
                    run_id=run_id,
                    task_id=ctx.task_id,
                    event_type="reviews_recorded",
                    payload_json=json.dumps(
                        {
                            "sha": sha,
                            "adapters": adapters,
                            "models": models,
                            "cross_model": cross,
                            "cross_model_basis": basis,
                            "reviewer_retries": len(records),
                        },
                        ensure_ascii=False,
                    ),
                )
            )
        any_fake = any(result.is_fake for _role, result, _aid, _t in outcomes)
        return evaluate_reviews(parsed), env_error, any_fake

    def _flush_review_logs(
        self, ctx: _TaskContext, logs: Sequence[tuple[AgentRole, int, AgentResult]]
    ) -> None:
        if not logs:
            return
        with self._sf.begin() as s:
            for role, attempt_id, result in logs:
                text, error = result.log_text, result.error
                attempt = s.get_one(Attempt, attempt_id)
                attempt.usage_json = _usage_json(result)
                attempt.model = result.model
                if (
                    error
                    and attempt.status == "failed"
                    and attempt.error
                    and (attempt.error.startswith("실행 실패 (상세는"))
                ):
                    attempt.error = bounded(redact(error), 1000)
                if text is None:
                    continue
                folder = self._config.evidence_dir / ctx.key / "review-logs" / role.value
                path = folder / f"attempt-{attempt_id}.log"
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                except OSError as exc:
                    # 로그를 못 써도 리뷰 판정과 무효 기록은 이어져야 한다 (7회차 B).
                    # 실패 사실은 별도 이벤트로 남긴다
                    s.add(Event(task_id=ctx.task_id, event_type="review_log_write_failed",
                                payload_json=json.dumps({"attempt_id": attempt_id,
                                                         "error": exc.strerror})))  # fmt: skip
                    continue
                attempt.log_path = str(path)

    def _scan_suppressions(self, wt: Worktree | None, sha: str) -> Suppressions | None:
        if wt is None or self._config.workspace is None:
            return None
        return scan(parse_unified_zero(added_python_lines(wt.path, wt.base_sha, sha)))

    def _record_suppressions(
        self, ctx: _TaskContext, sha: str, is_fake: bool, supp: Suppressions | None
    ) -> list[Finding]:
        """파일 수준 억제는 게이트 실패다. 검증 행으로 남기고 결함으로 돌려준다 (D9 Q3)."""
        if supp is None:
            return []
        with self._sf.begin() as s:
            s.add(
                Verification(
                    task_id=ctx.task_id, requirement_id=None,
                    baseline_id=s.get_one(Task, ctx.task_id).baseline_id, commit_sha=sha,
                    check_type="check:suppressions",
                    status="failed" if supp.file_level else "passed", is_fake=is_fake,
                )
            )  # fmt: skip
        return [
            Finding(
                severity=Severity.HIGH,
                description=f"파일 수준 검사 억제를 새로 넣었다. 지우고 원인을 고쳐라: {item}",
            )
            for item in supp.file_level
        ]

    def _review_problem(
        self, result: AgentResult, role: AgentRole, task_key: str, sha: str
    ) -> str | None:
        review = self._parse(result, ReviewOutput)
        if isinstance(review, str):
            return review
        bad = check_review_identity(review, role, task_key, sha)
        return bad.reason if bad is not None else None

    async def _validate(
        self,
        run_id: int,
        ctx: _TaskContext,
        sha: str,
        is_fake: bool,
        guard: Callable[[], str | None] = lambda: None,
    ) -> list[Finding] | _EnvError | _Hold | None:
        """None = 통과, list = 실패 결함, _EnvError = 검사 환경 오류(사유와 함께 찾은 결함),
        _Hold = 보안 보류.

        작업 공간이 있으면 검사마다 스냅샷 SHA를 새로 풀어 낸 복사본에서 실행한다.
        pytest는 구현 코드를 실행하므로, 같은 복사본을 쓰면 그 코드가 설정 파일을 고쳐
        다음 도구를 속일 수 있다. 각 결과가 정말 그 SHA의 내용에 대한 것이게 한다 (3회차 A, B).
        """
        # 같은 SHA를 다시 검사해도 이전 로그를 덮지 않는다 (M3 리뷰 지적)
        log_dir = (
            self._config.evidence_dir / ctx.key / f"{run_id}-{sha[:12]}-{uuid.uuid4().hex[:8]}"
        )
        results: list[CheckResult] = []
        copy_error: str | None = None
        for spec in self._config.checks:
            if (tamper := guard()) is not None:
                # 앞 검사(pytest)가 실행한 코드가 복사본 밖을 바꿨으면, 다음 복사본을 풀려고
                # git을 부르기 전에 멈춘다 (6회차 B). 실행한 검사 결과는 저장하지 않는다.
                self._store_check_results(ctx, sha, is_fake, results)  # 이미 실행한 증거는 남긴다
                return _Hold(f"검사 중 {tamper} (보안)")
            try:
                cwd = await self._export_async(sha)
            except GitError as exc:
                # 이 검사만 실패로 남기고 나머지 검사는 계속한다. 이미 실행한 결과도 저장한다
                # (AC-09.2, 4회차 A, B)
                copy_error = copy_error or f"스냅샷 복사본 준비 실패: {exc}"
                text = f"[agentflow] 검사 복사본 준비 실패: {exc}"
                log: str | None = None
                with contextlib.suppress(OSError):
                    log_dir.mkdir(parents=True, exist_ok=True)
                    (log_dir / f"{spec.name}.log").write_text(text, encoding="utf-8")
                    log = str(log_dir / f"{spec.name}.log")
                results.append(CheckResult(spec.name, False, None, False, False, 0, text, log))
                continue
            try:
                results += await run_checks([spec], cwd or self._config.workdir, log_dir)
            finally:
                if cwd is not None:
                    await asyncio.to_thread(shutil.rmtree, cwd, True)
        self._store_check_results(ctx, sha, is_fake, results)
        # 환경 문제로 멈추더라도, 정상적으로 실행되어 실패한 검사의 결함은 함께 돌려준다.
        # 차단을 풀고 다시 실행할 때 구현 에이전트가 받아야 한다 (AC-09.1, 9회차 B)
        failed = [
            Finding(
                severity=Severity.HIGH,
                description=f"검사 실패: {r.name} (exit={r.exit_code}, timeout={r.timed_out})",
                # 비밀값은 피드백 저장과 프롬프트 직전의 _masked()가 가린다 (10회차 A,
                # 15회차에 마스킹 지점을 출구 하나로 모음)
                evidence=r.output_tail[-2000:],
            )
            for r in results
            if not r.passed
            and r.exit_code is not None
            # 버전 조회만 실패한 검사도 실행 결과가 실패면 결함을 전달한다 (10회차 B, AC-09.1)
            and (not r.tool_missing or (r.version_missing and (r.timed_out or r.exit_code != 0)))
        ]
        # 종료 코드를 얻지 못한 실패도 통과로 두지 않는다 (11회차 A). 다른 실패나 환경 오류가
        # 함께 있어도 빠뜨리지 않고 피드백에 넣는다 (13회차 B, 14회차 B, AC-09.1).
        # 도구 없음은 아래에서 환경 오류다.
        failed += [
            Finding(severity=Severity.HIGH, description=f"검사 실패: {r.name} (종료 코드 없음)")
            for r in results
            if not r.passed and r.exit_code is None and not r.tool_missing
        ]
        if copy_error is not None:
            return _EnvError(copy_error, failed)
        if any(r.tool_missing for r in results):
            return _EnvError("필수 검사 도구 없음", failed)
        return failed or None

    def _store_check_results(
        self, ctx: _TaskContext, sha: str, is_fake: bool, results: Sequence[CheckResult]
    ) -> None:
        with self._sf.begin() as s:
            baseline_id = s.get_one(Task, ctx.task_id).baseline_id
            for r in results:
                s.add(
                    Verification(
                        task_id=ctx.task_id,
                        requirement_id=None,
                        baseline_id=baseline_id,
                        commit_sha=sha,
                        check_type=f"check:{r.name}",
                        status="passed" if r.passed else "failed",
                        exit_code=r.exit_code,
                        evidence_path=r.log_path,
                        tool_version=r.tool_version,
                        is_fake=is_fake,
                    )
                )

    async def _integrate(
        self,
        run_id: int,
        ctx: _TaskContext,
        sha: str,
        is_fake: bool,
        dep_snapshot: dict[int, str | None],
    ) -> bool:
        """외부 통합 전에 의도를 기록하고, 성공하면 마커를 integrated로 바꾼다 (AC-10.1, 10.4).

        같은 (작업, SHA)가 이미 통합되었으면 다시 통합하지 않는다. 통합 호출 중 죽으면 마커가
        intent로 남아, 재시작한 실행이 사람 확인으로 넘긴다 (_resume_integration).
        """
        with self._sf.begin() as s:
            marker = s.scalars(
                select(Integration).where(
                    Integration.task_id == ctx.task_id, Integration.commit_sha == sha
                )
            ).first()
            if marker is not None and marker.state in ("integrated", "verified"):
                # 이미 통합한 수정본이다 (intent는 재개 단계에서 걸러진다). 재검증으로 다시 온
                # verified 마커는 검증이 끝날 때까지 integrated로 둔다. 재개가 이 회차의 증거로
                # 기록을 마치도록 Fake 여부와 선행 스냅샷을 이번 값으로 바꾼다 (4회차 A, ADR-0008)
                marker.state = "integrated"
                marker.run_id, marker.is_fake = run_id, is_fake
                marker.dep_snapshot_json = json.dumps({str(k): v for k, v in dep_snapshot.items()})
                return True
            if marker is not None:
                # superseded는 선행이 바뀌기 전 기준에서 이미 통합한 수정본이다. 표시만 바꿔
                # 되살리면 새 기준에서 통합하지 않은 결과가 통과하고(1회차 A4), 다시 통합하면
                # 같은 (작업, SHA)를 두 번 통합한다(2회차 B, AC-10.4). 둘 다 하지 않고 통합
                # 실패로 돌려 새 수정본을 요구한다
                s.add(
                    Event(run_id=run_id, task_id=ctx.task_id, event_type="integration_refused",
                          payload_json=json.dumps({"sha": sha, "reason": "superseded"}))
                )  # fmt: skip
                return False
            s.add(
                Integration(
                    task_id=ctx.task_id, commit_sha=sha, state="intent", run_id=run_id,
                    is_fake=is_fake,
                    dep_snapshot_json=json.dumps({str(k): v for k, v in dep_snapshot.items()}),
                )
            )  # fmt: skip
        ok = await self._integrator.integrate(ctx.key, sha)
        with self._sf.begin() as s:
            marker = s.scalars(
                select(Integration).where(
                    Integration.task_id == ctx.task_id, Integration.commit_sha == sha
                )
            ).one()
            if not ok:
                s.delete(marker)  # 통합되지 않았다. 같은 SHA로 다시 시도할 수 있게 지운다
                return False
            marker.state = "integrated"
            s.add(
                Event(
                    run_id=run_id,
                    task_id=ctx.task_id,
                    event_type="integrated",
                    payload_json=json.dumps({"sha": sha}),
                )
            )
        return True

    def _resume_integration(self, run_id: int, ctx: _TaskContext) -> TaskStatus | None:
        """끝나지 않은 통합 마커가 있으면 다시 구현, 통합하지 않고 처리한다 (AC-10.4).

        - integrated: 통합은 끝났고 VERIFIED 기록 전에 멈췄다. 마커의 증거 정보로 기록을 마친다.
        - intent: 통합 호출 중 멈춰 통합 여부를 알 수 없다. 다시 통합하면 중복일 수 있으므로
          사람 확인으로 넘긴다 (보안 보류와 같은 hold).
        """
        with self._sf() as s:
            marker = s.scalars(
                select(Integration)
                .where(
                    Integration.task_id == ctx.task_id,
                    Integration.state.in_(("intent", "integrated")),
                )
                .order_by(Integration.id.desc())
            ).first()
            if marker is None:
                return None
            state, sha, is_fake = marker.state, marker.commit_sha, marker.is_fake
            snapshot = {int(k): v for k, v in json.loads(marker.dep_snapshot_json).items()}
        if state == "intent":
            return self._block(
                run_id,
                ctx.task_id,
                f"통합 호출 중 중단되어 통합 여부를 알 수 없음 (SHA {sha}). 사람 확인 필요",
                hold=True,
            )
        with self._sf.begin() as s:
            s.get_one(Task, ctx.task_id).snapshot_sha = sha
            apply_event(s, run_id, ctx.task_id, TaskEvent.INTEGRATION_RESUMED, {"sha": sha})
        return self._mark_verified(run_id, ctx, sha, is_fake, snapshot)

    def _mark_verified(
        self,
        run_id: int,
        ctx: _TaskContext,
        sha: str,
        is_fake: bool,
        dep_snapshot: dict[int, str | None],
    ) -> TaskStatus:
        """VERIFIED 전이, 증거 기록, 요구사항 상태, 후속 작업 준비를 한 트랜잭션으로 처리한다.

        중간에 프로세스가 죽어도 'VERIFIED인데 증거가 없는' 상태가 커밋되지 않는다.
        트랜잭션의 첫 문장을 쓰기로 해 쓰기 잠금을 먼저 잡은 뒤 선행 작업을 다시 확인한다.
        그 사이 다른 세션이 선행 작업을 무효화할 수 없으므로 확인과 기록 사이의 틈(TOCTOU)이
        닫힌다 (v2 리뷰 1회차 지적, 추적표 K3 일부 해소).
        """
        with self._sf.begin() as s:
            s.execute(update(Task).where(Task.id == ctx.task_id).values(updated_at=utcnow()))
            if not dependencies_unchanged(s, ctx.task_id, dep_snapshot):
                # 선행이 무효화되었거나, 무효화 뒤 다른 SHA로 다시 검증되었다 (ABA).
                # 이 작업은 옛 전제 위에서 만들어졌으므로 다시 해야 한다.
                apply_event(
                    s,
                    run_id,
                    ctx.task_id,
                    TaskEvent.DEPENDENCY_INVALIDATED,
                    {"reason": "선행 작업 검증 상실 (기록 직전 확인)"},
                )
                # 통합은 됐지만 이 수정본으로는 끝낼 수 없다. 재개 대상에서 뺀다 (AC-10.4)
                s.execute(
                    update(Integration)
                    .where(Integration.task_id == ctx.task_id, Integration.commit_sha == sha,
                           Integration.state == "integrated")
                    .values(state="superseded")
                )  # fmt: skip
                sync_requirement_statuses(s, ctx.task_id)
                # 선행이 이미 새 SHA로 검증되었으면(ABA) 곧바로 다시 하도록 준비 상태를 갱신
                refresh_readiness(s, s.get_one(Task, ctx.task_id).project_id)
                return TaskStatus.PENDING
            apply_event(s, run_id, ctx.task_id, TaskEvent.INTEGRATION_PASSED, {"sha": sha})
            # 마커 완료를 VERIFIED와 같은 트랜잭션에 묶는다 (AC-10.4)
            s.execute(
                update(Integration)
                .where(Integration.task_id == ctx.task_id, Integration.commit_sha == sha)
                .values(state="verified")
            )
            task = s.get_one(Task, ctx.task_id)
            task.verified_sha = sha
            task.last_feedback_json = None
            for req_id in s.scalars(
                select(TaskRequirement.requirement_id).where(TaskRequirement.task_id == ctx.task_id)
            ):
                s.add(
                    Verification(
                        task_id=ctx.task_id,
                        requirement_id=req_id,
                        baseline_id=task.baseline_id,
                        commit_sha=sha,
                        check_type="task_verified",
                        status="passed",
                        is_fake=is_fake,
                    )
                )
            s.flush()
            sync_requirement_statuses(s, ctx.task_id)
            refresh_readiness(s, task.project_id)
        return TaskStatus.VERIFIED

    # -------------------------------------------------------------- prompts
    def _implementer_prompt(self, ctx: _TaskContext, feedback: Sequence[Finding]) -> str:
        body: dict[str, Any] = {
            "instruction": (
                "현재 디렉터리가 이 작업의 작업 공간이다. 아래 요구사항을 구현하고 단위 테스트를 "
                "추가하라. allowed_paths 밖의 파일은 바꾸지 마라 (바꾸면 그 결과는 실패 처리된다). "
                "git commit은 하지 마라. 오케스트레이터가 변경을 커밋하고 검증한다. "
                "review_feedback가 있으면 그 결함을 먼저 고쳐라. "
                "마지막 응답은 출력 스키마를 따르라 (task_id, summary, changed_files)."
            ),
            "task": {"id": ctx.key, "title": ctx.title},
            "requirements": ctx.requirements,
            "allowed_paths": self._config.allowed_paths,
            "review_feedback": [_masked(f).model_dump(mode="json") for f in feedback],
        }
        return json.dumps(body, ensure_ascii=False, indent=2)

    @staticmethod
    def _reviewer_prompt(ctx: _TaskContext, sha: str, supp: Suppressions | None = None) -> str:
        body: dict[str, Any] = {
            "instruction": (
                "현재 디렉터리는 commit_sha 스냅샷의 읽기 전용 복사본이다. 아래 요구사항 기준으로 "
                "독립적으로 리뷰하라. 다른 리뷰어의 의견은 받지 않는다. 파일을 수정하지 마라. "
                "blocker/high는 요구사항을 통과시키면 안 되는 결함에만 쓴다. "
                "수용 기준 위반은 violates_acceptance_criteria=true로 표시하라. "
                "결과는 출력 스키마를 따르라. role은 시스템이 알려준 역할 값, "
                "task_id와 commit_sha는 아래 값을 그대로 적어라."
            ),
            "task": {"id": ctx.key, "title": ctx.title},
            "requirements": ctx.requirements,
            "commit_sha": sha,
        }
        if supp is not None:
            # 두 리뷰어에게 같은 목록을 준다. 정당한 억제인지 판단하는 것은 리뷰어 몫이다 (D9 Q3)
            body["added_suppressions"] = {
                "note": "구현 에이전트가 이번 변경에서 새로 넣은 검사 억제. 정당한지 확인하라.",
                "file_level": supp.file_level,
                "line_level": supp.line_level,
            }
        return json.dumps(body, ensure_ascii=False, indent=2)


def _check_interpreter(python: str, workspace: WorktreeManager) -> None:
    """표준 검사의 인터프리터가 작업 공간 밖의 실제 Python인지 확인한다 (5회차 A).

    `/bin/echo` 같은 명령은 무엇을 받아도 0으로 끝나고 무엇이든 출력하므로, 이름과 인자가
    맞아도 아무 검사도 하지 않는다. 상대 경로는 검사 복사본(구현 에이전트가 쓴 파일) 안을
    가리킬 수 있다.
    """
    path = Path(python)
    if not path.is_absolute():
        raise ValueError(f"표준 검사의 인터프리터는 절대 경로여야 함: {python}")
    resolved = path.resolve()
    # 링크를 따라간 경로뿐 아니라 원래 경로도 본다. 가상환경의 python은 보통 시스템 python을
    # 가리키는 링크지만, 모듈은 원래 경로 옆의 가상환경에서 찾는다 (9회차 A)
    absolute = Path(os.path.abspath(path))
    for area in (workspace.repo, workspace.root, workspace.export_root):
        if resolved.is_relative_to(area) or absolute.is_relative_to(area):
            raise ValueError(f"표준 검사의 인터프리터가 작업 공간 안에 있음: {python}")
    probe = subprocess.run(  # noqa: S603  # nosec B603  (고정 인자 배열)
        [python, "-I", "-c", "import sys; print(sys.implementation.name)"],
        capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    if probe.returncode != 0 or probe.stdout.strip() not in ("cpython", "pypy"):
        raise ValueError(f"표준 검사의 인터프리터가 Python이 아님: {python}")


FINDING_TEXT_LIMIT = 8192


def _masked(finding: Finding) -> Finding:
    """리뷰어나 검사가 낸 결함 문구의 비밀값을 가리고 크기를 제한한다.

    리뷰어가 스냅샷의 비밀값을 근거로 인용하면 DB와 구현 에이전트 프롬프트(외부 CLI 입력)에
    그대로 들어가기 때문이다 (15회차 A, CLAUDE.md 6)."""

    def clean(text: str | None) -> str | None:
        return None if text is None else bounded(redact(text), FINDING_TEXT_LIMIT)

    return finding.model_copy(
        update={
            "description": clean(finding.description) or "[REDACTED]",
            "evidence": clean(finding.evidence),
            "suggested_test": clean(finding.suggested_test),
            "file": clean(finding.file),
        }
    )


def _mark_attempt_invalid(session: Session, attempt_id: int, reason: str) -> None:
    """프로세스는 끝났지만 출력이 계약과 맞지 않는 attempt를 실패로 기록한다 (AC-05.2)."""
    attempt = session.get(Attempt, attempt_id)
    if attempt is not None and attempt.status == "succeeded":
        attempt.status = "failed"
        attempt.error = f"출력 검증 실패: {reason}"[:1000]


def apply_event(
    session: Session,
    run_id: int | None,
    task_id: int,
    event: TaskEvent,
    payload: dict[str, Any] | None = None,
) -> TaskStatus:
    """주어진 세션 안에서 상태 전이 1회와 이벤트 기록. 커밋은 호출자가 한다."""
    task = session.get_one(Task, task_id)
    old = TaskStatus(task.status)
    new = transition(old, event)
    task.status = new.value
    body = {"from": old.value, "to": new.value, **(payload or {})}
    session.add(
        Event(
            run_id=run_id,
            task_id=task_id,
            event_type=f"task_{event.value}",
            payload_json=json.dumps(body, ensure_ascii=False),
        )
    )
    session.flush()
    return new


def sync_requirement_statuses(session: Session, task_id: int) -> None:
    """작업에 매핑된 요구사항의 상태를, 그 요구사항에 매핑된 모든 작업 상태로부터 다시 계산한다.

    모든 작업이 verified → verified, 하나라도 blocked → blocked, 그 외 → pending/in_progress.
    """
    req_ids = list(
        session.scalars(
            select(TaskRequirement.requirement_id).where(TaskRequirement.task_id == task_id)
        )
    )
    for req_id in req_ids:
        statuses = [
            TaskStatus(st)
            for st in session.scalars(
                select(Task.status)
                .join(TaskRequirement, TaskRequirement.task_id == Task.id)
                .where(TaskRequirement.requirement_id == req_id)
            )
        ]
        if all(st is TaskStatus.VERIFIED for st in statuses):
            new = "verified"
        elif any(st is TaskStatus.BLOCKED for st in statuses):
            new = "blocked"
        elif all(st in (TaskStatus.PENDING, TaskStatus.READY) for st in statuses):
            new = "pending"
        else:
            new = "in_progress"
        session.get_one(Requirement, req_id).status = new
    session.flush()


def downstream_task_ids(session: Session, task_id: int) -> list[int]:
    """task_id에 직접 또는 간접으로 의존하는 모든 작업 ID (BFS 순서, 자기 자신 제외)."""
    edges: dict[int, list[int]] = {}
    for dep in session.scalars(select(TaskDependency)):
        edges.setdefault(dep.depends_on_task_id, []).append(dep.task_id)
    seen: set[int] = {task_id}
    order: list[int] = []
    queue = [task_id]
    while queue:
        current = queue.pop(0)
        for nxt in sorted(edges.get(current, [])):
            if nxt not in seen:
                seen.add(nxt)
                order.append(nxt)
                queue.append(nxt)
    return order


def invalidate_task(
    session: Session, task_id: int, reason: str, run_lease_sec: float = DEFAULT_RUN_LEASE_SEC
) -> list[int]:
    """검증 증거가 무효가 되면 VERIFIED에서 PENDING으로 되돌린다 (AC-13.4).

    기준선 v2 AC-03.4 (사용자 결정 D7): 이 작업에 직접 또는 간접으로 의존하는 후속 작업 중
    VERIFIED인 것도 모두 무효화한다. READY인 후속 작업은 refresh_readiness가 PENDING으로 돌리고,
    실행 중인 후속 작업은 통합 직전 선행 재확인이 막는다.
    무효화된 작업 ID 목록(자기 자신 포함)을 돌려준다.
    """
    # 읽기 전에 쓰기 잠금을 잡는다. 동시에 두 번 무효화해도 오래된 상태로 판단하지 않게 한다.
    session.execute(update(Task).where(Task.id == task_id).values(updated_at=utcnow()))
    session.expire_all()
    task = session.get_one(Task, task_id)
    _invalidate_one(session, task_id, {"reason": reason})
    invalidated = [task_id]
    for dep_id in downstream_task_ids(session, task_id):
        dep = session.get_one(Task, dep_id)
        cause: dict[str, Any] = {"reason": f"선행 작업 무효화: {reason}", "cause_task_id": task_id}
        if dep.status == TaskStatus.VERIFIED.value:
            _invalidate_one(session, dep_id, cause)
            invalidated.append(dep_id)
        elif dep.status in (TaskStatus.RETRY_WAIT.value, TaskStatus.BLOCKED.value):
            # 기준선 v2 AC-03.4: 모든 후속 작업을 pending으로. 차단 사유는 이벤트에 남긴다.
            cause["previous_blocked_reason"] = dep.blocked_reason
            cause["previous_retry_count"] = dep.retry_count
            apply_event(session, None, dep_id, TaskEvent.DEPENDENCY_INVALIDATED, cause)
            dep.blocked_reason = None
            # 전제가 바뀌었으므로 재시도 예산을 새로 준다 (unblock_task와 일관, v2 리뷰 3회차)
            dep.retry_count = 0
            invalidated.append(dep_id)
        elif TaskStatus(dep.status) in IN_FLIGHT and not _owner_alive(session, dep, run_lease_sec):
            # 실행 루프가 죽어 아무도 확인하지 않을 작업은 여기서 바로 복구한다 (AC-03.4, AF-10)
            _recover_one(session, dep, {**cause, "reason": f"고아 작업 복구: {reason}"})
            invalidated.append(dep_id)
        # 살아 있는 실행 루프가 진행 중인 후속 작업은 그 루프가 통합 직전과 기록 직전에 확인한다.
    for tid in invalidated:
        sync_requirement_statuses(session, tid)
    refresh_readiness(session, task.project_id)
    return invalidated


def dependencies_unchanged(session: Session, task_id: int, snapshot: dict[int, str | None]) -> bool:
    """선점 이후 선행 작업이 그대로인가: 모두 VERIFIED이고 verified_sha가 선점 때와 같다.

    무효화(SHA가 비워짐)와 ABA(무효화 뒤 다른 SHA로 재검증)를 함께 잡는다.
    """
    current = dependency_shas(session, task_id)
    if current != snapshot:
        return False
    return all(session.get_one(Task, d).status == TaskStatus.VERIFIED.value for d in current)


def dependency_shas(session: Session, task_id: int) -> dict[int, str | None]:
    """선행 작업별 현재 verified_sha."""
    deps = list(
        session.scalars(
            select(TaskDependency.depends_on_task_id).where(TaskDependency.task_id == task_id)
        )
    )
    return {d: session.get_one(Task, d).verified_sha for d in deps}


def _owner_alive(session: Session, task: Task, run_lease_sec: float) -> bool:
    """작업을 붙잡은 실행이 아직 살아 있는가 (heartbeat가 lease 안에 있는가)."""
    if task.owner_run_id is None:
        return False
    run = session.get_one(Run, task.owner_run_id)
    if run.status != "running" or run.heartbeat_at is None:
        return False
    return _aware(run.heartbeat_at) >= utcnow() - timedelta(seconds=run_lease_sec)


def _aware(value: datetime) -> datetime:
    """SQLite는 시간대를 저장하지 않는다. 저장한 값은 모두 UTC다."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _lease_expired(attempt: Attempt, now: datetime) -> bool:
    """lease가 기록되어 있고 지났는가. lease가 없는 attempt는 실행 heartbeat로만 판정한다."""
    return attempt.lease_until is not None and _aware(attempt.lease_until) < now


def _end_orphan_attempt(session: Session, attempt: Attempt, error: str, now: datetime) -> None:
    """고아 attempt를 실패로 닫는다. 그 외부 프로세스 그룹이 아직 살아 있으면 먼저 끝낸다.

    옛 오케스트레이터가 멈춰 있거나(SIGSTOP), 죽었는데 손자 프로세스가 남았으면 작업을 넘겨받은
    새 실행의 에이전트와 같은 작업 공간에서 겹쳐 돈다. 펜싱은 DB 쓰기만 막는다 (AF-10 3회차).
    """
    if attempt.pgid is not None and kill_group_if_same(attempt.pgid, attempt.proc_start):
        session.add(
            Event(task_id=attempt.task_id, event_type="orphan_process_killed",
                  payload_json=json.dumps({"attempt_id": attempt.id, "pgid": attempt.pgid}))
        )  # fmt: skip
    attempt.status, attempt.error, attempt.ended_at = "failed", error, now


def _fail_dead_owner(session: Session, task: Task) -> None:
    if task.owner_run_id is not None:
        run = session.get_one(Run, task.owner_run_id)
        if run.status == "running":
            run.status = "failed"
            run.stopped_at = utcnow()


def _recover_one(session: Session, task: Task, payload: dict[str, Any]) -> None:
    """고아 작업을 PENDING으로. 남은 활성 attempt는 실패로 정리하고 죽은 실행도 기록한다."""
    for orphan in session.scalars(
        select(Attempt).where(
            Attempt.task_id == task.id, Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES)
        )
    ):
        _end_orphan_attempt(session, orphan, "orphaned (실행 루프 heartbeat 끊김)", utcnow())
    _fail_dead_owner(session, task)
    # 소유권을 회수한다. 죽은 것으로 판정된 실행이 실제로 살아 있어도 이후 쓰기는 실패한다
    task.owner_run_id = None
    apply_event(session, None, task.id, TaskEvent.ORPHAN_RECOVERED, payload)
    sync_requirement_statuses(session, task.id)


def take_write_lock(session: Session) -> None:
    """이 트랜잭션의 첫 문장으로 SQLite 쓰기 잠금을 잡는다. 갱신되는 행은 없다.

    pysqlite는 DML 직전에야 BEGIN을 보내므로, 앞선 SELECT는 트랜잭션 밖의 낡은 읽기일 수 있다.
    0행 UPDATE도 쓰기 잠금을 잡는다 (직접 확인). 잠금 뒤에는 세션에 남은 값도 버린다.
    """
    session.execute(update(Run).where(false()).values(status=Run.status))
    session.expire_all()


def recover_orphans(
    session: Session, project_id: int, run_lease_sec: float = DEFAULT_RUN_LEASE_SEC
) -> list[int]:
    """실행 루프가 죽어 진행 중 상태에 남은 작업을 PENDING으로 복구한다 (AF-10, AC-10.2).

    1) lease가 지난 활성 attempt는 작업 상태와 무관하게 고아로 식별해 실패로 닫는다. 남겨 두면
       (작업, 역할) 고유 제약 때문에 다음 실행이 같은 역할의 attempt를 만들지 못한다.
    2) 진행 중 작업은 소유 실행의 heartbeat가 끊겼거나 lease가 지난 attempt가 있으면 고아다.
       attempt lease는 실행 heartbeat가 함께 늘리므로, lease가 지났다는 것은 그 실행의
       heartbeat가 멈췄다는 뜻이다.
    """
    # 읽기 전에 쓰기 잠금을 잡는다. 동시에 재시작한 두 실행 중 하나가 오래된 읽기로, 다른
    # 실행이 방금 선점한 작업과 새 attempt를 빼앗지 않게 한다 (AF-10 2회차 A, B)
    take_write_lock(session)
    baseline_id = approved_baseline_id(session, project_id)
    now = utcnow()
    expired_tasks: set[int] = set()
    for orphan in session.scalars(
        select(Attempt)
        .join(Task, Task.id == Attempt.task_id)
        .join(Baseline, Baseline.id == Task.baseline_id)
        # 대체된 기준선의 작업도 본다. 실행 중 기준선이 바뀐 뒤 죽은 attempt가 활성으로 남지
        # 않고, 그 프로세스 그룹도 끝낸다 (AF-10 5회차 B, K38)
        .where(Baseline.project_id == project_id, Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES))
    ):
        if _lease_expired(orphan, now):
            _end_orphan_attempt(session, orphan, "orphaned (attempt lease 만료)", now)
            expired_tasks.add(orphan.task_id)
            payload = json.dumps({"attempt_id": orphan.id, "role": orphan.role})
            session.add(
                Event(task_id=orphan.task_id, event_type="attempt_orphaned", payload_json=payload)
            )
    session.flush()
    recovered: list[int] = []
    for task in session.scalars(
        select(Task).where(
            Task.baseline_id == baseline_id, Task.status.in_([s.value for s in IN_FLIGHT])
        )
    ):
        if task.id in expired_tasks:
            _recover_one(session, task, {"reason": "고아 작업 복구 (attempt lease 만료)"})
            recovered.append(task.id)
        elif not _owner_alive(session, task, run_lease_sec):
            _recover_one(session, task, {"reason": "고아 작업 복구 (heartbeat 끊김)"})
            recovered.append(task.id)
    # 재시도 대기 중에 죽은 실행의 작업은 상태를 그대로 두고 소유권만 거둔다. 그래야 다음
    # 실행이 이어서 재시도한다. 살아 있는 실행의 재시도 대기는 건드리지 않는다 (2회차 B)
    for task in session.scalars(
        select(Task).where(
            Task.baseline_id == baseline_id,
            Task.status == TaskStatus.RETRY_WAIT.value,
            Task.owner_run_id.is_not(None),
        )
    ):
        if not _owner_alive(session, task, run_lease_sec):
            _fail_dead_owner(session, task)
            task.owner_run_id = None
            session.add(
                Event(task_id=task.id, event_type="retry_wait_orphan_released",
                      payload_json=json.dumps({"reason": "재시도 대기 중 실행 중단"}))
            )  # fmt: skip
            recovered.append(task.id)
    session.flush()
    return recovered


def _invalidate_one(session: Session, task_id: int, payload: dict[str, Any]) -> None:
    apply_event(session, None, task_id, TaskEvent.INVALIDATE, payload)
    session.get_one(Task, task_id).verified_sha = None
    session.flush()
