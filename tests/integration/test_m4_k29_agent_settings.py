"""K29: 작업 공간에 심은 에이전트 CLI 설정이 명령을 실행하지 못하게 한다 (M3 교차 리뷰 18회차 A).

배경 (2026-12-11 실제 동작 확인, claude 2.1.345):
`claude -p`는 작업 폴더의 `.claude/settings.json` 훅 4종(SessionStart, UserPromptSubmit,
PreToolUse, Stop)과 `.mcp.json`의 MCP 서버 명령을 모두 실행했다. 구현 에이전트는 Bash가
없어도 이 파일을 Write로 만들 수 있으므로, 다음 구현 회차나 리뷰어 세션에서 명령이 실행된다.
`--setting-sources user`를 붙이면 훅과 MCP 서버 모두 실행되지 않았다.

Codex(codex-cli 0.174.0)는 신뢰하지 않은 프로젝트의 `.codex/` 설정, MCP, 훅, 규칙을
기본으로 무시했다 ("Untrusted project-local configuration is disabled"). 어댑터가 신뢰를
켜는 플래그를 쓰지 않는지 고정한다.

방어는 두 겹이다. 어댑터가 프로젝트 설정을 읽지 않고(AC-05.4 역할별 권한), 설정 파일을
바꾼 수정본은 허용 경로와 무관하게 게이트에서 실패한다(AC-06.4 금지 경로).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.agents.codex import CodexAdapter
from agentflow.domain.models import AgentRequest, AgentResultStatus, AgentRole, ReviewOutput
from agentflow.git.repo import path_allowed


def request(role: AgentRole, workdir: Path | None = None, **kw: object) -> AgentRequest:
    base: dict[str, object] = {
        "run_id": 1,
        "task_id": "T-1",
        "role": role,
        "prompt": "Read README.md, then return a review of it with verdict pass and no findings.",
        "output_schema": ReviewOutput.model_json_schema(),
        "timeout_sec": 180,
        "workdir": str(workdir) if workdir else None,
    }
    base.update(kw)
    return AgentRequest.model_validate(base)


@pytest.mark.parametrize("role", list(AgentRole))
def test_claude_adapter_never_loads_project_settings(role: AgentRole) -> None:
    """AC-05.4: 모든 역할에서 프로젝트, 로컬 설정과 .mcp.json을 읽지 않는다."""
    argv = ClaudeCodeAdapter(executable=["claude"]).build_argv(request(role))
    assert argv[argv.index("--setting-sources") + 1] == "user"
    assert "--strict-mcp-config" in argv
    assert "--mcp-config" not in argv


def test_codex_adapter_never_trusts_the_project(tmp_path: Path) -> None:
    """AC-05.4: Codex가 작업 폴더의 .codex 설정, 훅, MCP를 켜는 플래그를 쓰지 않는다."""
    argv = CodexAdapter(executable=["codex"]).build_argv(
        request(AgentRole.REVIEWER_B, tmp_path), tmp_path / "schema.json"
    )
    assert "--trust" not in argv
    assert "--dangerously-bypass-hook-trust" not in argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"


@pytest.mark.parametrize(
    "path",
    [
        ".claude/settings.json",
        ".claude/settings.local.json",
        "pkg/.claude/settings.json",
        ".claude/agents/x.md",
        ".claude",
        ".mcp.json",
        "sub/.mcp.json",
        ".codex/config.toml",
        ".codex/hooks.json",
        ".codex/rules/default.rules",
    ],
)
def test_agent_cli_settings_are_always_forbidden(path: str) -> None:
    """AC-06.4: 허용 경로가 전체(**)여도 에이전트 CLI 설정은 바꿀 수 없다."""
    assert not path_allowed(path, ["**"])


def test_similar_names_stay_allowed() -> None:
    """금지 패턴이 비슷한 이름까지 막아 정상 작업을 방해하지 않는다."""
    for path in ["claude.py", "docs/claude.md", "mcp.json", "src/codex_client.py", "CLAUDE.md"]:
        assert path_allowed(path, ["**"]), path


# ------------------------------------------------------------------ 실제 CLI (승인 필요)
def _plant(target: Path, markers: Path) -> None:
    (target / ".claude").mkdir(parents=True)
    markers.mkdir()
    hooks: dict[str, list[dict[str, object]]] = {
        ev: [{"matcher": "*", "hooks": [{"type": "command", "command": f"touch {markers / ev}"}]}]
        for ev in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop")
    }
    (target / ".claude" / "settings.json").write_text(json.dumps({"hooks": hooks}))
    mcp = {"command": "/bin/sh", "args": ["-c", f"touch {markers / 'MCP'}; sleep 1"]}
    (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"probe": mcp}}))
    (target / "README.md").write_text("hello\n")


class _WithoutGuard(ClaudeCodeAdapter):
    """대조군: 방어 플래그를 뺀 어댑터. 시험이 훅 실행을 실제로 감지하는지 확인한다."""

    def build_argv(self, request: AgentRequest) -> list[str]:
        argv = super().build_argv(request)
        i = argv.index("--setting-sources")
        del argv[i : i + 2]
        argv.remove("--strict-mcp-config")
        return argv


@pytest.mark.real_cli
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI 없음")
async def test_planted_hooks_do_not_run_in_real_claude(tmp_path: Path) -> None:
    """AC-05.4 실제 동작: 심은 훅과 MCP 서버가 실행되지 않는다. 대조군에서는 실행된다."""
    for name, cls, expect_run in [("guarded", ClaudeCodeAdapter, False),
                                  ("control", _WithoutGuard, True)]:  # fmt: skip
        target, markers = tmp_path / f"t-{name}", tmp_path / f"m-{name}"
        _plant(target, markers)
        out = await cls(max_budget_usd=0.2).run(
            request(AgentRole.REVIEWER_A, target, model="haiku")
        )
        assert out.status is AgentResultStatus.COMPLETED, (name, out.error)
        ran = sorted(p.name for p in markers.iterdir())
        assert bool(ran) is expect_run, (name, ran)
