"""자동 검증 실행 (AF-08의 기반).

명령은 인자 배열로만 실행한다 (shell 문자열 조합 금지, PRD §3.3).
도구 미설치와 타임아웃은 통과가 아니라 실패다 (PRD §7, AC-08.3).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_OUTPUT_BYTES = 64 * 1024


@dataclass(frozen=True)
class CheckSpec:
    name: str
    argv: list[str]
    timeout_sec: float = 600.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    exit_code: int | None
    timed_out: bool
    tool_missing: bool
    duration_ms: int
    output_tail: str
    log_path: str | None = None


def _tail(data: bytes) -> str:
    if len(data) > MAX_OUTPUT_BYTES:
        data = b"...[truncated]...\n" + data[-MAX_OUTPUT_BYTES:]
    return data.decode("utf-8", errors="replace")


def _write_log(log_dir: Path, name: str, text: str) -> str:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{name}.log"
    path.write_text(text, encoding="utf-8")
    return str(path)


async def run_check(spec: CheckSpec, cwd: Path, log_dir: Path | None = None) -> CheckResult:
    started = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *spec.argv,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError:
        return CheckResult(spec.name, False, None, False, True, 0, f"도구 없음: {spec.argv[0]}")
    timed_out = False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=spec.timeout_sec)
    except TimeoutError:
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        out, _ = await proc.communicate()
    duration = int((time.monotonic() - started) * 1000)
    text = _tail(out)
    log_path: str | None = None
    if log_dir is not None:
        log_path = await asyncio.to_thread(_write_log, log_dir, spec.name, text)
    code = proc.returncode
    passed = (not timed_out) and code == 0
    return CheckResult(spec.name, passed, code, timed_out, False, duration, text, log_path)


async def run_checks(
    specs: Sequence[CheckSpec], cwd: Path, log_dir: Path | None = None
) -> list[CheckResult]:
    """모든 검사를 순서대로 실행한다. 앞 검사가 실패해도 나머지를 실행해 전체 상황을 남긴다."""
    if not specs:
        raise ValueError("검사 목록이 비어 있음: 검사 없이 통과시키지 않는다")
    return [await run_check(s, cwd, log_dir) for s in specs]
