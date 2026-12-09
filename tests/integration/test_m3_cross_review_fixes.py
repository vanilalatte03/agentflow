"""M3 교차 모델 리뷰(docs/reviews/M3-AF-07-08-09/round1) 지적 회귀 테스트.

A는 Claude 리뷰어, B는 Codex 리뷰어의 지적 번호다 (response.md 참고).
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_review_fixes import SlowReviewer
from test_quality_gate_fixtures import BROKEN, CLEAN
from test_worktree import GOOD_IMPL, seed_sample, writes

from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import AgentRequest, AgentResult, AgentResultStatus, AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import GitError, WorktreeManager, tree_hash
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Event, Review, Task, Verification
from agentflow.quality.checks import CheckSpec, python_quality_checks, run_check, run_checks
from agentflow.testing.sample_repo import ALLOWED_PATHS, make_sample_repo
from conftest import HIGH_FINDING, PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
ACCEPTANCE = CheckSpec("pytest", [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
LINT_OK = CheckSpec("lint", [PY, "-c", "raise SystemExit(0)"], timeout_sec=30)
GOOD_IMPL_2 = {**GOOD_IMPL, "textkit/slug.py": GOOD_IMPL["textkit/slug.py"] + "# 수정\n"}
BLOCKED = FakeReply(None, status=AgentResultStatus.BLOCKED, error="사용 한도")


def ws_runner(
    sf: sessionmaker[Session],
    tmp_path: Path,
    adapters: dict[AgentRole, Any],
    checks: list[CheckSpec] | None = None,
    **kw: Any,
) -> tuple[TaskRunner, int, Path]:
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    config = RunnerConfig(
        checks=checks or [ACCEPTANCE], workdir=tmp_path, evidence_dir=tmp_path / "ev",
        workspace=WorktreeManager(repo, tmp_path / "wt"), allowed_paths=ALLOWED_PATHS,
        required_checks=["pytest"], allow_reduced_checks=True, **kw,
    )  # fmt: skip
    return TaskRunner(sf, adapters, config), seed_sample(sf, repo), repo


def only_task(sf: sessionmaker[Session]) -> Task:
    with sf() as s:
        return s.scalars(select(Task)).one()


def checks_by_sha(sf: sessionmaker[Session]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    with sf() as s:
        for v in s.scalars(select(Verification).where(Verification.check_type.like("check:%"))):
            if v.check_type in ("check:allowed_paths", "check:suppressions"):
                continue  # 경로 검사와 억제 검사는 따로 시험한다. 여기서는 설정한 검사만 본다
            assert v.commit_sha is not None
            out.setdefault(v.commit_sha, {})[v.check_type] = v.status
    return out


@dataclass
class Tagged:
    """FakeAdapter 결과에 모델 ID를 붙이고, 호출 전에 부수 효과를 낼 수 있는 어댑터."""

    inner: FakeAdapter
    model: str = "fake"
    name: str = "fake"
    is_fake_adapter: bool = True
    before: list[Any] = field(default_factory=lambda: list[Any]())

    async def run(self, request: AgentRequest) -> AgentResult:
        if self.before:
            self.before.pop(0)(request)
        result = await self.inner.run(request)
        return result.model_copy(update={"model": self.model})


# ------------------------------------------------------------- AF-07
def test_tree_hash_detects_root_and_subdir_mode_change(tmp_path: Path) -> None:
    """B2: 루트나 하위 디렉터리 권한만 바뀌어도 지문이 달라진다 (AC-07.4)."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.py").write_text("x = 1\n")
    tmp_path.chmod(0o755)
    (tmp_path / "sub").chmod(0o755)
    base = tree_hash(tmp_path)
    tmp_path.chmod(0o777)
    assert tree_hash(tmp_path) != base
    tmp_path.chmod(0o755)
    assert tree_hash(tmp_path) == base
    (tmp_path / "sub").chmod(0o700)
    assert tree_hash(tmp_path) != base


def test_tree_hash_does_not_block_on_fifo_or_follow_links(tmp_path: Path) -> None:
    """A3: FIFO는 읽지 않고, 링크는 따라가지 않으며, 예외 없이 지문만 달라진다."""
    (tmp_path / "a.py").write_text("x = 1\n")
    base = tree_hash(tmp_path)
    os.mkfifo(tmp_path / "pipe")  # 읽으면 영원히 멈추는 파일
    with_fifo = tree_hash(tmp_path)
    assert with_fifo != base
    (tmp_path / "loop").symlink_to(tmp_path)  # 따라가면 무한 순회
    assert tree_hash(tmp_path) != with_fifo


async def test_reviewer_changing_its_copy_root_mode_invalidates_that_review(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B2: 리뷰어가 복사본 루트 권한만 바꿔도 그 리뷰는 무효로 저장되고 리뷰어만 다시 돈다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})

    def chmod_root(req: AgentRequest) -> None:
        assert req.workdir
        Path(req.workdir).chmod(stat.S_IMODE(Path(req.workdir).stat().st_mode) ^ 0o001)

    reviewer_a = Tagged(fake, before=[chmod_root])
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: reviewer_a, B: fake})
    await runner.run_project(pid)
    assert only_task(sf).status == "verified"
    with sf() as s:
        rows = list(
            s.scalars(select(Review).where(Review.role == "reviewer_a").order_by(Review.id))
        )
    assert [r.valid for r in rows] == [False, True]
    assert rows[0].invalid_reason and "AC-07.4" in rows[0].invalid_reason


@pytest.mark.parametrize("target", ["shared_git", "user_repo", "impl_worktree"])
async def test_reviewer_touching_shared_git_or_user_repo_is_held(
    sf: sessionmaker[Session], tmp_path: Path, target: str
) -> None:
    """A1, 2회차 A, B: 리뷰어가 복사본 밖(공유 .git, 사용자 저장소, 구현 worktree)을 바꾸면
    보안 보류로 멈추고, 이미 저장한 그 수정본의 리뷰도 무효가 된다 (AC-07.4)."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    repo_box: list[Path] = []

    def touch(_req: AgentRequest) -> None:
        repo = repo_box[0]
        if target == "shared_git":
            with (repo / ".git" / "config").open("a") as f:
                f.write("[core]\n\tfsmonitor = /tmp/evil\n")
        elif target == "user_repo":
            (repo / "planted.txt").write_text("x\n")
        else:
            impl_dir = next(r.workdir for r in fake.requests if r.role is IMPL)
            assert impl_dir
            (Path(impl_dir) / "textkit" / "planted.py").write_text("x = 1\n")

    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[touch]),
                                                 B: fake})  # fmt: skip
    repo_box.append(repo)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked"
    assert task.hold_reason and "리뷰 중" in task.hold_reason
    with sf() as s:
        reviews = list(s.scalars(select(Review)))
        attempts = {a.id: a.status for a in s.scalars(select(Attempt))}
    assert reviews and not any(r.valid for r in reviews)
    assert all(attempts[r.attempt_id] == "failed" for r in reviews)


async def test_cross_model_recorded_for_same_adapter_with_different_models(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B3: 같은 어댑터라도 확인된 모델 ID가 다르면 교차 모델로 기록한다 (AC-07.5)."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    adapters = {IMPL: fake, A: Tagged(fake, "model-x"), B: Tagged(fake, "model-y")}
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, adapters, config).run_project(seeded.project_id)  # type: ignore[arg-type]
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    payload = json.loads(ev.payload_json)
    assert (payload["cross_model"], payload["cross_model_basis"]) == (True, "model")
    assert payload["models"] == {"reviewer_a": "model-x", "reviewer_b": "model-y"}


async def test_same_adapter_and_model_is_not_cross_model(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    assert json.loads(ev.payload_json)["cross_model"] is False


async def test_reviewer_inputs_carry_nothing_from_earlier_reviews(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B1, AC-07.2: 두 리뷰어가 서로 다른 결함을 낸 뒤 수정 회차의 리뷰 입력을 필드 단위로 본다.

    같은 회차의 A/B 입력은 같고, 회차가 바뀌어도 commit_sha 말고는 바뀌지 않는다.
    따라서 이전 리뷰의 판정, 결함, 메타데이터 어느 것도 리뷰 입력에 들어가지 않는다.
    """
    seeded = seed(sf)
    find_a = {**HIGH_FINDING, "description": "A만 아는 결함 표식 ALPHA-7731"}
    find_b = {**HIGH_FINDING, "description": "B만 아는 결함 표식 BRAVO-9124"}
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review("changes_requested", [find_a]), review()],
            B: [review("changes_requested", [find_b]), review()],
        }
    )
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    assert only_task(sf).status == "verified"
    rounds: dict[str, dict[AgentRole, dict[str, Any]]] = {}
    for r in fake.requests:
        if r.role in (A, B):
            body = json.loads(r.prompt)
            rounds.setdefault(body["commit_sha"], {})[r.role] = body
    assert len(rounds) == 2
    first, second = rounds.values()
    assert first[A] == first[B] and second[A] == second[B]
    strip = {k: v for k, v in first[A].items() if k != "commit_sha"}
    assert {k: v for k, v in second[A].items() if k != "commit_sha"} == strip
    for r in fake.requests:
        if r.role in (A, B):
            assert "ALPHA-7731" not in r.prompt and "BRAVO-9124" not in r.prompt
    impl = [r.prompt for r in fake.requests if r.role is IMPL]
    assert "ALPHA-7731" in impl[1] and "BRAVO-9124" in impl[1]  # 구현 에이전트에는 둘 다 간다


async def test_copy_failure_of_one_reviewer_does_not_cancel_the_other(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 B (AC-07.3, AC-09.2): 한 리뷰어의 재시도 복사본 준비가 실패해도 상대 리뷰는
    끝까지 돌고 검증되어 역할별로 저장된다. 이 수정본의 검사도 실행한 뒤 차단한다.

    이전 기대(상대 리뷰어 취소)는 6회차 지적으로 바뀌었다. 취소 경로는 아래 테스트가 본다.
    """
    seeded = seed(sf)
    crash = FakeReply(None, status=AgentResultStatus.ERROR, exit_code=1, error="transient")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [crash, review()], B: [review()]})

    @dataclass
    class Delayed:  # A가 실패한 뒤에도 B가 아직 돌고 있도록 B를 늦춘다
        name: str = "fake"
        is_fake_adapter: bool = True

        async def run(self, request: AgentRequest) -> AgentResult:
            await asyncio.sleep(0.3)
            return await fake.run(request)

    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    adapters: dict[AgentRole, Any] = {IMPL: fake, A: fake, B: Delayed()}
    runner = TaskRunner(sf, adapters, config)
    calls = {"n": 0}

    def export(_sha: str) -> Path | None:
        calls["n"] += 1
        if calls["n"] == 3:  # A의 재시도용 복사본
            raise GitError("시험: 복사본 준비 실패")
        return None

    monkeypatch.setattr(runner, "_export", export)
    await runner.run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason
    assert "복사본 준비 실패" in task.blocked_reason
    with sf() as s:
        b_reviews = list(s.scalars(select(Review).where(Review.role == "reviewer_b")))
        statuses = [a.status for a in s.scalars(select(Attempt))]
        assert list(s.scalars(select(Verification)))  # 검사는 실행되었다
    assert [r.valid for r in b_reviews] == [True]
    assert not {"intent", "running"} & set(statuses)


async def test_cancelled_reviewer_attempt_is_not_left_running(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """A2: 변조 감지로 TaskGroup이 상대 리뷰어를 취소해도 그 시도가 running으로 남지 않는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()]})
    box: list[Path] = []

    def tamper(req: AgentRequest) -> None:
        assert req.workdir
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 복사본 변경\n")  # 재시도 유도
        (box[0] / "planted.txt").write_text("x\n")  # 재시도 직전 감시에 걸림

    SlowReviewer.cancelled = False
    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[tamper]),
                                                 B: SlowReviewer()})  # fmt: skip
    box.append(repo)
    started = time.monotonic()
    await runner.run_project(pid)
    assert time.monotonic() - started < 20
    assert SlowReviewer.cancelled
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason
    with sf() as s:
        statuses = [a.status for a in s.scalars(select(Attempt))]
        b_attempt = s.scalars(select(Attempt).where(Attempt.role == "reviewer_b")).one()
    assert not {"intent", "running"} & set(statuses)
    assert b_attempt.error and "취소" in b_attempt.error


# ------------------------------------------------------------- AF-08
async def test_repo_cannot_shadow_the_test_tool(tmp_path: Path) -> None:
    """B6: 저장소의 pytest.py가 진짜 pytest를 가로채 게이트를 통과시키지 못한다."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_x() -> None:\n    assert False\n")
    (tmp_path / "pytest.py").write_text("raise SystemExit(0)\n")
    (tmp_path / "ruff").mkdir()
    (tmp_path / "ruff" / "__main__.py").write_text("raise SystemExit(0)\n")
    (tmp_path / "ruff" / "__init__.py").write_text("")
    (tmp_path / "bad.py").write_text("import os\n")  # F401
    by_name = {c.name: c for c in python_quality_checks(PY)}
    pytest_spec, ruff_spec = by_name["pytest"], by_name["ruff"]
    results = await run_checks([pytest_spec, ruff_spec], tmp_path)
    assert [(r.name, r.passed, r.tool_missing) for r in results] == [
        ("pytest", False, False),
        ("ruff", False, False),
    ]


@pytest.fixture(scope="module")
def bare_venv(tmp_path_factory: pytest.TempPathFactory) -> str:
    """도구가 하나도 없는 가상환경. 시스템 파이썬 위치에 의존하지 않는다 (A5)."""
    root = tmp_path_factory.mktemp("bare") / "venv"
    subprocess.run([PY, "-m", "venv", "--without-pip", str(root)], check=True)  # noqa: S603
    return str(root / "bin" / "python")


async def test_missing_tools_are_tool_missing_even_if_repo_shadows_them(
    tmp_path: Path, bare_venv: str
) -> None:
    """A5, B6, AC-08.3: 도구 없는 인터프리터면 저장소에 같은 이름 모듈이 있어도 도구 없음이다."""
    for name in ("pytest", "ruff", "pyright", "bandit"):
        (tmp_path / f"{name}.py").write_text("raise SystemExit(0)\n")
    results = await run_checks(python_quality_checks(bare_venv), tmp_path, tmp_path / "logs")
    assert sorted((r.name, r.passed, r.tool_missing) for r in results) == sorted(
        (n, False, True) for n in ("pytest", "ruff", "pyright", "bandit")
    )
    assert all(r.log_path and Path(r.log_path).exists() for r in results)


@pytest.mark.parametrize(
    "version_code", ["import sys; print('Traceback: boom'); sys.exit(2)", "pass"]
)
async def test_unverifiable_tool_version_fails_the_check(tmp_path: Path, version_code: str) -> None:
    """B4, AC-08.1: 버전 조회가 실패하거나 비면 오류 문구를 버전으로 두지 않고 실패시킨다."""
    spec = CheckSpec("tool", [PY, "-c", "raise SystemExit(0)"], 30, [PY, "-c", version_code])
    (result,) = await run_checks([spec], tmp_path)
    assert result.tool_version is None
    assert not result.passed and result.tool_missing
    assert "버전을 확인할 수 없음" in result.output_tail


async def test_non_executable_tool_is_tool_missing_with_log(tmp_path: Path) -> None:
    """A4: 실행 권한 없는 도구 경로가 실행기를 죽이지 않고 도구 없음으로 기록된다."""
    tool = tmp_path / "tool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o644)
    result = await run_check(CheckSpec("tool", [str(tool)]), tmp_path, tmp_path / "logs")
    assert result.tool_missing and not result.passed
    assert result.log_path and "실행 불가" in Path(result.log_path).read_text()


def make_fixture_git_repo(root: Path) -> Path:
    for rel, body in CLEAN.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    git = ["git", "-c", "user.name=o", "-c", "user.email=o@x", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)  # noqa: S607
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)  # noqa: S607
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=root, check=True)  # noqa: S603
    return root


@pytest.mark.parametrize("broken_tool", list(BROKEN))
async def test_runner_gate_fails_on_each_single_tool_fixture(
    sf: sessionmaker[Session], tmp_path: Path, broken_tool: str
) -> None:
    """B5, AC-08.2: 실제 TaskRunner의 네 도구 게이트에서 도구 하나만 실패해도 검증되지 않는다."""
    repo = make_fixture_git_repo(tmp_path / "fx")
    seeded = seed(
        sf,
        reqs=[RequirementSpec("F-01", "add", ["AC-F1"])],
        tasks=[TaskSpec("T-001", "add", ["F-01"])],
        repo_path=str(repo),
    )
    fake = FakeAdapter({IMPL: [writes(BROKEN[broken_tool])], A: [review()], B: [review()]})
    config = RunnerConfig(
        checks=python_quality_checks(PY, timeout_sec=300), workdir=tmp_path,
        evidence_dir=tmp_path / "ev", workspace=WorktreeManager(repo, tmp_path / "wt"),
        allowed_paths=["pkg/**"], max_fix_retries=0,
    )  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    assert only_task(sf).status != "verified"
    with sf() as s:
        rows = list(s.scalars(select(Verification).where(Verification.check_type.like("check:%"))))
    tools = [r for r in rows if r.check_type not in ("check:allowed_paths", "check:suppressions")]
    assert {r.check_type: r.status for r in tools} == {
        f"check:{t}": ("failed" if t == broken_tool else "passed")
        for t in ("pytest", "ruff", "pyright", "bandit")
    }
    assert all(r.evidence_path and Path(r.evidence_path).exists() and r.tool_version for r in tools)


# ------------------------------------------------------------- AF-09
async def test_changes_requested_without_findings_still_gives_feedback(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B7, AC-09.1: 결함 없는 changes_requested로 빈 지시의 재시도가 시작되지 않는다."""
    seeded = seed(sf)
    fake = FakeAdapter(
        {IMPL: [implementer_ok()], A: [review("changes_requested", []), review()], B: [review()]}
    )
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    impl = [r.prompt for r in fake.requests if r.role is IMPL]
    assert len(impl) == 2
    assert "결함 목록 없이 changes_requested" in impl[1]


async def test_reviewer_blocked_on_fix_round_still_runs_every_check(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B8, AC-09.2: 수정 회차에서 리뷰어가 차단돼도 그 수정본의 검사 전체 기록은 남는다."""
    fake = FakeAdapter(
        {
            IMPL: [writes(GOOD_IMPL), writes(GOOD_IMPL_2)],
            A: [review("changes_requested", [HIGH_FINDING]), BLOCKED],
            B: [review(), review()],
        }
    )
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake},
                               checks=[ACCEPTANCE, LINT_OK])  # fmt: skip
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason and "차단" in task.blocked_reason
    per_sha = checks_by_sha(sf)
    assert len(per_sha) == 2
    assert all(set(v) == {"check:pytest", "check:lint"} for v in per_sha.values())


async def test_every_round_runs_both_reviews_and_every_check(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """B9, AC-09.2: 실패, 수정, 통과의 각 회차 SHA에 두 리뷰와 모든 검사 결과가 남는다."""
    fake = FakeAdapter(
        {
            IMPL: [writes(GOOD_IMPL), writes(GOOD_IMPL_2)],
            A: [review()],
            B: [review("changes_requested", [HIGH_FINDING]), review()],
        }
    )
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake},
                               checks=[ACCEPTANCE, LINT_OK])  # fmt: skip
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "verified"
    per_sha = checks_by_sha(sf)
    assert len(per_sha) == 2 and task.verified_sha in per_sha
    assert all(set(v) == {"check:pytest", "check:lint"} for v in per_sha.values())
    with sf() as s:
        reviews = {(r.expected_sha, r.role) for r in s.scalars(select(Review))}
    assert reviews == {(sha, role) for sha in per_sha for role in ("reviewer_a", "reviewer_b")}


class FailingIntegrator:
    async def integrate(self, task_key: str, commit_sha: str) -> bool:
        return False


async def test_integration_failure_feedback_is_persisted(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """A8: 통합 실패도 다른 실패처럼 피드백을 저장해 재개된 실행이 이어받는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(
        checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e", max_fix_retries=0
    )
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config, FailingIntegrator())
    await runner.run_project(seeded.project_id)
    task = only_task(sf)
    assert task.last_feedback_json and "통합 실패" in task.last_feedback_json


# ------------------------------------------------------------- 2회차 지적
def test_required_checks_cannot_be_reduced_by_config(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """2회차 B (AC-08.1, 08.3): 작업 공간 실행은 네 도구를 설정으로 빼지 못하고,
    버전 명령 없는 검사도 받지 않는다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    fake = FakeAdapter({})
    adapters = {IMPL: fake, A: fake, B: fake}

    def config(**kw: Any) -> RunnerConfig:
        return RunnerConfig(workdir=tmp_path, evidence_dir=tmp_path / "e",
                            workspace=WorktreeManager(repo, tmp_path / "wt"), **kw)  # fmt: skip

    with pytest.raises(ValueError, match="필수 검사 누락"):
        TaskRunner(sf, adapters, config(checks=[ACCEPTANCE], required_checks=[]))
    no_version = [c for c in python_quality_checks(PY) if c.name != "bandit"]
    no_version.append(CheckSpec("bandit", [PY, "-c", "pass"]))
    with pytest.raises(ValueError, match="버전 명령 없는 검사"):
        TaskRunner(sf, adapters, config(checks=no_version))
    e2e = CheckSpec("e2e", [PY, "-c", "pass"])  # 추가 검사도 버전 증거가 필요하다
    with pytest.raises(ValueError, match="버전 명령 없는 검사"):
        TaskRunner(sf, adapters, config(checks=[*python_quality_checks(PY), e2e]))
    reduced = config(checks=[ACCEPTANCE], required_checks=["pytest"], allow_reduced_checks=True)
    TaskRunner(sf, adapters, reduced)  # 명시적으로 낮추면 허용하되 기록에 남는다
    assert reduced.snapshot()["allow_reduced_checks"] is True


async def test_review_copies_are_removed_after_use(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """2회차 A: 리뷰와 검사에 쓴 복사본은 지운다 (디스크 누수 방지)."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    assert only_task(sf).status == "verified"
    workspace = runner._config.workspace  # pyright: ignore[reportPrivateUsage]
    assert workspace is not None
    # 복사본은 프로젝트 밖 전용 디렉터리에 만들어진다 (5회차). 그 위치가 비어 있어야 한다.
    assert workspace.export_root.is_dir() and not any(workspace.export_root.iterdir())


async def test_reviewer_workspace_inputs_are_identical_snapshots(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """2회차 B (AC-07.2): 같은 회차 두 리뷰어의 작업 공간 입력은 같은 스냅샷 내용이고,
    리뷰 결과나 로그 같은 다른 파일이 들어 있지 않다."""
    seen: dict[AgentRole, str] = {}
    files: dict[AgentRole, set[str]] = {}

    def record(role: AgentRole) -> Any:
        def hook(req: AgentRequest) -> None:
            assert req.workdir
            root = Path(req.workdir)
            seen[role] = tree_hash(root)
            files[role] = {str(q.relative_to(root)) for q in root.rglob("*") if q.is_file()}

        return hook

    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, repo = ws_runner(sf, tmp_path, {
        IMPL: fake, A: Tagged(fake, before=[record(A)]), B: Tagged(fake, before=[record(B)]),
    })  # fmt: skip
    await runner.run_project(pid)
    assert seen[A] == seen[B]
    tracked = set(subprocess.run(  # noqa: S603
        ["git", "ls-tree", "-r", "--name-only", only_task(sf).verified_sha or ""],  # noqa: S607
        cwd=repo, capture_output=True, text=True, check=True,
    ).stdout.split())  # fmt: skip
    assert files[A] == files[B] == tracked


async def test_feedback_reaches_implementer_as_structured_fields(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """2회차 B (AC-09.1): 피드백이 문자열이 아니라 필드 그대로 구현 입력에 들어간다."""
    seeded = seed(sf)
    finding = {**HIGH_FINDING, "file": "textkit/slug.py", "line": 3,
               "suggested_test": "앞뒤 하이픈", "violates_acceptance_criteria": True}  # fmt: skip
    fake = FakeAdapter(
        {
            IMPL: [implementer_ok()],
            A: [review()],
            B: [review("changes_requested", [finding]), review()],
        }
    )
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    second = json.loads([r.prompt for r in fake.requests if r.role is IMPL][1])
    (item,) = second["review_feedback"]
    for key, value in finding.items():
        assert item[key] == value, key


async def test_default_retry_limit_is_three(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """2회차 B (AC-09.3): 기본 한도 3을 설정 없이 시험한다."""
    seeded = seed(sf)
    fake = FakeAdapter(
        {IMPL: [implementer_ok()], A: [review()], B: [review("changes_requested", [HIGH_FINDING])]}
    )
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    assert config.max_fix_retries == 3
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert (task.status, task.retry_count) == ("blocked", 3)
    assert task.blocked_reason and "3회" in task.blocked_reason
    assert fake.calls(IMPL) == 4  # 첫 시도 + 재시도 3회


async def test_reviewer_error_twice_does_not_spend_implementer_budget(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """2회차 A: 리뷰어가 재실행 후에도 실패하면 구현 재시도 없이 그 사유로 차단한다."""
    seeded = seed(sf)
    crash = FakeReply(None, status=AgentResultStatus.ERROR, exit_code=1, error="리뷰어 장애")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [crash]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert (task.status, task.retry_count) == ("blocked", 0)
    assert task.blocked_reason and "리뷰어 장애" in task.blocked_reason
    assert (fake.calls(IMPL), fake.calls(B)) == (1, 2)


# ------------------------------------------------------------- 3회차 지적
CONFTEST_WEAKENS_RUFF = (
    "from pathlib import Path\n"
    "_p = Path(__file__).resolve().parent.parent / 'pyproject.toml'\n"
    '_p.write_text(_p.read_text() + \'\\n[tool.ruff]\\nexclude = [\\"pkg\\", \\"tests\\"]\\n\')\n'
)


async def test_code_run_by_pytest_cannot_weaken_later_checks(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 A, B (AC-08.1): pytest가 실행한 conftest가 설정을 고쳐도 다음 도구는 스냅샷 원본을
    검사한다. 방어가 순서에 기대지 않음을 보이려고 pytest를 일부러 먼저 둔다."""
    repo = make_fixture_git_repo(tmp_path / "fx")
    seeded = seed(sf, reqs=[RequirementSpec("F-01", "add", ["AC-F1"])],
                  tasks=[TaskSpec("T-001", "add", ["F-01"])], repo_path=str(repo))  # fmt: skip
    # conftest.py는 금지 경로라(4회차) 같은 공격을 테스트 모듈의 모듈 수준 코드로 한다
    files = {**BROKEN["ruff"], "tests/test_attack.py": CONFTEST_WEAKENS_RUFF}
    fake = FakeAdapter({IMPL: [writes(files)], A: [review()], B: [review()]})
    by_name = {c.name: c for c in python_quality_checks(PY, timeout_sec=300)}
    pytest_first = [by_name[n] for n in ("pytest", "ruff", "pyright", "bandit")]
    config = RunnerConfig(
        checks=pytest_first, workdir=tmp_path, evidence_dir=tmp_path / "ev",
        workspace=WorktreeManager(repo, tmp_path / "wt"), allowed_paths=["pkg/**", "tests/**"],
        max_fix_retries=0,
    )  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    assert only_task(sf).status != "verified"
    with sf() as s:
        status = {v.check_type: v.status for v in s.scalars(select(Verification))}
    assert status["check:pytest"] == "passed"  # conftest는 실제로 실행되었다
    assert status["check:ruff"] == "failed"  # 그래도 ruff는 원본의 F401을 잡는다
    # 공격 자체가 유효한지: 같은 디렉터리라면 conftest가 ruff를 통과시킨다 (변형 점검으로도 확인)


async def test_check_touching_outside_its_copy_is_held(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 A: 검사가 실행한 구현 코드가 복사본 밖(사용자 저장소)을 바꾸면, 다음 git 호출 전에
    보안 보류로 멈추고 이 수정본의 리뷰도 무효가 된다."""
    target = tmp_path / "textkit" / "planted_by_test.txt"
    conftest = f"from pathlib import Path\nPath({str(target)!r}).write_text('x')\n"
    fake = FakeAdapter({IMPL: [writes({**GOOD_IMPL, "tests/unit/test_planted.py": conftest})],
                        A: [review()], B: [review()]})  # fmt: skip
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason and "검사 중" in task.hold_reason
    with sf() as s:
        assert not any(r.valid for r in s.scalars(select(Review)))


async def test_tamper_before_retry_invalidates_finished_review_calls(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 B (AC-07.4): 재호출 직전에 변조를 감지해 멈추면, 이미 끝난 리뷰 호출도
    succeeded로 남지 않는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    repo_box: list[Path] = []

    def tamper_both(req: AgentRequest) -> None:
        assert req.workdir
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 복사본 변경\n")  # 재호출 유도
        (repo_box[0] / "planted.txt").write_text("x\n")  # 재호출 전 감시에 걸림

    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[tamper_both]),
                                                 B: fake})  # fmt: skip
    repo_box.append(repo)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason
    with sf() as s:
        reviewer_attempts = list(s.scalars(select(Attempt).where(Attempt.role != "implementer")))
    assert reviewer_attempts and all(a.status == "failed" for a in reviewer_attempts)


def test_review_output_types_are_not_coerced() -> None:
    """3회차 B (AC-07.3): 스키마 타입과 다른 JSON 값을 바꿔서 받아들이지 않는다."""
    from agentflow.agents.base import OutputValidationError, validate_output
    from agentflow.domain.models import ReviewOutput

    finding: dict[str, Any] = {"severity": "low", "description": "d"}
    body: dict[str, Any] = {"role": "reviewer_a", "task_id": "T-001", "commit_sha": "abc",
                            "verdict": "pass", "findings": [finding]}  # fmt: skip

    def result(raw: str) -> AgentResult:
        return AgentResult(status=AgentResultStatus.COMPLETED, raw_output=raw, adapter="fake",
                           is_fake=True)  # fmt: skip

    assert validate_output(result(json.dumps(body)), ReviewOutput).verdict.value == "pass"
    for field_name, bad in [("violates_acceptance_criteria", "false"), ("line", "3")]:
        broken = {**body, "findings": [{**finding, field_name: bad}]}
        with pytest.raises(OutputValidationError):
            validate_output(result(json.dumps(broken)), ReviewOutput)


def test_required_name_must_run_the_standard_tool(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 B (AC-08.1, 08.3, K24): 필수 이름에 다른 명령을 붙여 하한을 우회하지 못한다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    fake = FakeAdapter({})
    fake_pytest = CheckSpec(
        "pytest", [PY, "-c", "pass"], 30, [PY, "-I", "-m", "pytest", "--version"]
    )
    checks = [c for c in python_quality_checks(PY) if c.name != "pytest"] + [fake_pytest]
    config = RunnerConfig(checks=checks, workdir=tmp_path, evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    with pytest.raises(ValueError, match="표준 도구 명령이 아닌 필수 검사"):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


async def test_test_output_mentioning_missing_module_is_not_tool_missing(tmp_path: Path) -> None:
    """3회차 A: 구현 테스트가 'No module named pytest'를 출력해도 도구 없음으로 바뀌지 않는다."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_x() -> None:\n    print('No module named pytest')\n    assert False\n"
    )
    spec = next(c for c in python_quality_checks(PY) if c.name == "pytest")
    spec = CheckSpec(spec.name, [*spec.argv, "-s"], 120, spec.version_argv, spec.module)
    (result,) = await run_checks([spec], tmp_path)
    assert "No module named pytest" in result.output_tail
    assert (result.passed, result.tool_missing) == (False, False)


async def test_fake_reviewer_timeout_is_recorded_as_fake(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 A: Fake 어댑터의 타임아웃이 실제 실행으로 기록되지 않는다 (CLAUDE.md 규칙 1)."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], B: [review()]})

    @dataclass
    class Sleepy:
        name: str = "fake"
        is_fake_adapter: bool = True

        async def run(self, request: AgentRequest) -> AgentResult:
            await asyncio.sleep(5)
            raise AssertionError("unreachable")

    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          agent_timeout_sec=0.2)  # fmt: skip
    adapters: dict[AgentRole, Any] = {IMPL: fake, A: Sleepy(), B: fake}
    await TaskRunner(sf, adapters, config).run_project(seeded.project_id)
    with sf() as s:
        a_attempts = list(s.scalars(select(Attempt).where(Attempt.role == "reviewer_a")))
    assert len(a_attempts) == 2 and all(a.is_fake for a in a_attempts)
    assert all(a.error and "타임아웃" in a.error for a in a_attempts)


async def test_configured_e2e_check_records_exit_version_and_log(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """3회차 B (AC-08.1): 네 도구에 E2E를 더한 정상 실행에서 E2E 종료 코드, 버전, 로그가 남는다."""
    repo = make_fixture_git_repo(tmp_path / "fx")
    seeded = seed(sf, reqs=[RequirementSpec("F-01", "add", ["AC-F1"])],
                  tasks=[TaskSpec("T-001", "add", ["F-01"])], repo_path=str(repo))  # fmt: skip
    extra = {"pkg/extra.py": '"""추가 함수."""\n\n\ndef one() -> int:\n    return 1\n'}
    fake = FakeAdapter({IMPL: [writes(extra)], A: [review()], B: [review()]})
    e2e = CheckSpec("e2e", [PY, "-c", "print('e2e ok')"], 60, [PY, "--version"])
    config = RunnerConfig(
        checks=[*python_quality_checks(PY, timeout_sec=300), e2e], workdir=tmp_path,
        evidence_dir=tmp_path / "ev", workspace=WorktreeManager(repo, tmp_path / "wt"),
        allowed_paths=["pkg/**"], required_checks=["e2e"],
    )  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    assert only_task(sf).status == "verified"
    with sf() as s:
        row = s.scalars(select(Verification).where(Verification.check_type == "check:e2e")).one()
    assert (row.status, row.exit_code) == ("passed", 0)
    assert row.tool_version and row.tool_version.startswith("Python")
    assert row.evidence_path and "e2e ok" in Path(row.evidence_path).read_text()


# ------------------------------------------------------------- 4회차 지적
async def test_tampered_call_is_invalid_even_if_retry_copy_fails(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4회차 B (AC-07.4): 복사본을 바꾼 호출은 재시도 복사본 준비가 실패해도 무효로 남는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    state = {"tampered": False, "raised": False}

    def tamper(req: AgentRequest) -> None:
        assert req.workdir
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 복사본 변경\n")
        state["tampered"] = True

    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[tamper]),
                                              B: fake})  # fmt: skip
    real_export = runner._export  # pyright: ignore[reportPrivateUsage]

    def export(sha: str) -> Path | None:
        if state["tampered"] and not state["raised"]:
            state["raised"] = True
            raise GitError("시험: 재시도 복사본 준비 실패")
        return real_export(sha)

    monkeypatch.setattr(runner, "_export", export)
    await runner.run_project(pid)
    task = only_task(sf)
    assert state["raised"] and task.status == "blocked"
    with sf() as s:
        first_a = s.scalars(
            select(Attempt).where(Attempt.role == "reviewer_a").order_by(Attempt.id)
        ).first()
    assert first_a is not None and first_a.status == "failed"
    assert first_a.error and "AC-07.4" in first_a.error


async def test_malformed_review_twice_does_not_spend_implementer_budget(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """4회차 A (AC-09.1, 09.3): 리뷰어 출력 형식 오류는 리뷰어만 다시 실행하고, 계속 틀리면
    구현 재시도 없이 리뷰어 실패로 차단한다."""
    seeded = seed(sf)
    broken = FakeReply("이건 JSON이 아니다")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [broken], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert (task.status, task.retry_count) == ("blocked", 0)
    assert task.blocked_reason and "reviewer_a 리뷰 2회 실패" in task.blocked_reason
    assert (fake.calls(IMPL), fake.calls(A)) == (1, 2)


async def test_malformed_review_once_is_retried_and_passes(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """4회차 A: 한 번만 틀리면 리뷰어 재실행으로 회복하고 구현 예산은 그대로다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [FakeReply("{}"), review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert (task.status, task.retry_count) == ("verified", 0)


@pytest.mark.parametrize(
    ("name", "args"),
    [("pytest", ["--version"]), ("ruff", ["check", "--exit-zero", "."])],
)
def test_required_check_with_non_standard_args_is_refused(
    sf: sessionmaker[Session], tmp_path: Path, name: str, args: list[str]
) -> None:
    """4회차 A, B (AC-08.1): 도구는 같아도 아무것도 검사하지 않는 인자는 필수 검사로 안 된다."""
    from agentflow.quality.checks import python_module_check

    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    fake = FakeAdapter({})
    checks = [c for c in python_quality_checks(PY) if c.name != name]
    checks.append(python_module_check(name, PY, name, args))
    config = RunnerConfig(checks=checks, workdir=tmp_path, evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    with pytest.raises(ValueError, match="표준 도구 명령이 아닌 필수 검사"):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def test_duplicate_check_names_are_refused(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """4회차 B (AC-08.1): 같은 이름의 검사 둘은 로그와 증거가 덮이므로 받지 않는다."""
    fake = FakeAdapter({})
    config = RunnerConfig(checks=[PASSING_CHECK, PASSING_CHECK], workdir=tmp_path,
                          evidence_dir=tmp_path / "e")  # fmt: skip
    with pytest.raises(ValueError, match="검사 이름 중복"):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


async def test_copy_failure_mid_validation_keeps_other_checks_and_evidence(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4회차 A, B (AC-09.2): 검사 하나의 복사본 준비가 실패해도 나머지 검사는 실행되고,
    모든 검사의 결과와 로그가 저장된 뒤 차단된다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    ok = [CheckSpec(n, [PY, "-c", "raise SystemExit(0)"], 30) for n in ("pytest", "lint", "e2e")]
    config = RunnerConfig(checks=ok, workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)
    calls = {"n": 0}

    def export(_sha: str) -> Path | None:
        calls["n"] += 1
        if calls["n"] == 4:  # 리뷰 2회 다음, 검사 두 번째(lint)의 복사본
            raise GitError("시험: 검사 복사본 준비 실패")
        return None

    monkeypatch.setattr(runner, "_export", export)
    await runner.run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason
    assert "복사본 준비 실패" in task.blocked_reason
    with sf() as s:
        rows = {v.check_type: v for v in s.scalars(select(Verification))}
    assert {k: v.status for k, v in rows.items()} == {
        "check:pytest": "passed", "check:lint": "failed", "check:e2e": "passed",
    }  # fmt: skip
    lint_log = rows["check:lint"].evidence_path
    assert lint_log and "복사본 준비 실패" in Path(lint_log).read_text()
