"""ClaudeCodeAdapter 계약 테스트 (AC-05.1, 05.2, 05.4, 05.5). 실제 CLI는 호출하지 않는다.

가짜 실행 파일(tests/fixtures/fake_claude.py)이 실제 CLI 출력 봉투 모양을 흉내 낸다.
FakeAdapter와 같은 계약 검사를 함께 돌려 두 어댑터가 같은 규칙을 따르는지 확인한다.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from agentflow.agents.base import AgentAdapter, OutputValidationError, validate_output
from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import (
    AgentRequest,
    AgentResultStatus,
    AgentRole,
    ImplementationOutput,
    ReviewOutput,
)
from conftest import PY

FAKE_CLI = [PY, str(Path(__file__).resolve().parents[1] / "fixtures" / "fake_claude.py")]


def request(role: AgentRole = AgentRole.REVIEWER_A, **kw: object) -> AgentRequest:
    prompt = json.dumps({"task": {"id": "T-1"}, "commit_sha": "abc123"})
    base: dict[str, object] = {
        "run_id": 1,
        "task_id": "T-1",
        "role": role,
        "prompt": prompt,
        "output_schema": ReviewOutput.model_json_schema(),
        "timeout_sec": 30,
    }
    base.update(kw)
    return AgentRequest.model_validate(base)


def adapter(tmp_path: Path) -> ClaudeCodeAdapter:
    return ClaudeCodeAdapter(executable=FAKE_CLI, log_dir=tmp_path / "logs")


@pytest.fixture
def scenario(monkeypatch: pytest.MonkeyPatch) -> object:
    def set_(name: str) -> None:
        monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", name)

    return set_


# ------------------------------------------------------------------ 성공 경로
async def test_success_yields_structured_output(tmp_path: Path, scenario: object) -> None:
    scenario("ok_review")  # type: ignore[operator]
    out = await adapter(tmp_path).run(request())
    assert out.status is AgentResultStatus.COMPLETED
    review = validate_output(out, ReviewOutput)
    assert review.commit_sha == "abc123"
    assert out.is_fake is False
    assert out.model == "fake-model-1"
    assert out.cli_version == "9.9.9 (Fake Claude)"
    assert out.usage is not None
    assert out.usage["estimated_list_cost_usd"] == 0.0123
    assert "구독 청구액 아님" in out.usage["cost_note"]


async def test_argv_contract_and_prompt_via_stdin(
    tmp_path: Path, scenario: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0005: 확인된 플래그만, 프롬프트는 stdin으로, 역할별 도구 제한."""
    scenario("ok_review")  # type: ignore[operator]
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(rec))
    prompt_marker = "PROMPT-MARKER-XYZ"
    req = request(
        prompt=json.dumps({"task": {"id": "T-1"}, "commit_sha": "s", "note": prompt_marker}),
        workdir=str(tmp_path),
    )
    await adapter(tmp_path).run(req)
    seen = json.loads(rec.read_text())
    argv: list[str] = seen["argv"]
    assert prompt_marker not in " ".join(argv)
    assert prompt_marker in seen["stdin"]
    assert Path(seen["cwd"]).resolve() == tmp_path.resolve()
    assert argv[:3] == ["-p", "--output-format", "json"]
    assert argv[argv.index("--tools") + 1] == "Read,Glob,Grep"
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert "--no-session-persistence" in argv
    assert "reviewer_a" in argv[argv.index("--append-system-prompt") + 1]
    assert json.loads(argv[argv.index("--json-schema") + 1])["title"] == "ReviewOutput"


def test_implementer_policy_has_no_bash() -> None:
    argv = ClaudeCodeAdapter(executable=["claude"]).build_argv(
        request(AgentRole.IMPLEMENTER, output_schema=ImplementationOutput.model_json_schema())
    )
    tools = argv[argv.index("--tools") + 1]
    assert "Bash" not in tools
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"


# ------------------------------------------------------------------ 실패 분류 (AC-05.5)
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("auth", AgentResultStatus.BLOCKED),
        ("limit", AgentResultStatus.BLOCKED),
        ("crash", AgentResultStatus.ERROR),
        ("not_json", AgentResultStatus.ERROR),
        ("no_structured", AgentResultStatus.ERROR),
    ],
)
async def test_failure_classification(
    tmp_path: Path, scenario: object, name: str, expected: AgentResultStatus
) -> None:
    scenario(name)  # type: ignore[operator]
    out = await adapter(tmp_path).run(request())
    assert out.status is expected
    with pytest.raises(OutputValidationError):
        validate_output(out, ReviewOutput)


async def test_missing_cli_is_blocked(tmp_path: Path) -> None:
    out = await ClaudeCodeAdapter(executable=[str(tmp_path / "no-such-claude")]).run(request())
    assert out.status is AgentResultStatus.BLOCKED


# ------------------------------------------------------------------ 로그와 마스킹 (AC-05.4)
async def test_logs_are_masked(tmp_path: Path, scenario: object) -> None:
    scenario("secret")  # type: ignore[operator]
    out = await adapter(tmp_path).run(request())
    assert out.log_path is not None
    log = Path(out.log_path).read_text()
    assert "sk-ant-abcdefghijklmnopqrstuvwx" not in log
    assert "supersecretvalue123" not in log
    assert "[REDACTED" in log


# ------------------------------------------------------------------ 타임아웃 시 프로세스 정리
async def test_timeout_kills_process_group(
    tmp_path: Path, scenario: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario("hang")  # type: ignore[operator]
    pid_file = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_CLAUDE_CHILD_PID", str(pid_file))
    with pytest.raises(TimeoutError):
        await adapter(tmp_path).run(request(timeout_sec=2))
    child = int(pid_file.read_text())
    await asyncio.sleep(0.3)
    assert not _running(child)


def _running(pid: int) -> bool:
    """프로세스가 실제로 실행 중인가. 종료됐지만 회수되지 않은 좀비(Z)는 실행 중이 아니다.

    이 컨테이너의 PID 1은 고아 프로세스를 회수하지 않아, 죽은 손자 프로세스가 좀비로 남는다.
    그래서 os.kill(pid, 0) 성공 여부만으로는 판단할 수 없다.
    """
    stat = Path(f"/proc/{pid}/stat")
    if not stat.exists():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    state = stat.read_text().rsplit(")", 1)[1].split()[0]
    return state not in ("Z", "X")


# ------------------------------------------------------------------ 공통 계약 (AC-05.1)
def _fake_adapter(valid: bool) -> FakeAdapter:
    good: dict[str, object] = {
        "role": "reviewer_a",
        "task_id": "T-1",
        "commit_sha": "abc123",
        "verdict": "pass",
        "findings": [],
    }
    return FakeAdapter({AgentRole.REVIEWER_A: [FakeReply(good if valid else {"unexpected": True})]})


@pytest.mark.parametrize("kind", ["fake", "claude", "codex"])
@pytest.mark.parametrize("valid", [True, False])
async def test_shared_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, valid: bool
) -> None:
    """같은 요청에 대해 두 어댑터가 같은 검증 경로를 지난다: 올바르면 파싱, 아니면 실행 오류."""
    monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", "ok_review" if valid else "bad_schema")
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review" if valid else "bad_schema")
    impl: AgentAdapter
    if kind == "fake":
        impl = _fake_adapter(valid)
    elif kind == "claude":
        impl = adapter(tmp_path)
    else:
        from agentflow.agents.codex import CodexAdapter

        fake_codex = Path(__file__).resolve().parents[1] / "fixtures" / "fake_codex.py"
        impl = CodexAdapter(executable=[PY, str(fake_codex)])
    out = await impl.run(request())
    assert out.is_fake is (kind == "fake")
    if valid:
        assert validate_output(out, ReviewOutput).verdict.value == "pass"  # 세 어댑터 공통
    else:
        with pytest.raises(OutputValidationError, match="스키마 불일치"):
            validate_output(out, ReviewOutput)
