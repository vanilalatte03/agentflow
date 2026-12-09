"""자동 검증 실행 (AF-08의 기반).

명령은 인자 배열로만 실행한다 (shell 문자열 조합 금지, PRD §3.3).
도구 미설치와 타임아웃은 통과가 아니라 실패다 (PRD §7, AC-08.3).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import signal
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
    version_argv: list[str] | None = None
    """도구 버전을 묻는 명령. 결과를 증거에 함께 남긴다 (AC-08.1)."""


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
    tool_version: str | None = None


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
            start_new_session=True,  # 시간 초과 시 손자 프로세스까지 정리하기 위함
        )
    except FileNotFoundError:
        return CheckResult(spec.name, False, None, False, True, 0, f"도구 없음: {spec.argv[0]}")
    timed_out = False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=spec.timeout_sec)
    except TimeoutError:
        timed_out = True
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)  # 손자 프로세스가 출력을 잡고 있어도 끝나게
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        except TimeoutError:
            out = b"[timeout: output not collected]"
    duration = int((time.monotonic() - started) * 1000)
    text = _tail(out)
    log_path: str | None = None
    if log_dir is not None:
        log_path = await asyncio.to_thread(_write_log, log_dir, spec.name, text)
    code = proc.returncode
    passed = (not timed_out) and code == 0
    # `python -m 도구`에서 모듈이 없으면 일반 실패가 아니라 도구 없음이다 (M3 리뷰 지적)
    module_missing = (
        not passed and len(spec.argv) > 2 and spec.argv[1] == "-m"
        and f"No module named {spec.argv[2]}" in text
    )  # fmt: skip
    return CheckResult(spec.name, passed, code, timed_out, module_missing, duration, text,
                       log_path)  # fmt: skip


async def _tool_version(spec: CheckSpec, cwd: Path) -> str | None:
    if spec.version_argv is None:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            *spec.version_argv, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )  # fmt: skip
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
    except (OSError, TimeoutError):
        return None
    lines = out.decode(errors="replace").strip().splitlines()
    return lines[0][:200] if lines else None


def python_quality_checks(python: str, timeout_sec: float = 600.0) -> list[CheckSpec]:
    """대상 Python 저장소의 표준 검사 묶음: pytest, Ruff, Pyright, Bandit (AF-08, PRD §3.1).

    검사는 스냅샷 복사본에서 돌므로 캐시와 바이트코드를 남기지 않게 한다.
    """

    def mod(name: str, *args: str) -> list[str]:
        return [python, "-m", name, *args]

    return [
        CheckSpec("pytest", mod("pytest", "-q", "-p", "no:cacheprovider"), timeout_sec,
                  mod("pytest", "--version")),
        CheckSpec("ruff", mod("ruff", "check", "--no-cache", "."), timeout_sec,
                  mod("ruff", "--version")),
        CheckSpec("pyright", mod("pyright", "."), timeout_sec, mod("pyright", "--version")),
        CheckSpec("bandit", mod("bandit", "-q", "-r", ".", "-x", "./tests"), timeout_sec,
                  mod("bandit", "--version")),
    ]  # fmt: skip


async def run_checks(
    specs: Sequence[CheckSpec], cwd: Path, log_dir: Path | None = None
) -> list[CheckResult]:
    """모든 검사를 순서대로 실행한다. 앞 검사가 실패해도 나머지를 실행해 전체 상황을 남긴다."""
    if not specs:
        raise ValueError("검사 목록이 비어 있음: 검사 없이 통과시키지 않는다")
    results: list[CheckResult] = []
    for s in specs:
        result = await run_check(s, cwd, log_dir)
        version = await _tool_version(s, cwd) if not result.tool_missing else None
        results.append(dataclasses.replace(result, tool_version=version))
    return results
