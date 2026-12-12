"""외부 프로세스가 오케스트레이터보다 오래 살지 않게 한다 (AF-10 2회차 B).

에이전트 CLI와 검사는 시간 초과 때 손자까지 정리하려고 새 세션(`start_new_session`)으로 띄운다.
그 대가로 오케스트레이터가 SIGKILL로 죽으면 정리 코드가 돌지 않아 자식이 계속 산다. 재시작한
실행이 같은 작업을 다시 시작하면 두 에이전트가 같은 작업 공간에서 겹쳐 돈다.

Linux에서는 자식이 부모 사망 신호(PR_SET_PDEATHSIG)를 SIGKILL로 받게 한다. 다른 OS에서는
아무것도 하지 않는다 (알려진 이슈로 기록).

부모 사망 신호는 직계 자식에게만 걸리고, 부모가 죽지 않고 멈춘 경우(SIGSTOP 등)에는 오지 않는다.
그래서 에이전트를 띄우면 프로세스 그룹과 시작 시각을 attempt에 남기고, 고아 복구가 작업을
회수하기 전에 그 그룹 전체(손자 포함)를 끝낸다 (AF-10 3회차).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import sys
import time
from collections.abc import Callable, Generator
from contextvars import ContextVar

_PR_SET_PDEATHSIG = 1


def _die_with_parent(parent_pid: int) -> None:
    """fork 뒤 exec 전에 자식 안에서 돈다. 부모가 죽으면 커널이 이 프로세스에 SIGKILL을 보낸다."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    if os.getppid() != parent_pid:  # 설정 전에 부모가 이미 죽었다
        os._exit(1)


def die_with_parent_hook() -> Callable[[], None] | None:
    """`preexec_fn`에 넘길 함수. Linux가 아니면 None (기본 동작)."""
    if not sys.platform.startswith("linux"):
        return None
    parent = os.getpid()
    return lambda: _die_with_parent(parent)


_ON_SPAWN: ContextVar[Callable[[int], None] | None] = ContextVar("agentflow_on_spawn", default=None)


@contextlib.contextmanager
def on_spawn(callback: Callable[[int], None]) -> Generator[None]:
    """이 범위 안에서 어댑터가 띄운 프로세스의 PID를 callback으로 받는다."""
    token = _ON_SPAWN.set(callback)
    try:
        yield
    finally:
        _ON_SPAWN.reset(token)


def report_spawn(pid: int) -> None:
    """어댑터가 새 세션으로 프로세스를 띄운 직후 부른다. 기록 실패가 실행을 막지 않는다."""
    callback = _ON_SPAWN.get()
    if callback is not None:
        with contextlib.suppress(Exception):
            callback(pid)


def process_start(pid: int) -> str | None:
    """프로세스 시작 시각(부팅 뒤 커널 틱, /proc/<pid>/stat 22번째 값). 없으면 None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return None
    fields = stat[stat.rindex(")") + 2 :].split()  # 이름에 공백이나 괄호가 있어도 된다
    return fields[19] if len(fields) > 19 else None


def kill_group_if_same(pgid: int, start: str | None, wait_sec: float = 2.0) -> bool:
    """기록한 시작 시각과 같은 프로세스가 그룹을 이끌고 있으면 그룹 전체를 끝낸다.

    시작 시각이 다르거나 알 수 없으면 PID가 재사용된 것일 수 있어 건드리지 않는다.
    """
    if start is None or process_start(pgid) != start:
        return False
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline and process_start(pgid) == start and not _zombie(pgid):
        time.sleep(0.02)
    return True


def _zombie(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return True
    return stat[stat.rindex(")") + 2 :].split()[0] == "Z"
