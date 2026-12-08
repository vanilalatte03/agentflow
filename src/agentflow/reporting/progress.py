"""진행률 산정 (AF-13, ADR-0001).

- 분모: 프로젝트의 승인된 기준선 하나의 가중치 합. 다른 버전과 섞지 않는다 (AC-13.6).
- 분자: verified 상태이면서, 그 검증 증거가 FakeAdapter에서 나오지 않은 요구사항의 가중치 합.
  Fake 증거로만 verified인 요구사항은 별도 수치(fake_verified_weight)로만 보여준다 (ADR-0008).
- 표시: 소수 첫째 자리 내림. 반올림 때문에 100%가 먼저 나오지 않게 한다 (AC-13.3).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentflow.domain.states import TaskStatus
from agentflow.persistence.schema import (
    Baseline,
    Requirement,
    Task,
    TaskRequirement,
    Verification,
)


@dataclass(frozen=True)
class Progress:
    baseline_version: int
    total_weight: int
    verified_weight: int
    fake_verified_weight: int
    total_requirements: int
    verified_requirements: int
    tasks_total: int
    tasks_verified: int

    @property
    def display(self) -> str:
        pct = floor_percent_display(self.verified_weight, self.total_weight)
        return f"{pct} ({self.verified_weight}/{self.total_weight})"

    @property
    def task_display(self) -> str:
        """작업 완료율 (AC-13.5). 진행률과 같은 내림 규칙을 쓴다."""
        if self.tasks_total == 0:
            return "0.0% (0/0)"
        pct = floor_percent_display(self.tasks_verified, self.tasks_total)
        return f"{pct} ({self.tasks_verified}/{self.tasks_total})"

    @property
    def is_complete(self) -> bool:
        return self.total_weight > 0 and self.verified_weight == self.total_weight


class NoApprovedBaselineError(Exception):
    pass


def floor_percent_display(numerator: int, denominator: int) -> str:
    if denominator <= 0:
        return "0.0%"  # 요구사항이 없는 기준선은 진행률이 없다 (v2 리뷰 4회차)
    """0.1% 단위 내림 표시. 정수 연산만 써서 부동소수점 오차도 피한다."""
    tenths = (numerator * 1000) // denominator
    return f"{tenths // 10}.{tenths % 10}%"


def _requirement_evidence_kind(session: Session, req: Requirement, baseline_id: int) -> str | None:
    """요구사항 검증 증거의 종류: 'real', 'fake', 또는 None(인정 안 함).

    인정 조건 (리뷰 1회차 지적 반영):
    - 요구사항 상태가 verified
    - 매핑된 작업이 하나 이상이고, 모두 VERIFIED
    - 각 작업의 현재 verified_sha에 대한 task_verified 증거가 있다 (과거 SHA의 증거는 무시)
    하나라도 Fake 증거면 전체를 Fake로 본다.
    """
    if req.status != "verified":
        return None
    tasks = list(
        session.scalars(
            select(Task)
            .join(TaskRequirement, TaskRequirement.task_id == Task.id)
            .where(TaskRequirement.requirement_id == req.id)
        )
    )
    if not tasks:
        return None
    any_fake = False
    for t in tasks:
        if t.status != TaskStatus.VERIFIED.value or t.verified_sha is None:
            return None
        rows = list(
            session.scalars(
                select(Verification.is_fake).where(
                    Verification.requirement_id == req.id,
                    Verification.task_id == t.id,
                    Verification.baseline_id == baseline_id,
                    Verification.check_type == "task_verified",
                    Verification.commit_sha == t.verified_sha,
                )
            )
        )
        if not rows:
            return None
        any_fake = any_fake or any(rows)
    return "fake" if any_fake else "real"


def compute_progress(session: Session, project_id: int) -> Progress:
    baseline = session.scalars(
        select(Baseline).where(Baseline.project_id == project_id, Baseline.status == "approved")
    ).one_or_none()
    if baseline is None:
        raise NoApprovedBaselineError("승인된 기준선이 없어 진행률을 산정할 수 없음")
    reqs = list(session.scalars(select(Requirement).where(Requirement.baseline_id == baseline.id)))
    total = sum(r.weight for r in reqs)
    verified_real = 0
    verified_fake = 0
    verified_count = 0
    for r in reqs:
        kind = _requirement_evidence_kind(session, r, baseline.id)
        if kind == "real":
            verified_real += r.weight
            verified_count += 1
        elif kind == "fake":
            verified_fake += r.weight
    task_statuses = list(
        session.scalars(
            select(Task.status).where(
                Task.project_id == project_id, Task.baseline_id == baseline.id
            )
        )
    )
    return Progress(
        baseline_version=baseline.version,
        total_weight=total,
        verified_weight=verified_real,
        fake_verified_weight=verified_fake,
        total_requirements=len(reqs),
        verified_requirements=verified_count,
        tasks_total=len(task_statuses),
        tasks_verified=sum(1 for s in task_statuses if s == TaskStatus.VERIFIED.value),
    )
