"""외부 프로세스가 오케스트레이터보다 오래 살지 않게 한다 (AF-10 2회차 B).

에이전트 CLI와 검사는 시간 초과 때 손자까지 정리하려고 새 세션(`start_new_session`)으로 띄운다.
그 대가로 오케스트레이터가 SIGKILL로 죽으면 정리 코드가 돌지 않아 자식이 계속 산다. 재시작한
실행이 같은 작업을 다시 시작하면 두 에이전트가 같은 작업 공간에서 겹쳐 돈다.

Linux에서는 자식이 부모 사망 신호(PR_SET_PDEATHSIG)를 SIGKILL로 받게 한다. 다른 OS에서는
아무것도 하지 않는다 (알려진 이슈로 기록).
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
from collections.abc import Callable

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
