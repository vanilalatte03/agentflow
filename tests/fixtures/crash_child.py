"""SIGKILL 복구 시험용 자식 프로세스: 구현 에이전트 호출 도중 멈춰 있다가 부모가 강제 종료한다."""

import asyncio
import sys
from pathlib import Path

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.db import make_engine, make_session_factory
from agentflow.quality.checks import CheckSpec

# 검사 단계에는 도달하지 않는다. 빈 검사 목록은 설정에서 거절되므로 하나를 둔다 (11회차 B)
UNREACHED = CheckSpec("pytest", [sys.executable, "-c", "raise SystemExit(0)"], timeout_sec=30)


class HangingAdapter:
    name = "fake"
    is_fake_adapter = True

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


async def main(db: str, workdir: str) -> None:
    sf = make_session_factory(make_engine(Path(db)))
    hang = HangingAdapter()
    idle = FakeAdapter({})
    config = RunnerConfig(
        checks=[UNREACHED],
        workdir=Path(workdir),
        evidence_dir=Path(workdir) / "e",
        heartbeat_sec=0.2,
    )
    runner = TaskRunner(
        sf,
        {AgentRole.IMPLEMENTER: hang, AgentRole.REVIEWER_A: idle, AgentRole.REVIEWER_B: idle},
        config,
    )
    await runner.run_project(int(sys.argv[3]))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
