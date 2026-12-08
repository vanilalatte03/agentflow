"""프로젝트 등록 (AF-01).

등록 조건:
- 저장소 경로가 존재하고 Git 작업 트리여야 한다. 하위 디렉터리를 주면 최상위로 정규화한다.
- 요구사항 문서가 존재하는 파일이어야 한다.
- 경로는 심볼릭 링크를 해석해 저장한다. 같은 저장소의 중복 등록을 막기 위함이다 (AC-01.3).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentflow.git.repo import git_toplevel
from agentflow.persistence.schema import Project


class RegistrationErrorCode(StrEnum):
    PATH_NOT_FOUND = "path_not_found"
    NOT_A_GIT_REPOSITORY = "not_a_git_repository"
    REQUIREMENTS_NOT_FOUND = "requirements_not_found"
    DUPLICATE_PROJECT = "duplicate_project"


class RegistrationError(Exception):
    def __init__(self, code: RegistrationErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def register_project(
    session: Session, name: str, repo_path: str, requirements_path: str
) -> Project:
    raw = Path(repo_path).expanduser()
    if not raw.exists():
        raise RegistrationError(RegistrationErrorCode.PATH_NOT_FOUND, f"경로 없음: {repo_path}")
    top = git_toplevel(raw.resolve())
    if top is None:
        raise RegistrationError(
            RegistrationErrorCode.NOT_A_GIT_REPOSITORY, f"Git 저장소가 아님: {repo_path}"
        )
    req = Path(requirements_path).expanduser()
    if not req.is_absolute():
        req = top / req
    req = req.resolve()
    if not req.is_file():
        raise RegistrationError(
            RegistrationErrorCode.REQUIREMENTS_NOT_FOUND, f"요구사항 문서 없음: {requirements_path}"
        )
    existing = session.scalars(select(Project).where(Project.repo_path == str(top))).first()
    if existing is not None:
        raise RegistrationError(
            RegistrationErrorCode.DUPLICATE_PROJECT, f"이미 등록된 저장소 (project {existing.id})"
        )
    project = Project(name=name, repo_path=str(top), requirements_path=str(req))
    session.add(project)
    session.flush()
    return project
