"""SQLite 스키마 (PRD §8).

중요한 불변 조건은 애플리케이션 코드뿐 아니라 DB 제약으로도 강제한다.
코드에 버그가 있어도 DB가 마지막 방어선이 되게 하기 위함이다 (ADR-0007).

- 승인된 기준선의 요구사항 내용은 수정·삭제·추가 불가 (트리거, AC-02.2)
- 프로젝트당 승인된 기준선은 하나 (부분 고유 인덱스, AC-02.4)
- 같은 작업, 같은 역할의 활성 attempt는 하나 (부분 고유 인덱스, AC-10.3)
- 같은 작업, 같은 SHA의 통합은 한 번 (고유 제약, AC-10.4)
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DDL,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from agentflow.domain.states import TRANSITIONS, TaskStatus


def utcnow() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: list[str]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


BASELINE_STATUSES = ["draft", "approved", "superseded"]
REQUIREMENT_STATUSES = ["pending", "in_progress", "verified", "failed", "blocked"]
RUN_STATUSES = [
    "created",
    "running",
    "pausing",
    "paused",
    "stopping",
    "stopped",
    "completed",
    "blocked",
    "failed",
]
ATTEMPT_STATUSES = ["intent", "running", "succeeded", "failed"]
ACTIVE_ATTEMPT_STATUSES = ["intent", "running"]
INTEGRATION_STATES = ["intent", "integrated", "verified", "superseded"]
"""통합 마커 상태 (AC-10.4). intent: 통합 호출 전 기록, integrated: 통합 성공, verified: VERIFIED와
같은 트랜잭션에서 완료, superseded: 통합 뒤 선행 작업이 바뀌어 이 수정본으로는 끝낼 수 없음."""


class Base(DeclarativeBase):
    pass


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    repo_path: Mapped[str] = mapped_column(Text, unique=True)
    requirements_path: Mapped[str | None] = mapped_column(Text, default=None)
    integration_branch: Mapped[str] = mapped_column(String(200), default="agentflow/integration")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Baseline(Base):
    __tablename__ = "baselines"
    __table_args__ = (
        UniqueConstraint("project_id", "version"),
        CheckConstraint(_in("status", BASELINE_STATUSES), name="ck_baseline_status"),
        CheckConstraint("version >= 1", name="ck_baseline_version"),
        Index(
            "ux_one_approved_baseline_per_project",
            "project_id",
            unique=True,
            sqlite_where=text("status = 'approved'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    version: Mapped[int]
    source_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    approved_at: Mapped[datetime | None] = mapped_column(default=None)


class Requirement(Base):
    __tablename__ = "requirements"
    __table_args__ = (
        UniqueConstraint("baseline_id", "external_id"),
        CheckConstraint("weight > 0", name="ck_requirement_weight"),
        CheckConstraint(_in("status", REQUIREMENT_STATUSES), name="ck_requirement_status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    baseline_id: Mapped[int] = mapped_column(ForeignKey("baselines.id"))
    external_id: Mapped[str] = mapped_column(String(50))
    description: Mapped[str] = mapped_column(Text)
    acceptance_criteria_json: Mapped[str] = mapped_column(Text, default="[]")
    depends_on_json: Mapped[str] = mapped_column(Text, default="[]")
    weight: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="pending")


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("baseline_id", "key"),
        Index("ux_task_key_nocase", "baseline_id", func.lower(text("key")), unique=True),
        CheckConstraint(_in("status", [s.value for s in TaskStatus]), name="ck_task_status"),
        CheckConstraint("retry_count >= 0", name="ck_task_retry"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    baseline_id: Mapped[int] = mapped_column(ForeignKey("baselines.id"))
    key: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=TaskStatus.PENDING.value)
    retry_count: Mapped[int] = mapped_column(default=0)
    branch: Mapped[str | None] = mapped_column(default=None)
    worktree_path: Mapped[str | None] = mapped_column(default=None)
    base_sha: Mapped[str | None] = mapped_column(default=None)
    """작업 공간을 처음 만들 때의 기준 SHA. 메타 파일과 대조해 조작을 감지한다."""
    snapshot_sha: Mapped[str | None] = mapped_column(default=None)
    """현재 리뷰·검증 대상 스냅샷. 재시도마다 바뀐다."""
    verified_sha: Mapped[str | None] = mapped_column(default=None)
    blocked_reason: Mapped[str | None] = mapped_column(Text, default=None)
    owner_run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), default=None)
    """이 작업을 마지막으로 선점한 실행. 고아 판정에 쓴다 (AF-10)."""
    last_feedback_json: Mapped[str | None] = mapped_column(Text, default=None)
    """구현 에이전트에게 다음 시도에 줄 결함 목록. 실행이 끊겼다 재개돼도 유지된다 (AC-09.1)."""
    hold_reason: Mapped[str | None] = mapped_column(Text, default=None)
    """사람 확인 대기 (보안 차단 등). 있으면 상태와 무관하게 ready가 되지 않는다.
    연쇄 무효화로 pending이 되어도 유지되며, release_hold나 unblock_task로만 풀린다."""
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class TaskRequirement(Base):
    __tablename__ = "task_requirements"
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirements.id"), primary_key=True)


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    __table_args__ = (
        CheckConstraint("task_id != depends_on_task_id", name="ck_no_self_dependency"),
    )
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    depends_on_task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (CheckConstraint(_in("status", RUN_STATUSES), name="ck_run_status"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    status: Mapped[str] = mapped_column(String(20), default="created")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    stopped_at: Mapped[datetime | None] = mapped_column(default=None)
    heartbeat_at: Mapped[datetime | None] = mapped_column(default=None)
    """실행 루프가 살아 있는 동안 주기적으로 갱신한다. 끊기면 이 실행의 작업은 고아다."""
    config_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        CheckConstraint(_in("status", ATTEMPT_STATUSES), name="ck_attempt_status"),
        Index(
            "ux_one_active_attempt_per_task_role",
            "task_id",
            "role",
            unique=True,
            sqlite_where=text(_in("status", ACTIVE_ATTEMPT_STATUSES)),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_key: Mapped[str] = mapped_column(String(64), unique=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    role: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="intent")
    adapter: Mapped[str | None] = mapped_column(default=None)
    is_fake: Mapped[bool | None] = mapped_column(default=None)
    lease_until: Mapped[datetime | None] = mapped_column(default=None)
    heartbeat_at: Mapped[datetime | None] = mapped_column(default=None)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(default=None)
    exit_code: Mapped[int | None] = mapped_column(default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    usage_json: Mapped[str | None] = mapped_column(Text, default=None)
    """공급자가 준 사용량. 없으면 NULL(= unknown). 비용은 정가 환산 추정치다 (PRD §10)."""
    model: Mapped[str | None] = mapped_column(default=None)
    log_path: Mapped[str | None] = mapped_column(Text, default=None)
    pgid: Mapped[int | None] = mapped_column(default=None)
    """외부 프로세스 그룹 ID. 고아 복구가 남은 프로세스를 끝낼 때 쓴다 (AF-10 3회차)."""
    proc_start: Mapped[str | None] = mapped_column(String(32), default=None)
    """그룹 대표 프로세스의 시작 시각(커널 틱). PID 재사용 때 남의 프로세스를 끝내지 않게 한다."""


class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("attempts.id"), unique=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    role: Mapped[str] = mapped_column(String(20))
    expected_sha: Mapped[str] = mapped_column(String(64))
    commit_sha: Mapped[str | None] = mapped_column(String(64), default=None)
    verdict: Mapped[str | None] = mapped_column(String(30), default=None)
    findings_json: Mapped[str] = mapped_column(Text, default="[]")
    valid: Mapped[bool]
    invalid_reason: Mapped[str | None] = mapped_column(Text, default=None)
    is_fake: Mapped[bool]
    adapter: Mapped[str | None] = mapped_column(String(50), default=None)
    """리뷰를 만든 어댑터 (claude_code_cli, codex_cli, fake). 교차 모델 판정에 쓴다 (AC-07.5)."""
    model: Mapped[str | None] = mapped_column(String(100), default=None)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("requirements.id"))
    baseline_id: Mapped[int] = mapped_column(ForeignKey("baselines.id"))
    commit_sha: Mapped[str] = mapped_column(String(64))
    check_type: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20))
    exit_code: Mapped[int | None] = mapped_column(default=None)
    evidence_path: Mapped[str | None] = mapped_column(Text, default=None)
    tool_version: Mapped[str | None] = mapped_column(String(200), default=None)
    is_fake: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Integration(Base):
    """통합 마커. 재시작 후 같은 작업을 다시 통합하지 않도록 한다 (AC-10.4).

    외부 통합 호출 전에 intent로 기록하고(AC-10.1), 성공하면 integrated, VERIFIED 기록과 같은
    트랜잭션에서 verified로 바꾼다. 재시작한 실행은 integrated 마커를 보면 다시 구현, 통합하지 않고
    기록만 마치고, intent 마커를 보면 통합 여부를 알 수 없으므로 사람 확인으로 넘긴다.
    """

    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint("task_id", "commit_sha"),
        CheckConstraint(_in("state", INTEGRATION_STATES), name="ck_integration_state"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    commit_sha: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="intent")
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), default=None)
    is_fake: Mapped[bool] = mapped_column(default=True)
    """통합한 수정본의 증거가 Fake인가. 재시작 후 기록을 마칠 때 그대로 쓴다. 모르면 True."""
    dep_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    """선점 시점의 선행 작업 검증 SHA. 재시작 후 기록을 마칠 때 선행이 바뀌었는지 본다."""
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Event(Base):
    """단조 증가 ID를 가진 이벤트 로그. SSE 재연결(Last-Event-ID)에 쓴다 (PRD §8)."""

    __tablename__ = "events"
    __table_args__ = ({"sqlite_autoincrement": True},)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), default=None)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), default=None)
    event_type: Mapped[str] = mapped_column(String(50))
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


# 승인된 기준선의 요구사항 내용 불변 (AC-02.2). status 열은 검증 결과에 따라 바뀌므로 제외한다.
_NOT_DRAFT = "(SELECT status FROM baselines WHERE id = {ref}.baseline_id) != 'draft'"
_TRIGGERS = [
    f"""
    CREATE TRIGGER trg_requirements_immutable_update
    BEFORE UPDATE OF baseline_id, external_id, description, acceptance_criteria_json,
                     depends_on_json, weight ON requirements
    WHEN {_NOT_DRAFT.format(ref="OLD")}
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    f"""
    CREATE TRIGGER trg_requirements_immutable_delete
    BEFORE DELETE ON requirements
    WHEN {_NOT_DRAFT.format(ref="OLD")}
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    f"""
    CREATE TRIGGER trg_requirements_immutable_insert
    BEFORE INSERT ON requirements
    WHEN {_NOT_DRAFT.format(ref="NEW")}
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    """
    CREATE TRIGGER trg_requirements_no_move
    BEFORE UPDATE OF baseline_id ON requirements
    WHEN NEW.baseline_id != OLD.baseline_id
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    """
    CREATE TRIGGER trg_baseline_insert_draft
    BEFORE INSERT ON baselines
    WHEN NEW.status != 'draft'
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    """
    CREATE TRIGGER trg_baseline_status_transition
    BEFORE UPDATE OF status ON baselines
    WHEN NEW.status != OLD.status AND NOT (
        (OLD.status = 'draft' AND NEW.status = 'approved')
        OR (OLD.status = 'approved' AND NEW.status = 'superseded')
    )
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
    """
    CREATE TRIGGER trg_baseline_version_forward
    BEFORE UPDATE OF status ON baselines
    WHEN NEW.status = 'approved' AND OLD.status = 'draft' AND EXISTS (
        SELECT 1 FROM baselines b
        WHERE b.project_id = NEW.project_id AND b.status != 'draft' AND b.version >= NEW.version
    )
    BEGIN SELECT RAISE(ABORT, 'baseline_version_backward'); END;
    """,
    """
    CREATE TRIGGER trg_baseline_content_immutable
    BEFORE UPDATE OF project_id, version, source_hash ON baselines
    WHEN OLD.status != 'draft'
    BEGIN SELECT RAISE(ABORT, 'baseline_immutable'); END;
    """,
]

for _ddl in _TRIGGERS:
    event.listen(Requirement.__table__, "after_create", DDL(_ddl))


def _allowed_status_pairs() -> str:
    """상태 전이 표에서 (이전, 다음) 상태 쌍을 뽑아 SQL 조건으로 만든다.

    표가 바뀌면 트리거도 함께 바뀐다. 표와 트리거가 따로 놀 수 없게 하기 위함이다.
    """
    pairs = sorted({(src.value, dst.value) for (src, _evt), dst in TRANSITIONS.items()})
    return " OR ".join(f"(OLD.status = '{a}' AND NEW.status = '{b}')" for a, b in pairs)


# 작업 상태 전이 강제 (AC-04.3). 서비스 코드를 우회한 갱신도 표에 없는 전이면 거절한다 (ADR-0007).
_TASK_TRIGGERS = [
    f"""
    CREATE TRIGGER trg_task_status_transition
    BEFORE UPDATE OF status ON tasks
    WHEN NEW.status != OLD.status AND NOT ({_allowed_status_pairs()})
    BEGIN SELECT RAISE(ABORT, 'illegal_transition'); END;
    """,
    """
    CREATE TRIGGER trg_task_initial_status
    BEFORE INSERT ON tasks
    WHEN NEW.status != 'pending'
    BEGIN SELECT RAISE(ABORT, 'illegal_initial_status'); END;
    """,
]

for _ddl in _TASK_TRIGGERS:
    event.listen(Task.__table__, "after_create", DDL(_ddl))
