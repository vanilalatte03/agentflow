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
from agentflow.persistence.schema import Baseline, Requirement, Task, Verification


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
    def is_complete(self) -> bool:
        return self.verified_weight == self.total_weight


class NoApprovedBaselineError(Exception):
    pass


def floor_percent_display(numerator: int, denominator: int) -> str:
    """0.1% 단위 내림 표시. 정수 연산만 써서 부동소수점 오차도 피한다."""
    tenths = (numerator * 1000) // denominator
    return f"{tenths // 10}.{tenths % 10}%"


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
        if r.status != "verified":
            continue
        latest = session.scalars(
            select(Verification)
            .where(
                Verification.requirement_id == r.id,
                Verification.check_type == "task_verified",
                Verification.baseline_id == baseline.id,
            )
            .order_by(Verification.id.desc())
        ).first()
        if latest is None:
            continue  # 증거 없는 verified는 인정하지 않는다
        if latest.is_fake:
            verified_fake += r.weight
        else:
            verified_real += r.weight
            verified_count += 1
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
