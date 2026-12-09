"""CodexAdapter 계약 테스트 (AC-05.1, 05.2, 05.5). 실제 CLI는 호출하지 않는다."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentflow.agents.base import OutputValidationError, validate_output
from agentflow.agents.codex import CodexAdapter, to_strict_schema
from agentflow.domain.models import (
    AgentRequest,
    AgentResultStatus,
    AgentRole,
    ImplementationOutput,
    ReviewOutput,
)
from conftest import PY

FAKE = [PY, str(Path(__file__).resolve().parents[1] / "fixtures" / "fake_codex.py")]


def request(role: AgentRole = AgentRole.REVIEWER_B, **kw: object) -> AgentRequest:
    base: dict[str, object] = {
        "run_id": 1, "task_id": "T-1", "role": role,
        "prompt": json.dumps({"task": {"id": "T-1"}, "commit_sha": "abc123"}),
        "output_schema": ReviewOutput.model_json_schema(), "timeout_sec": 30,
    }  # fmt: skip
    base.update(kw)
    return AgentRequest.model_validate(base)


def adapter(tmp_path: Path) -> CodexAdapter:
    return CodexAdapter(executable=FAKE, log_dir=tmp_path / "logs")


async def test_success_and_argv_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_CODEX_RECORD", str(rec))
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review")
    out = await adapter(tmp_path).run(request(workdir=str(tmp_path)))
    assert out.status is AgentResultStatus.COMPLETED
    review = validate_output(out, ReviewOutput)
    assert (review.role.value, review.commit_sha) == ("reviewer_b", "abc123")
    assert out.is_fake is False and out.adapter == "codex_cli"
    assert out.usage is not None and out.usage["estimated_list_cost_usd"] == "unknown"
    assert out.model is None  # Codex 출력에 모델 이름이 없다
    assert out.cli_version == "codex-cli 9.9.9-fake"
    seen = json.loads(rec.read_text())
    argv: list[str] = seen["argv"]
    assert argv[:2] == ["exec", "--json"]
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("-C") + 1] == str(tmp_path)
    assert argv[-1] == "-"
    assert "abc123" in seen["stdin"] and "abc123" not in " ".join(argv)  # 프롬프트는 stdin
    assert seen["stdin"].startswith("AgentFlow 역할: reviewer_b")
    assert seen["schema"]["additionalProperties"] is False


async def test_implementer_role_is_refused(tmp_path: Path) -> None:
    out = await adapter(tmp_path).run(
        request(AgentRole.IMPLEMENTER, output_schema=ImplementationOutput.model_json_schema())
    )
    assert out.status is AgentResultStatus.BLOCKED
    assert out.error is not None and "리뷰어 전용" in out.error


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("auth", AgentResultStatus.BLOCKED),
        ("limit", AgentResultStatus.BLOCKED),
        ("crash", AgentResultStatus.ERROR),
        ("no_final", AgentResultStatus.ERROR),
        ("bad_schema", AgentResultStatus.COMPLETED),  # 실행은 정상, 내용 검증에서 실패
    ],
)
async def test_failure_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, expected: AgentResultStatus
) -> None:
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", scenario)
    out = await adapter(tmp_path).run(request())
    assert out.status is expected
    with pytest.raises(OutputValidationError):
        validate_output(out, ReviewOutput)


async def test_timeout_raises_and_kills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "hang")
    with pytest.raises(TimeoutError):
        await adapter(tmp_path).run(request(timeout_sec=1))


async def test_missing_cli_is_blocked(tmp_path: Path) -> None:
    out = await CodexAdapter(executable=[str(tmp_path / "nope")]).run(request())
    assert out.status is AgentResultStatus.BLOCKED


def test_strict_schema_requires_every_field_and_inlines_refs() -> None:
    s = to_strict_schema(ReviewOutput.model_json_schema())
    assert "$defs" not in json.dumps(s) and "$ref" not in json.dumps(s)
    assert set(s["required"]) == set(s["properties"])
    finding = s["properties"]["findings"]["items"]
    assert set(finding["required"]) == set(finding["properties"])
    assert finding["additionalProperties"] is False
    assert "minLength" not in json.dumps(s) and "default" not in json.dumps(s)


async def test_requested_model_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M3 교차 리뷰 4회차 B (AC-07.5): -m으로 지정한 모델을 결과에 남긴다 (교차 모델 판정용)."""
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_CODEX_RECORD", str(rec))
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review")
    out = await adapter(tmp_path).run(request(workdir=str(tmp_path), model="gpt-x"))
    argv: list[str] = json.loads(rec.read_text())["argv"]
    assert argv[argv.index("-m") + 1] == "gpt-x"
    assert out.model == "gpt-x"


async def test_final_message_comes_from_stdout_not_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 A, B (AC-07.2 v3): `-o` 파일을 쓰지 않는다. 최종 리뷰가 회차 중에 디스크에
    남지 않게, stdout의 마지막 agent_message에서 읽는다."""
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_CODEX_RECORD", str(rec))
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review")
    out = await adapter(tmp_path).run(request(workdir=str(tmp_path)))
    argv: list[str] = json.loads(rec.read_text())["argv"]
    assert "-o" not in argv and "--output-last-message" not in argv
    assert validate_output(out, ReviewOutput).commit_sha == "abc123"
