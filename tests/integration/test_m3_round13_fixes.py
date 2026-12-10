"""M3 교차 리뷰 13회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round13/response.md
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import only_task

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.gate import evaluate_reviews
from agentflow.domain.models import AgentRole, Finding, ReviewOutput, Severity, Verdict
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.quality.checks import CheckResult, CheckSpec, run_checks
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


async def test_version_probe_value_error_does_not_stop_other_checks(tmp_path: Path) -> None:
    """13회차 B(AC-09.2, AC-08.1): 버전 조회 인자의 NUL 문자로 ValueError가 나도 예외로
    나머지 검사를 건너뛰지 않는다. 그 검사는 버전 없음으로 기록된다."""
    bad = CheckSpec("e2e", PASSING_CHECK.argv, version_argv=[PY, "--version\x00"])
    after = CheckSpec("after", PASSING_CHECK.argv)
    results = await run_checks([bad, after], tmp_path, tmp_path / "logs")
    assert [r.name for r in results] == ["e2e", "after"]
    assert results[0].version_missing and not results[0].passed
    assert results[1].passed


async def test_exit_code_less_failure_is_fed_back_alongside_other_failures(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """13회차 B(AC-09.1): 종료 코드 없는 실패는 다른 실패가 함께 있어도 피드백에 들어간다."""
    import agentflow.orchestration.runner as runner_module

    async def mixed(specs: list[CheckSpec], *_a: Any) -> list[CheckResult]:
        # 검사마다 새 복사본에서 하나씩 불린다
        return [
            CheckResult(s.name, False, None, True, False, 0, "멈춤")
            if s.name == "second"
            else CheckResult(s.name, False, 1, False, False, 0, "보통 실패")
            for s in specs
        ]

    monkeypatch.setattr(runner_module, "run_checks", mixed)
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    second = CheckSpec("second", PASSING_CHECK.argv)
    config = RunnerConfig(checks=[PASSING_CHECK, second], workdir=tmp_path,
                          evidence_dir=tmp_path / "e", max_fix_retries=0)  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status != "verified"
    assert task.last_feedback_json
    assert f"검사 실패: {PASSING_CHECK.name} (exit=1" in task.last_feedback_json
    assert "검사 실패: second (종료 코드 없음)" in task.last_feedback_json


def test_pass_verdict_with_blocking_finding_keeps_non_blocking_findings() -> None:
    """13회차 B(AC-09.1): verdict가 pass여도 차단 결함으로 수정 회차가 되면 같은 리뷰의
    비차단 결함도 한 번씩 넘긴다. 차단 결함이 없는 pass 리뷰는 아무것도 넘기지 않는다."""
    high = Finding(severity=Severity.HIGH, description="높음")
    low_a = Finding(severity=Severity.LOW, description="A 낮음")
    low_b = Finding(severity=Severity.LOW, description="B 낮음")
    a = ReviewOutput(role=A, task_id="T-1", commit_sha="x", verdict=Verdict.PASS,
                     findings=[low_a, high])  # fmt: skip
    b = ReviewOutput(role=B, task_id="T-1", commit_sha="x", verdict=Verdict.PASS, findings=[low_b])
    decision = evaluate_reviews({A: a, B: b})
    assert not decision.passed
    # 14회차 B: 수정 회차를 촉발하지 않은 B의 비차단 결함도 넘긴다
    assert decision.feedback == [high, low_a, low_b]
    passing = evaluate_reviews({A: b, B: b.model_copy(update={"role": B})})
    assert passing.passed and passing.feedback == [] and passing.advisory == [low_b, low_b]
