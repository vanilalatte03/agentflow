"""프로젝트, 기준선, 작업 계획의 저장과 준비 상태 갱신 (AF-02, AF-03)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentflow.domain.plan import RequirementSpec, TaskSpec, find_cycle, validate_plan
from agentflow.domain.states import TaskEvent, TaskStatus, transition
from agentflow.persistence.schema import (
    Baseline,
    Event,
    Requirement,
    Task,
    TaskDependency,
    TaskRequirement,
    utcnow,
)


class BaselineImmutableError(Exception):
    """승인된 기준선을 바꾸려는 시도 (AC-02.2)."""


def create_baseline(
    session: Session,
    project_id: int,
    source_text: str | bytes,
    requirements: Sequence[RequirementSpec],
) -> Baseline:
    """새 draft 기준선을 만든다. 버전은 프로젝트 안에서 1씩 증가한다 (AC-02.3)."""
    if not requirements:
        raise ValueError("요구사항이 없는 기준선은 만들 수 없음")
    ids = [r.external_id for r in requirements]
    if len(set(ids)) != len(ids):
        raise ValueError("요구사항 ID 중복")
    for spec in requirements:
        unknown = set(spec.depends_on) - set(ids)
        if unknown:
            raise ValueError(f"{spec.external_id}: 기준선에 없는 의존 요구사항 {sorted(unknown)}")
    cycle = find_cycle({r.external_id: list(r.depends_on) for r in requirements})
    if cycle is not None:
        raise ValueError("요구사항 의존성 순환: " + " -> ".join(cycle))
    last = session.scalars(
        select(Baseline.version)
        .where(Baseline.project_id == project_id)
        .order_by(Baseline.version.desc())
    ).first()
    baseline = Baseline(
        project_id=project_id,
        version=(last or 0) + 1,
        source_hash=hashlib.sha256(
            source_text if isinstance(source_text, bytes) else source_text.encode()
        ).hexdigest(),
        status="draft",
    )
    session.add(baseline)
    session.flush()
    for spec in requirements:
        session.add(
            Requirement(
                baseline_id=baseline.id,
                external_id=spec.external_id,
                description=spec.description,
                acceptance_criteria_json=json.dumps(spec.acceptance_criteria, ensure_ascii=False),
                depends_on_json=json.dumps(spec.depends_on),
                weight=spec.weight,
            )
        )
    session.flush()
    return baseline


def approve_baseline(session: Session, baseline_id: int) -> Baseline:
    """draft 기준선을 승인한다. 이전에 승인된 기준선은 superseded가 된다."""
    baseline = session.get_one(Baseline, baseline_id)
    if baseline.status != "draft":
        raise BaselineImmutableError(f"기준선 {baseline_id}은(는) 이미 {baseline.status}")
    if (
        session.scalars(
            select(Requirement.id).where(Requirement.baseline_id == baseline_id)
        ).first()
        is None
    ):
        raise BaselineImmutableError("요구사항이 없는 기준선은 승인할 수 없음")
    newest = session.scalars(
        select(Baseline.version)
        .where(Baseline.project_id == baseline.project_id, Baseline.status != "draft")
        .order_by(Baseline.version.desc())
    ).first()
    if newest is not None and baseline.version <= newest:
        # 활성 기준선이 낮은 버전으로 되돌아가지 않게 한다 (AC-02.3, v2 리뷰 3회차)
        raise BaselineImmutableError(
            f"v{baseline.version}은(는) 이미 승인된 v{newest}보다 새롭지 않아 승인할 수 없음"
        )
    for old in session.scalars(
        select(Baseline).where(
            Baseline.project_id == baseline.project_id, Baseline.status == "approved"
        )
    ):
        old.status = "superseded"
    session.flush()
    baseline.status = "approved"
    baseline.approved_at = utcnow()
    session.flush()
    session.add(Event(event_type="baseline_approved", payload_json=json.dumps({"id": baseline_id})))
    return baseline


def update_requirement_description(session: Session, requirement_id: int, text: str) -> None:
    """서비스 계층 검사. DB 트리거는 이 검사를 우회하는 경로에 대한 두 번째 방어선이다."""
    req = session.get_one(Requirement, requirement_id)
    baseline = session.get_one(Baseline, req.baseline_id)
    if baseline.status != "draft":
        raise BaselineImmutableError(f"기준선 v{baseline.version}은(는) {baseline.status}")
    req.description = text
    session.flush()


def delete_requirement(session: Session, requirement_id: int) -> None:
    """draft 기준선의 요구사항만 지울 수 있다 (AC-02.2)."""
    req = session.get_one(Requirement, requirement_id)
    baseline = session.get_one(Baseline, req.baseline_id)
    if baseline.status != "draft":
        raise BaselineImmutableError(f"기준선 v{baseline.version}은(는) {baseline.status}")
    dependents = [
        r.external_id
        for r in session.scalars(select(Requirement).where(Requirement.baseline_id == baseline.id))
        if req.external_id in json.loads(r.depends_on_json)
    ]
    if dependents:
        # 의존이 끊긴 요구사항이 남지 않게 한다 (v2 리뷰 4회차)
        raise ValueError(f"{req.external_id}에 의존하는 요구사항이 있음: {dependents}")
    session.delete(req)
    session.flush()


def create_tasks(session: Session, baseline_id: int, specs: Sequence[TaskSpec]) -> list[Task]:
    """계획을 검증하고 저장한다. 승인된 기준선에만 작업을 만들 수 있다."""
    baseline = session.get_one(Baseline, baseline_id)
    if baseline.status != "approved":
        raise ValueError("승인되지 않은 기준선에는 작업을 만들 수 없음")
    reqs = {
        r.external_id: r
        for r in session.scalars(select(Requirement).where(Requirement.baseline_id == baseline_id))
    }
    validate_plan(specs, reqs.keys())
    tasks: dict[str, Task] = {}
    for spec in specs:
        task = Task(
            project_id=baseline.project_id, baseline_id=baseline_id, key=spec.key, title=spec.title
        )
        session.add(task)
        tasks[spec.key] = task
    session.flush()
    for spec in specs:
        for rid in spec.requirement_ids:
            session.add(TaskRequirement(task_id=tasks[spec.key].id, requirement_id=reqs[rid].id))
        for dep in spec.depends_on:
            session.add(
                TaskDependency(task_id=tasks[spec.key].id, depends_on_task_id=tasks[dep].id)
            )
    session.flush()
    refresh_readiness(session, baseline.project_id)
    return list(tasks.values())


def approved_baseline_id(session: Session, project_id: int) -> int | None:
    return session.scalars(
        select(Baseline.id).where(Baseline.project_id == project_id, Baseline.status == "approved")
    ).one_or_none()


def dependencies_verified(session: Session, task_id: int) -> bool:
    """선행 작업이 모두 VERIFIED인가 (AC-03.3)."""
    dep_ids = list(
        session.scalars(
            select(TaskDependency.depends_on_task_id).where(TaskDependency.task_id == task_id)
        )
    )
    if not dep_ids:
        return True
    statuses = session.scalars(select(Task.status).where(Task.id.in_(dep_ids)))
    return all(s == TaskStatus.VERIFIED.value for s in statuses)


def unblock_task(session: Session, task_id: int, reason: str) -> TaskStatus:
    """사람이 차단 원인을 해결한 뒤 BLOCKED에서 다시 진행시킨다.

    재시도 예산은 새로 준다 (사람의 판단이 개입했으므로). 선행 작업이 verified가 아니면
    refresh_readiness가 곧바로 PENDING으로 돌려보낸다 (리뷰 1회차 지적: UNBLOCK 경로의 의존성 우회).
    """
    task = session.get_one(Task, task_id)
    old = TaskStatus(task.status)
    task.status = transition(old, TaskEvent.UNBLOCK).value
    task.retry_count = 0
    task.blocked_reason = None
    task.hold_reason = None  # 사람이 직접 푼다
    session.add(
        Event(
            task_id=task_id,
            event_type="task_unblock",
            payload_json=json.dumps(
                {"from": old.value, "to": task.status, "reason": reason}, ensure_ascii=False
            ),
        )
    )
    session.flush()
    refresh_readiness(session, task.project_id)
    return TaskStatus(task.status)


def release_hold(session: Session, task_id: int, reason: str) -> TaskStatus:
    """사람이 보안 차단 원인을 확인한 뒤 hold를 푼다 (pending 상태에서 hold만 남은 경우)."""
    task = session.get_one(Task, task_id)
    if task.hold_reason is None:
        raise ValueError(f"작업 {task_id}에는 hold가 없음")
    previous = task.hold_reason
    task.hold_reason = None
    session.add(
        Event(
            task_id=task_id,
            event_type="task_hold_released",
            payload_json=json.dumps(
                {"reason": reason, "previous_hold": previous}, ensure_ascii=False
            ),
        )
    )
    session.flush()
    refresh_readiness(session, task.project_id)
    return TaskStatus(task.status)


def refresh_readiness(session: Session, project_id: int) -> None:
    """선행 작업이 모두 verified인 pending 작업은 ready로, 아닌 ready 작업은 pending으로.

    AC-03.3, AC-03.4. 승인된 기준선의 작업만 대상이다. 상태 변경은 반드시 transition()을 거친다.
    """
    baseline_id = approved_baseline_id(session, project_id)
    if baseline_id is None:
        return
    tasks = list(session.scalars(select(Task).where(Task.baseline_id == baseline_id)))
    status_by_id = {t.id: TaskStatus(t.status) for t in tasks}
    deps: dict[int, list[int]] = {t.id: [] for t in tasks}
    for d in session.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(list(deps)))):
        deps[d.task_id].append(d.depends_on_task_id)
    for t in tasks:
        all_verified = all(status_by_id[d] is TaskStatus.VERIFIED for d in deps[t.id])
        current = TaskStatus(t.status)
        event: TaskEvent | None = None
        if current is TaskStatus.PENDING and all_verified and t.hold_reason is None:
            event = TaskEvent.DEPENDENCIES_VERIFIED
        elif current is TaskStatus.READY and not all_verified:
            event = TaskEvent.DEPENDENCY_INVALIDATED
        if event is not None:
            t.status = transition(current, event).value
            session.add(
                Event(
                    task_id=t.id,
                    event_type=f"task_{event.value}",
                    payload_json=json.dumps({"from": current.value, "to": t.status}),
                )
            )
    session.flush()
