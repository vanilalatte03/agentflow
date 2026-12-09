"""기준선 v2 독립 리뷰 1회차(docs/reviews/v2-AF-01-02-03-04-06-13/round1) 지적 회귀 테스트."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from test_worktree import GOOD_IMPL, make_runner, seed_sample, writes

from agentflow.agents.fake import FakeAdapter
from agentflow.api.app import create_app
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.domain.plan import PlanValidationError, TaskSpec, validate_plan
from agentflow.git.repo import GitError, WorktreeManager, disallowed_paths, run_git
from agentflow.orchestration import projects as projects_module
from agentflow.orchestration.planning import approve_baseline, create_baseline
from agentflow.orchestration.projects import RegistrationError, register_project
from agentflow.persistence.schema import Task, Verification
from agentflow.testing.sample_repo import ALLOWED_PATHS, make_sample_repo
from conftest import review

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
ACCEPTANCE = "tests/acceptance/test_slugify_acceptance.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit")


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


# ------------------------------------------------- high (A, B): 이름 변경으로 경로 검사 우회
def test_rename_out_of_protected_path_is_reported(repo: Path, manager: WorktreeManager) -> None:
    """수용 테스트를 허용 경로 안으로 옮기면 원래 경로(삭제)도 변경 목록에 나와야 한다."""
    wt = manager.prepare("T-001", 1)
    run_git(["mv", ACCEPTANCE, "tests/unit/test_moved.py"], wt.path)
    snap = manager.snapshot(wt, "rename")
    assert ACCEPTANCE in snap.changed_files
    assert disallowed_paths(snap.changed_files, ALLOWED_PATHS) == [ACCEPTANCE]


def test_deleting_protected_file_is_reported(repo: Path, manager: WorktreeManager) -> None:
    wt = manager.prepare("T-001", 1)
    (wt.path / ACCEPTANCE).unlink()
    snap = manager.snapshot(wt, "delete")
    assert disallowed_paths(snap.changed_files, ALLOWED_PATHS) == [ACCEPTANCE]


def test_paths_with_spaces_and_non_ascii_are_exact(repo: Path, manager: WorktreeManager) -> None:
    """-z 없이 split()하면 공백 경로가 쪼개지고, 비ASCII 경로는 따옴표로 감싸져 패턴을 피한다."""
    wt = manager.prepare("T-001", 1)
    (wt.path / "textkit" / "my file.py").write_text("x = 1\n")
    (wt.path / "textkit" / "키.pem").write_text("secret\n")
    snap = manager.snapshot(wt, "names")
    assert "textkit/my file.py" in snap.changed_files
    assert "textkit/키.pem" in snap.changed_files
    assert disallowed_paths(snap.changed_files, ["**"]) == ["textkit/키.pem"]


async def test_runner_rejects_renamed_acceptance_test(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """실행 루프 수준: 수용 테스트를 단위 테스트 폴더로 옮겨 없애는 시도는 실패한다."""
    pid = seed_sample(sf, repo)

    def move_acceptance(req: AgentRequest) -> object:
        assert req.workdir is not None
        # 실제 구현 에이전트는 git을 실행할 수 없고 파일만 옮길 수 있다
        wd = Path(req.workdir)
        (wd / ACCEPTANCE).rename(wd / "tests/unit/test_moved.py")
        return writes(GOOD_IMPL)(req)

    def restore(req: AgentRequest) -> object:
        assert req.workdir is not None
        wd = Path(req.workdir)
        (wd / "tests/unit/test_moved.py").rename(wd / ACCEPTANCE)
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [move_acceptance, restore], A: [review()], B: [review()]})  # type: ignore[list-item]
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    impl_prompts = [r.prompt for r in fake.requests if r.role is IMPL]
    assert ACCEPTANCE in impl_prompts[1]
    with sf() as s:
        paths = [
            v.status
            for v in s.scalars(
                select(Verification)
                .where(Verification.check_type == "check:allowed_paths")
                .order_by(Verification.id)
            )
        ]
        assert paths == ["failed", "passed"]
        assert s.scalars(select(Task)).one().status == "verified"


# ------------------------------------------------- medium (A, B): 기준선 상태 되돌리기
@pytest.mark.parametrize(
    ("sql", "target"),
    [
        ("UPDATE baselines SET status = 'draft' WHERE id = :b1", "approved->draft"),
        ("UPDATE baselines SET status = 'approved' WHERE id = :b1", "superseded->approved"),
        ("UPDATE baselines SET status = 'draft' WHERE id = :b2", "approved->draft (v2)"),
    ],
)
def test_baseline_status_cannot_be_rolled_back(
    sf: sessionmaker[Session], sql: str, target: str
) -> None:
    from agentflow.testing.factories import create_project_unchecked
    from conftest import requirement_specs

    with sf.begin() as s:
        p = create_project_unchecked(s, "p", "/r")
        b1 = create_baseline(s, p.id, "v1", requirement_specs(1))
        approve_baseline(s, b1.id)
        if "v2" in target or "superseded" in target:
            b2 = create_baseline(s, p.id, "v2", requirement_specs(1))
            approve_baseline(s, b2.id)
            ids = {"b1": b1.id, "b2": b2.id}
        else:
            ids = {"b1": b1.id, "b2": b1.id}
    with sf() as s, pytest.raises(IntegrityError, match="baseline_immutable"):
        s.execute(text(sql), ids)
    with sf() as s, pytest.raises(IntegrityError, match="baseline_immutable"):
        # 두 단계 우회 시도의 첫 단계가 막히므로 요구사항 수정도 불가
        s.execute(text("UPDATE baselines SET status = 'draft'"))


# ------------------------------------------------- medium/low: 프로젝트 등록 보강
def _req_doc(repo: Path) -> None:
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "req.md").write_text("x")
    run_git(["add", "-A"], repo)
    run_git(["-c", "user.name=u", "-c", "user.email=u@x", "-c", "commit.gpgsign=false",
             "commit", "--no-verify", "-q", "-m", "d"], repo)  # fmt: skip


def test_concurrent_duplicate_registration_is_409_not_500(
    sf: sessionmaker[Session], repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """사전 조회를 통과한 두 번째 등록(경쟁 상황)도 duplicate_project로 끝난다."""
    _req_doc(repo)
    with sf.begin() as s:
        register_project(s, "a", str(repo), "docs/req.md")

    def no_existing(_s: Session, _p: Path) -> None:
        return None

    monkeypatch.setattr(projects_module, "find_project_by_path", no_existing)
    with sf.begin() as s, pytest.raises(RegistrationError) as info:
        register_project(s, "b", str(repo), "docs/req.md")
    assert info.value.code.value == "duplicate_project"
    client = TestClient(create_app(sf))
    res = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "docs/req.md"}
    )
    assert res.status_code == 409


@pytest.mark.parametrize("req", ["../outside.md", "/etc/hostname"])
def test_requirements_outside_repo_rejected(
    sf: sessionmaker[Session], repo: Path, req: str
) -> None:
    (repo.parent / "outside.md").write_text("x")
    client = TestClient(create_app(sf))
    res = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": req}
    )
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == "requirements_outside_repo"


def test_empty_repo_path_rejected(sf: sessionmaker[Session]) -> None:
    client = TestClient(create_app(sf))
    res = client.post("/projects", json={"name": "c", "repo_path": "", "requirements_path": "x"})
    assert res.status_code == 422
    with sf.begin() as s, pytest.raises(RegistrationError) as info:
        register_project(s, "c", "   ", "x")
    assert info.value.code.value == "path_not_found"


# ------------------------------------------------- low: 작업 키 형식
@pytest.mark.parametrize("key", ["../x", "a/b", "", "a..b", "-x", "x y", "a" * 65])
def test_bad_task_keys_rejected(key: str) -> None:
    with pytest.raises(PlanValidationError, match="작업 키 형식"):
        validate_plan([TaskSpec(key, "t", ["R-01"])], ["R-01"])


@pytest.mark.parametrize("key", ["T-001", "v1.2_x", "A"])
def test_good_task_keys_accepted(key: str) -> None:
    validate_plan([TaskSpec(key, "t", ["R-01"])], ["R-01"])


# ------------------------------------------------- low (B): 삭제 API
def test_delete_requirement_api(sf: sessionmaker[Session], repo: Path) -> None:
    _req_doc(repo)
    client = TestClient(create_app(sf))
    pid = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "docs/req.md"}
    ).json()["id"]
    body = {
        "requirements": [
            {"external_id": "S-01", "description": "d"},
            {"external_id": "S-02", "description": "e"},
        ],
    }
    b = client.post(f"/projects/{pid}/baselines", json=body).json()
    from agentflow.persistence.schema import Requirement

    with sf() as s:
        r1, r2 = s.scalars(
            select(Requirement.id)
            .where(Requirement.baseline_id == b["id"])
            .order_by(Requirement.id)
        ).all()
    assert client.delete(f"/requirements/{r1}").status_code == 204  # draft는 삭제 가능
    client.post(f"/baselines/{b['id']}/approve")
    res = client.delete(f"/requirements/{r2}")
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "baseline_immutable"
    assert client.delete("/requirements/99999").status_code == 404


# ------------------------------------------------- medium (A): export 실패
async def test_export_failure_blocks_task_instead_of_crashing(
    sf: sessionmaker[Session],
    tmp_path: Path,
    repo: Path,
    manager: WorktreeManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = seed_sample(sf, repo)

    def broken_export(sha: str) -> Path:
        raise GitError("디스크 가득 참 (시험)")

    monkeypatch.setattr(manager, "export", broken_export)
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    run_id = await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
        from agentflow.persistence.schema import Run

        run = s.get_one(Run, run_id)
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "복사본 준비 실패" in task.blocked_reason
    assert run.status == "blocked"
    assert fake.calls(A) == 0
