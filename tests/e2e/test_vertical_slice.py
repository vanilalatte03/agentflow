"""M1 수직 슬라이스 E2E: FakeAdapter + 실제 SQLite + 실제 subprocess 검사.

외부 CLI는 쓰지 않는다. 모든 에이전트 결과는 is_fake=True이며,
그 때문에 진행률 분자(실제 검증)는 0으로 남아야 한다는 점도 함께 확인한다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.base import AgentAdapter
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
)
from agentflow.domain.plan import TaskSpec
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, invalidate_task
from agentflow.persistence.schema import (
    Attempt,
    Event,
    Integration,
    Requirement,
    Review,
    Run,
    Task,
    Verification,
)
from agentflow.quality.checks import CheckSpec
from agentflow.reporting.progress import compute_progress
from conftest import (
    HIGH_FINDING,
    PASSING_CHECK,
    PY,
    implementer_ok,
    requirement_specs,
    review,
    seed,
)

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


def make_runner(
    sf: sessionmaker[Session],
    tmp_path: Path,
    adapter: AgentAdapter,
    *,
    checks: list[CheckSpec] | None = None,
    max_fix_retries: int = 3,
    agent_timeout_sec: float = 30,
    integrator: Any = None,
) -> TaskRunner:
    config = RunnerConfig(
        checks=checks or [PASSING_CHECK],
        workdir=tmp_path,
        evidence_dir=tmp_path / "evidence",
        max_fix_retries=max_fix_retries,
        agent_timeout_sec=agent_timeout_sec,
        allow_unisolated=True,  # 이 파일은 작업 공간 없이 계산 규칙을 시험하는 스텁만 쓴다
    )
    adapters: Mapping[AgentRole, AgentAdapter] = {IMPL: adapter, A: adapter, B: adapter}
    return TaskRunner(sf, adapters, config, integrator)


def task_events(sf: sessionmaker[Session], task_id: int) -> list[str]:
    with sf() as s:
        return [
            json.loads(e.payload_json)["to"]
            for e in s.scalars(select(Event).where(Event.task_id == task_id).order_by(Event.id))
            if e.event_type.startswith("task_")
        ]


def get_task(sf: sessionmaker[Session], task_id: int) -> Task:
    with sf() as s:
        return s.get_one(Task, task_id)


# --------------------------------------------------------------------------- 성공 경로
async def test_happy_path_end_to_end(sf: sessionmaker[Session], tmp_path: Path) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    seen_attempt_status: list[str] = []

    def check_intent_written(req: AgentRequest) -> None:
        """외부 호출 시점에 attempt가 이미 DB에 커밋되어 있어야 한다 (AC-10.1)."""
        with sf() as s:
            a = s.scalars(
                select(Attempt).where(Attempt.task_id == tid, Attempt.role == req.role.value)
            ).one()
            seen_attempt_status.append(a.status)

    fake = FakeAdapter({IMPL: [implementer_ok(check_intent_written)], A: [review()], B: [review()]})
    run_id = await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)

    task = get_task(sf, tid)
    assert task.status == "verified"
    assert task.verified_sha == task.snapshot_sha
    assert task.retry_count == 0
    assert seen_attempt_status == ["running"]
    assert task_events(sf, tid) == [
        "ready",
        "running",
        "reviewing",
        "validating",
        "integrating",
        "verified",
    ]
    with sf() as s:
        attempts = list(s.scalars(select(Attempt).where(Attempt.task_id == tid)))
        assert sorted(a.role for a in attempts) == ["implementer", "reviewer_a", "reviewer_b"]
        assert all(a.status == "succeeded" and a.is_fake and a.ended_at for a in attempts)
        reviews = list(s.scalars(select(Review)))
        assert len(reviews) == 2
        assert all(r.valid and r.commit_sha == task.verified_sha for r in reviews)
        checks = list(
            s.scalars(select(Verification).where(Verification.check_type == "check:pytest"))
        )
        assert [c.status for c in checks] == ["passed"]
        assert checks[0].evidence_path and Path(checks[0].evidence_path).exists()
        assert s.scalars(select(Requirement.status)).one() == "verified"
        assert len(list(s.scalars(select(Integration)))) == 1
        assert s.get_one(Run, run_id).status == "completed"

        progress = compute_progress(s, seeded.project_id)
    # Fake 증거만 있으므로 실제 진행률은 0이고, Fake 수치는 따로 보인다 (AC-05.3, ADR-0008).
    assert progress.verified_weight == 0
    assert progress.fake_verified_weight == 1
    assert progress.display == "0.0% (0/1)"
    assert (progress.tasks_verified, progress.tasks_total) == (1, 1)


# --------------------------------------------------------------------------- 수정 루프
async def test_fix_loop_reruns_full_review_and_passes(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-09.1, AC-09.2, AC-07.2."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review()],
            B: [review("changes_requested", [HIGH_FINDING]), review()],
        }
    )
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)

    task = get_task(sf, tid)
    assert task.status == "verified"
    assert task.retry_count == 1
    # 수정 후 두 리뷰 모두 다시 실행 (부분 재검증 금지)
    assert (fake.calls(IMPL), fake.calls(A), fake.calls(B)) == (2, 2, 2)
    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert HIGH_FINDING["description"] not in impl_prompts[0]
    assert HIGH_FINDING["description"] in impl_prompts[1]  # 구조화된 피드백 전달
    # 리뷰어 입력에는 다른 리뷰 결과가 들어가지 않는다
    for r in fake.requests:
        if r.role in (A, B):
            assert HIGH_FINDING["description"] not in r.prompt
    # 같은 회차의 두 리뷰는 같은 입력(같은 스냅샷)을 받는다
    a_prompts = [r.prompt for r in fake.requests if r.role is A]
    b_prompts = [r.prompt for r in fake.requests if r.role is B]
    assert a_prompts == b_prompts
    assert a_prompts[0] != a_prompts[1]  # 재시도마다 새 스냅샷
    assert task_events(sf, tid) == [
        "ready",
        "running",
        "reviewing",
        "retry_wait",
        "ready",
        "running",
        "reviewing",
        "validating",
        "integrating",
        "verified",
    ]


async def test_retry_limit_exceeded_blocks(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-09.3, AC-13.2."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    fake = FakeAdapter(
        {IMPL: [implementer_ok()], A: [review()], B: [review("changes_requested", [HIGH_FINDING])]}
    )
    run_id = await make_runner(sf, tmp_path, fake, max_fix_retries=3).run_project(seeded.project_id)

    task = get_task(sf, tid)
    assert task.status == "blocked"
    assert task.retry_count == 3
    assert fake.calls(IMPL) == 4  # 최초 1회 + 수정 3회
    assert task.blocked_reason is not None and "한도" in task.blocked_reason
    with sf() as s:
        assert s.scalars(select(Requirement.status)).one() == "blocked"
        assert s.get_one(Run, run_id).status == "blocked"
        progress = compute_progress(s, seeded.project_id)
    assert (progress.verified_weight, progress.fake_verified_weight) == (0, 0)


# ------------------------------------------------------------------ 리뷰 무효 = 통과 아님
@pytest.mark.parametrize(
    ("reply_a", "reason_part"),
    [
        (FakeReply("this is not json"), "JSON 파싱 실패"),
        (review(sha="stale-sha"), "스냅샷 불일치"),
        (
            FakeReply(None, status=AgentResultStatus.ERROR, exit_code=1, error="crash"),
            "정상 종료되지 않음",
        ),
    ],
    ids=["parse_failure", "sha_mismatch", "reviewer_crash"],
)
async def test_invalid_review_never_passes(
    sf: sessionmaker[Session], tmp_path: Path, reply_a: Any, reason_part: str
) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [reply_a], B: [review()]})
    await make_runner(sf, tmp_path, fake, max_fix_retries=0).run_project(seeded.project_id)

    assert get_task(sf, tid).status == "blocked"
    assert "verified" not in task_events(sf, tid)
    with sf() as s:
        # 리뷰어 실행 오류나 무효 출력은 리뷰어만 한 번 더 시도한다 (구현 예산 미소모).
        a_reviews = list(
            s.scalars(select(Review).where(Review.role == "reviewer_a").order_by(Review.id))
        )
        a_review = a_reviews[-1]
    assert not a_review.valid
    assert a_review.invalid_reason is not None and reason_part in a_review.invalid_reason


# ------------------------------------------------------- 자동 검증 (실제 subprocess)
async def test_gate_failure_then_fix_with_real_subprocess(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-08.1 (부분): 실제 프로세스 종료 코드로 게이트가 실패하고, 수정 후 통과한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    marker = tmp_path / "fixed.txt"
    check = CheckSpec(
        "pytest",
        [
            PY,
            "-c",
            "import pathlib,sys; print('checking');"
            "sys.exit(0 if pathlib.Path('fixed.txt').exists() else 1)",
        ],
    )

    def fix_on_second_call(req: AgentRequest) -> None:
        if json.loads(req.prompt)["review_feedback"]:
            marker.write_text("ok")

    fake = FakeAdapter({IMPL: [implementer_ok(fix_on_second_call)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, fake, checks=[check]).run_project(seeded.project_id)

    assert get_task(sf, tid).status == "verified"
    with sf() as s:
        rows = list(
            s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:pytest")
                .order_by(Verification.id)
            )
        )
    assert [(r.status, r.exit_code) for r in rows] == [("failed", 1), ("passed", 0)]
    assert all(r.evidence_path and "checking" in Path(r.evidence_path).read_text() for r in rows)
    impl_second = [r for r in fake.requests if r.role is IMPL][1]
    assert "검사 실패: pytest" in impl_second.prompt


async def test_missing_tool_blocks_without_retry(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-08.3: 필수 도구가 없으면 실패. 재시도로 해결되지 않으므로 바로 blocked."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    checks = [CheckSpec("pyright", ["agentflow-definitely-missing-tool-xyz"])]
    await make_runner(sf, tmp_path, fake, checks=checks).run_project(seeded.project_id)

    task = get_task(sf, tid)
    assert task.status == "blocked"
    assert fake.calls(IMPL) == 1
    assert task.blocked_reason == "필수 검사 도구 없음"


async def test_gate_timeout_is_failure(sf: sessionmaker[Session], tmp_path: Path) -> None:
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    slow = CheckSpec("e2e", [PY, "-c", "import time; time.sleep(30)"], timeout_sec=0.3)
    await make_runner(sf, tmp_path, fake, checks=[slow], max_fix_retries=0).run_project(
        seeded.project_id
    )
    assert get_task(sf, seeded.task_ids["T-001"]).status == "blocked"
    with sf() as s:
        row = s.scalars(select(Verification).where(Verification.check_type == "check:e2e")).one()
    assert row.status == "failed"


# ------------------------------------------------------------ 에이전트 실패 분류
async def test_auth_blocked_agent_stops_immediately(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-05.5: 인증 만료·한도 초과는 blocked, 재시도하지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    fake = FakeAdapter(
        {
            IMPL: [FakeReply(None, status=AgentResultStatus.BLOCKED, error="usage limit reached")],
            A: [review()],
            B: [review()],
        }
    )
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    task = get_task(sf, tid)
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "usage limit" in task.blocked_reason
    assert (fake.calls(IMPL), fake.calls(A), fake.calls(B)) == (1, 0, 0)


async def test_reviewer_auth_blocked_blocks(sf: sessionmaker[Session], tmp_path: Path) -> None:
    seeded = seed(sf)
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review()],
            B: [FakeReply(None, status=AgentResultStatus.BLOCKED, error="not logged in")],
        }
    )
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    task = get_task(sf, seeded.task_ids["T-001"])
    assert task.status == "blocked"
    assert fake.calls(IMPL) == 1


async def test_invalid_implementer_output_is_retried(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    broken = FakeReply("{broken")
    fake = FakeAdapter({IMPL: [broken, implementer_ok()], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    task = get_task(sf, tid)
    assert task.status == "verified"
    assert task.retry_count == 1
    assert task_events(sf, tid)[:4] == ["ready", "running", "retry_wait", "ready"]


class SlowAdapter:
    name = "slow"

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(10)
        raise AssertionError("unreachable")


async def test_agent_timeout_recorded(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """AC-11.4 (부분): 에이전트 호출 타임아웃."""
    seeded = seed(sf)
    runner = make_runner(sf, tmp_path, SlowAdapter(), agent_timeout_sec=0.2, max_fix_retries=0)
    await runner.run_project(seeded.project_id)
    assert get_task(sf, seeded.task_ids["T-001"]).status == "blocked"
    with sf() as s:
        a = s.scalars(select(Attempt)).one()
    assert a.status == "failed"
    assert a.error is not None and "타임아웃" in a.error


# ---------------------------------------------------------------- DAG와 통합
async def test_dag_runs_in_dependency_order(sf: sessionmaker[Session], tmp_path: Path) -> None:
    tasks = [
        TaskSpec("T-2", "후속", ["R-02"], depends_on=["T-1"]),
        TaskSpec("T-1", "선행", ["R-01"]),
    ]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(2))
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    run_id = await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)

    order = [r.task_id for r in fake.requests if r.role is IMPL]
    assert order == ["T-1", "T-2"]
    with sf() as s:
        assert {t.status for t in s.scalars(select(Task))} == {"verified"}
        assert s.get_one(Run, run_id).status == "completed"
        progress = compute_progress(s, seeded.project_id)
    assert progress.fake_verified_weight == 2
    assert progress.verified_weight == 0


class CountingIntegrator:
    def __init__(self) -> None:
        self.calls = 0

    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        self.calls += 1
        return True


async def test_same_snapshot_is_not_integrated_twice(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-10.4 (부분): 같은 (작업, SHA)는 재실행되어도 다시 통합하지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]

    def same_sha(req: AgentRequest) -> FakeReply:
        return FakeReply({"task_id": req.task_id, "commit_sha": "fixed-sha", "summary": "s"})

    fake = FakeAdapter({IMPL: [same_sha], A: [review()], B: [review()]})
    integrator = CountingIntegrator()
    runner = make_runner(sf, tmp_path, fake, integrator=integrator)
    await runner.run_project(seeded.project_id)
    with sf.begin() as s:
        invalidate_task(s, tid, "재검증 시험")
    await runner.run_project(seeded.project_id)

    assert get_task(sf, tid).status == "verified"
    assert integrator.calls == 1
    with sf() as s:
        assert len(list(s.scalars(select(Integration)))) == 1


async def test_failed_integration_does_not_verify(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-12.2 (부분): 통합 실패 시 완료 처리하지 않는다."""

    class Failing:
        async def integrate(self, task_key: str, commit_sha: str) -> bool:
            return False

    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, fake, integrator=Failing(), max_fix_retries=1).run_project(
        seeded.project_id
    )
    tid = seeded.task_ids["T-001"]
    assert get_task(sf, tid).status == "blocked"
    assert "verified" not in task_events(sf, tid)
    with sf() as s:
        assert s.scalars(select(Integration)).first() is None


# ------------------------------------------------------------ 진행률 산정 로직
class NonFakeStubAdapter:
    """진행률 계산 로직만 시험하기 위한 테스트 스텁. is_fake=False를 돌려주지만 실제 모델이 아니다.
    작업 공간 없이 돌리므로 실행기는 그 증거를 Fake로 기록한다 (11회차 B).

    이 테스트의 결과는 '실제 에이전트가 동작했다'는 증거가 아니라,
    is_fake=False 증거가 분자에 들어가는 계산 규칙의 증거다.
    """

    name = "non-fake-stub"

    def __init__(self) -> None:
        self._inner = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})

    async def run(self, request: AgentRequest) -> AgentResult:
        out = await self._inner.run(request)
        return out.model_copy(update={"is_fake": False, "adapter": self.name})


async def test_progress_counts_non_fake_and_drops_on_invalidation(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-13.1, AC-13.4. 11회차 B (AC-08.1, 08.3): 작업 공간 없이 돈 실행의 증거는 구현과
    리뷰가 실제여도 Fake로 기록된다. 그래서 실제 진행률은 0이고, 같은 계산 규칙(분자 포함,
    무효화 시 제외)은 Fake 쪽 가중치로 확인한다."""
    tasks = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"])]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(3))
    await make_runner(sf, tmp_path, NonFakeStubAdapter()).run_project(seeded.project_id)
    with sf() as s:
        p = compute_progress(s, seeded.project_id)
    assert p.display == "0.0% (0/3)"  # 격리 없는 실행은 실제 증거가 아니다
    assert p.fake_verified_weight == 2  # R-03은 작업이 없어 미검증
    assert not p.is_complete
    with sf.begin() as s:
        invalidate_task(s, seeded.task_ids["T-1"], "증거 무효")
    with sf() as s:
        p = compute_progress(s, seeded.project_id)
    assert p.fake_verified_weight == 1 and p.display == "0.0% (0/3)"


async def test_cascade_invalidation_drops_progress(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """AC-03.4 (v2) + AC-13.4: 루트 무효화 시 하위 요구사항까지 진행률에서 빠진다."""
    tasks = [
        TaskSpec("T-1", "a", ["R-01"]),
        TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"]),
        TaskSpec("T-3", "c", ["R-03"], depends_on=["T-2"]),
    ]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(3))
    await make_runner(sf, tmp_path, NonFakeStubAdapter()).run_project(seeded.project_id)
    with sf() as s:
        p = compute_progress(s, seeded.project_id)
    # 격리 없는 실행의 증거는 Fake다 (11회차 B). 계산 규칙은 Fake 쪽 가중치로 본다
    assert (p.display, p.fake_verified_weight) == ("0.0% (0/3)", 3)
    with sf.begin() as s:
        invalidate_task(s, seeded.task_ids["T-1"], "루트 증거 무효")
    with sf() as s:
        p = compute_progress(s, seeded.project_id)
    assert (p.display, p.fake_verified_weight) == ("0.0% (0/3)", 0)


async def test_fake_reviews_make_evidence_fake_even_with_real_implementer(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """ADR-0008: 구현이 실제여도 리뷰 하나가 Fake면 그 증거는 Fake다."""
    seeded = seed(sf)
    real_impl = NonFakeStubAdapter()
    fake_reviews = FakeAdapter({A: [review()], B: [review()]})
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e", allow_unisolated=True
    )
    runner = TaskRunner(sf, {IMPL: real_impl, A: fake_reviews, B: fake_reviews}, config)
    await runner.run_project(seeded.project_id)
    with sf() as s:
        p = compute_progress(s, seeded.project_id)
        rows = list(s.scalars(select(Verification).where(Verification.check_type != "x")))
    assert (p.verified_weight, p.fake_verified_weight) == (0, 1)
    assert all(r.is_fake for r in rows)


def test_real_adapter_without_workspace_is_refused(
    tmp_path: Path, sf: sessionmaker[Session]
) -> None:
    """fail-closed (v2 리뷰 4회차): 실제 어댑터를 작업 공간 없이 쓰면 실행 자체를 거부한다."""
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    assert config.allowed_paths == []  # 기본값은 아무 경로도 허용하지 않는다
    stub = NonFakeStubAdapter()
    with pytest.raises(ValueError, match="작업 공간"):
        TaskRunner(sf, {IMPL: stub, A: stub, B: stub}, config)


@pytest.mark.parametrize(("b_name", "cross"), [("fake", False), ("other-provider", True)])
async def test_cross_model_flag_recorded(
    sf: sessionmaker[Session], tmp_path: Path, b_name: str, cross: bool
) -> None:
    """AC-07.5: 두 리뷰어의 어댑터와 교차 모델 여부를 기록한다."""
    seeded = seed(sf)
    impl_a = FakeAdapter({IMPL: [implementer_ok()], A: [review()]})
    rev_b = FakeAdapter({B: [review()]}, name=b_name)
    config = RunnerConfig(  # 이름만 다른 Fake라 격리 없는 실행을 명시적으로 허용
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e", allow_unisolated=True
    )
    runner = TaskRunner(sf, {IMPL: impl_a, A: impl_a, B: rev_b}, config)
    await runner.run_project(seeded.project_id)
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
        reviews = {r.role: r.adapter for r in s.scalars(select(Review))}
    payload = json.loads(ev.payload_json)
    assert payload["cross_model"] is cross
    assert payload["adapters"] == {"reviewer_a": "fake", "reviewer_b": b_name}
    assert reviews == {"reviewer_a": "fake", "reviewer_b": b_name}
