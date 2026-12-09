"""M3 교차 모델 리뷰 1회차(docs/reviews/M3-AF-05-07-08-09/round1) 지적 회귀 테스트."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_worktree import GOOD_IMPL, seed_sample, writes

from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.agents.redact import redact
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
)
from agentflow.git.repo import WorktreeManager, tree_hash
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Event, Task, Verification
from agentflow.quality.checks import CheckSpec, python_quality_checks, run_check
from agentflow.testing.sample_repo import ALLOWED_PATHS, make_sample_repo
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
ACCEPTANCE = CheckSpec("pytest", [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])


def ws_runner(
    sf: sessionmaker[Session], tmp_path: Path, adapters: dict[AgentRole, object], **kw: object
) -> tuple[TaskRunner, int]:
    repo = make_sample_repo(tmp_path / "textkit")
    config = RunnerConfig(
        checks=[ACCEPTANCE], workdir=tmp_path, evidence_dir=tmp_path / "ev",
        workspace=WorktreeManager(repo, tmp_path / "wt"), allowed_paths=ALLOWED_PATHS,
        required_checks=["pytest"], allow_reduced_checks=True, **kw,  # type: ignore[arg-type]
    )  # fmt: skip
    return TaskRunner(sf, adapters, config), seed_sample(sf, repo)  # type: ignore[arg-type]


# ------------------------------------------------------------- AF-07
def test_tree_hash_detects_mode_change(tmp_path: Path) -> None:
    f = tmp_path / "a.sh"
    f.write_text("echo\n")
    before = tree_hash(tmp_path)
    f.chmod(0o755)
    assert tree_hash(tmp_path) != before


async def test_each_reviewer_gets_its_own_copy(sf: sessionmaker[Session], tmp_path: Path) -> None:
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    dirs = {r.role: r.workdir for r in fake.requests if r.role is not IMPL}
    assert dirs[A] and dirs[B] and dirs[A] != dirs[B]


async def test_reviewer_error_retries_reviewer_only(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    crash = FakeReply(None, status=AgentResultStatus.ERROR, exit_code=1, error="transient")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [crash, review()]})
    seeded = seed(sf)
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, seeded.task_ids["T-001"])
    assert (task.status, task.retry_count) == ("verified", 0)
    assert (fake.calls(IMPL), fake.calls(B)) == (1, 2)


class RaisingAdapter:
    name = "fake"
    is_fake_adapter = True

    async def run(self, request: AgentRequest) -> AgentResult:
        raise PermissionError("시험: 프로세스 생성 실패")


class SlowReviewer:
    name = "fake"
    is_fake_adapter = True
    cancelled = False

    async def run(self, request: AgentRequest) -> AgentResult:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            SlowReviewer.cancelled = True
            raise
        raise AssertionError("unreachable")


async def test_reviewer_adapter_exception_blocks_without_crashing(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """어댑터 예외는 실행을 죽이지 않고 실행 오류가 된다. 재시도 후에도 실패하면 구현 예산을
    쓰지 않고 리뷰어 환경 실패로 차단한다 (M3 교차 리뷰 2회차 A, B).

    이전 기대(예외가 실행 밖으로 전파되어 다른 리뷰어 취소)는 2회차 지적으로 바뀌었다.
    TaskGroup 취소 경로는 test_cancelled_reviewer_attempt_is_not_left_running이 시험한다.
    """
    seeded = seed(sf)
    impl = FakeAdapter({IMPL: [implementer_ok()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: impl, A: RaisingAdapter(), B: impl}, config)  # type: ignore[dict-item]
    await runner.run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, seeded.task_ids["T-001"])
        checks = list(s.scalars(select(Verification)))
    assert (task.status, task.retry_count) == ("blocked", 0)
    assert task.blocked_reason and "리뷰 2회 실패" in task.blocked_reason
    assert "PermissionError" in task.blocked_reason
    assert checks, "차단 전에도 이 수정본의 검사는 실행한다 (AC-09.2)"
    assert impl.calls(IMPL) == 1


# ------------------------------------------------------------- AF-08
def test_missing_required_check_is_refused(sf: sessionmaker[Session], tmp_path: Path) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    config = RunnerConfig(checks=[ACCEPTANCE], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    fake = FakeAdapter({})
    with pytest.raises(ValueError, match="필수 검사 누락"):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)
    full = RunnerConfig(
        checks=python_quality_checks(sys.executable),
        workdir=tmp_path,
        evidence_dir=tmp_path / "e",
        workspace=WorktreeManager(repo, tmp_path / "wt"),
    )
    TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, full)  # 네 도구가 있으면 통과


async def test_check_timeout_kills_grandchildren(tmp_path: Path) -> None:
    script = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    )
    spec = CheckSpec("slow", [PY, "-c", script], timeout_sec=1)
    started = time.monotonic()
    result = await run_check(spec, tmp_path)
    assert result.timed_out and not result.passed
    # 프로세스 그룹 전체를 죽이면 곧바로 끝난다. 직계 자식만 죽이면 손자가 출력을 잡고 있어
    # 수집 대기 상한(10초)까지 기다리게 된다. 그 차이를 구별할 수 있게 기준을 좁힌다.
    assert time.monotonic() - started < 5


async def test_python_module_missing_is_tool_missing(tmp_path: Path) -> None:
    spec = CheckSpec("ghost", [PY, "-m", "agentflow_no_such_tool_xyz"])
    result = await run_check(spec, tmp_path)
    assert result.tool_missing and not result.passed


async def test_recheck_of_same_sha_keeps_previous_logs(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    run_id = runner.start_run(pid)
    with sf() as s:
        tid = s.scalars(select(Task.id)).one()
    from agentflow.orchestration.runner import invalidate_task

    await runner.run_task(run_id, tid)
    with sf.begin() as s:
        invalidate_task(s, tid, "같은 SHA 재검사")
    await runner.run_task(run_id, tid)  # 변경 없음 -> 구현 실패로 재시도, 다시 같은 내용
    with sf() as s:
        paths = [
            v.evidence_path
            for v in s.scalars(
                select(Verification).where(Verification.check_type == "check:pytest")
            )
        ]
    assert len(paths) == len(set(paths))  # 로그 경로가 겹치지 않는다


# ------------------------------------------------------------- AF-09
async def test_feedback_survives_runner_restart(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-09.1: 피드백은 DB에 남아, 다른 실행이 이어받아도 구현 에이전트에게 전달된다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    finding = {"severity": "high", "description": "앞뒤 하이픈 제거 누락"}

    class Crash(Exception):
        pass

    first = FakeAdapter({IMPL: [implementer_ok()],
                         A: [review()], B: [review("changes_requested", [finding])]})  # fmt: skip
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          run_lease_sec=0.5)  # fmt: skip
    runner = TaskRunner(sf, {IMPL: first, A: first, B: first}, config)
    real_prompt = runner._implementer_prompt  # pyright: ignore[reportPrivateUsage]
    calls: list[int] = []

    def crash_on_second(*args: Any) -> str:
        # 두 번째 구현 직전에 실행 루프가 죽는 상황. 어댑터 예외는 이제 실행 오류로
        # 바뀌므로(2회차 지적) 루프 자체의 예외로 흉내 낸다.
        calls.append(1)
        if len(calls) == 2:
            raise Crash("실행 루프가 죽는 상황")
        return real_prompt(*args)

    runner._implementer_prompt = crash_on_second  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await runner.run_project(seeded.project_id)
    with sf() as s:
        saved = s.get_one(Task, tid).last_feedback_json
    assert saved is not None and "앞뒤 하이픈" in saved

    await asyncio.sleep(0.7)
    second = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    await TaskRunner(sf, {IMPL: second, A: second, B: second}, config).run_project(
        seeded.project_id
    )
    prompt = json.loads(next(r.prompt for r in second.requests if r.role is IMPL))
    assert any("앞뒤 하이픈" in f["description"] for f in prompt["review_feedback"])
    with sf() as s:
        task = s.get_one(Task, tid)
        assert (task.status, task.last_feedback_json) == ("verified", None)


async def test_checks_run_even_when_reviews_request_changes(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-09.2: 리뷰에서 결함이 나온 수정본도 자동 검증을 실행하고, 결과를 함께 피드백한다."""
    wrong = {"textkit/slug.py": "def slugify(text: str) -> str:\n    return text\n"}
    finding = {"severity": "high", "description": "구현이 비어 있음"}
    fake = FakeAdapter(
        {
            IMPL: [writes(wrong), writes(GOOD_IMPL)],
            A: [review("changes_requested", [finding]), review()],
            B: [review()],
        }
    )
    runner, pid = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    with sf() as s:
        runs = [
            v.status
            for v in s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:pytest")
                .order_by(Verification.id)
            )
        ]
        ev = s.scalars(select(Event).where(Event.event_type == "task_changes_requested")).one()
    assert runs == ["failed", "passed"]  # 리뷰가 실패한 1회차에도 검사가 돌았다
    assert json.loads(ev.payload_json)["gate_failed"]
    second_prompt = [r.prompt for r in fake.requests if r.role is IMPL][1]
    assert "구현이 비어 있음" in second_prompt and "검사 실패: pytest" in second_prompt


# ------------------------------------------------------------- AF-05
async def test_invalid_output_marks_attempt_failed(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-05.2: 프로세스가 끝났어도 출력이 계약과 맞지 않으면 attempt는 실패로 기록된다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [FakeReply("{broken"), implementer_ok()], A: [review()],
                        B: [FakeReply("not json"), review()]})  # fmt: skip
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    with sf() as s:
        attempts = list(s.scalars(select(Attempt).order_by(Attempt.id)))
    failed = [(a.role, a.error) for a in attempts if a.status == "failed"]
    assert any(r == "implementer" and e and "출력 검증 실패" in e for r, e in failed)
    assert any(r == "reviewer_b" and e and "출력 검증 실패" in e for r, e in failed)


def test_json_secret_fields_are_redacted() -> None:
    text = '{"api_key": "abcd1234efgh", "access_token": "tok-zzzz-1111", "other": "keep"}'
    out = redact(text)
    assert "abcd1234efgh" not in out and "tok-zzzz-1111" not in out and '"keep"' in out


def test_claude_429_is_blocked() -> None:
    adapter = ClaudeCodeAdapter(executable=["claude"])
    envelope = json.dumps({"is_error": True, "subtype": "error", "result": "",
                           "api_error_status": 429})  # fmt: skip
    out = adapter._interpret(1, envelope, "", time.monotonic(), None, None)  # pyright: ignore[reportPrivateUsage]
    assert out.status is AgentResultStatus.BLOCKED


def test_real_adapter_named_fake_is_still_refused(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    class Impostor:
        name = "fake"  # 이름만 fake

        async def run(self, request: AgentRequest) -> AgentResult:
            raise AssertionError

    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    with pytest.raises(ValueError, match="작업 공간"):
        TaskRunner(sf, {IMPL: Impostor(), A: Impostor(), B: Impostor()}, config)  # type: ignore[dict-item]
