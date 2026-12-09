"""독립 리뷰 1회차(docs/reviews/M1-AF-03-04-13/round1) 지적에 대한 회귀 테스트.

각 테스트 docstring에 대응 지적을 적었다. 지적된 결함이 다시 생기면 실패해야 한다.
"""

from __future__ import annotations

import itertools
import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import PlanValidationError, RequirementSpec, TaskSpec, validate_plan
from agentflow.domain.states import TRANSITIONS, TaskEvent
from agentflow.orchestration import runner as runner_module
from agentflow.orchestration.planning import (
    approve_baseline,
    create_baseline,
    create_tasks,
    refresh_readiness,
    unblock_task,
)
from agentflow.orchestration.runner import (
    RunnerConfig,
    TaskRunner,
    apply_event,
    invalidate_task,
)
from agentflow.persistence.schema import Event, Requirement, Task, Verification
from agentflow.reporting.progress import compute_progress
from conftest import (
    PASSING_CHECK,
    PY,
    drive_to_verified,
    implementer_ok,
    requirement_specs,
    review,
    seed,
)

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
CHAIN = [TaskSpec("T-1", "선행", ["R-01"]), TaskSpec("T-2", "후속", ["R-02"], depends_on=["T-1"])]


def make_runner(sf: sessionmaker[Session], tmp_path: Path, fake: FakeAdapter) -> TaskRunner:
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "ev")
    return TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def statuses(sf: sessionmaker[Session]) -> dict[str, str]:
    with sf() as s:
        return {t.key: t.status for t in s.scalars(select(Task).order_by(Task.id))}


# ------------------------------------------------- high (A): 의존성 우회 경로 (AC-03.3)
async def test_prerequisite_invalidated_during_run_blocks_successor_verification(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """리뷰 A high: 후속 작업 실행 중 선행 작업이 무효화되면 후속 작업은 verified가 되면 안 된다."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    invalidated: list[bool] = []

    def invalidate_t1_once(req: AgentRequest) -> None:
        if req.task_id == "T-2" and not invalidated:
            invalidated.append(True)
            with sf.begin() as s:  # 다른 세션에서의 무효화를 흉내 낸다
                invalidate_task(s, t1, "동시 무효화 시험")

    fake = FakeAdapter({IMPL: [implementer_ok(invalidate_t1_once)], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)

    order = [r.task_id for r in fake.requests if r.role is IMPL]
    assert order == ["T-1", "T-2", "T-1", "T-2"]  # T-1을 다시 검증한 뒤에야 T-2 재실행
    with sf() as s:
        t2_events = [
            json.loads(e.payload_json)
            for e in s.scalars(select(Event).where(Event.task_id == t2).order_by(Event.id))
            if e.event_type.startswith("task_")
        ]
    path = [e["to"] for e in t2_events]
    # 기준선 v2 AC-03.4: 재시도(retry_wait)를 거치지 않고 곧바로 pending
    assert path[:7] == [
        "ready", "running", "reviewing", "validating", "integrating", "pending", "ready",
    ]  # fmt: skip
    assert any(e.get("reason") == "선행 작업 검증 상실" for e in t2_events)
    assert statuses(sf) == {"T-1": "verified", "T-2": "verified"}
    with sf() as s:
        assert s.get_one(Task, t2).retry_count == 0  # 후속 작업의 재시도 예산을 쓰지 않음


def test_unblock_with_unverified_prerequisite_goes_pending(sf: sessionmaker[Session]) -> None:
    """리뷰 A high: BLOCKED --UNBLOCK--> READY 경로도 선행 작업을 확인해야 한다."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
        apply_event(s, None, t2, TaskEvent.START)
        apply_event(s, None, t2, TaskEvent.ENVIRONMENT_ERROR)
        s.get_one(Task, t2).retry_count = 2
        # 연쇄 무효화를 거치지 않고 선행 작업만 VERIFIED에서 벗어난 상태를 만든다
        # (불일치 상태에서도 UNBLOCK 경로가 의존성을 확인하는지 보기 위함)
        apply_event(s, None, t1, TaskEvent.INVALIDATE)
        assert unblock_task(s, t2, "인증 갱신 완료").value == "pending"
        assert s.get_one(Task, t2).retry_count == 0
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
    assert statuses(sf)["T-2"] == "ready"


def test_invalidation_sends_blocked_and_retry_wait_descendants_to_pending(
    sf: sessionmaker[Session],
) -> None:
    """v2 리뷰 1회차 (B): 기준선 v2 AC-03.4는 '모든 후속 작업'을 pending으로 돌린다."""
    tasks = [
        TaskSpec("T-1", "a", ["R-01"]),
        TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"]),
        TaskSpec("T-3", "c", ["R-02"], depends_on=["T-1"]),
    ]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(2))
    t1, t2, t3 = (seeded.task_ids[k] for k in ("T-1", "T-2", "T-3"))
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
        for tid in (t2, t3):
            apply_event(s, None, tid, TaskEvent.START)
        apply_event(s, None, t2, TaskEvent.ENVIRONMENT_ERROR)  # BLOCKED
        s.get_one(Task, t2).blocked_reason = "인증 만료"
        apply_event(s, None, t3, TaskEvent.IMPLEMENTATION_FAILED)  # RETRY_WAIT
        s.get_one(Task, t3).retry_count = 1
        invalidated = invalidate_task(s, t1, "선행 무효")
    assert set(invalidated) == {t1, t2, t3}
    assert statuses(sf) == {"T-1": "ready", "T-2": "pending", "T-3": "pending"}
    with sf() as s:
        t2_event = s.scalars(
            select(Event).where(
                Event.task_id == t2, Event.event_type == "task_dependency_invalidated"
            )
        ).one()
        assert json.loads(t2_event.payload_json)["previous_blocked_reason"] == "인증 만료"
        # v2 리뷰 3회차: 전제가 바뀌었으므로 예산을 새로 준다. 이전 값은 이벤트에 남는다.
        assert s.get_one(Task, t3).retry_count == 0
        t3_event = s.scalars(
            select(Event).where(
                Event.task_id == t3, Event.event_type == "task_dependency_invalidated"
            )
        ).one()
        assert json.loads(t3_event.payload_json)["previous_retry_count"] == 1


async def test_retry_wait_with_lost_dependency_does_not_burn_budget(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """v2 리뷰 1회차 (A, B): 재시도 대기 중 선행이 무효화되면 예산 소모나 blocked 없이 pending."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]
    with sf.begin() as s:
        drive_to_verified(s, t1)
        refresh_readiness(s, seeded.project_id)
        apply_event(s, None, t2, TaskEvent.START)
        apply_event(s, None, t2, TaskEvent.IMPLEMENTATION_FAILED)
        s.get_one(Task, t2).retry_count = 3  # 한도에 닿은 상태
        apply_event(s, None, t1, TaskEvent.INVALIDATE)  # 연쇄 없이 선행만 무효
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    runner = make_runner(sf, tmp_path, fake)
    run_id = runner.start_run(seeded.project_id)
    assert (await runner.run_task(run_id, t2)).value == "pending"
    with sf() as s:
        task = s.get_one(Task, t2)
        assert (task.status, task.retry_count, task.blocked_reason) == ("pending", 3, None)
    assert fake.calls(IMPL) == 0


async def test_invalidation_during_integration_window_prevents_verified(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """v2 리뷰 1회차 (B, TOCTOU): 선행 재확인 뒤 통합 도중 무효화되어도 verified가 되지 않는다."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1 = seeded.task_ids["T-1"]

    class InvalidatingIntegrator:
        async def integrate(self, task_key: str, commit_sha: str) -> bool:
            if task_key == "T-2":
                with sf.begin() as s:
                    invalidate_task(s, t1, "통합 도중 무효화")
            return True

    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config, InvalidatingIntegrator())
    run_id = runner.start_run(seeded.project_id)
    assert (await runner.run_task(run_id, t1)).value == "verified"
    assert (await runner.run_task(run_id, seeded.task_ids["T-2"])).value == "pending"
    with sf() as s:
        rows = list(
            s.scalars(
                select(Verification).where(
                    Verification.task_id == seeded.task_ids["T-2"],
                    Verification.check_type == "task_verified",
                )
            )
        )
    assert rows == []


# ------------------------------------------------- high (B): 저장 계층의 전이 강제 (AC-04.3)
def test_db_rejects_illegal_transition_via_raw_sql(sf: sessionmaker[Session]) -> None:
    """리뷰 B high: 서비스 코드를 우회한 불법 전이도 저장 전에 거절된다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf() as s, pytest.raises(IntegrityError, match="illegal_transition"):
        s.execute(text("UPDATE tasks SET status = 'verified' WHERE id = :i"), {"i": tid})
    with sf() as s, pytest.raises(IntegrityError, match="illegal_transition"):
        s.get_one(Task, tid).status = "verified"
        s.flush()
    with sf.begin() as s:  # 합법 전이는 raw SQL이라도 허용
        s.execute(text("UPDATE tasks SET status = 'running' WHERE id = :i"), {"i": tid})
    with sf.begin() as s:  # status 외 열 갱신은 영향 없음
        s.execute(text("UPDATE tasks SET title = 'x' WHERE id = :i"), {"i": tid})


def test_db_rejects_non_pending_initial_status(sf: sessionmaker[Session]) -> None:
    seeded = seed(sf)
    with sf() as s, pytest.raises(IntegrityError, match="illegal_initial_status"):
        s.add(
            Task(
                project_id=seeded.project_id,
                baseline_id=seeded.baseline_id,
                key="X",
                title="x",
                status="verified",
            )
        )
        s.flush()


def test_trigger_pairs_match_transition_table(sf: sessionmaker[Session]) -> None:
    """트리거에 들어간 상태 쌍 = 전이 표에서 나온 상태 쌍. 표만 고치고 트리거를 잊는 일이 없게."""
    expected = {(a.value, b.value) for (a, _e), b in TRANSITIONS.items()}
    with sf() as s:
        sql = s.execute(
            text("SELECT sql FROM sqlite_master WHERE name = 'trg_task_status_transition'")
        ).scalar_one()
    import re

    found = set(re.findall(r"OLD\.status = '(\w+)' AND NEW\.status = '(\w+)'", sql))
    assert found == expected


# ------------------------------------------------- medium (A): verified 처리 원자성 (AC-04)
async def test_verified_write_is_atomic(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """리뷰 A medium: verified 처리 도중 실패하면 VERIFIED 상태도, 증거 행도 남지 않는다."""
    seeded = seed(sf)

    def boom(session: Session, task_id: int) -> None:
        raise RuntimeError("요구사항 동기화 도중 강제 실패")

    monkeypatch.setattr(runner_module, "sync_requirement_statuses", boom)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    with pytest.raises(RuntimeError, match="강제 실패"):
        await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    with sf() as s:
        task = s.get_one(Task, seeded.task_ids["T-001"])
        assert task.status == "integrating"
        assert task.verified_sha is None
        rows = s.scalars(select(Verification).where(Verification.check_type == "task_verified"))
        assert list(rows) == []


async def test_run_project_recovers_stale_readiness(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """리뷰 A medium: 준비 상태 갱신 전에 멈춘 경우에도 다음 실행이 이어서 진행한다."""
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["T-1"])  # refresh_readiness 없이 멈춘 상황
    assert statuses(sf)["T-2"] == "pending"
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    assert statuses(sf)["T-2"] == "verified"


# ------------------------------------------------- medium (A/B): 진행률 증거 판정 (AF-13)
def _task_verified_row(s: Session, task: Task, req: Requirement, *, fake: bool) -> None:
    s.add(
        Verification(
            task_id=task.id,
            requirement_id=req.id,
            baseline_id=req.baseline_id,
            commit_sha=task.verified_sha or "",
            check_type="task_verified",
            status="passed",
            is_fake=fake,
        )
    )


def test_requirement_with_partly_fake_evidence_is_not_real(sf: sessionmaker[Session]) -> None:
    """리뷰 A/B medium: 한 요구사항의 작업 중 하나라도 Fake 증거면 실제 진행률에 넣지 않는다."""
    tasks = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-01"])]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(1))
    with sf.begin() as s:
        req = s.scalars(select(Requirement)).one()
        t1, t2 = (s.get_one(Task, seeded.task_ids[k]) for k in ("T-1", "T-2"))
        drive_to_verified(s, t1.id, "sha-1")
        drive_to_verified(s, t2.id, "sha-2")
        _task_verified_row(s, t1, req, fake=True)
        _task_verified_row(s, t2, req, fake=False)  # 최신 행은 실제
        req.status = "verified"
        p = compute_progress(s, seeded.project_id)
    assert (p.verified_weight, p.fake_verified_weight) == (0, 1)


def test_stale_evidence_for_old_sha_is_ignored(sf: sessionmaker[Session]) -> None:
    """리뷰 A/B medium: 현재 verified_sha가 아닌 과거 SHA의 증거는 인정하지 않는다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        req = s.scalars(select(Requirement)).one()
        task = s.get_one(Task, tid)
        drive_to_verified(s, tid, "old-sha")
        _task_verified_row(s, task, req, fake=False)
        invalidate_task(s, tid, "무효")
        drive_to_verified(s, tid, "new-sha")  # 새 SHA로 다시 verified, 증거 행은 아직 없음
        req.status = "verified"
        p = compute_progress(s, seeded.project_id)
    assert (p.verified_weight, p.fake_verified_weight) == (0, 0)


def test_task_display_uses_floor(sf: sessionmaker[Session]) -> None:
    """리뷰 B low: 작업 완료율도 같은 내림 규칙."""
    tasks = [TaskSpec(f"T-{i}", "t", ["R-01"]) for i in range(3)]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(1))
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["T-0"])
        drive_to_verified(s, seeded.task_ids["T-1"])
        assert compute_progress(s, seeded.project_id).task_display == "66.6% (2/3)"


# ------------------------------------------------- medium (B): 새 프로세스 재시작 (AC-04.2)
_READER = """
import json, sys
from sqlalchemy import func, select
from agentflow.persistence.db import make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Event, Review, Run, Task, Verification
sf = make_session_factory(make_engine(sys.argv[1]))
with sf() as s:
    t = s.scalars(select(Task)).one()
    out = {"task": [t.status, t.retry_count, t.snapshot_sha, t.verified_sha],
           "counts": {m.__tablename__: s.scalar(select(func.count()).select_from(m))
                      for m in (Run, Attempt, Event, Review, Verification)},
           "max_event_id": s.scalar(select(func.max(Event.id)))}
print(json.dumps(out))
"""


async def test_full_history_restored_in_new_process(
    sf: sessionmaker[Session], tmp_path: Path, db_path: Path
) -> None:
    """리뷰 B medium: 별도 프로세스에서 DB를 열어 작업 상태와 실행 이력 전체가 같은지 확인한다."""
    seeded = seed(sf)
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review()],
            B: [review("changes_requested", [{"severity": "high", "description": "x"}]), review()],
        }
    )
    await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    sf.kw["bind"].dispose()

    proc = subprocess.run(  # noqa: S603 (고정 인자, 테스트 내부 스크립트)
        [PY, "-c", _READER, str(db_path)], capture_output=True, text=True, timeout=60, check=True
    )
    restored = json.loads(proc.stdout)
    with sf() as s:
        t = s.get_one(Task, seeded.task_ids["T-001"])
        assert restored["task"] == [t.status, t.retry_count, t.snapshot_sha, t.verified_sha]
    assert restored["task"][0] == "verified"
    assert restored["task"][1] == 1
    assert restored["counts"] == {
        "runs": 1,
        "attempts": 6,
        "events": restored["counts"]["events"],
        "reviews": 4,
        # 리뷰 결함이 있어도 모든 수정본에 검사를 실행한다 (AC-09.2): 검사 2회 + task_verified 1
        "verifications": 3,
    }
    assert restored["counts"]["events"] >= 12


# ------------------------------------------------- medium (A/B): 대체된 기준선의 작업
async def test_superseded_baseline_tasks_are_not_run(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """리뷰 A/B medium: 새 기준선 승인 후에는 이전 기준선의 작업을 실행하지 않는다."""
    seeded = seed(sf)
    with sf.begin() as s:
        b2 = create_baseline(s, seeded.project_id, "v2", requirement_specs(1))
        approve_baseline(s, b2.id)
        create_tasks(s, b2.id, [TaskSpec("T-001", "같은 키 재사용", ["R-01"])])
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    run_id = await make_runner(sf, tmp_path, fake).run_project(seeded.project_id)
    assert fake.calls(IMPL) == 1
    with sf() as s:
        old = s.get_one(Task, seeded.task_ids["T-001"])
        new = s.scalars(select(Task).where(Task.baseline_id == b2.id)).one()
        assert (old.status, new.status) == ("ready", "verified")
        from agentflow.persistence.schema import Run

        assert s.get_one(Run, run_id).status == "completed"


# ------------------------------------------------- low (A/B): 계획 검증 보강
@pytest.mark.parametrize(
    ("spec", "match"),
    [
        (TaskSpec("A", "a", ["R-01", "R-01"]), "요구사항 매핑 중복"),
        (TaskSpec("A", "a", ["R-01"], depends_on=["B", "B"]), "선행 작업 중복"),
    ],
)
def test_duplicate_entries_rejected_as_plan_error(spec: TaskSpec, match: str) -> None:
    with pytest.raises(PlanValidationError, match=match):
        validate_plan([spec, TaskSpec("B", "b", ["R-01"])], ["R-01"])


def test_cycle_path_follows_real_edges() -> None:
    from agentflow.domain.plan import find_cycle

    graph = {"A": ["C"], "B": ["A"], "C": ["B"], "D": ["A"]}
    cycle = find_cycle(graph)
    assert cycle is not None
    for src, dst in itertools.pairwise(cycle):
        assert dst in graph[src]


def test_successor_waits_for_all_predecessors(sf: sessionmaker[Session]) -> None:
    """리뷰 B low: 선행이 둘일 때 하나만 verified면 후속은 pending."""
    tasks = [
        TaskSpec("P1", "p1", ["R-01"]),
        TaskSpec("P2", "p2", ["R-01"]),
        TaskSpec("S", "s", ["R-02"], depends_on=["P1", "P2"]),
    ]
    seeded = seed(sf, tasks=tasks, reqs=requirement_specs(2))
    with sf.begin() as s:
        drive_to_verified(s, seeded.task_ids["P1"])
        refresh_readiness(s, seeded.project_id)
    assert statuses(sf)["S"] == "pending"
    with sf.begin() as s:
        p2 = seeded.task_ids["P2"]
        apply_event(s, None, p2, TaskEvent.START)
        apply_event(s, None, p2, TaskEvent.ENVIRONMENT_ERROR)  # 선행이 blocked
        refresh_readiness(s, seeded.project_id)
    assert statuses(sf)["S"] == "pending"


def test_requirement_spec_weight_default() -> None:
    assert RequirementSpec("R", "d").weight == 1
