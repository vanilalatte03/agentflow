"""M3 교차 리뷰 15회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round15/response.md
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import only_task
from test_worktree import GOOD_IMPL, make_runner, seed_sample, writes

from agentflow.agents.base import OutputValidationError, validate_output
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
    ReviewOutput,
)
from agentflow.git.repo import WorktreeManager
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Event, Review, Verification
from agentflow.quality.checks import CheckSpec
from agentflow.testing.sample_repo import make_sample_repo
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


@dataclass
class AsCodex:
    """결과의 어댑터 이름을 codex_cli로 바꿔, 공급자가 다른 리뷰어처럼 보이게 한다."""

    inner: FakeAdapter
    name: str = "codex_cli"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        result = await self.inner.run(request)
        return result.model_copy(update={"adapter": self.name})


async def test_cross_model_is_not_claimed_when_a_reviewer_cli_never_started(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """15회차 B(AC-07.5): 리뷰어 B의 CLI가 시작조차 못 해(실행 파일 없음, BLOCKED) 리뷰를 내지
    못하면 어댑터가 달라도 교차 모델 리뷰로 기록하지 않는다."""
    seeded = seed(sf)
    missing = FakeReply(None, AgentResultStatus.BLOCKED, None, "codex 실행 파일 없음")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [missing]})
    codex = AsCodex(fake)
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: codex}, config).run_project(seeded.project_id)  # type: ignore[dict-item]
    assert only_task(sf).status == "blocked"
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    payload = json.loads(ev.payload_json)
    assert set(payload["adapters"].values()) == {"fake", "codex_cli"}
    assert (payload["cross_model"], payload["cross_model_basis"]) == (
        False,
        "reviewer_without_valid_review",
    )


async def test_advisory_findings_survive_a_block_caused_only_by_a_missing_tool(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """15회차 B(AC-09.1): 두 리뷰가 통과하며 비차단 결함을 남기고, 필수 도구 미설치만으로
    차단돼도 그 결함은 저장되어 차단을 푼 뒤 구현 프롬프트에 전달된다."""
    seeded = seed(sf)
    note = [{"severity": "low", "description": "도구 차단 뒤에도 전달될 참고 DELTA-4471"}]
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review(findings=note)], B: [review()]})
    ghost = CheckSpec("ghost", [PY, "-m", "agentflow_no_such_tool_xyz"], 30)
    config = RunnerConfig(checks=[ghost], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"
    stored = json.loads(task.last_feedback_json or "[]")
    assert [f["description"] for f in stored] == [note[0]["description"]]
    assert stored[0]["severity"] == "low"


def writes_then_bad_output(files: dict[str, str]) -> Callable[[AgentRequest], FakeReply]:
    """worktree의 파일을 실제로 고친 뒤 스키마에 맞지 않는 응답을 내는 가짜 구현 에이전트."""
    inner = writes(files)

    def reply(req: AgentRequest) -> FakeReply:
        inner(req)
        return FakeReply("이건 JSON이 아니다")

    return reply


async def test_fix_with_invalid_output_is_still_reviewed_and_checked(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """15회차 B(AC-09.2): 수정 회차의 구현자가 파일을 실제로 고치고 잘못된 응답을 내도, 그
    수정본의 리뷰 A/B와 필수 검사 전체가 실행된 뒤 게이트에서 실패한다."""
    repo = make_sample_repo(tmp_path / "textkit")
    manager = WorktreeManager(repo, tmp_path / "runtime" / "worktrees")
    pid = seed_sample(sf, repo)
    fix = {**GOOD_IMPL, "textkit/extra.py": "X = 1\n"}
    again = {**GOOD_IMPL, "textkit/extra.py": "X = 2\n"}  # 다음 시도도 실제로 바꾼다
    finding = {"severity": "high", "description": "고쳐라"}
    fake = FakeAdapter(
        {
            IMPL: [writes(GOOD_IMPL), writes_then_bad_output(fix), writes(again)],
            A: [review("changes_requested", [finding]), review(), review()],
            B: [review()],
        }
    )
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        reviewed = {(r.role, r.commit_sha) for r in s.scalars(select(Review)) if r.valid}
        pytest_shas = [
            v.commit_sha
            for v in s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:pytest")
                .order_by(Verification.id)
            )
        ]
        impl_invalid = [
            a.error
            for a in s.scalars(select(Attempt).order_by(Attempt.id))
            if a.role == "implementer"
        ]
    assert len(pytest_shas) == 3 and len(set(pytest_shas)) == 3
    bad_sha = pytest_shas[1]
    assert {("reviewer_a", bad_sha), ("reviewer_b", bad_sha)} <= reviewed
    assert impl_invalid[1] is not None and "구현 출력 오류" in impl_invalid[1]
    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert "구현 출력 오류" in impl_prompts[2]
    assert only_task(sf).status == "verified"


def test_deeply_nested_json_is_an_output_validation_error() -> None:
    """15회차 A(AC-07.3): 깊게 중첩된 JSON(RecursionError)도 역할 단위 출력 검증 실패가 된다.
    상대 리뷰어를 취소하는 실행 예외로 새지 않는다."""
    result = AgentResult(
        status=AgentResultStatus.COMPLETED, raw_output="[" * 100_000, adapter="fake", is_fake=True
    )
    with pytest.raises(OutputValidationError, match="중첩이 너무 깊음"):
        validate_output(result, ReviewOutput)


async def test_secrets_in_review_findings_are_masked_before_storage_and_prompt(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """15회차 A(CLAUDE.md 6, AC-05.4): 리뷰어가 근거로 인용한 비밀값은 리뷰 행, 피드백,
    다음 구현 프롬프트에 그대로 들어가지 않는다."""
    secret = "sk-ant-" + "Q" * 30
    seeded = seed(sf)
    finding = {"severity": "high", "description": f"키 노출 {secret}", "evidence": secret}
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review("changes_requested", [finding]), review()],
            B: [review()],
        }
    )
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    with sf() as s:
        stored = [r.findings_json for r in s.scalars(select(Review))]
    prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert len(prompts) == 2 and "REDACTED" in prompts[1]
    assert all(secret not in text for text in [*stored, *prompts])
    assert any("REDACTED" in text for text in stored)
