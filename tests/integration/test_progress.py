"""진행률 산정의 경계 조건. AC-13.2, AC-13.5, AC-13.6."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.domain.plan import TaskSpec
from agentflow.orchestration.planning import (
    approve_baseline,
    create_baseline,
    create_tasks,
)
from agentflow.persistence.schema import Requirement, Task, Verification
from agentflow.reporting.progress import NoApprovedBaselineError, compute_progress
from agentflow.testing.factories import create_project_unchecked
from conftest import drive_to_verified, requirement_specs, seed


def _verify(s: Session, req: Requirement, task_id: int, *, fake: bool) -> None:
    """작업을 합법 경로로 VERIFIED까지 보내고, 그 SHA에 대한 증거 행을 남긴다."""
    task = s.get_one(Task, task_id)
    if task.status != "verified":
        drive_to_verified(s, task_id)
    req.status = "verified"
    s.add(
        Verification(
            task_id=task_id,
            requirement_id=req.id,
            baseline_id=req.baseline_id,
            commit_sha=task.verified_sha or "",
            check_type="task_verified",
            status="passed",
            is_fake=fake,
        )
    )


def test_no_approved_baseline_raises(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        create_baseline(s, p.id, "src", requirement_specs(1))
        with pytest.raises(NoApprovedBaselineError):
            compute_progress(s, p.id)


@pytest.mark.parametrize("status", ["pending", "in_progress", "failed", "blocked"])
def test_non_verified_statuses_excluded(sf: sessionmaker[Session], status: str) -> None:
    """AC-13.2: verified가 아닌 상태는 증거가 있어도 분자에서 제외."""
    seeded = seed(sf)
    with sf.begin() as s:
        req = s.scalars(select(Requirement)).one()
        _verify(s, req, seeded.task_ids["T-001"], fake=False)
        req.status = status
        p = compute_progress(s, seeded.project_id)
    assert p.verified_weight == 0


def test_verified_without_evidence_not_counted(sf: sessionmaker[Session]) -> None:
    """상태만 verified이고 증거 행이 없으면 인정하지 않는다 (ADR-0001)."""
    seeded = seed(sf)
    with sf.begin() as s:
        s.scalars(select(Requirement)).one().status = "verified"
        p = compute_progress(s, seeded.project_id)
    assert p.verified_weight == 0


def test_weights_are_respected(sf: sessionmaker[Session]) -> None:
    from agentflow.domain.plan import RequirementSpec

    reqs = [RequirementSpec("R-01", "a", weight=3), RequirementSpec("R-02", "b", weight=1)]
    seeded = seed(sf, reqs=reqs, tasks=[TaskSpec("T-001", "t", ["R-01", "R-02"])])
    with sf.begin() as s:
        r1 = s.scalars(select(Requirement).where(Requirement.external_id == "R-01")).one()
        _verify(s, r1, seeded.task_ids["T-001"], fake=False)
        p = compute_progress(s, seeded.project_id)
    assert p.display == "75.0% (3/4)"


def test_task_rate_is_separate_from_requirement_progress(sf: sessionmaker[Session]) -> None:
    """AC-13.5: 작업 완료율은 별도 수치."""
    tasks = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-01"])]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(2))
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["T-1"])
        p = compute_progress(s, seeded.project_id)
    assert (p.tasks_verified, p.tasks_total) == (1, 2)
    assert p.verified_weight == 0  # 작업 하나가 끝나도 요구사항은 아직 검증 전


def test_baseline_versions_are_not_mixed(sf: sessionmaker[Session]) -> None:
    """AC-13.6: v1에서 얻은 검증은 v2 진행률에 섞이지 않는다."""
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b1 = create_baseline(s, p.id, "v1", requirement_specs(1))
        approve_baseline(s, b1.id)
        (t1,) = create_tasks(s, b1.id, [TaskSpec("T-1", "a", ["R-01"])])
        _verify(
            s,
            s.scalars(select(Requirement).where(Requirement.baseline_id == b1.id)).one(),
            t1.id,
            fake=False,
        )
        assert compute_progress(s, p.id).display == "100.0% (1/1)"

        b2 = create_baseline(s, p.id, "v2", requirement_specs(2))
        approve_baseline(s, b2.id)
        progress = compute_progress(s, p.id)
    assert progress.baseline_version == 2
    assert progress.display == "0.0% (0/2)"
    assert progress.tasks_total == 0  # v1 작업도 섞지 않는다
