"""FastAPI 앱.

API는 오래 걸리는 실행을 블로킹하지 않는다 (실행 API는 M4). 기본 바인딩은 127.0.0.1이다.
오류 응답은 {"code": ..., "message": ...} 형식으로 통일한다.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.domain.plan import RequirementSpec
from agentflow.orchestration.planning import (
    BaselineImmutableError,
    approve_baseline,
    approved_baseline_id,
    create_baseline,
    delete_requirement,
    update_requirement_description,
)
from agentflow.orchestration.projects import (
    RegistrationError,
    RegistrationErrorCode,
    register_project,
)
from agentflow.persistence.schema import Baseline, Project, Requirement
from agentflow.reporting.progress import NoApprovedBaselineError, compute_progress

DEFAULT_HOST = "127.0.0.1"


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    repo_path: str = Field(min_length=1)
    requirements_path: str = Field(min_length=1)


class ProjectOut(BaseModel):
    id: int
    name: str
    repo_path: str
    requirements_path: str | None
    integration_branch: str


class RequirementIn(BaseModel):
    external_id: str = Field(min_length=1, max_length=50)
    description: str
    acceptance_criteria: list[str] = Field(default_factory=lambda: list[str]())
    depends_on: list[str] = Field(default_factory=lambda: list[str]())
    weight: int = Field(default=1, gt=0)


class BaselineIn(BaseModel):
    source_text: str | None = None
    """생략하면 등록된 요구사항 문서의 내용을 원본으로 쓴다. 주면 그 문서와 같아야 한다."""
    requirements: list[RequirementIn] = Field(min_length=1)


class RequirementPatch(BaseModel):
    description: str


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _project_out(p: Project) -> ProjectOut:
    return ProjectOut(
        id=p.id,
        name=p.name,
        repo_path=p.repo_path,
        requirements_path=p.requirements_path,
        integration_branch=p.integration_branch,
    )


def _source_text(project: Project, given: str | None) -> str:
    """AC-02.3: source_hash는 등록된 요구사항 문서의 실제 내용으로 계산한다 (v2 리뷰 2회차 지적)."""
    if project.requirements_path is None:
        if given is None:
            raise _error(
                400, "source_required", "요구사항 문서가 등록되지 않아 source_text가 필요함"
            )
        return given
    try:
        actual = Path(project.requirements_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise _error(
            409, "requirements_unreadable", f"요구사항 문서를 읽을 수 없음: {exc}"
        ) from exc
    if given is not None and given != actual:
        raise _error(400, "source_mismatch", "source_text가 등록된 요구사항 문서와 다름")
    return actual


def create_app(sf: sessionmaker[Session]) -> FastAPI:
    app = FastAPI(title="AgentFlow", version="0.0.1")

    @app.post("/projects", status_code=201)
    def post_project(body: ProjectIn) -> ProjectOut:
        try:
            with sf.begin() as s:
                return _project_out(
                    register_project(s, body.name, body.repo_path, body.requirements_path)
                )
        except RegistrationError as exc:
            status = 409 if exc.code is RegistrationErrorCode.DUPLICATE_PROJECT else 400
            raise _error(status, exc.code.value, str(exc)) from exc

    @app.get("/projects/{project_id}")
    def get_project(project_id: int) -> ProjectOut:
        with sf() as s:
            project = s.get(Project, project_id)
            if project is None:
                raise _error(404, "not_found", f"project {project_id} 없음")
            return _project_out(project)

    @app.post("/projects/{project_id}/baselines", status_code=201)
    def post_baseline(project_id: int, body: BaselineIn) -> dict[str, Any]:
        with sf.begin() as s:
            project = s.get(Project, project_id)
            if project is None:
                raise _error(404, "not_found", f"project {project_id} 없음")
            source = _source_text(project, body.source_text)
            specs = [RequirementSpec(**r.model_dump()) for r in body.requirements]
            try:
                b = create_baseline(s, project_id, source, specs)
            except ValueError as exc:
                raise _error(400, "invalid_requirements", str(exc)) from exc
            except IntegrityError as exc:  # 동시 생성으로 버전이 겹친 경우, 중복 ID
                raise _error(409, "conflict", "기준선 버전 또는 요구사항 ID 충돌") from exc
            return {
                "id": b.id,
                "version": b.version,
                "status": b.status,
                "source_hash": b.source_hash,
            }

    @app.post("/baselines/{baseline_id}/approve")
    def post_approve(baseline_id: int) -> dict[str, Any]:
        """멱등: 이미 승인된 기준선을 다시 승인하면 같은 결과를 돌려준다."""
        with sf.begin() as s:
            b = s.get(Baseline, baseline_id)
            if b is None:
                raise _error(404, "not_found", f"baseline {baseline_id} 없음")
            if b.status == "approved":
                return {"id": b.id, "version": b.version, "status": b.status}
            try:
                b = approve_baseline(s, baseline_id)
            except BaselineImmutableError as exc:
                raise _error(409, "baseline_immutable", str(exc)) from exc
            except IntegrityError as exc:  # 동시 승인 경쟁
                raise _error(409, "conflict", "다른 기준선이 동시에 승인됨") from exc
            return {"id": b.id, "version": b.version, "status": b.status}

    @app.get("/projects/{project_id}/requirements")
    def get_requirements(project_id: int) -> dict[str, Any]:
        with sf() as s:
            bid = approved_baseline_id(s, project_id)
            if bid is None:
                raise _error(404, "no_approved_baseline", "승인된 기준선 없음")
            reqs = s.scalars(
                select(Requirement)
                .where(Requirement.baseline_id == bid)
                .order_by(Requirement.external_id)
            )
            return {
                "baseline_id": bid,
                "baseline_version": s.get_one(Baseline, bid).version,
                "requirements": [
                    {
                        "id": r.id,
                        "external_id": r.external_id,
                        "description": r.description,
                        "acceptance_criteria": json.loads(r.acceptance_criteria_json),
                        "depends_on": json.loads(r.depends_on_json),
                        "weight": r.weight,
                        "status": r.status,
                    }
                    for r in reqs
                ],
            }

    @app.patch("/requirements/{requirement_id}")
    def patch_requirement(requirement_id: int, body: RequirementPatch) -> dict[str, Any]:
        """AC-02.2 (API 계층): 승인된 기준선의 요구사항 수정은 409."""
        try:
            with sf.begin() as s:
                if s.get(Requirement, requirement_id) is None:
                    raise _error(404, "not_found", f"requirement {requirement_id} 없음")
                update_requirement_description(s, requirement_id, body.description)
                return {"id": requirement_id, "description": body.description}
        except BaselineImmutableError as exc:
            raise _error(409, "baseline_immutable", str(exc)) from exc

    @app.delete("/requirements/{requirement_id}", status_code=204)
    def delete_requirement_route(requirement_id: int) -> None:
        """AC-02.2 (API 계층): 승인된 기준선의 요구사항 삭제는 409."""
        try:
            with sf.begin() as s:
                if s.get(Requirement, requirement_id) is None:
                    raise _error(404, "not_found", f"requirement {requirement_id} 없음")
                delete_requirement(s, requirement_id)
        except BaselineImmutableError as exc:
            raise _error(409, "baseline_immutable", str(exc)) from exc

    @app.get("/projects/{project_id}/progress")
    def get_progress(project_id: int) -> dict[str, Any]:
        with sf() as s:
            try:
                p = compute_progress(s, project_id)
            except NoApprovedBaselineError as exc:
                raise _error(404, "no_approved_baseline", str(exc)) from exc
            return {
                "baseline_version": p.baseline_version,
                "display": p.display,
                "verified_weight": p.verified_weight,
                "total_weight": p.total_weight,
                "fake_verified_weight": p.fake_verified_weight,
                "task_display": p.task_display,
            }

    return app


def server_host() -> str:
    """기본은 127.0.0.1. 다른 주소는 환경 변수로 명시해야만 쓴다 (PRD §9.1)."""
    return os.environ.get("AGENTFLOW_HOST", DEFAULT_HOST)
