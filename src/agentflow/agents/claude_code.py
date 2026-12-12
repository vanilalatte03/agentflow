"""Claude Code CLI 어댑터 (AF-05, ADR-0005).

2026-12-08에 도움말과 smoke test로 확인한 동작만 사용한다.
- `claude -p --output-format json --json-schema <schema>`: 성공 시 `structured_output`에 객체,
  `subtype: "success"`, `is_error: false`.
- `total_cost_usd`는 정가 환산값(costBasis=list)이다. 실제 청구액으로 쓰지 않는다.

확인하지 못한 것 (보수적으로 처리):
- 구독 한도, 인증 만료 시의 정확한 출력 형식. 아래 _BLOCKED_HINTS에 걸리면 BLOCKED, 아니면 ERROR.
  BLOCKED는 재시도하지 않으므로, 애매하면 ERROR(재시도 가능)보다 BLOCKED 쪽이 비용상 안전하다.

프롬프트는 인자가 아니라 stdin으로 보낸다 (인자 길이 제한, 프로세스 목록 노출 회피).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from agentflow.agents.redact import bounded, redact
from agentflow.domain.models import AgentRequest, AgentResult, AgentResultStatus, AgentRole
from agentflow.procguard import die_with_parent_hook, report_spawn

_BLOCKED_HINTS = re.compile(
    r"(?i)(usage limit|rate limit|limit reached|quota|credit balance|"
    r"not logged in|please run .*login|authenticat|unauthori[sz]ed|forbidden|\b401\b|\b403\b|"
    r"\b429\b|"
    r"oauth token|expired)"
)


@dataclass(frozen=True)
class RolePolicy:
    tools: str
    permission_mode: str
    charter: str
    """역할 지시. 작업 입력(stdin)과 분리해 시스템 프롬프트로 붙인다.
    두 리뷰어는 같은 작업 입력을 받고 역할 지시만 다르다 (PRD §3.2)."""


DEFAULT_POLICIES: dict[AgentRole, RolePolicy] = {
    # 구현: 파일 읽기와 편집만. Bash는 주지 않는다.
    # (모델이 만든 명령을 그대로 실행하지 않음, PRD §10)
    AgentRole.IMPLEMENTER: RolePolicy(
        "Read,Edit,Write,Glob,Grep",
        "acceptEdits",
        "AgentFlow 역할: implementer. 작업 공간에서 요구사항을 구현하고 단위 테스트를 추가한다. "
        "자신의 변경을 최종 승인하지 않는다.",
    ),
    # 리뷰: 읽기 전용 도구와 plan 모드.
    AgentRole.REVIEWER_A: RolePolicy(
        "Read,Glob,Grep",
        "plan",
        "AgentFlow 역할: reviewer_a (출력 role 값). 코드 정확성, 설계, 예외 처리, 동시성, "
        "보안을 검토한다. 실제로 잘못 동작하는 경로를 찾는 데 집중한다. 코드를 수정하지 않는다.",
    ),
    AgentRole.REVIEWER_B: RolePolicy(
        "Read,Glob,Grep",
        "plan",
        "AgentFlow 역할: reviewer_b (출력 role 값). 수용 기준 하나하나가 코드와 테스트로 실제 "
        "충족되는지, 테스트 품질, 반례, 누락된 수용 기준을 검토한다. 코드를 수정하지 않는다.",
    ),
    AgentRole.PLANNER: RolePolicy(
        "Read,Glob,Grep", "plan", "AgentFlow 역할: planner. 요구사항을 작업으로 나눈다."
    ),
}


@dataclass
class ClaudeCodeAdapter:
    executable: Sequence[str] = field(default_factory=lambda: [shutil.which("claude") or "claude"])
    log_dir: Path | None = None
    max_budget_usd: float | None = 5.0
    policies: dict[AgentRole, RolePolicy] = field(default_factory=lambda: dict(DEFAULT_POLICIES))
    name: str = "claude_code_cli"
    _version: str | None = None

    def build_argv(self, request: AgentRequest) -> list[str]:
        policy = self.policies[request.role]
        argv = [
            *self.executable,
            "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(request.output_schema),
            "--no-session-persistence",
            "--tools", policy.tools,
            "--permission-mode", policy.permission_mode,
            "--append-system-prompt", policy.charter,
            # 작업 공간의 프로젝트 설정(.claude/settings*.json)과 .mcp.json을 읽지 않는다.
            # -p 모드에서도 프로젝트 훅과 MCP 서버 명령이 실행되어, 구현 에이전트가 심은
            # 설정이 Bash 금지를 우회한다 (2026-12-11 실제 동작 확인, claude 2.1.345, K29)
            "--setting-sources", "user",
            "--strict-mcp-config",
        ]  # fmt: skip
        if request.model:
            argv += ["--model", request.model]
        if self.max_budget_usd is not None:
            argv += ["--max-budget-usd", str(self.max_budget_usd)]
        return argv

    async def version(self) -> str | None:
        if self._version is None:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.executable, "--version",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    preexec_fn=die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (5회차)
                )  # fmt: skip
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
                self._version = out.decode(errors="replace").strip() or None
            except (OSError, TimeoutError):
                self._version = None
        return self._version

    async def run(self, request: AgentRequest) -> AgentResult:
        started = time.monotonic()
        cli_version = await self.version()
        cwd = Path(request.workdir) if request.workdir else None
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.build_argv(request),
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,  # 타임아웃, 중단 시 하위 프로세스까지 정리하기 위함
                preexec_fn=die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 2회차)
            )
        except FileNotFoundError:
            return self._result(
                AgentResultStatus.BLOCKED, None, None, "Claude CLI 없음", started, cli_version
            )
        report_spawn(proc.pid)  # 고아 복구가 이 그룹을 끝낼 수 있게 (AF-10 3회차)
        try:
            out_b, err_b = await asyncio.wait_for(
                proc.communicate(request.prompt.encode()), timeout=request.timeout_sec
            )
        except (TimeoutError, asyncio.CancelledError):
            _kill_group(proc)
            await proc.wait()
            raise
        stdout = out_b.decode(errors="replace")
        stderr = err_b.decode(errors="replace")
        if request.defer_log:  # 리뷰 회차가 끝난 뒤 오케스트레이터가 쓴다 (D9 Q1)
            result = self._interpret(proc.returncode, stdout, stderr, started, cli_version, None)
            return result.model_copy(update={"log_text": self._log_body(request, stdout, stderr)})
        log_path = await asyncio.to_thread(self._write_log, request, stdout, stderr)
        return self._interpret(proc.returncode, stdout, stderr, started, cli_version, log_path)

    def _interpret(
        self,
        code: int | None,
        stdout: str,
        stderr: str,
        started: float,
        cli_version: str | None,
        log_path: str | None,
    ) -> AgentResult:
        envelope: dict[str, Any] | None
        try:
            parsed: object = json.loads(stdout)
            envelope = parsed if isinstance(parsed, dict) else None  # pyright: ignore[reportUnknownVariableType]
        except json.JSONDecodeError:
            envelope = None
        if envelope is None:
            status = self._classify(f"{stderr}\n{stdout}")
            return self._result(
                status,
                None,
                code,
                f"CLI 출력이 JSON이 아님 (exit {code})",
                started,
                cli_version,
                log_path=log_path,
            )
        usage = {
            "tokens": envelope.get("usage"),
            "estimated_list_cost_usd": envelope.get("total_cost_usd"),
            "cost_note": "정가 환산 추정치. 구독 청구액 아님",
            "num_turns": envelope.get("num_turns"),
        }
        model_usage: object = envelope.get("modelUsage")
        model: str | None = None
        if isinstance(model_usage, dict) and model_usage:
            # 보조 모델이 함께 쓰일 수 있으므로 첫 키가 아니라 토큰을 가장 많이 쓴 모델을 고른다
            # (5회차 A). 교차 모델 판정에 쓰이는 값이다.
            model = max(cast(dict[str, object], model_usage).items(), key=_model_weight)[0]
        ok = (
            code == 0 and envelope.get("is_error") is False and envelope.get("subtype") == "success"
        )
        if not ok:
            detail = f"{stderr}\n{envelope.get('result')}\n{envelope.get('api_error_status')}"
            status = self._classify(detail)
            reason = f"CLI 실패 (exit {code}, subtype={envelope.get('subtype')})"
            return self._result(
                status,
                None,
                code,
                f"{reason}: {redact(str(envelope.get('result')))[:300]}",
                started,
                cli_version,
                usage=usage,
                model=model,
                log_path=log_path,
            )
        structured = envelope.get("structured_output")
        if structured is None:
            return self._result(
                AgentResultStatus.ERROR,
                None,
                code,
                "structured_output 없음",
                started,
                cli_version,
                usage=usage,
                model=model,
                log_path=log_path,
            )
        return self._result(
            AgentResultStatus.COMPLETED,
            json.dumps(structured, ensure_ascii=False),
            code,
            None,
            started,
            cli_version,
            usage=usage,
            model=model,
            log_path=log_path,
        )

    @staticmethod
    def _classify(text: str) -> AgentResultStatus:
        return AgentResultStatus.BLOCKED if _BLOCKED_HINTS.search(text) else AgentResultStatus.ERROR

    def _result(
        self,
        status: AgentResultStatus,
        raw: str | None,
        code: int | None,
        error: str | None,
        started: float,
        cli_version: str | None,
        *,
        usage: dict[str, Any] | None = None,
        model: str | None = None,
        log_path: str | None = None,
    ) -> AgentResult:
        return AgentResult(
            status=status,
            raw_output=raw,
            exit_code=code,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
            adapter=self.name,
            model=model,
            cli_version=cli_version,
            usage=usage,
            log_path=log_path,
            is_fake=False,
        )

    def _write_log(self, request: AgentRequest, stdout: str, stderr: str) -> str | None:
        if self.log_dir is None:
            return None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = (
            self.log_dir / f"run{request.run_id}-{request.task_id}-{request.role.value}-{stamp}.log"
        )
        path.write_text(self._log_body(request, stdout, stderr), encoding="utf-8")
        return str(path)

    def _log_body(self, request: AgentRequest, stdout: str, stderr: str) -> str:
        return (
            f"# argv(프롬프트 제외): {redact(' '.join(self.build_argv(request)[:3]))} ...\n"
            f"# prompt (마스킹, 최대 64KB)\n{bounded(redact(request.prompt))}\n"
            f"# stdout (마스킹, 최대 64KB)\n{bounded(redact(stdout))}\n"
            f"# stderr (마스킹, 최대 64KB)\n{bounded(redact(stderr))}\n"
        )


def _model_weight(item: tuple[str, object]) -> float:
    usage = item[1]
    if not isinstance(usage, dict):
        return 0.0
    u = cast(dict[str, object], usage)
    total = 0.0
    for key in ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"):
        value = u.get(key)
        if isinstance(value, int | float):
            total += float(value)
    return total


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
