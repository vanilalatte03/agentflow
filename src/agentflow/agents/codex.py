"""Codex CLI 어댑터 (AF-05, ADR-0005). 리뷰어 전용.

2026-12-09 smoke test로 확인한 동작만 사용한다 (docs/environment-report.md §6).
- `codex exec --json`: JSONL 이벤트. 최종 응답은 `-o <파일>`에 기록된다.
- `--output-schema`: OpenAI 엄격 모드. 모든 필드가 required여야 한다 → to_strict_schema().
- `--sandbox read-only`: 이 컨테이너에서 쓰기 차단을 실제로 확인했다.
- 사용량: `turn.completed.usage`의 토큰 수뿐. 비용과 모델 이름은 없으므로 `unknown`으로 기록한다.

Codex를 구현자로는 쓰지 않는다. Codex는 셸 명령을 실행하며 일하므로, 쓰기 권한을 주면
"모델이 생성한 명령을 그대로 실행하지 않는다"(PRD §10)와 충돌한다. 구현자 요청은 BLOCKED.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import re
import shutil
import signal
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from agentflow.agents.redact import bounded, redact
from agentflow.domain.models import (
    REVIEWER_ROLES,
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
)
from agentflow.procguard import die_with_parent_hook, report_spawn

_BLOCKED_HINTS = re.compile(
    r"(?i)(usage limit|rate limit|limit reached|quota|\b429\b|not logged in|codex login|"
    r"unauthori[sz]ed|\b401\b|\b403\b|authenticat|token (has )?expired|sign in)"
)

# 엄격 모드에서 쓸 수 없거나 불필요한 키워드. 값 검증은 Pydantic이 다시 한다.
_DROP_KEYS = frozenset(
    {"default", "minLength", "maxLength", "pattern", "format", "minimum", "maximum",
     "minItems", "maxItems", "title", "examples"}
)  # fmt: skip

CHARTERS: dict[AgentRole, str] = {
    AgentRole.REVIEWER_A: (
        "AgentFlow 역할: reviewer_a (출력 role 값). 코드 정확성, 설계, 예외 처리, 동시성, "
        "보안을 검토한다. 코드를 수정하지 않는다."
    ),
    AgentRole.REVIEWER_B: (
        "AgentFlow 역할: reviewer_b (출력 role 값). 수용 기준 하나하나가 코드와 테스트로 "
        "실제 충족되는지, 테스트 품질, 반례, 누락된 수용 기준을 검토한다. 코드를 수정하지 않는다."
    ),
}


def to_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Pydantic JSON 스키마를 OpenAI 엄격 모드 형식으로 바꾼다.

    - $ref를 펼친다 ($defs 제거).
    - 객체는 additionalProperties=false, 모든 속성을 required로.
      원래 선택 필드는 그대로 required가 된다 (null 허용 여부는 원래 타입을 따른다).
      모델이 값을 채워야 하며, 결과는 원래 Pydantic 모델로 다시 검증한다.
    - 엄격 모드가 받지 않는 키워드(default, minLength 등)를 뺀다.
    """
    defs: dict[str, Any] = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(x) for x in cast(list[Any], node)]
        if not isinstance(node, dict):
            return node
        obj = cast(dict[str, Any], node)
        if "$ref" in obj:
            name = str(obj["$ref"]).rsplit("/", 1)[-1]
            return walk(copy.deepcopy(defs[name]))
        out: dict[str, Any] = {}
        for key, value in obj.items():
            if key in _DROP_KEYS or key == "$defs":
                continue
            out[key] = walk(value)
        if out.get("type") == "object" or "properties" in out:
            props = cast(dict[str, Any], out.get("properties", {}))
            out["additionalProperties"] = False
            out["required"] = list(props)
        return out

    return cast(dict[str, Any], walk(schema))


@dataclass
class CodexAdapter:
    executable: Sequence[str] = field(default_factory=lambda: [shutil.which("codex") or "codex"])
    log_dir: Path | None = None
    name: str = "codex_cli"
    _version: str | None = None

    def build_argv(self, request: AgentRequest, schema_file: Path) -> list[str]:
        # `-o 파일`을 쓰지 않는다. 최종 리뷰가 회차 중에 디스크에 남으면 같은 사용자로 도는
        # 다른 리뷰어가 읽을 수 있다 (AC-07.2 v3, 6회차 A, B). 최종 메시지는 stdout의
        # JSON 이벤트(item.completed, agent_message)에서 읽는다.
        argv = [
            *self.executable, "exec", "--json", "--ephemeral",
            "--sandbox", "read-only", "--skip-git-repo-check",
            "--output-schema", str(schema_file),
        ]  # fmt: skip
        if request.workdir:
            argv += ["-C", request.workdir]
        if request.model:
            argv += ["-m", request.model]
        return [*argv, "-"]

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
        if request.role not in REVIEWER_ROLES:
            return self._result(AgentResultStatus.BLOCKED, None, None,
                                "CodexAdapter는 리뷰어 전용 (구현자에 셸 실행 권한을 주지 않음)",
                                started, None)  # fmt: skip
        cli_version = await self.version()
        with tempfile.TemporaryDirectory(prefix="agentflow-codex-") as tmp:
            schema_file = Path(tmp) / "schema.json"
            schema_file.write_text(json.dumps(to_strict_schema(request.output_schema)))
            prompt = f"{CHARTERS[request.role]}\n\n{request.prompt}"
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.build_argv(request, schema_file),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    preexec_fn=die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다
                )
            except FileNotFoundError:
                return self._result(AgentResultStatus.BLOCKED, None, None, "Codex CLI 없음",
                                    started, cli_version)  # fmt: skip
            report_spawn(proc.pid)  # 고아 복구가 이 그룹을 끝낼 수 있게 (AF-10 3회차)
            try:
                out_b, err_b = await asyncio.wait_for(
                    proc.communicate(prompt.encode()), timeout=request.timeout_sec
                )
            except (TimeoutError, asyncio.CancelledError):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
                raise
        stdout = out_b.decode(errors="replace")
        final = final_agent_message(stdout)
        stderr = err_b.decode(errors="replace")
        log_path = (
            None
            if request.defer_log  # 리뷰 회차가 끝난 뒤 오케스트레이터가 쓴다 (D9 Q1)
            else await asyncio.to_thread(self._write_log, request, prompt, stdout, stderr)
        )
        result = self._interpret(proc.returncode, stdout, stderr, final, started, cli_version,
                                 log_path)  # fmt: skip
        if request.defer_log:
            result = result.model_copy(update={"log_text": _log_body(prompt, stdout, stderr)})
        # 출력에 모델 이름이 없어 요청한 모델(-m)을 기록한다. 지정하지 않으면 모른다 (4회차 B)
        return result.model_copy(update={"model": request.model}) if request.model else result

    def _interpret(
        self,
        code: int | None,
        stdout: str,
        stderr: str,
        final: str | None,
        started: float,
        cli_version: str | None,
        log_path: str | None,
    ) -> AgentResult:
        usage: dict[str, Any] | None = None
        errors: list[str] = []
        for line in stdout.splitlines():
            try:
                event: object = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            ev = cast(dict[str, Any], event)
            if ev.get("type") == "turn.completed" and isinstance(ev.get("usage"), dict):
                usage = {
                    "tokens": ev["usage"],
                    "estimated_list_cost_usd": "unknown",
                    "cost_note": "Codex 출력에 비용 정보 없음",
                }
            if ev.get("type") in ("error", "turn.failed"):
                errors.append(json.dumps(ev, ensure_ascii=False)[:500])
        if code != 0 or errors:
            detail = f"{stderr}\n{' '.join(errors)}"
            status = (
                AgentResultStatus.BLOCKED
                if _BLOCKED_HINTS.search(detail)
                else (AgentResultStatus.ERROR)
            )
            return self._result(status, None, code,
                                f"Codex 실패 (exit {code}): {redact(detail.strip())[-300:]}",
                                started, cli_version, usage=usage, log_path=log_path)  # fmt: skip
        if not final or not final.strip():
            return self._result(AgentResultStatus.ERROR, None, code, "최종 메시지 없음",
                                started, cli_version, usage=usage, log_path=log_path)  # fmt: skip
        return self._result(AgentResultStatus.COMPLETED, final.strip(), code, None, started,
                            cli_version, usage=usage, log_path=log_path)  # fmt: skip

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
        log_path: str | None = None,
        model: str | None = None,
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

    def _write_log(
        self, request: AgentRequest, prompt: str, stdout: str, stderr: str
    ) -> str | None:
        if self.log_dir is None:
            return None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = (
            self.log_dir
            / f"run{request.run_id}-{request.task_id}-{request.role.value}-codex-{stamp}.log"
        )
        path.write_text(_log_body(prompt, stdout, stderr), encoding="utf-8")
        return str(path)


def _log_body(prompt: str, stdout: str, stderr: str) -> str:
    return (
        f"# prompt (마스킹, 최대 64KB)\n{bounded(redact(prompt))}\n"
        f"# stdout (마스킹, 최대 64KB)\n{bounded(redact(stdout))}\n"
        f"# stderr (마스킹, 최대 64KB)\n{bounded(redact(stderr))}\n"
    )


def final_agent_message(stdout: str) -> str | None:
    """JSONL 이벤트 중 마지막 agent_message 본문. 실제 출력으로 확인한 형식이다
    (codex-cli 0.174.0, docs/evidence/m3/real-run-20261209T081245Z의 리뷰 B 로그)."""
    final: str | None = None
    for line in stdout.splitlines():
        try:
            event: object = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        ev = cast(dict[str, Any], event)
        item: object = ev.get("item")
        if ev.get("type") == "item.completed" and isinstance(item, dict):
            it = cast(dict[str, Any], item)
            if it.get("type") == "agent_message" and isinstance(it.get("text"), str):
                final = it["text"]
    return final
