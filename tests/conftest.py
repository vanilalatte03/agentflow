"""공통 테스트 도구.

FakeAdapter 응답 생성기는 요청 내용을 읽어 응답을 만든다. 예를 들어 리뷰어 응답은
요청 프롬프트에 들어 있는 commit_sha를 그대로 돌려준다 (실제 리뷰어가 해야 할 일).
"""

from __future__ import annotations

import itertools
import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeReply
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.domain.states import TaskEvent
from agentflow.orchestration.planning import (
    approve_baseline,
    create_baseline,
    create_tasks,
)
from agentflow.orchestration.runner import apply_event
from agentflow.persistence.db import init_db, make_engine, make_session_factory
from agentflow.persistence.schema import Task
from agentflow.quality.checks import CheckSpec
from agentflow.testing.factories import create_project_unchecked

PY = sys.executable
PASSING_CHECK = CheckSpec("pytest", [PY, "-c", "raise SystemExit(0)"], timeout_sec=30)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "runtime" / "agentflow.db"


@pytest.fixture
def sf(db_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(db_path)
    init_db(engine)
    yield make_session_factory(engine)
    engine.dispose()


def requirement_specs(n: int = 2) -> list[RequirementSpec]:
    return [RequirementSpec(f"R-{i:02d}", f"요구사항 {i}", [f"AC-{i}.1"]) for i in range(1, n + 1)]


@dataclass(frozen=True)
class Seeded:
    project_id: int
    baseline_id: int
    task_ids: dict[str, int]


def seed(
    sf: sessionmaker[Session],
    tasks: list[TaskSpec] | None = None,
    reqs: list[RequirementSpec] | None = None,
    repo_path: str = "/tmp/fake-repo",  # noqa: S108 (DB에 저장될 문자열일 뿐 실제 경로 접근 없음)
) -> Seeded:
    reqs = reqs or requirement_specs(1)
    tasks = tasks or [TaskSpec("T-001", "첫 작업", [reqs[0].external_id])]
    with sf.begin() as s:
        project = create_project_unchecked(s, "demo", repo_path)
        baseline = create_baseline(s, project.id, "source", reqs)
        approve_baseline(s, baseline.id)
        created = create_tasks(s, baseline.id, tasks)
        return Seeded(project.id, baseline.id, {t.key: t.id for t in created})


def drive_to_verified(s: Session, task_id: int, sha: str = "sha") -> None:
    """READY 작업을 합법 전이만으로 VERIFIED까지 진행시킨다 (테스트 준비용).

    DB 트리거가 불법 전이를 거절하므로, 테스트도 상태를 직접 대입할 수 없다.
    """
    for event in (
        TaskEvent.START,
        TaskEvent.SNAPSHOT_CREATED,
        TaskEvent.REVIEWS_PASSED,
        TaskEvent.GATE_PASSED,
        TaskEvent.INTEGRATION_PASSED,
    ):
        apply_event(s, None, task_id, event)
    s.get_one(Task, task_id).verified_sha = sha
    s.flush()


# ---------------------------------------------------------------- fake replies
_sha_counter = itertools.count(1)


def implementer_ok(
    on_call: Callable[[AgentRequest], None] | None = None,
) -> Callable[[AgentRequest], FakeReply]:
    def reply(req: AgentRequest) -> FakeReply:
        if on_call is not None:
            on_call(req)
        sha = f"sha{next(_sha_counter):04d}"
        return FakeReply(
            {"task_id": req.task_id, "commit_sha": sha, "summary": "구현", "changed_files": []}
        )

    return reply


def prompt_sha(req: AgentRequest) -> str:
    return str(json.loads(req.prompt)["commit_sha"])


def review(
    verdict: str = "pass", findings: list[dict[str, Any]] | None = None, sha: str | None = None
) -> Callable[[AgentRequest], FakeReply]:
    def reply(req: AgentRequest) -> FakeReply:
        return FakeReply(
            {
                "role": req.role.value,
                "task_id": req.task_id,
                "commit_sha": sha or prompt_sha(req),
                "verdict": verdict,
                "findings": findings or [],
            }
        )

    return reply


HIGH_FINDING: dict[str, Any] = {
    "severity": "high",
    "requirement_id": "R-01",
    "description": "재시작 시 중복 실행 가능",
}

ALL_PASS: dict[AgentRole, Any] = {
    AgentRole.IMPLEMENTER: [implementer_ok()],
    AgentRole.REVIEWER_A: [review()],
    AgentRole.REVIEWER_B: [review()],
}
