"""리뷰 판정 규칙 (PRD §7)."""

from __future__ import annotations

from agentflow.domain.gate import (
    InvalidReview,
    check_review_identity,
    evaluate_reviews,
)
from agentflow.domain.models import AgentRole, Finding, ReviewOutput, Severity, Verdict

A, B = AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def rv(role: AgentRole, verdict: Verdict = Verdict.PASS, *findings: Finding) -> ReviewOutput:
    return ReviewOutput(
        role=role, task_id="T-1", commit_sha="abc", verdict=verdict, findings=list(findings)
    )


def f(sev: Severity, *, ac: bool = False) -> Finding:
    return Finding(severity=sev, description="d", violates_acceptance_criteria=ac)


def test_both_pass() -> None:
    assert evaluate_reviews({A: rv(A), B: rv(B)}).passed


def test_high_finding_blocks_even_if_verdict_pass() -> None:
    d = evaluate_reviews({A: rv(A), B: rv(B, Verdict.PASS, f(Severity.HIGH))})
    assert not d.passed
    assert len(d.feedback) == 1


def test_blocker_blocks() -> None:
    assert not evaluate_reviews({A: rv(A, Verdict.PASS, f(Severity.BLOCKER)), B: rv(B)}).passed


def test_medium_and_low_with_pass_verdict_pass() -> None:
    d = evaluate_reviews(
        {A: rv(A, Verdict.PASS, f(Severity.MEDIUM)), B: rv(B, Verdict.PASS, f(Severity.LOW))}
    )
    assert d.passed


def test_low_finding_violating_acceptance_criteria_blocks() -> None:
    assert not evaluate_reviews({A: rv(A, Verdict.PASS, f(Severity.LOW, ac=True)), B: rv(B)}).passed


def test_changes_requested_blocks() -> None:
    d = evaluate_reviews({A: rv(A), B: rv(B, Verdict.CHANGES_REQUESTED, f(Severity.MEDIUM))})
    assert not d.passed
    assert d.feedback  # medium 결함도 수정 근거로 전달


def test_disagreement_takes_stricter_side() -> None:
    d = evaluate_reviews({A: rv(A), B: rv(B, Verdict.CHANGES_REQUESTED)})
    assert not d.passed
    assert any("reviewer_b" in r for r in d.reasons)


def test_invalid_review_is_not_pass() -> None:
    d = evaluate_reviews({A: rv(A), B: InvalidReview("JSON 파싱 실패")})
    assert not d.passed


def test_missing_review_is_not_pass() -> None:
    d = evaluate_reviews({A: rv(A)})
    assert not d.passed
    assert any("누락" in r for r in d.reasons)


def test_identity_mismatch_detected() -> None:
    review = rv(A)
    assert check_review_identity(review, A, "T-1", "abc") is None
    assert check_review_identity(review, A, "T-1", "zzz") is not None  # 다른 스냅샷
    assert check_review_identity(review, B, "T-1", "abc") is not None  # 다른 역할
    assert check_review_identity(review, A, "T-2", "abc") is not None  # 다른 작업
