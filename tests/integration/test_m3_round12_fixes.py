"""M3 교차 리뷰 12회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round12/response.md
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import checks_by_sha, only_task, ws_runner
from test_worktree import GOOD_IMPL, seed_sample, writes

from agentflow.agents.base import OutputValidationError, validate_output
from agentflow.agents.codex import CodexAdapter
from agentflow.agents.fake import FakeAdapter
from agentflow.domain.gate import evaluate_reviews
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
    Finding,
    ReviewOutput,
    Severity,
    Verdict,
)
from agentflow.git.repo import WorktreeManager
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Event, Review
from agentflow.quality.checks import CheckSpec, python_quality_checks, run_check, run_checks
from agentflow.testing.sample_repo import ALLOWED_PATHS, make_sample_repo
from conftest import PASSING_CHECK, PY, review

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
FAKE_CODEX = [PY, str(Path(__file__).resolve().parents[1] / "fixtures" / "fake_codex.py")]
HUGE = "9" * 5000


async def test_codex_reviewers_with_different_models_are_cross_model(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12회차 B(AC-07.5): 같은 Codex 어댑터라도 요청한 모델이 다르면 -m으로 넘기고
    그 모델 ID로 교차 모델을 기록한다."""
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review")
    codex = CodexAdapter(executable=FAKE_CODEX, log_dir=tmp_path / "logs")
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)]})
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    config = RunnerConfig(checks=python_quality_checks(PY), workdir=tmp_path,
                          evidence_dir=tmp_path / "ev", allowed_paths=ALLOWED_PATHS,
                          workspace=WorktreeManager(repo, tmp_path / "wt"),
                          models={A: "m-x", B: "m-y"})  # fmt: skip
    pid = seed_sample(sf, repo)
    await TaskRunner(sf, {IMPL: fake, A: codex, B: codex}, config).run_project(pid)
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).first()
    assert ev is not None
    payload = json.loads(ev.payload_json)
    assert payload["models"] == {"reviewer_a": "m-x", "reviewer_b": "m-y"}
    assert (payload["cross_model"], payload["cross_model_basis"]) == (True, "model")
    argv = codex.build_argv(
        AgentRequest(run_id=1, task_id="T-1", role=A, prompt="{}", output_schema={},
                     model="m-x"),
        Path("s.json"),
    )  # fmt: skip
    assert argv[argv.index("-m") + 1] == "m-x"


async def test_check_with_nul_argument_fails_without_raising(tmp_path: Path) -> None:
    """12회차 B(AC-08.1, AC-09.2): 실행 준비가 ValueError로 실패해도 예외로 나머지 검사를
    건너뛰지 않는다. 앞뒤 검사 결과가 모두 남는다."""
    bad = CheckSpec("e2e", [PY, "-c", "print(1)\x00"])
    alone = await run_check(bad, tmp_path, tmp_path / "logs")
    assert (alone.passed, alone.tool_missing) == (False, True)
    after = CheckSpec("after", PASSING_CHECK.argv)
    results = await run_checks([PASSING_CHECK, bad, after], tmp_path, tmp_path / "logs")
    assert [(r.name, r.passed) for r in results] == [
        (PASSING_CHECK.name, True), ("e2e", False), ("after", True),
    ]  # fmt: skip


def _completed(raw: str) -> AgentResult:
    return AgentResult(status=AgentResultStatus.COMPLETED, raw_output=raw, adapter="fake",
                       is_fake=True)  # fmt: skip


def test_huge_integer_json_is_a_validation_failure() -> None:
    """12회차 B(AC-07.3): int 자릿수 한도를 넘는 JSON은 ValueError가 아니라 검증 실패다."""
    raw = '{"role": "reviewer_a", "task_id": "T-1", "commit_sha": "x", "verdict": "pass", '
    raw += f'"findings": [], "n": {HUGE}}}'
    with pytest.raises(OutputValidationError):
        validate_output(_completed(raw), ReviewOutput)


@dataclass
class HugeIntReviewer:
    """스키마에 맞지 않는 5,000자리 정수를 돌려주는 가짜 리뷰어."""

    name: str = "fake"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        return _completed(f'{{"role": "{request.role.value}", "line": {HUGE}}}')


@dataclass
class SlowReviewer:
    """A의 파싱이 끝날 때까지 기다렸다가 정상 리뷰를 내는 가짜 리뷰어."""

    inner: FakeAdapter
    name: str = "fake"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(0.3)
        return await self.inner.run(request)


async def test_huge_integer_review_invalidates_only_that_role(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """12회차 B(AC-09.2, AC-07.3): A의 출력 디코딩 오류가 B를 취소하지 않는다.
    A 시도는 무효, B 리뷰와 검사 결과는 저장된다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], B: [review()]})
    runner, pid, _repo = ws_runner(
        sf, tmp_path, {IMPL: fake, A: HugeIntReviewer(), B: SlowReviewer(fake)},
        max_fix_retries=0,
    )  # fmt: skip
    await runner.run_project(pid)
    with sf() as s:
        reviews = {r.role: r.valid for r in s.scalars(select(Review))}
        attempts = {(a.role, a.status) for a in s.scalars(select(Attempt))}
    assert reviews.get("reviewer_b") is True
    assert reviews.get("reviewer_a") in (None, False)
    assert ("reviewer_a", "failed") in attempts
    assert checks_by_sha(sf)  # 이 수정본의 검사도 실행되었다
    assert only_task(sf).status != "verified"


def test_changes_requested_keeps_blocking_and_non_blocking_findings() -> None:
    """12회차 B(AC-09.1): 차단 결함과 비차단 결함이 함께 있으면 둘 다 한 번씩 넘긴다."""
    high = Finding(severity=Severity.HIGH, description="높음")
    medium = Finding(severity=Severity.MEDIUM, description="보통", file="a.py", line=3)
    out = ReviewOutput(role=A, task_id="T-1", commit_sha="x",
                       verdict=Verdict.CHANGES_REQUESTED, findings=[high, medium])  # fmt: skip
    ok = ReviewOutput(role=B, task_id="T-1", commit_sha="x", verdict=Verdict.PASS, findings=[])
    decision = evaluate_reviews({A: out, B: ok})
    assert decision.feedback == [high, medium]
