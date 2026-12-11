"""작업(Task) 상태 머신.

PRD §6의 상태도를 표(TRANSITIONS)로 옮긴 것이다. 표에 없는 (상태, 이벤트) 조합은
전부 IllegalTransitionError로 거절한다. 상태 변경은 반드시 transition()을 거친다.

PRD 상태도에 없던 전이 7개는 ADR-0006에 이유를 기록했다:
- RUNNING --IMPLEMENTATION_FAILED--> RETRY_WAIT
- READY --DEPENDENCY_INVALIDATED--> PENDING (AC-03.4)
- REVIEWING --ENVIRONMENT_ERROR--> BLOCKED
- VALIDATING --ENVIRONMENT_ERROR--> BLOCKED
- INTEGRATING --DEPENDENCY_INVALIDATED--> PENDING (기준선 v2 AC-03.4, 재시도 예산 미소모)
- RETRY_WAIT --DEPENDENCY_INVALIDATED--> PENDING (같은 이유)
- BLOCKED --DEPENDENCY_INVALIDATED--> PENDING (같은 이유)
- RUNNING/REVIEWING/VALIDATING/INTEGRATING --ORPHAN_RECOVERED--> PENDING
  (실행 루프가 죽어 heartbeat가 끊긴 작업 복구, AF-10. K19 재리뷰 2회차 A의 AC-03.4 지적)
"""

from __future__ import annotations

from enum import StrEnum


class TaskStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    REVIEWING = "reviewing"
    VALIDATING = "validating"
    INTEGRATING = "integrating"
    VERIFIED = "verified"
    RETRY_WAIT = "retry_wait"
    BLOCKED = "blocked"


class TaskEvent(StrEnum):
    DEPENDENCIES_VERIFIED = "dependencies_verified"
    DEPENDENCY_INVALIDATED = "dependency_invalidated"
    START = "start"
    SNAPSHOT_CREATED = "snapshot_created"
    IMPLEMENTATION_FAILED = "implementation_failed"
    ENVIRONMENT_ERROR = "environment_error"
    REVIEWS_PASSED = "reviews_passed"
    CHANGES_REQUESTED = "changes_requested"
    GATE_PASSED = "gate_passed"
    GATE_FAILED = "gate_failed"
    INTEGRATION_PASSED = "integration_passed"
    INTEGRATION_FAILED = "integration_failed"
    RETRY = "retry"
    RETRY_EXHAUSTED = "retry_exhausted"
    UNBLOCK = "unblock"
    INVALIDATE = "invalidate"
    ORPHAN_RECOVERED = "orphan_recovered"
    INTEGRATION_RESUMED = "integration_resumed"
    """재시작한 실행이 통합 마커(integrated)를 보고 구현과 통합 없이 기록만 마친다 (AC-10.4)."""


S = TaskStatus
E = TaskEvent

TRANSITIONS: dict[tuple[TaskStatus, TaskEvent], TaskStatus] = {
    (S.PENDING, E.DEPENDENCIES_VERIFIED): S.READY,
    (S.READY, E.DEPENDENCY_INVALIDATED): S.PENDING,
    (S.READY, E.START): S.RUNNING,
    (S.RUNNING, E.SNAPSHOT_CREATED): S.REVIEWING,
    (S.RUNNING, E.IMPLEMENTATION_FAILED): S.RETRY_WAIT,
    (S.RUNNING, E.ENVIRONMENT_ERROR): S.BLOCKED,
    (S.REVIEWING, E.REVIEWS_PASSED): S.VALIDATING,
    (S.REVIEWING, E.CHANGES_REQUESTED): S.RETRY_WAIT,
    (S.REVIEWING, E.ENVIRONMENT_ERROR): S.BLOCKED,
    (S.VALIDATING, E.GATE_PASSED): S.INTEGRATING,
    (S.VALIDATING, E.GATE_FAILED): S.RETRY_WAIT,
    (S.VALIDATING, E.ENVIRONMENT_ERROR): S.BLOCKED,
    (S.INTEGRATING, E.INTEGRATION_PASSED): S.VERIFIED,
    (S.INTEGRATING, E.INTEGRATION_FAILED): S.RETRY_WAIT,
    (S.INTEGRATING, E.DEPENDENCY_INVALIDATED): S.PENDING,
    (S.RETRY_WAIT, E.RETRY): S.READY,
    (S.RETRY_WAIT, E.RETRY_EXHAUSTED): S.BLOCKED,
    (S.RETRY_WAIT, E.DEPENDENCY_INVALIDATED): S.PENDING,
    (S.BLOCKED, E.UNBLOCK): S.READY,
    (S.BLOCKED, E.DEPENDENCY_INVALIDATED): S.PENDING,
    (S.VERIFIED, E.INVALIDATE): S.PENDING,
    (S.RUNNING, E.ORPHAN_RECOVERED): S.PENDING,
    (S.REVIEWING, E.ORPHAN_RECOVERED): S.PENDING,
    (S.VALIDATING, E.ORPHAN_RECOVERED): S.PENDING,
    (S.INTEGRATING, E.ORPHAN_RECOVERED): S.PENDING,
    (S.RUNNING, E.INTEGRATION_RESUMED): S.INTEGRATING,
}

TERMINAL_FOR_RUN: frozenset[TaskStatus] = frozenset({S.VERIFIED, S.BLOCKED})
"""한 번의 실행 루프가 멈추는 상태. VERIFIED도 무효화로 다시 PENDING이 될 수 있으므로
'영구 종료'가 아니라 '이번 실행에서 더 할 일이 없음'을 뜻한다."""


class IllegalTransitionError(Exception):
    def __init__(self, state: TaskStatus, event: TaskEvent) -> None:
        super().__init__(f"허용되지 않은 전이: {state.value} --{event.value}-->")
        self.state = state
        self.event = event


def transition(state: TaskStatus, event: TaskEvent) -> TaskStatus:
    """(현재 상태, 이벤트)로 다음 상태를 돌려준다. 표에 없으면 예외."""
    try:
        return TRANSITIONS[(state, event)]
    except KeyError:
        raise IllegalTransitionError(state, event) from None
