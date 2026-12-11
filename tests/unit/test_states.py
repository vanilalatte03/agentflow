"""상태 머신 표 검증. AC-04.3: 상태 머신에 없는 전이는 거절된다."""

from __future__ import annotations

import itertools

import pytest

from agentflow.domain.states import (
    TRANSITIONS,
    IllegalTransitionError,
    TaskEvent,
    TaskStatus,
    transition,
)

ALL_PAIRS = list(itertools.product(TaskStatus, TaskEvent))
LEGAL = [(s, e) for s, e in ALL_PAIRS if (s, e) in TRANSITIONS]
ILLEGAL = [(s, e) for s, e in ALL_PAIRS if (s, e) not in TRANSITIONS]


@pytest.mark.parametrize(("state", "event"), LEGAL)
def test_legal_transitions(state: TaskStatus, event: TaskEvent) -> None:
    assert transition(state, event) is TRANSITIONS[(state, event)]


@pytest.mark.parametrize(("state", "event"), ILLEGAL)
def test_illegal_transitions_rejected(state: TaskStatus, event: TaskEvent) -> None:
    with pytest.raises(IllegalTransitionError):
        transition(state, event)


def test_table_matches_prd_diagram_plus_documented_additions() -> None:
    """PRD §6 상태도의 전이 + ADR-0006의 추가 전이 12개 = 표 전체. 몰래 늘어나지 않게 고정한다."""
    s, e = TaskStatus, TaskEvent
    prd = {
        (s.PENDING, e.DEPENDENCIES_VERIFIED),
        (s.READY, e.START),
        (s.RUNNING, e.SNAPSHOT_CREATED),
        (s.REVIEWING, e.REVIEWS_PASSED),
        (s.VALIDATING, e.GATE_PASSED),
        (s.INTEGRATING, e.INTEGRATION_PASSED),
        (s.REVIEWING, e.CHANGES_REQUESTED),
        (s.VALIDATING, e.GATE_FAILED),
        (s.INTEGRATING, e.INTEGRATION_FAILED),
        (s.RETRY_WAIT, e.RETRY),
        (s.RETRY_WAIT, e.RETRY_EXHAUSTED),
        (s.RUNNING, e.ENVIRONMENT_ERROR),
        (s.BLOCKED, e.UNBLOCK),
        (s.VERIFIED, e.INVALIDATE),
    }
    adr_0006 = {
        (s.RUNNING, e.IMPLEMENTATION_FAILED),
        (s.READY, e.DEPENDENCY_INVALIDATED),
        (s.REVIEWING, e.ENVIRONMENT_ERROR),
        (s.VALIDATING, e.ENVIRONMENT_ERROR),
        (s.INTEGRATING, e.DEPENDENCY_INVALIDATED),
        (s.RETRY_WAIT, e.DEPENDENCY_INVALIDATED),
        (s.BLOCKED, e.DEPENDENCY_INVALIDATED),
        (s.RUNNING, e.ORPHAN_RECOVERED),
        (s.REVIEWING, e.ORPHAN_RECOVERED),
        (s.VALIDATING, e.ORPHAN_RECOVERED),
        (s.INTEGRATING, e.ORPHAN_RECOVERED),
        (s.RUNNING, e.INTEGRATION_RESUMED),  # 2026-12-11, AC-10.4
    }
    assert set(TRANSITIONS) == prd | adr_0006


def test_verified_is_only_reached_through_integration() -> None:
    """VERIFIED로 들어가는 길은 통합 통과 하나뿐이다. 다른 경로로 성공 판정이 생기지 않는다."""
    into_verified = [k for k, v in TRANSITIONS.items() if v is TaskStatus.VERIFIED]
    assert into_verified == [(TaskStatus.INTEGRATING, TaskEvent.INTEGRATION_PASSED)]
