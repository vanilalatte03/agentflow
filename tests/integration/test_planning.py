"""작업 계획 저장과 준비 상태. AC-03.1~4."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.domain.plan import CycleError, TaskSpec
from agentflow.orchestration.planning import (
    create_baseline,
    create_tasks,
    refresh_readiness,
)
from agentflow.orchestration.runner import invalidate_task
from agentflow.persistence.schema import Event, Task
from agentflow.testing.factories import create_project_unchecked
from conftest import drive_to_verified, requirement_specs, seed

CHAIN = [
    TaskSpec("T-1", "a", ["R-01"]),
    TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"]),
]


def statuses(sf: sessionmaker[Session]) -> dict[str, str]:
    with sf() as s:
        return {t.key: t.status for t in s.scalars(select(Task))}


def test_tasks_require_approved_baseline(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b = create_baseline(s, p.id, "src", requirement_specs(1))
        with pytest.raises(ValueError, match="승인되지 않은"):
            create_tasks(s, b.id, [TaskSpec("T-1", "a", ["R-01"])])


def test_cycle_rejected_and_nothing_saved(sf: sessionmaker[Session]) -> None:
    with pytest.raises(CycleError):
        seed(sf, tasks=[TaskSpec("T-1", "a", ["R-01"], depends_on=["T-1"])])
    with sf() as s:
        assert s.scalars(select(Task)).first() is None


def test_dependent_not_ready_until_prerequisite_verified(sf: sessionmaker[Session]) -> None:
    """AC-03.3."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    assert statuses(sf) == {"T-1": "ready", "T-2": "pending"}
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["T-1"])
        refresh_readiness(s, seeded.project_id)
    assert statuses(sf) == {"T-1": "verified", "T-2": "ready"}


def test_invalidation_reverts_dependent_ready(sf: sessionmaker[Session]) -> None:
    """AC-03.4 [추가]: 선행 작업 검증이 무효화되면 ready였던 후속 작업도 pending."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["T-1"])
        refresh_readiness(s, seeded.project_id)
    with sf() as s:
        last_event = s.scalars(select(Event.id).order_by(Event.id.desc())).first() or 0
    with sf.begin() as s:
        invalidate_task(s, seeded.task_ids["T-1"], "통합 테스트 실패")
    # T-1은 VERIFIED -> PENDING을 거쳐, 선행 작업이 없으므로 곧바로 재실행 대기(READY)가 된다.
    # T-2는 선행 작업이 더 이상 verified가 아니므로 READY -> PENDING.
    assert statuses(sf) == {"T-1": "ready", "T-2": "pending"}
    with sf() as s:
        events = [
            (e.task_id, e.event_type)
            for e in s.scalars(select(Event).where(Event.id > last_event).order_by(Event.id))
        ]
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    assert events == [
        (t1, "task_invalidate"),
        (t1, "task_dependencies_verified"),
        (t2, "task_dependency_invalidated"),
    ]


# ------------------------------------------------- 기준선 v2 AC-03.4: 연쇄 무효화 (D7)
def _verify_in_order(sf: sessionmaker[Session], project_id: int, ids: list[int]) -> None:
    for tid in ids:
        with sf.begin() as s:
            drive_to_verified(s, tid)
            refresh_readiness(s, project_id)


def test_invalidation_cascades_to_verified_descendants(sf: sessionmaker[Session]) -> None:
    """AC-03.4 (v2): A -> B -> C가 모두 verified일 때 A를 무효화하면 B, C도 무효화된다."""
    from conftest import requirement_specs as reqs

    chain = [
        TaskSpec("A", "a", ["R-01"]),
        TaskSpec("B", "b", ["R-02"], depends_on=["A"]),
        TaskSpec("C", "c", ["R-03"], depends_on=["B"]),
        TaskSpec("X", "무관", ["R-03"]),
    ]
    seeded = seed(sf, tasks=chain, reqs=reqs(3))
    ids = seeded.task_ids
    _verify_in_order(sf, seeded.project_id, [ids["A"], ids["B"], ids["C"], ids["X"]])
    assert set(statuses(sf).values()) == {"verified"}

    with sf.begin() as s:
        invalidated = invalidate_task(s, ids["A"], "통합 테스트 실패")
    assert invalidated == [ids["A"], ids["B"], ids["C"]]
    assert statuses(sf) == {"A": "ready", "B": "pending", "C": "pending", "X": "verified"}
    with sf() as s:
        b_event = s.scalars(
            select(Event).where(Event.task_id == ids["B"], Event.event_type == "task_invalidate")
        ).one()
        assert json.loads(b_event.payload_json)["cause_task_id"] == ids["A"]
        from agentflow.persistence.schema import Requirement

        req_status = {r.external_id: r.status for r in s.scalars(select(Requirement))}
    # R-03은 C(pending)와 X(verified)에 매핑되어 있으므로 verified가 아니라 in_progress다
    assert req_status == {"R-01": "pending", "R-02": "pending", "R-03": "in_progress"}


def test_invalidation_cascades_through_diamond_once(sf: sessionmaker[Session]) -> None:
    """A -> B, A -> C, (B, C) -> D: D는 한 번만 무효화된다."""
    tasks = [
        TaskSpec("A", "a", ["R-01"]),
        TaskSpec("B", "b", ["R-01"], depends_on=["A"]),
        TaskSpec("C", "c", ["R-01"], depends_on=["A"]),
        TaskSpec("D", "d", ["R-02"], depends_on=["B", "C"]),
    ]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(2))
    ids = seeded.task_ids
    _verify_in_order(sf, seeded.project_id, [ids[k] for k in "ABCD"])
    with sf.begin() as s:
        invalidated = invalidate_task(s, ids["B"], "B 증거 무효")
    assert invalidated == [ids["B"], ids["D"]]
    assert statuses(sf) == {"A": "verified", "B": "ready", "C": "verified", "D": "pending"}
