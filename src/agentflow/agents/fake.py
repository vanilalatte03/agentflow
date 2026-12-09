"""테스트용 FakeAdapter.

미리 정한 시나리오대로 응답한다. 모든 결과에 is_fake=True가 붙어
보고서와 대시보드에서 실제 모델 실행과 구분된다 (AC-05.3).
받은 요청은 전부 requests에 남겨 독립성 테스트(AC-07.2)에서 입력을 검사할 수 있게 한다.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agentflow.domain.models import AgentRequest, AgentResult, AgentResultStatus, AgentRole


@dataclass(frozen=True)
class FakeReply:
    """하나의 가짜 응답. output이 dict면 JSON으로 직렬화하고, str이면 원문 그대로 쓴다."""

    output: dict[str, Any] | str | None = None
    status: AgentResultStatus = AgentResultStatus.COMPLETED
    exit_code: int | None = 0
    error: str | None = None


ReplyFactory = Callable[[AgentRequest], FakeReply]
Script = Sequence[FakeReply | ReplyFactory]


@dataclass
class FakeAdapter:
    """역할별 응답 목록을 순서대로 돌려준다. 목록이 끝나면 마지막 응답을 반복한다."""

    scripts: dict[AgentRole, Script]
    name: str = "fake"
    is_fake_adapter: bool = True
    requests: list[AgentRequest] = field(default_factory=lambda: list[AgentRequest]())
    _calls: defaultdict[AgentRole, int] = field(default_factory=lambda: defaultdict(int))

    async def run(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        script = self.scripts.get(request.role)
        if not script:
            return AgentResult(
                status=AgentResultStatus.BLOCKED,
                raw_output=None,
                error=f"FakeAdapter에 {request.role.value} 시나리오가 없음",
                adapter=self.name,
                is_fake=True,
            )
        index = min(self._calls[request.role], len(script) - 1)
        self._calls[request.role] += 1
        entry = script[index]
        reply = entry if isinstance(entry, FakeReply) else entry(request)
        raw = reply.output if isinstance(reply.output, str | None) else json.dumps(reply.output)
        return AgentResult(
            status=reply.status,
            raw_output=raw,
            exit_code=reply.exit_code,
            error=reply.error,
            adapter=self.name,
            model="fake",
            is_fake=True,
        )

    def calls(self, role: AgentRole) -> int:
        return self._calls[role]
