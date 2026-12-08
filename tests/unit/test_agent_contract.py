"""AgentAdapter 계약. AC-05.2 (파싱·스키마 실패는 성공이 아님), AC-05.3 (Fake 표시)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agentflow.agents.base import OutputValidationError, validate_output
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
    ReviewOutput,
)

GOOD: dict[str, Any] = {
    "role": "reviewer_a",
    "task_id": "T-1",
    "commit_sha": "abc",
    "verdict": "pass",
    "findings": [],
}


def result(raw: str | None, status: AgentResultStatus = AgentResultStatus.COMPLETED) -> AgentResult:
    return AgentResult(status=status, raw_output=raw, adapter="t", is_fake=True)


def test_valid_output_parses() -> None:
    out = validate_output(result(json.dumps(GOOD)), ReviewOutput)
    assert out.commit_sha == "abc"


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("not json", "JSON 파싱 실패"),
        ("", "비어 있음"),
        (None, "비어 있음"),
        (json.dumps({**GOOD, "verdict": "looks good"}), "스키마 불일치"),
        (json.dumps({k: v for k, v in GOOD.items() if k != "commit_sha"}), "스키마 불일치"),
        (json.dumps({**GOOD, "extra": 1}), "스키마 불일치"),
        (
            json.dumps({**GOOD, "findings": [{"severity": "critical", "description": "x"}]}),
            "스키마 불일치",
        ),
        ("[]", "스키마 불일치"),
    ],
)
def test_bad_output_is_error_not_success(raw: str | None, match: str) -> None:
    with pytest.raises(OutputValidationError, match=match):
        validate_output(result(raw), ReviewOutput)


@pytest.mark.parametrize("status", [AgentResultStatus.ERROR, AgentResultStatus.BLOCKED])
def test_non_completed_status_is_error_even_with_valid_json(status: AgentResultStatus) -> None:
    with pytest.raises(OutputValidationError, match="정상 종료되지 않음"):
        validate_output(result(json.dumps(GOOD), status), ReviewOutput)


def _req(role: AgentRole) -> AgentRequest:
    return AgentRequest(run_id=1, task_id="T-1", role=role, prompt="p", output_schema={})


async def test_fake_adapter_marks_results_fake() -> None:
    adapter = FakeAdapter({AgentRole.REVIEWER_A: [FakeReply(GOOD)]})
    out = await adapter.run(_req(AgentRole.REVIEWER_A))
    assert out.is_fake is True
    assert out.adapter == "fake"


async def test_fake_adapter_without_script_is_blocked_not_success() -> None:
    out = await FakeAdapter({}).run(_req(AgentRole.IMPLEMENTER))
    assert out.status is AgentResultStatus.BLOCKED


async def test_fake_adapter_repeats_last_reply_and_counts_calls() -> None:
    adapter = FakeAdapter({AgentRole.REVIEWER_A: [FakeReply("1"), FakeReply("2")]})
    outs = [await adapter.run(_req(AgentRole.REVIEWER_A)) for _ in range(3)]
    assert [o.raw_output for o in outs] == ["1", "2", "2"]
    assert adapter.calls(AgentRole.REVIEWER_A) == 3
