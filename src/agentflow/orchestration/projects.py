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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentflow.git.repo import git_toplevel
from agentflow.persistence.schema import Project


class RegistrationErrorCode(StrEnum):
    PATH_NOT_FOUND = "path_not_found"
    NOT_A_GIT_REPOSITORY = "not_a_git_repository"
    REQUIREMENTS_NOT_FOUND = "requirements_not_found"
    REQUIREMENTS_OUTSIDE_REPO = "requirements_outside_repo"
    DUPLICATE_PROJECT = "duplicate_project"


class RegistrationError(Exception):
    def __init__(self, code: RegistrationErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def register_project(
    session: Session, name: str, repo_path: str, requirements_path: str
) -> Project:
    if not repo_path.strip():
        raise RegistrationError(RegistrationErrorCode.PATH_NOT_FOUND, "경로가 비어 있음")
    if "\0" in repo_path or "\0" in requirements_path:
        raise RegistrationError(RegistrationErrorCode.PATH_NOT_FOUND, "경로에 NUL 문자가 있음")
    try:
        raw = Path(repo_path).expanduser().resolve()
        exists = raw.is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        # 없는 사용자의 홈(~x), 권한 없음, 너무 긴 경로 등도 구분된 4xx로 (v2 리뷰 4회차)
        raise RegistrationError(
            RegistrationErrorCode.PATH_NOT_FOUND, f"경로에 접근할 수 없음: {exc}"
        ) from exc
    if not exists:
        raise RegistrationError(RegistrationErrorCode.PATH_NOT_FOUND, f"경로 없음: {repo_path}")
    top = git_toplevel(raw)
    if top is None:
        raise RegistrationError(
            RegistrationErrorCode.NOT_A_GIT_REPOSITORY, f"Git 저장소가 아님: {repo_path}"
        )
    try:
        req = Path(requirements_path).expanduser()
        if not req.is_absolute():
            req = top / req
        req = req.resolve()
        req_is_file = req.is_file()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RegistrationError(
            RegistrationErrorCode.REQUIREMENTS_NOT_FOUND, f"요구사항 문서에 접근할 수 없음: {exc}"
        ) from exc
    if not req.is_relative_to(top):
        raise RegistrationError(
            RegistrationErrorCode.REQUIREMENTS_OUTSIDE_REPO,
            f"요구사항 문서는 저장소 안에 있어야 함: {requirements_path}",
        )
    if not req_is_file:
        raise RegistrationError(
            RegistrationErrorCode.REQUIREMENTS_NOT_FOUND, f"요구사항 문서 없음: {requirements_path}"
        )
    existing = find_project_by_path(session, top)
    if existing is not None:
        raise RegistrationError(
            RegistrationErrorCode.DUPLICATE_PROJECT, f"이미 등록된 저장소 (project {existing.id})"
        )
    project = Project(name=name, repo_path=str(top), requirements_path=str(req))
    try:
        with session.begin_nested():  # 동시 등록 경쟁에서 진 쪽도 409로 끝나게 한다
            session.add(project)
            session.flush()
    except IntegrityError as exc:
        raise RegistrationError(
            RegistrationErrorCode.DUPLICATE_PROJECT, "이미 등록된 저장소 (동시 등록)"
        ) from exc
    return project


def find_project_by_path(session: Session, top: Path) -> Project | None:
    return session.scalars(select(Project).where(Project.repo_path == str(top))).first()
