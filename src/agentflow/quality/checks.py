"""자동 검증 실행 (AF-08의 기반).

명령은 인자 배열로만 실행한다 (shell 문자열 조합 금지, PRD §3.3).
도구 미설치와 타임아웃은 통과가 아니라 실패다 (PRD §7, AC-08.3).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import re
import signal
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agentflow.procguard import die_with_parent_hook

MAX_OUTPUT_BYTES = 64 * 1024


@dataclass(frozen=True)
class CheckSpec:
    name: str
    argv: list[str]
    timeout_sec: float = 600.0
    version_argv: list[str] | None = None
    """도구 버전을 묻는 명령. 결과를 증거에 함께 남긴다 (AC-08.1).

    검사 대상 밖의 빈 임시 디렉터리에서 실행한다. 종료 코드가 0이 아니거나 출력이 비면
    버전 증거가 없는 것이므로 도구 없음으로 본다 (M3 교차 리뷰 B4).
    """
    module: str | None = None
    """파이썬 모듈로 실행하는 도구의 모듈 이름. 미설치 판정에 쓴다."""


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
    version_missing: bool = False
    """검사는 실행됐지만 버전을 확인하지 못해 도구 없음으로 바꾼 결과. 실행 결과의 결함은
    구현 에이전트에게 전달해야 하므로 구분한다 (10회차 B, AC-09.1)."""


def _tail(data: bytes) -> str:
    if len(data) > MAX_OUTPUT_BYTES:
        data = b"...[truncated]...\n" + data[-MAX_OUTPUT_BYTES:]
    return data.decode("utf-8", errors="replace")


CHECK_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
"""검사 이름 형식. 이름이 로그 파일 이름이 되므로 경로 문자를 막는다. `ruff`와 `./ruff`,
`Ruff`(대소문자 구분 없는 파일 시스템)가 같은 로그로 겹치지 않게 한다 (10회차 B, AC-08.1)."""


def _write_log(log_dir: Path, name: str, text: str) -> str | None:
    """로그를 쓴다. 못 쓰면 None. 로그 쓰기 실패가 나머지 검사를 멈추지 않게 한다 (7회차 B).
    로그 경로가 없는 결과는 AC-08.1 증거가 빠진 것이므로 실행기가 통과로 보지 않는다."""
    if CHECK_NAME_RE.fullmatch(name) is None:
        return None  # 형식 밖의 이름은 다른 검사의 로그를 덮을 수 있다
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"{name}.log"
        path.write_text(text, encoding="utf-8")
    except OSError:
        return None
    return str(path)


async def run_check(spec: CheckSpec, cwd: Path, log_dir: Path | None = None) -> CheckResult:
    started = time.monotonic()
    if not spec.argv:
        # 실행기 밖에서 불려도 예외로 나머지 검사를 건너뛰지 않는다 (11회차 B)
        text = "실행 명령이 비어 있음"
        log_path = (
            await asyncio.to_thread(_write_log, log_dir, spec.name, text) if log_dir else None
        )
        return CheckResult(spec.name, False, None, False, True, 0, text, log_path)
    try:
        proc = await asyncio.create_subprocess_exec(
            *spec.argv,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,  # 시간 초과 시 손자 프로세스까지 정리하기 위함
            preexec_fn=die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 2회차)
        )
    except (OSError, ValueError) as exc:
        # 없는 경로뿐 아니라 실행 권한 없음 등 실행 자체가 안 되는 경우도 도구 없음이다.
        # 실행기가 예외로 죽지 않게 하고 로그 경로도 남긴다 (M3 교차 리뷰 A4).
        # 인자에 NUL 문자가 있으면 ValueError가 난다. 이것도 나머지 검사를 건너뛰게 하지
        # 않는다 (12회차 B)
        detail = exc.strerror if isinstance(exc, OSError) and exc.strerror else exc
        text = f"도구 실행 불가: {spec.argv[0]} ({type(exc).__name__}: {detail})"
        log_path = (
            await asyncio.to_thread(_write_log, log_dir, spec.name, text) if log_dir else None
        )
        return CheckResult(spec.name, False, None, False, True, 0, text, log_path)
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
    except asyncio.CancelledError:
        # 실행이 취소되어도 구현 코드를 돌리는 검사 프로세스를 감시 없이 남기지 않는다 (8회차 A)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        raise
    duration = int((time.monotonic() - started) * 1000)
    text = _tail(out)
    log_path: str | None = None
    if log_dir is not None:
        log_path = await asyncio.to_thread(_write_log, log_dir, spec.name, text)
    code = proc.returncode
    # 로그를 남겨야 하는데 못 남겼으면 증거가 없으므로 통과가 아니다 (AC-08.1)
    passed = (not timed_out) and code == 0 and (log_dir is None or log_path is not None)
    # 파이썬 모듈 도구가 없으면 일반 실패가 아니라 도구 없음이다 (M3 리뷰 지적).
    # 검사 출력에는 구현 코드의 출력도 섞이므로 문구만으로 판정하지 않는다 (3회차 A).
    if spec.module is not None:  # 실행기: 전용 종료 코드와 표식
        module_missing = code == _MISSING_EXIT and f"{_MISSING_MARK}{spec.module}" in text
    elif len(spec.argv) > 2 and spec.argv[1] == "-m":  # `python -m X`: 그 한 줄만 나온다
        lines = text.strip().splitlines()
        module_missing = (
            not passed and len(lines) == 1
            and lines[0].endswith(f"No module named {spec.argv[2]}")
        )  # fmt: skip
    else:
        module_missing = False
    return CheckResult(spec.name, passed, code, timed_out, module_missing, duration, text,
                       log_path)  # fmt: skip


VERSION_TIMEOUT_SEC = 60.0


async def _tool_version(spec: CheckSpec) -> str | None:
    """버전 문자열. 확인할 수 없으면 None (종료 코드가 0이 아니거나 출력이 비었을 때)."""
    if spec.version_argv is None:
        return None
    # 검사 대상 저장소의 파일이 버전 조회에 끼어들지 않게 빈 디렉터리에서 묻는다 (B6).
    # 임시 디렉터리 생성 실패(OSError)나 인자의 NUL 문자(ValueError)도 "버전 모름"이다.
    # 예외로 새면 나머지 검사와 결과 저장을 건너뛴다 (13회차 B, AC-09.2)
    try:
        with tempfile.TemporaryDirectory(prefix="agentflow-ver-") as neutral:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *spec.version_argv, cwd=neutral,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                    start_new_session=True,  # 시간 초과 시 자식까지 정리하기 위함 (11회차 A)
                    preexec_fn=die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 5회차)
                )  # fmt: skip
            except (OSError, ValueError):
                return None
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=VERSION_TIMEOUT_SEC)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                # 파이프를 물려받은 자식이 그룹을 벗어나 살아 있으면 wait()가 끝나지 않는다.
                # 기다림에도 한도를 둔다. 검증 회차가 여기서 멈추지 않게 한다 (14회차 B)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=10)
                return None
    except OSError:
        return None
    if proc.returncode != 0:
        return None  # 오류 메시지를 버전으로 저장하지 않는다 (B4)
    lines = out.decode(errors="replace").strip().splitlines()
    return lines[0][:200] if lines else None


# 검사 대상 저장소가 도구 모듈을 가로채지 못하게 하는 실행기 (M3 교차 리뷰 B6).
# `python -m pytest`는 현재 디렉터리를 모듈 경로 맨 앞에 넣으므로 저장소의 pytest.py가
# 진짜 pytest 대신 실행되어 게이트를 통과시킬 수 있었다. -I로 띄워 현재 디렉터리와
# PYTHON* 환경 변수를 뺀다. 그러면 도구는 설치된 위치에서만 찾아진다.
# 저장소 코드는 경로 맨 뒤에 붙여 import는 되지만 설치된 패키지를 덮지는 못한다.
_MISSING_EXIT = 127
_MISSING_MARK = "[agentflow-launcher] No module named "
_LAUNCHER = """\
import importlib.util, os, runpy, sys
m = sys.argv[1]
s = importlib.util.find_spec(m)  # -I라서 현재 디렉터리는 찾는 범위에 없다
if s is None:
    print("[agentflow-launcher] No module named " + m)
    sys.exit(127)
sys.argv = [s.origin or m, *sys.argv[2:]]
sys.path.append(os.getcwd())
runpy.run_module(m, run_name="__main__", alter_sys=True)
"""


def is_standard_tool_check(spec: CheckSpec) -> bool:
    """표준 검사 묶음의 같은 이름 검사와 명령, 인자, 버전 명령이 정확히 같은가.

    인자까지 비교한다. `pytest --version`이나 `ruff check --exit-zero`처럼 도구는 같아도
    아무것도 검사하지 않는 설정을 필수 검사로 인정하지 않는다 (4회차 A, B).
    """
    if not spec.argv:
        return False
    canon = {c.name: c for c in python_quality_checks(spec.argv[0])}.get(spec.name)
    return (
        canon is not None
        and spec.argv == canon.argv
        and spec.version_argv == canon.version_argv
        and spec.module == canon.module
    )


def python_module_check(
    name: str, python: str, module: str, args: Sequence[str], timeout_sec: float = 600.0
) -> CheckSpec:
    """설치된 파이썬 모듈 도구를 검사 대상에 가로채이지 않게 실행하는 검사."""
    return CheckSpec(
        name,
        [python, "-I", "-B", "-c", _LAUNCHER, module, *args],
        timeout_sec,
        [python, "-I", "-m", module, "--version"],
        module,
    )


def python_quality_checks(python: str, timeout_sec: float = 600.0) -> list[CheckSpec]:
    """대상 Python 저장소의 표준 검사 묶음: pytest, Ruff, Pyright, Bandit (AF-08, PRD §3.1).

    검사는 스냅샷 복사본에서 돌므로 캐시와 바이트코드를 남기지 않게 한다.
    """

    def mod(name: str, *args: str) -> CheckSpec:
        return python_module_check(name, python, name, args, timeout_sec)

    # 대상 코드를 실행하지 않는 정적 검사를 먼저, 대상 코드를 실행하는 pytest를 마지막에 둔다.
    # 검사마다 새 복사본을 쓰지만, 복사본 밖(같은 OS 사용자 설정 등)의 흔적이 같은 회차의
    # 다른 검사에 닿지 않게 하기 위함이다 (3회차 A, K25).
    return [
        # Ruff는 기본으로 .ignore, .gitignore를 따라 파일을 건너뛴다. 구현 에이전트가 허용 경로에
        # .ignore 하나를 넣으면 검사를 끌 수 있으므로 따르지 않는다 (17회차 A, D11)
        mod("ruff", "check", "--no-cache", "--no-respect-gitignore", "."),
        mod("pyright", "."),
        mod("bandit", "-q", "-r", ".", "-x", "./tests"),
        mod("pytest", "-q", "-p", "no:cacheprovider"),
    ]


async def run_checks(
    specs: Sequence[CheckSpec], cwd: Path, log_dir: Path | None = None
) -> list[CheckResult]:
    """모든 검사를 순서대로 실행한다. 앞 검사가 실패해도 나머지를 실행해 전체 상황을 남긴다."""
    if not specs:
        raise ValueError("검사 목록이 비어 있음: 검사 없이 통과시키지 않는다")
    results: list[CheckResult] = []
    for s in specs:
        result = await run_check(s, cwd, log_dir)
        if result.tool_missing:
            results.append(result)
            continue
        version = await _tool_version(s)
        if s.version_argv is not None and version is None:
            # 버전을 확인할 수 없으면 AC-08.1 증거가 빠진 것이다. 통과로 두지 않는다 (B4).
            note = "\n[agentflow] 도구 버전을 확인할 수 없음: 도구 없음으로 판정"
            result = dataclasses.replace(
                result,
                passed=False,
                tool_missing=True,
                version_missing=True,
                output_tail=result.output_tail + note,
            )
        results.append(dataclasses.replace(result, tool_version=version))
    return results
