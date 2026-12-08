"""영속화와 DB 제약. AC-02.2~4, AC-04.2, AC-04.4, AC-10.3."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.orchestration.planning import (
    BaselineImmutableError,
    approve_baseline,
    create_baseline,
    update_requirement_description,
)
from agentflow.persistence.db import init_db, make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Baseline, Requirement, Run, Task
from agentflow.testing.factories import create_project_unchecked
from conftest import requirement_specs, seed


def test_foreign_keys_are_enforced(sf: sessionmaker[Session]) -> None:
    """AC-04.4: SQLite FK는 기본으로 꺼져 있다. 실제로 켜져 있는지 위반 삽입으로 확인한다."""
    with sf() as s:
        assert s.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        s.add(Baseline(project_id=9999, version=1, source_hash="x"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_wal_mode_enabled(sf: sessionmaker[Session]) -> None:
    with sf() as s:
        assert s.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"


def test_requirement_fields_roundtrip(sf: sessionmaker[Session]) -> None:
    """AC-02.1: ID, 설명, 수용 기준, 의존성, 가중치를 저장하고 그대로 조회한다."""
    from agentflow.domain.plan import RequirementSpec

    spec = RequirementSpec("AF-03", "작업 계획", ["AC-03.1", "AC-03.2"], ["AF-02"], weight=2)
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b = create_baseline(s, p.id, "src", [RequirementSpec("AF-02", "기준선"), spec])
        bid = b.id
    with sf() as s:
        r = s.scalars(
            select(Requirement).where(
                Requirement.baseline_id == bid, Requirement.external_id == "AF-03"
            )
        ).one()
        assert (r.external_id, r.description, r.weight) == ("AF-03", "작업 계획", 2)
        assert r.acceptance_criteria_json == '["AC-03.1", "AC-03.2"]'
        assert r.depends_on_json == '["AF-02"]'


def test_service_rejects_change_after_approval(sf: sessionmaker[Session]) -> None:
    """AC-02.2 (서비스 계층)."""
    seeded = seed(sf)
    with sf.begin() as s:
        req_id = s.scalars(
            select(Requirement.id).where(Requirement.baseline_id == seeded.baseline_id)
        ).first()
        assert req_id is not None
        with pytest.raises(BaselineImmutableError):
            update_requirement_description(s, req_id, "바꿈")


def test_draft_can_be_edited(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b = create_baseline(s, p.id, "src", requirement_specs(1))
        rid = s.scalars(select(Requirement.id).where(Requirement.baseline_id == b.id)).one()
        update_requirement_description(s, rid, "수정됨")
        assert s.get_one(Requirement, rid).description == "수정됨"


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE requirements SET description = 'x'",
        "UPDATE requirements SET weight = 5",
        "UPDATE requirements SET acceptance_criteria_json = '[]'",
        "DELETE FROM requirements",
        "INSERT INTO requirements (baseline_id, external_id, description, "
        "acceptance_criteria_json, depends_on_json, weight, status) "
        "VALUES (:b, 'NEW', 'd', '[]', '[]', 1, 'pending')",
        "UPDATE baselines SET source_hash = 'tampered'",
    ],
)
def test_db_trigger_blocks_raw_sql_change_after_approval(
    sf: sessionmaker[Session], sql: str
) -> None:
    """AC-02.2 (저장 계층): 서비스 계층을 우회한 SQL도 DB가 거절한다."""
    seeded = seed(sf)
    with sf() as s, pytest.raises(IntegrityError, match="baseline_immutable"):
        s.execute(text(sql), {"b": seeded.baseline_id})


def test_requirement_status_can_still_change_after_approval(sf: sessionmaker[Session]) -> None:
    """검증 결과에 따른 status 변경은 허용되어야 한다 (트리거가 너무 넓지 않은지)."""
    seed(sf)
    with sf.begin() as s:
        s.execute(text("UPDATE requirements SET status = 'verified'"))


def test_one_approved_baseline_per_project(sf: sessionmaker[Session]) -> None:
    """AC-02.4: 승인 함수는 이전 기준선을 superseded로 바꾸고, DB도 둘째 approved를 거절한다."""
    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b1 = create_baseline(s, p.id, "v1", requirement_specs(1))
        approve_baseline(s, b1.id)
        b2 = create_baseline(s, p.id, "v2", requirement_specs(2))
        assert b2.version == 2
        approve_baseline(s, b2.id)
        assert s.get_one(Baseline, b1.id).status == "superseded"
        pid = p.id
    with sf() as s:
        s.add(Baseline(project_id=pid, version=3, source_hash="x", status="approved"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_source_hash_recorded(sf: sessionmaker[Session]) -> None:
    """AC-02.3."""
    import hashlib

    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b = create_baseline(s, p.id, "원본 문서", requirement_specs(1))
        assert b.source_hash == hashlib.sha256("원본 문서".encode()).hexdigest()


def test_only_one_active_attempt_per_task_role(sf: sessionmaker[Session]) -> None:
    """AC-10.3 (부분): 같은 작업·역할에 활성 attempt 두 번째 삽입은 DB 제약으로 실패한다."""
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        run = Run(project_id=seeded.project_id, status="running")
        s.add(run)
        s.flush()
        rid = run.id
        s.add(
            Attempt(attempt_key="a1", run_id=rid, task_id=tid, role="implementer", status="running")
        )
    with sf() as s:
        s.add(
            Attempt(attempt_key="a2", run_id=rid, task_id=tid, role="implementer", status="intent")
        )
        with pytest.raises(IntegrityError):
            s.flush()
    with sf.begin() as s:  # 다른 역할(리뷰어)은 동시에 활성일 수 있다
        s.add(
            Attempt(attempt_key="a3", run_id=rid, task_id=tid, role="reviewer_a", status="running")
        )
        s.add(
            Attempt(attempt_key="a4", run_id=rid, task_id=tid, role="reviewer_b", status="running")
        )
    with sf.begin() as s:  # 끝난 attempt 뒤에는 새 attempt 가능
        s.get_one(Attempt, 1).status = "failed"
        s.add(
            Attempt(attempt_key="a5", run_id=rid, task_id=tid, role="implementer", status="intent")
        )


def test_state_survives_restart(db_path: Path, sf: sessionmaker[Session]) -> None:
    """AC-04.2: 엔진을 완전히 닫고 새로 열어도 커밋된 상태가 그대로다."""
    seeded = seed(sf)
    with sf.begin() as s:
        s.get_one(Task, seeded.task_ids["T-001"]).status = "running"
    sf.kw["bind"].dispose()

    engine2 = make_engine(db_path)
    init_db(engine2)  # 이미 있는 테이블에 대해 아무것도 하지 않아야 한다
    sf2 = make_session_factory(engine2)
    with sf2() as s:
        assert s.get_one(Task, seeded.task_ids["T-001"]).status == "running"
        assert s.get_one(Baseline, seeded.baseline_id).status == "approved"
    engine2.dispose()


def test_uncommitted_change_is_not_restored(db_path: Path, sf: sessionmaker[Session]) -> None:
    seeded = seed(sf)
    s = sf()
    s.get_one(Task, seeded.task_ids["T-001"]).status = "running"
    s.flush()  # 커밋하지 않고 버림
    s.close()
    sf.kw["bind"].dispose()
    engine2 = make_engine(db_path)
    with make_session_factory(engine2)() as s2:
        assert s2.get_one(Task, seeded.task_ids["T-001"]).status == "ready"
    engine2.dispose()
