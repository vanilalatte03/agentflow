"""리뷰 판정 규칙 (PRD §7). 순수 함수.

규칙:
1. 두 리뷰 모두 유효해야 한다. 오류, 누락, 파싱 실패, 다른 SHA를 본 리뷰는 통과가 아니다.
2. Blocker/High 결함 또는 수용 기준 위반 결함이 하나라도 있으면 통과가 아니다.
3. verdict가 changes_requested면 통과가 아니다.
4. 두 리뷰가 다르면 더 엄격한 쪽을 따른다. 평균 내지 않는다.
   (위 규칙을 리뷰별로 적용하면 자연히 성립한다.)
5. Medium/Low만 있고 verdict가 pass면 통과다 (기본 정책).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from agentflow.domain.models import (
    BLOCKING_SEVERITIES,
    REVIEWER_ROLES,
    AgentRole,
    Finding,
    ReviewOutput,
    Severity,
    Verdict,
)


@dataclass(frozen=True)
class InvalidReview:
    """유효하지 않은 리뷰와 그 이유 (실행 오류, 파싱 실패, SHA 불일치 등)."""

    reason: str


@dataclass(frozen=True)
class GateDecision:
    passed: bool
    reasons: list[str] = field(default_factory=lambda: list[str]())
    feedback: list[Finding] = field(default_factory=lambda: list[Finding]())
    """구현 에이전트에게 돌려줄 결함 목록."""
    advisory: list[Finding] = field(default_factory=lambda: list[Finding]())
    """두 리뷰의 비차단 결함 전체. 검사 실패 등으로 수정 회차가 되면 함께 넘긴다 (14회차 B)."""


def is_blocking(finding: Finding) -> bool:
    return finding.severity in BLOCKING_SEVERITIES or finding.violates_acceptance_criteria


def check_review_identity(
    review: ReviewOutput, role: AgentRole, task_key: str, expected_sha: str
) -> InvalidReview | None:
    """리뷰가 정말 이 역할, 이 작업, 이 스냅샷에 대한 것인지 확인한다 (AC-07.1)."""
    if review.role is not role:
        return InvalidReview(f"역할 불일치: {review.role.value} != {role.value}")
    if review.task_id != task_key:
        return InvalidReview(f"작업 불일치: {review.task_id} != {task_key}")
    if review.commit_sha != expected_sha:
        return InvalidReview(f"스냅샷 불일치: {review.commit_sha} != {expected_sha}")
    return None


def evaluate_reviews(reviews: Mapping[AgentRole, ReviewOutput | InvalidReview]) -> GateDecision:
    reasons: list[str] = []
    feedback: list[Finding] = []
    advisory: list[Finding] = []
    for role in REVIEWER_ROLES:
        review = reviews.get(role)
        if review is None:
            reasons.append(f"{role.value}: 리뷰 누락")
            continue
        if isinstance(review, InvalidReview):
            reasons.append(f"{role.value}: 유효하지 않은 리뷰 ({review.reason})")
            feedback.append(
                Finding(
                    severity=Severity.HIGH,
                    description=f"{role.value} 리뷰를 받지 못함: {review.reason}",
                )
            )
            continue
        blocking = [f for f in review.findings if is_blocking(f)]
        if blocking:
            reasons.append(f"{role.value}: 차단 결함 {len(blocking)}건")
            feedback.extend(blocking)
        requested = review.verdict is Verdict.CHANGES_REQUESTED
        if requested:
            reasons.append(f"{role.value}: changes_requested")
        advisory.extend(f for f in review.findings if not is_blocking(f))
        if requested and not review.findings:
            # 근거 없는 수정 요청이면 구현 에이전트가 받을 지시가 비게 된다.
            # 빈 피드백으로 재시도하지 않도록 그 사실을 결함으로 넘긴다 (M3 교차 리뷰 B7).
            feedback.append(
                Finding(
                    severity=Severity.HIGH,
                    description=(
                        f"{role.value}가 결함 목록 없이 changes_requested를 냈다. "
                        "수용 기준 전체를 다시 확인하라"
                    ),
                )
            )
    if reasons:
        # 수정 회차가 되면 어느 리뷰가 촉발했든 두 리뷰의 비차단 결함을 모두 넘긴다.
        # 차단 결함 뒤에 둔다 (12, 13, 14회차 B, AC-09.1)
        feedback.extend(advisory)
    return GateDecision(passed=not reasons, reasons=reasons, feedback=feedback, advisory=advisory)
