"""기준선 v2 독립 리뷰 3회차(docs/reviews/v2-AF-01-02-03-04-06-13/round3) 지적 회귀 테스트."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.fake import FakeAdapter
from agentflow.api.app import create_app
from agentflow.domain.models import AgentRole
from agentflow.domain.plan import TaskSpec
from agentflow.domain.states import TaskEvent
from agentflow.git.repo import GitError, WorktreeManager, run_git
from agentflow.orchestration.planning import (
    BaselineImmutableError,
    approve_baseline,
    create_baseline,
)
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, apply_event
from agentflow.persistence import db as db_module
from agentflow.persistence.db import schema_version
from agentflow.persistence.schema import Base, Baseline, Task
from agentflow.testing.factories import create_project_unchecked
from agentflow.testing.sample_repo import make_sample_repo
from conftest import PASSING_CHECK, requirement_specs, seed

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

OWNER = ["-c", "user.name=o", "-c", "user.email=o@x", "-c", "commit.gpgsign=false"]


# ------------------------------------------------- high (B): 기준선 버전 역행
def test_older_draft_cannot_be_approved_after_newer(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        pid = create_project_unchecked(s, "p", "/r").id
        v1 = create_baseline(s, pid, "v1", requirement_specs(1))
        v2 = create_baseline(s, pid, "v2", requirement_specs(2))
        approve_baseline(s, v2.id)
        with pytest.raises(BaselineImmutableError, match="새롭지 않아"):
            approve_baseline(s, v1.id)
        assert s.get_one(Baseline, v2.id).status == "approved"
        v1_id = v1.id
    # 저장 계층도 막는다
    with sf() as s, pytest.raises(IntegrityError, match="baseline_version_backward"):
        s.execute(text("UPDATE baselines SET status = 'approved' WHERE id = :b"), {"b": v1_id})


def test_older_draft_approve_via_api_is_409(sf: sessionmaker[Session], tmp_path: Path) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    (repo / "req.md").write_text("r")
    run_git(["add", "-A"], repo)
    run_git([*OWNER, "commit", "-q", "-m", "r"], repo)
    client = TestClient(create_app(sf))
    pid = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "req.md"}
    ).json()["id"]
    body = {"requirements": [{"external_id": "S-01", "description": "d"}]}
    b1 = client.post(f"/projects/{pid}/baselines", json=body).json()
    b2 = client.post(f"/projects/{pid}/baselines", json=body).json()
    assert client.post(f"/baselines/{b2['id']}/approve").status_code == 200
    res = client.post(f"/baselines/{b1['id']}/approve")
    assert res.status_code == 409
    assert client.get(f"/projects/{pid}/requirements").json()["baseline_version"] == 2


# ------------------------------------------------- medium (B): 스키마 지문에 트리거 포함
def test_fingerprint_includes_every_trigger() -> None:
    triggers = [d for t in Base.metadata.sorted_tables for d in db_module._ddl_listeners(t)]  # pyright: ignore[reportPrivateUsage]
    names = {str(d.statement).split("TRIGGER", 1)[1].split()[0] for d in triggers}
    assert {
        "trg_task_status_transition",
        "trg_requirements_immutable_update",
        "trg_baseline_status_transition",
        "trg_baseline_version_forward",
    } <= names


def test_fingerprint_changes_when_trigger_text_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """처음 구현은 트리거를 하나도 지문에 넣지 못했다. 트리거 문구가 바뀌면 지문이 바뀌어야 한다."""
    before = schema_version()
    ddl = db_module._ddl_listeners(Base.metadata.tables["tasks"])[0]  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(ddl, "statement", str(ddl.statement) + " -- changed")
    assert schema_version() != before


# ------------------------------------------------- medium (A, B): 원본 해시는 바이트 기준
@pytest.mark.parametrize("content", [b"line1\r\nline2\r\n", "한글".encode("cp949")])
def test_source_hash_uses_raw_bytes(
    sf: sessionmaker[Session], tmp_path: Path, content: bytes
) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    (repo / "req.md").write_bytes(content)
    run_git(["add", "-A"], repo)
    run_git([*OWNER, "commit", "-q", "-m", "r"], repo)
    client = TestClient(create_app(sf))
    pid = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "req.md"}
    ).json()["id"]
    res = client.post(
        f"/projects/{pid}/baselines",
        json={"requirements": [{"external_id": "S-01", "description": "d"}]},
    )
    assert res.status_code == 201  # CP949 문서도 500이 아니다
    assert res.json()["source_hash"] == hashlib.sha256(content).hexdigest()


# ------------------------------------------------- medium (A): 동시 무효화 경쟁에서 죽지 않음
async def test_run_task_on_task_that_left_ready_returns_quietly(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """_next_ready가 고른 뒤 다른 세션이 PENDING으로 돌렸어도 예외 없이 현재 상태를 돌려준다."""
    chain = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"])]
    seeded = seed(sf, tasks=chain, reqs=requirement_specs(2))
    fake = FakeAdapter({})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    roles = {AgentRole.IMPLEMENTER: fake, AgentRole.REVIEWER_A: fake, AgentRole.REVIEWER_B: fake}
    runner = TaskRunner(sf, roles, config)
    run_id = runner.start_run(seeded.project_id)
    claimed, won = runner._claim(run_id, seeded.task_ids["T-2"])  # pyright: ignore[reportPrivateUsage]
    assert claimed.value == "pending" and not won
    with sf.begin() as s:  # RETRY_WAIT이 아닌데 재시도 경로에 들어와도 예외 없음
        t1 = seeded.task_ids["T-1"]
        apply_event(s, None, t1, TaskEvent.START)
    assert runner._retry_or_block(run_id, t1).value == "running"  # pyright: ignore[reportPrivateUsage]
    with sf() as s:
        assert s.get_one(Task, t1).retry_count == 0
    assert fake.requests == []


# ------------------------------------------------- low: 입력 형식, 경로, 작업 공간 위치
def test_validation_errors_use_common_error_format(sf: sessionmaker[Session]) -> None:
    client = TestClient(create_app(sf))
    res = client.post("/projects", json={"name": "c", "repo_path": "", "requirements_path": "x"})
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_request"


def test_nul_in_path_is_rejected_not_500(sf: sessionmaker[Session], tmp_path: Path) -> None:
    client = TestClient(create_app(sf))
    res = client.post(
        "/projects",
        json={"name": "c", "repo_path": f"{tmp_path}\x00x", "requirements_path": "r.md"},
    )
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == "path_not_found"


def test_workspace_root_inside_repo_is_refused(tmp_path: Path) -> None:
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    with pytest.raises(GitError, match="대상 저장소 밖"):
        WorktreeManager(repo, repo / "runtime")
    with pytest.raises(GitError):
        WorktreeManager(repo, repo)
