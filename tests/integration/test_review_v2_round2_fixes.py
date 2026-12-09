"""기준선 v2 독립 리뷰 2회차(docs/reviews/v2-AF-01-02-03-04-06-13/round2) 지적 회귀 테스트."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from test_worktree import GOOD_IMPL, make_runner, seed_sample, writes

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.api.app import create_app
from agentflow.domain.models import AgentRequest, AgentResultStatus, AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import WorktreeManager, glob_match, path_allowed, run_git
from agentflow.orchestration import planning
from agentflow.orchestration.planning import create_baseline
from agentflow.orchestration.runner import RunnerConfig, TaskRunner, invalidate_task
from agentflow.persistence.db import SchemaMismatchError, init_db, make_engine
from agentflow.persistence.schema import Event, Requirement, Review, Task
from agentflow.testing.factories import create_project_unchecked
from agentflow.testing.sample_repo import ALLOWED_PATHS, hook_marker, make_sample_repo
from conftest import PASSING_CHECK, implementer_ok, requirement_specs, review, seed

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
CHAIN = [TaskSpec("T-1", "a", ["R-01"]), TaskSpec("T-2", "b", ["R-02"], depends_on=["T-1"])]
OWNER = ["-c", "user.name=o", "-c", "user.email=o@x", "-c", "commit.gpgsign=false"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit")


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


# ------------------------------------------- 차단 사유 (A, AC 위반): 실행 중 후속 작업의 환경 오류
async def test_inflight_successor_ending_blocked_goes_pending_after_invalidation(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    seeded = seed(sf, tasks=CHAIN, reqs=requirement_specs(2))
    t1, t2 = seeded.task_ids["T-1"], seeded.task_ids["T-2"]

    def t2_reply(req: AgentRequest) -> FakeReply:
        if req.task_id == "T-2":
            with sf.begin() as s:  # 실행 도중 다른 세션이 선행을 무효화
                invalidate_task(s, t1, "동시 무효화")
            return FakeReply(None, status=AgentResultStatus.BLOCKED, error="usage limit reached")
        return implementer_ok()(req)

    fake = FakeAdapter({IMPL: [t2_reply], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)
    run_id = runner.start_run(seeded.project_id)
    assert (await runner.run_task(run_id, t1)).value == "verified"
    assert (await runner.run_task(run_id, t2)).value == "pending"
    with sf() as s:
        task = s.get_one(Task, t2)
        assert (task.status, task.blocked_reason) == ("pending", None)
        ev = s.scalars(
            select(Event).where(
                Event.task_id == t2, Event.event_type == "task_dependency_invalidated"
            )
        ).one()
    assert "usage limit" in json.loads(ev.payload_json)["previous_blocked_reason"]


# ------------------------------------------- AF-02: 요구사항 이동, 승인 상태로 직접 삽입
def test_requirement_cannot_move_to_another_baseline(sf: sessionmaker[Session]) -> None:
    seeded = seed(sf)
    with sf.begin() as s:
        draft = create_baseline(s, seeded.project_id, "v2", [RequirementSpec("NEW", "몰래 추가")])
        rid = s.scalars(select(Requirement.id).where(Requirement.baseline_id == draft.id)).one()
    with sf() as s, pytest.raises(IntegrityError, match="baseline_immutable"):
        s.execute(
            text("UPDATE requirements SET baseline_id = :b WHERE id = :r"),
            {"b": seeded.baseline_id, "r": rid},
        )


def test_baseline_cannot_be_inserted_as_approved(sf: sessionmaker[Session]) -> None:
    with sf.begin() as s:
        pid = create_project_unchecked(s, "p", "/r").id
    with sf() as s, pytest.raises(IntegrityError, match="baseline_immutable"):
        s.execute(
            text(
                "INSERT INTO baselines (project_id, version, source_hash, status) "
                "VALUES (:p, 9, 'x', 'approved')"
            ),
            {"p": pid},
        )


def test_requirement_dependencies_validated() -> None:
    with pytest.raises(ValueError, match="의존 요구사항"):
        _make_baseline([RequirementSpec("A", "a", depends_on=["Z"])])
    with pytest.raises(ValueError, match="순환"):
        _make_baseline(
            [
                RequirementSpec("A", "a", depends_on=["B"]),
                RequirementSpec("B", "b", depends_on=["A"]),
            ]
        )
    with pytest.raises(ValueError, match="중복"):
        _make_baseline([RequirementSpec("A", "a"), RequirementSpec("A", "b")])


def _make_baseline(specs: list[RequirementSpec]) -> None:
    import tempfile

    from agentflow.persistence.db import make_session_factory

    engine = make_engine(Path(tempfile.mkdtemp()) / "db.sqlite")
    init_db(engine)
    sf = make_session_factory(engine)
    with sf.begin() as s:
        create_baseline(s, create_project_unchecked(s, "p", "/r").id, "src", specs)


def test_source_hash_comes_from_registered_document(sf: sessionmaker[Session], repo: Path) -> None:
    """AC-02.3: 원본 해시는 클라이언트가 보낸 글이 아니라 등록된 문서 내용으로 계산한다."""
    doc = repo / "docs" / "req.md"
    doc.parent.mkdir()
    doc.write_text("# 실제 요구사항\n")
    run_git(["add", "-A"], repo)
    run_git([*OWNER, "commit", "--no-verify", "-q", "-m", "d"], repo)
    client = TestClient(create_app(sf))
    pid = client.post(
        "/projects", json={"name": "c", "repo_path": str(repo), "requirements_path": "docs/req.md"}
    ).json()["id"]
    reqs = [{"external_id": "S-01", "description": "d"}]
    res = client.post(
        f"/projects/{pid}/baselines", json={"source_text": "다른 글", "requirements": reqs}
    )
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == "source_mismatch"
    ok = client.post(f"/projects/{pid}/baselines", json={"requirements": reqs}).json()
    assert ok["source_hash"] == hashlib.sha256(doc.read_bytes()).hexdigest()
    bad = client.post(
        f"/projects/{pid}/baselines",
        json={
            "requirements": [{"external_id": "S-02", "description": "d", "depends_on": ["S-99"]}]
        },
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_requirements"


def test_unchecked_project_factory_is_not_in_product_code() -> None:
    """v2 리뷰 2회차 (B): 경로 검증을 건너뛰는 생성 함수는 테스트 전용 모듈에만 있다."""
    assert not hasattr(planning, "create_project")


# ------------------------------------------- AF-06: export와 경로 규칙
def test_export_ignores_gitattributes_export_ignore(repo: Path, manager: WorktreeManager) -> None:
    """export-ignore로 테스트를 숨겨도 검증용 복사본에는 모든 파일이 있다."""
    (repo / ".gitattributes").write_text("tests/** export-ignore\ntextkit/slug.py export-subst\n")
    run_git(["add", "-A"], repo)
    run_git([*OWNER, "commit", "--no-verify", "-q", "-m", "attrs"], repo)
    sha = run_git(["rev-parse", "HEAD"], repo).strip()
    exported = manager.export(sha)
    assert (exported / "tests/acceptance/test_slugify_acceptance.py").exists()
    assert (exported / "textkit/slug.py").read_text() == (repo / "textkit/slug.py").read_text()


@pytest.mark.parametrize(
    ("path", "pattern", "ok"),
    [
        ("src/a.py", "src/*", True),
        ("src/a/b.py", "src/*", False),
        ("src/a/b.py", "src/**", True),
        ("x.py", "**/*.py", True),
        ("a/b/x.py", "**/*.py", True),
    ],
)
def test_glob_semantics(path: str, pattern: str, ok: bool) -> None:
    assert glob_match(path, pattern) is ok


@pytest.mark.parametrize(
    "path",
    [
        "server.pem",
        "id_rsa",
        ".gitattributes",
        "a/.gitattributes",
        "deep/x.key",
        ".env",
        "a/.env.local",
    ],
)
def test_always_forbidden_includes_top_level(path: str) -> None:
    assert not path_allowed(path, ["**"])


def test_worktree_creation_does_not_run_post_checkout_hook(
    repo: Path, manager: WorktreeManager
) -> None:
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\necho post-checkout >> '{hook_marker(repo)}'\n")
    hook.chmod(0o755)
    manager.prepare("T-001", 1)
    assert not hook_marker(repo).exists()


def test_failed_worktree_add_leaves_no_stale_meta(repo: Path, manager: WorktreeManager) -> None:
    from agentflow.git.repo import GitError

    run_git(["branch", "agentflow/v1/T-001"], repo)  # 같은 이름의 브랜치가 이미 있음
    with pytest.raises(GitError):
        manager.prepare("T-001", 1)
    assert not (manager.root / "v1-T-001.base").exists()


async def test_reviewer_writing_to_snapshot_copy_invalidates_review(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """AC-07.4: 리뷰 중 복사본이 바뀌면 그 리뷰는 무효로 기록되고, 리뷰어만 새 복사본에서
    다시 실행한다. 구현 에이전트의 재시도 예산은 쓰지 않는다 (M3 리뷰 지적 반영)."""
    pid = seed_sample(sf, repo)

    def tampering_review(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 리뷰어가 바꿈\n")
        return review()(req)

    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [tampering_review, review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
        a_reviews = list(
            s.scalars(select(Review).where(Review.role == "reviewer_a").order_by(Review.id))
        )
        recorded = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    assert [r.valid for r in a_reviews] == [False, True]
    assert a_reviews[0].invalid_reason is not None
    assert "복사본 변경 감지" in a_reviews[0].invalid_reason
    assert json.loads(recorded.payload_json)["reviewer_retries"] == 1
    assert (task.status, task.retry_count) == ("verified", 0)
    assert fake.calls(IMPL) == 1


async def test_reviewer_tampering_twice_requests_changes(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """같은 리뷰어가 다시 실행해도 복사본을 바꾸면 그 리뷰는 무효이고 통과하지 않는다.

    M3 교차 리뷰 2회차 A로 결과가 바뀌었다: 리뷰어의 잘못을 구현 결함으로 돌려 구현 재시도
    예산을 쓰던 것을, 리뷰어 환경 실패로 차단하도록 했다 (통과하지 않는다는 핵심은 같다).
    """
    pid = seed_sample(sf, repo)

    def tampering_review(req: AgentRequest) -> FakeReply:
        assert req.workdir is not None
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 리뷰어가 바꿈\n")
        return review()(req)

    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [tampering_review, tampering_review,
                                                        review()], B: [review()]})  # fmt: skip
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
        valid = [r.valid for r in s.scalars(select(Review).where(Review.role == "reviewer_a"))]
    assert task.status == "blocked" and task.retry_count == 0
    assert task.blocked_reason and "복사본 변경 감지" in task.blocked_reason
    assert valid == [False, False]


async def test_user_repo_change_during_implementation_blocks(
    sf: sessionmaker[Session], tmp_path: Path, repo: Path, manager: WorktreeManager
) -> None:
    """AC-06.2 보강: 에이전트가 작업 공간 밖(사용자 저장소)을 바꾸면 차단하고 되돌리지 않는다."""
    pid = seed_sample(sf, repo)

    def escape(req: AgentRequest) -> FakeReply:
        (repo / "textkit" / "slug.py").write_text("# 사용자 저장소를 직접 바꿈\n")
        return writes(GOOD_IMPL)(req)

    fake = FakeAdapter({IMPL: [escape], A: [review()], B: [review()]})
    await make_runner(sf, tmp_path, manager, fake).run_project(pid)
    with sf() as s:
        task = s.scalars(select(Task)).one()
    assert task.status == "blocked"
    assert task.blocked_reason is not None and "사용자 저장소 변경 감지" in task.blocked_reason
    assert (repo / "textkit" / "slug.py").read_text() == "# 사용자 저장소를 직접 바꿈\n"
    assert fake.calls(A) == 0


def test_runner_allowed_paths_reject_gitattributes(tmp_path: Path) -> None:
    assert not path_allowed(".gitattributes", [*ALLOWED_PATHS, "**"])


# ------------------------------------------- AF-04: 스키마 지문
def test_schema_fingerprint_mismatch_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    engine = make_engine(db)
    init_db(engine)
    init_db(engine)  # 같은 코드로 다시 열면 문제없음
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA user_version = 12345")
    with pytest.raises(SchemaMismatchError):
        init_db(engine)
    engine.dispose()
