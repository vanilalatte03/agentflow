"""작업 계획 검증. AC-03.1 (요구사항 매핑 필수), AC-03.2 (순환 거절과 경로 표시)."""

from __future__ import annotations

import pytest

from agentflow.domain.plan import (
    CycleError,
    PlanValidationError,
    TaskSpec,
    find_cycle,
    validate_plan,
)

REQS = ["R-01", "R-02"]


def test_valid_plan_passes() -> None:
    validate_plan(
        [TaskSpec("A", "a", ["R-01"]), TaskSpec("B", "b", ["R-02"], depends_on=["A"])], REQS
    )


def test_task_without_requirement_rejected() -> None:
    with pytest.raises(PlanValidationError, match="요구사항 매핑이 없음"):
        validate_plan([TaskSpec("A", "a", [])], REQS)


def test_unknown_requirement_rejected() -> None:
    with pytest.raises(PlanValidationError, match="기준선에 없는"):
        validate_plan([TaskSpec("A", "a", ["R-99"])], REQS)


def test_unknown_dependency_rejected() -> None:
    with pytest.raises(PlanValidationError, match="존재하지 않는 선행"):
        validate_plan([TaskSpec("A", "a", ["R-01"], depends_on=["Z"])], REQS)


def test_self_cycle_rejected() -> None:
    with pytest.raises(CycleError) as info:
        validate_plan([TaskSpec("A", "a", ["R-01"], depends_on=["A"])], REQS)
    assert info.value.cycle == ["A", "A"]


def test_three_node_cycle_reports_path() -> None:
    tasks = [
        TaskSpec("A", "a", ["R-01"], depends_on=["C"]),
        TaskSpec("B", "b", ["R-01"], depends_on=["A"]),
        TaskSpec("C", "c", ["R-01"], depends_on=["B"]),
    ]
    with pytest.raises(CycleError) as info:
        validate_plan(tasks, REQS)
    cycle = info.value.cycle
    assert cycle[0] == cycle[-1]
    assert set(cycle) == {"A", "B", "C"}
    assert "->" in str(info.value)


def test_diamond_is_not_a_cycle() -> None:
    graph = {"A": [], "B": ["A"], "C": ["A"], "D": ["B", "C"]}
    assert find_cycle(graph) is None


def test_long_chain_does_not_hit_recursion_limit() -> None:
    graph = {f"T{i}": [f"T{i - 1}"] if i else [] for i in range(5000)}
    assert find_cycle(graph) is None
