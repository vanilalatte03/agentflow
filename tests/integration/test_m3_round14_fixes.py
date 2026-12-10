"""M3 교차 리뷰 14회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round14/response.md
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import only_task

import agentflow.orchestration.runner as runner_module
import agentflow.quality.checks as checks_module
from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt
from agentflow.quality.checks import CheckResult, CheckSpec, run_checks
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
FAILING_CHECK = CheckSpec("pytest", [PY, "-c", "raise SystemExit(1)"], timeout_sec=30)
MARK = "CLI-MARKER-KEY"


@dataclass
class WithUsage:
    """CLI 응답처럼 임의 문자열이 든 usage 키와 모델 값을 돌려주는 가짜 리뷰어.

    호출 전에 상대 리뷰어의 시도 행을 DB에서 읽어 둔다."""

    inner: FakeAdapter
    sf: sessionmaker[Session]
    delay: float = 0.0
    name: str = "fake"
    is_fake_adapter: bool = True
    seen: list[list[tuple[str | None, str | None]]] = field(
        default_factory=lambda: list[list[tuple[str | None, str | None]]]()
    )

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(self.delay)
        with self.sf() as s:
            rows = [a for a in s.scalars(select(Attempt)) if a.role == "reviewer_a"]
            self.seen.append([(a.usage_json, a.model) for a in rows])
        result = await self.inner.run(request)
        return result.model_copy(update={"usage": {MARK: 1}, "model": f"model-{MARK}"})


async def test_reviewer_usage_and_model_are_written_after_the_round(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """14회차 B(AC-07.2): 리뷰어 usage 키와 모델 값은 CLI 응답에서 온다. 상대 리뷰가 도는
    동안 DB에 쓰지 않고, 회차가 끝난 뒤에 쓴다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    a, b = WithUsage(fake, sf), WithUsage(fake, sf, delay=0.3)
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: a, B: b}, config).run_project(seeded.project_id)  # type: ignore[dict-item]
    assert b.seen and all(MARK not in str(row) for row in b.seen[0])
    with sf() as s:
        stored = {a.role: (a.usage_json, a.model) for a in s.scalars(select(Attempt))}
    assert MARK in str(stored["reviewer_a"]) and MARK in str(stored["reviewer_b"])


async def test_version_probe_timeout_does_not_hang_on_inherited_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """14회차 B(AC-08.1, AC-09.2): 버전 조회가 시간 초과되고 파이프를 물려받은 자식이 그룹을
    벗어나 살아 있어도 검증 회차가 멈추지 않는다."""
    monkeypatch.setattr(checks_module, "VERSION_TIMEOUT_SEC", 0.5)
    pid_file = tmp_path / "child.pid"
    script = (
        "import os, sys, time\n"
        "if os.fork() == 0:\n"
        "    os.setsid()\n"
        f"    open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "    time.sleep(40)\n"
        "    os._exit(0)\n"
        "time.sleep(40)\n"
    )
    hang = CheckSpec("e2e", PASSING_CHECK.argv, version_argv=[PY, "-c", script])
    try:
        results = await asyncio.wait_for(run_checks([hang, PASSING_CHECK], tmp_path), timeout=30)
    finally:
        # 그룹을 벗어난 자식은 시험이 직접 정리한다
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
        await asyncio.sleep(0.2)
    assert [r.name for r in results] == ["e2e", PASSING_CHECK.name]
    assert results[0].version_missing


async def test_review_non_blocking_findings_reach_feedback_when_only_checks_fail(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """14회차 B(AC-09.1): 두 리뷰가 통과하고 검사만 실패해도 리뷰의 비차단 결함을 넘긴다."""
    seeded = seed(sf)
    note = [{"severity": "low", "description": "리뷰 A의 참고 결함"}]
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review(findings=note)], B: [review()]})
    config = RunnerConfig(checks=[FAILING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          max_fix_retries=0)  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    feedback = only_task(sf).last_feedback_json
    assert feedback and "리뷰 A의 참고 결함" in feedback and "검사 실패" in feedback


async def test_exit_code_less_failure_survives_environment_error(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """14회차 B(AC-09.1): 종료 코드 없는 실패가 도구 없음(환경 오류)과 겹쳐도 피드백에 남는다."""

    async def mixed(specs: list[CheckSpec], *_a: Any) -> list[CheckResult]:
        return [
            CheckResult(s.name, False, None, True, False, 0, "멈춤")
            if s.name == "second"
            else CheckResult(s.name, False, None, False, True, 0, "도구 없음")
            for s in specs
        ]

    monkeypatch.setattr(runner_module, "run_checks", mixed)
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    second = CheckSpec("second", PASSING_CHECK.argv)
    config = RunnerConfig(checks=[PASSING_CHECK, second], workdir=tmp_path,
                          evidence_dir=tmp_path / "e", max_fix_retries=0)  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked"
    assert task.last_feedback_json and "second (종료 코드 없음)" in task.last_feedback_json
