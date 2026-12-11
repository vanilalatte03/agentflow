"""AC-10.5 시험용 자식 프로세스: 지정한 지점에서 멈춰 있다가 부모가 SIGKILL로 죽인다.

지점:
- implementer: 구현 에이전트 호출 중
- review: 구현이 끝나고 리뷰어 A 호출 중 (리뷰어 B는 이미 끝났을 수 있다)
- check: 리뷰가 끝나고 검사 실행 중
- integrating: 통합 의도를 기록한 뒤 외부 통합 호출 중
- integrated: 통합을 마치고 VERIFIED 기록 직전

인자: DB 경로, 작업 폴더, 프로젝트 ID, 지점.
"""

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.db import make_engine, make_session_factory
from agentflow.quality.checks import CheckSpec

# 부모(이 프로세스)가 죽으면 스스로 끝나는 검사. 고아 프로세스를 남기지 않는다
# 시작하면 작업 폴더에 check-started를 남긴다 (부모가 이 지점 도달을 확인한다)
WAIT_FOR_PARENT = (
    "import os, sys, time\n"
    "open(os.path.join(sys.argv[1], 'check-started'), 'w').close()\n"
    "p = os.getppid()\n"
    "while os.getppid() == p:\n"
    "    time.sleep(0.1)\n"
)
QUICK = [sys.executable, "-c", "raise SystemExit(0)"]


class Hang:
    name = "fake"
    is_fake_adapter = True

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


class HangingIntegrator:
    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        await asyncio.sleep(3600)
        return True


class FreezeBeforeVerified(TaskRunner):
    def _mark_verified(self, *args: Any, **kwargs: Any) -> Any:
        time.sleep(3600)  # 이벤트 루프째 멈춘다. heartbeat도 멈춘다
        raise AssertionError("unreachable")


def impl(req: AgentRequest) -> FakeReply:
    return FakeReply(
        {"task_id": req.task_id, "commit_sha": "crash-sha", "summary": "구현", "changed_files": []}
    )


def ok_review(req: AgentRequest) -> FakeReply:
    import json

    return FakeReply(
        {
            "role": req.role.value,
            "task_id": req.task_id,
            "commit_sha": json.loads(req.prompt)["commit_sha"],
            "verdict": "pass",
            "findings": [],
        }
    )


async def main(db: str, workdir: str, project_id: int, point: str) -> None:
    sf = make_session_factory(make_engine(Path(db)))
    fake = FakeAdapter({AgentRole.IMPLEMENTER: [impl], AgentRole.REVIEWER_A: [ok_review],
                        AgentRole.REVIEWER_B: [ok_review]})  # fmt: skip
    adapters: dict[AgentRole, Any] = {r: fake for r in AgentRole if r is not AgentRole.PLANNER}
    if point == "implementer":
        adapters[AgentRole.IMPLEMENTER] = Hang()
    if point == "review":
        adapters[AgentRole.REVIEWER_A] = Hang()
    check = [sys.executable, "-c", WAIT_FOR_PARENT, workdir] if point == "check" else QUICK
    config = RunnerConfig(
        checks=[CheckSpec("pytest", check, timeout_sec=3600)],
        workdir=Path(workdir),
        evidence_dir=Path(workdir) / "e",
        heartbeat_sec=0.2,
    )
    integrator = HangingIntegrator() if point == "integrating" else None
    cls = FreezeBeforeVerified if point == "integrated" else TaskRunner
    runner = cls(sf, adapters, config, integrator)
    await runner.run_project(project_id)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]))
