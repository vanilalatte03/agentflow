"""기준선 v2 독립 리뷰 4회차(docs/reviews/v2-AF-01-02-03-04-06-13/round4) 지적 회귀 테스트."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.api.app import create_app
from agentflow.domain.states import IllegalTransitionError
from agentflow.git import repo as repo_module
from agentflow.git.repo import GitError, git_toplevel, run_git
from agentflow.orchestration.planning import (
    BaselineImmutableError,
    approve_baseline,
    create_baseline,
    refresh_readiness,
)
from agentflow.orchestration.projects import RegistrationError, register_project
from agentflow.orchestration.runner import invalidate_task
from agentflow.persistence.schema import Event, Requirement
from agentflow.reporting.progress import Progress, floor_percent_display
from agentflow.testing.factories import create_project_unchecked
from agentflow.testing.sample_repo import make_sample_repo
from conftest import drive_to_verified, requirement_specs, seed

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false


# ------------------------------------------------- 차단 사유 (A, AC-01.2): 경로 오류가 500
@pytest.mark.parametrize(
    "path",
    ["~agentflow-no-such-user-xyz/repo", "/" + "a" * 5000, "/tmp/" + "b" * 300 + "/x"],  # noqa: S108
)
def test_unreachable_paths_are_registration_errors(sf: sessionmaker[Session], path: str) -> None:
    with sf.begin() as s, pytest.raises(RegistrationError) as info:
        register_project(s, "c", path, "req.md")
    assert info.value.code.value == "path_not_found"
    client = TestClient(create_app(sf))
    res = client.post("/projects", json={"name": "c", "repo_path": path, "requirements_path": "r"})
    assert res.status_code == 400


def test_bad_requirements_path_is_registration_error(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    with sf.begin() as s, pytest.raises(RegistrationError) as info:
        register_project(s, "c", str(repo), "~agentflow-no-such-user-xyz/req.md")
    assert info.value.code.value == "requirements_not_found"


def test_git_timeout_becomes_git_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_a: object, **_k: object) -> object:
        raise subprocess.TimeoutExpired(cmd="git", timeout=120)

    monkeypatch.setattr(repo_module, "_run", hang)
    with pytest.raises(GitError, match="실행 실패"):
        run_git(["status"], tmp_path)
    assert git_toplevel(tmp_path) is None  # 등록에서는 not_a_git_repository(4xx)로 이어진다


# ------------------------------------------------- medium (B): AC-02.4 인덱스 자체를 시험
def test_partial_unique_index_blocks_second_approved_baseline(sf: sessionmaker[Session]) -> None:
    """트리거(삽입은 draft만, 버전 순서, 상태 전이)를 모두 통과하는 경로로
    두 번째 approved를 만든다.

    이 경로를 막는 것은 부분 고유 인덱스뿐이다. 기존 테스트는 approved 직접 삽입을 써서
    트리거가 먼저 막았기 때문에, 인덱스를 지워도 통과했다 (v2 리뷰 4회차 리뷰 B 지적).
    """
    with sf.begin() as s:
        pid = create_project_unchecked(s, "p", "/r").id
        v1 = create_baseline(s, pid, "v1", requirement_specs(1))
        v2 = create_baseline(s, pid, "v2", requirement_specs(1))
        approve_baseline(s, v1.id)
        v2_id = v2.id
    with sf() as s, pytest.raises(IntegrityError, match="UNIQUE"):
        # draft -> approved, 버전 2 > 1: 트리거는 모두 허용. v1을 superseded로 바꾸지 않았다.
        s.execute(text("UPDATE baselines SET status = 'approved' WHERE id = :b"), {"b": v2_id})


# ------------------------------------------------- medium (A): 분모 0
def test_empty_baseline_cannot_be_approved(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        pid = create_project_unchecked(s, "p", "/r").id
        b = create_baseline(s, pid, "v1", requirement_specs(1))
        rid = s.scalars(select(Requirement.id).where(Requirement.baseline_id == b.id)).one()
        s.delete(s.get_one(Requirement, rid))
        s.flush()
        with pytest.raises(BaselineImmutableError, match="요구사항이 없는"):
            approve_baseline(s, b.id)


def test_zero_denominator_is_not_complete_and_does_not_crash() -> None:
    assert floor_percent_display(0, 0) == "0.0%"
    p = Progress(
        baseline_version=1,
        total_weight=0,
        verified_weight=0,
        fake_verified_weight=0,
        total_requirements=0,
        verified_requirements=0,
        tasks_total=0,
        tasks_verified=0,
    )
    assert not p.is_complete
    assert p.display == "0.0% (0/0)"


# ------------------------------------------------- low (A): 의존 대상 삭제, 이중 무효화
def test_deleting_requirement_with_dependents_is_refused(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    (repo / "req.md").write_text("r")
    run_git(["add", "-A"], repo)
    run_git(["-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "-m", "r"], repo)
    client = TestClient(create_app(sf))
    pid = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "req.md"}
    ).json()["id"]
    body = {
        "requirements": [
            {"external_id": "A", "description": "a"},
            {"external_id": "B", "description": "b", "depends_on": ["A"]},
        ]
    }
    b = client.post(f"/projects/{pid}/baselines", json=body).json()
    with sf() as s:
        rid = s.scalars(
            select(Requirement.id).where(
                Requirement.baseline_id == b["id"], Requirement.external_id == "A"
            )
        ).one()
    res = client.delete(f"/requirements/{rid}")
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "has_dependents"


def test_double_invalidation_is_rejected_without_duplicate_events(
    sf: sessionmaker[Session],
) -> None:
    seeded = seed(sf)
    tid = seeded.task_ids["T-001"]
    with sf.begin() as s:
        drive_to_verified(s, tid)
        refresh_readiness(s, seeded.project_id)
    with sf.begin() as s:
        invalidate_task(s, tid, "첫 무효화")
    with sf.begin() as s, pytest.raises(IllegalTransitionError):
        invalidate_task(s, tid, "두 번째 무효화")
    with sf() as s:
        events = s.scalars(
            select(Event).where(Event.task_id == tid, Event.event_type == "task_invalidate")
        ).all()
    assert len(events) == 1
