"""테스트 전용 생성 도구. 제품 코드에서 쓰지 않는다.

create_project_unchecked는 경로 검증(AF-01)을 건너뛴다. 실제 등록은
agentflow.orchestration.projects.register_project를 쓴다 (v2 리뷰 2회차 지적으로 이동).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from agentflow.persistence.schema import Project


def create_project_unchecked(session: Session, name: str, repo_path: str) -> Project:
    project = Project(name=name, repo_path=repo_path)
    session.add(project)
    session.flush()
    return project
