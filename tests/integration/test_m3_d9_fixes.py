"""D9(사용자 결정 Q1~Q4)와 M3 교차 리뷰 5회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round5/response.md, docs/implementation-plan.md D9.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import ACCEPTANCE, Tagged, checks_by_sha, only_task, ws_runner
from test_worktree import GOOD_IMPL, writes

from agentflow.agents.codex import CodexAdapter
from agentflow.agents.fake import FakeAdapter, FakeReply
from agentflow.domain.models import (
    AgentRequest,
    AgentResult,
    AgentResultStatus,
    AgentRole,
    ReviewOutput,
)
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import GitError, WorktreeManager, run_git
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Event, Review, Task, Verification
from agentflow.quality.checks import (
    CheckSpec,
    python_quality_checks,
    run_check,
    run_checks,
)
from agentflow.quality.suppressions import AddedLine, parse_unified_zero, scan
from agentflow.testing.sample_repo import make_sample_repo
from conftest import PASSING_CHECK, PY, implementer_ok, review, seed

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B
FAKE_CODEX = [PY, str(Path(__file__).resolve().parents[1] / "fixtures" / "fake_codex.py")]


# ------------------------------------------------------------- Q1 리뷰 로그
async def test_codex_defer_log_writes_nothing_and_returns_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D9 Q1: defer_log 요청이면 어댑터는 디스크에 쓰지 않고 본문을 돌려준다."""
    monkeypatch.setenv("FAKE_CODEX_SCENARIO", "ok_review")
    request = AgentRequest(
        run_id=1, task_id="T-1", role=B, prompt=json.dumps({"commit_sha": "abc"}),
        output_schema=ReviewOutput.model_json_schema(), workdir=str(tmp_path), defer_log=True,
    )  # fmt: skip
    out = await CodexAdapter(executable=FAKE_CODEX, log_dir=tmp_path / "logs").run(request)
    assert out.log_path is None and out.log_text and "# stdout" in out.log_text
    assert not (tmp_path / "logs").exists()


@dataclass
class LogEmitting:
    """리뷰 로그 본문을 돌려주는 가짜 리뷰어. 호출 시점에 디스크의 리뷰 로그를 살핀다."""

    inner: FakeAdapter
    evidence: Path
    delay: float = 0.0
    name: str = "fake"
    is_fake_adapter: bool = True
    seen_on_disk: list[list[str]] = field(default_factory=lambda: list[list[str]]())
    deferred: list[bool] = field(default_factory=lambda: list[bool]())

    async def run(self, request: AgentRequest) -> AgentResult:
        await asyncio.sleep(self.delay)
        self.seen_on_disk.append(sorted(str(p) for p in self.evidence.rglob("*.log")))
        self.deferred.append(request.defer_log)
        result = await self.inner.run(request)
        return result.model_copy(update={"log_text": f"{request.role.value} 리뷰 원문"})


async def test_review_logs_are_written_only_after_the_round_per_role(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """D9 Q1 (AC-07.2 v3): 먼저 끝난 리뷰어의 로그는 회차가 끝나기 전에 디스크에 없다.
    회차가 끝나면 역할별 디렉터리에 쓰이고 시도 기록에 경로가 남는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    ev = tmp_path / "e"
    fast, slow = LogEmitting(fake, ev), LogEmitting(fake, ev, delay=0.3)
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=ev)
    await TaskRunner(sf, {IMPL: fake, A: fast, B: slow}, config).run_project(seeded.project_id)  # type: ignore[dict-item]
    assert only_task(sf).status == "verified"
    assert slow.seen_on_disk == [[]], "A가 끝난 뒤에도 B 호출 시점에 A의 로그가 없어야 한다"
    assert fast.deferred == slow.deferred == [True]  # 실행기가 리뷰어에게 지연 기록을 요청
    with sf() as s:
        paths = {a.role: a.log_path for a in s.scalars(select(Attempt)) if a.role != "implementer"}
    for role in ("reviewer_a", "reviewer_b"):
        path = paths[role]
        assert path and f"review-logs/{role}/" in path
        assert Path(path).read_text() == f"{role} 리뷰 원문"


# ------------------------------------------------------------- Q2 보안 보류 예외
async def test_security_hold_skips_checks_by_design(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """D9 Q2 (AC-09.2 v3 예외): 리뷰 중 변조로 보안 보류되면 git을 더 부르지 않으므로
    그 수정본의 검사 결과가 없다. 리뷰는 무효다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    box: list[Path] = []

    def touch(_req: AgentRequest) -> None:
        with (box[0] / ".git" / "config").open("a") as f:
            f.write("[core]\n\tfsmonitor = /tmp/evil\n")

    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[touch]),
                                                 B: fake})  # fmt: skip
    box.append(repo)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason
    with sf() as s:
        kinds = {v.check_type for v in s.scalars(select(Verification))}
    assert "check:pytest" not in kinds


# ------------------------------------------------------------- Q3 검사 억제
def test_parse_and_scan_suppressions() -> None:
    """D9 Q3: 추가된 줄만 보고, 파일 수준과 줄 단위를 나눈다."""
    diff = (
        "diff --git a/pkg/a.py b/pkg/a.py\n--- a/pkg/a.py\n+++ b/pkg/a.py\n"
        "@@ -0,0 +1,3 @@\n+# ruff: noqa\n+import os  # noqa: F401\n+x = 1\n"
        "@@ -9 +12,2 @@\n+# pyright: basic\n+y = f()  # type: ignore\n"
    )
    lines = parse_unified_zero(diff)
    assert [(x.path, x.line) for x in lines] == [
        ("pkg/a.py", 1), ("pkg/a.py", 2), ("pkg/a.py", 3), ("pkg/a.py", 12), ("pkg/a.py", 13),
    ]  # fmt: skip
    found = scan(lines)
    assert [f.split(" | ")[0] for f in found.file_level] == ["ruff 파일 전체 억제",
                                                              "pyright 검사 수준 낮춤"]  # fmt: skip
    assert [f.split(" | ")[0] for f in found.line_level] == ["noqa", "type: ignore"]
    extra = scan([AddedLine("t.py", 1, "pytest.skip('x', allow_module_level=True)"),
                  AddedLine("t.py", 2, "@pytest.mark.skip"),
                  AddedLine("t.py", 3, "# type: ignore")])  # fmt: skip
    assert len(extra.file_level) == 2 and len(extra.line_level) == 1


async def test_file_level_suppression_fails_the_gate(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """D9 Q3: 새로 넣은 파일 수준 억제는 게이트 실패이고, 구현 에이전트가 그 사유를 받는다."""
    sneaky = {**GOOD_IMPL, "textkit/slug.py": "# ruff: noqa\n" + GOOD_IMPL["textkit/slug.py"]}
    fake = FakeAdapter({IMPL: [writes(sneaky), writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    task = only_task(sf)
    assert (task.status, task.retry_count) == ("verified", 1)
    with sf() as s:
        rows = [v.status for v in s.scalars(
            select(Verification).where(Verification.check_type == "check:suppressions")
            .order_by(Verification.id))]  # fmt: skip
    assert rows == ["failed", "passed"]
    second = [r.prompt for r in fake.requests if r.role is IMPL][1]
    assert "ruff 파일 전체 억제" in second


async def test_line_level_suppression_goes_to_both_reviewers(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """D9 Q3: 줄 단위 억제는 게이트를 막지 않고 두 리뷰어 입력에 같은 목록으로 들어간다."""
    body = GOOD_IMPL["textkit/slug.py"].replace("import re\n", "import re  # noqa: I001\n")
    fake = FakeAdapter(
        {IMPL: [writes({**GOOD_IMPL, "textkit/slug.py": body})], A: [review()], B: [review()]}
    )
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    await runner.run_project(pid)
    assert only_task(sf).status == "verified"
    prompts = [json.loads(r.prompt) for r in fake.requests if r.role is not IMPL]
    assert prompts[0]["added_suppressions"] == prompts[1]["added_suppressions"]
    assert prompts[0]["added_suppressions"]["file_level"] == []
    (item,) = prompts[0]["added_suppressions"]["line_level"]
    assert item.startswith("noqa | textkit/slug.py:1:")


# ------------------------------------------------------------- 5회차 비결정 항목
def test_export_root_must_not_sit_under_tool_config(tmp_path: Path) -> None:
    """5회차 A: 복사본 위치의 상위에 pyproject.toml 등이 있으면 시작하지 않는다.
    기본 위치는 어떤 프로젝트에도 속하지 않는 임시 디렉터리다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text("[tool.ruff]\n")
    with pytest.raises(GitError, match="상위에 검사 도구 설정"):
        WorktreeManager(repo, tmp_path / "wt", export_root=project / "runtime" / "exports")
    default = WorktreeManager(repo, project / "runtime" / "wt")  # 작업 공간은 어디든 된다
    assert not default.export_root.is_relative_to(project)


def test_reduced_checks_refused_with_real_adapter(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """5회차 B (AC-08.1, 08.3): 축소 검사는 시험 전용이다. 실제 어댑터와 함께 쓸 수 없다."""

    @dataclass
    class Real:
        name: str = "claude_code_cli"
        is_fake_adapter: bool = False

    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    config = RunnerConfig(checks=[ACCEPTANCE], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"),
                          required_checks=["pytest"], allow_reduced_checks=True)  # fmt: skip
    with pytest.raises(ValueError, match="allow_reduced_checks"):
        TaskRunner(sf, {IMPL: Real(), A: Real(), B: Real()}, config)  # type: ignore[dict-item]


@pytest.mark.parametrize(("python", "message"), [
    ("/bin/echo", "Python이 아님"),
    ("python3", "절대 경로"),
])  # fmt: skip
def test_standard_checks_need_a_real_python_outside_the_workspace(
    sf: sessionmaker[Session], tmp_path: Path, python: str, message: str
) -> None:
    """5회차 A: 인터프리터 자리를 바꿔 아무것도 검사하지 않는 설정을 받지 않는다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    fake = FakeAdapter({})
    config = RunnerConfig(checks=python_quality_checks(python), workdir=tmp_path,
                          evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    with pytest.raises(ValueError, match=message):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def test_user_repo_state_sees_ignored_file_changes(tmp_path: Path) -> None:
    """5회차 B (AC-07.4): git이 무시하는 파일의 변경도 사용자 저장소 감시에 잡힌다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    (repo / ".gitignore").write_text("*.log\n")
    run_git(["add", ".gitignore"], repo)
    run_git(["-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "-m", "ig"], repo)
    (repo / "debug.log").write_text("a\n")
    manager = WorktreeManager(repo, tmp_path / "wt")
    before = manager.user_repo_state()
    (repo / "debug.log").write_text("changed content\n")
    assert manager.user_repo_state() != before


async def test_unexpected_review_error_blocks_with_reason_after_checks(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5회차 A: 리뷰 단계의 예상 못 한 예외도 실행 루프를 죽이지 않는다. 검사를 남기고
    사유와 함께 차단한다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)

    def boom(*_args: Any) -> None:
        raise RuntimeError("시험: 리뷰 기록 실패")

    monkeypatch.setattr(runner, "_flush_review_logs", boom)
    monkeypatch.setattr(  # 로그 본문이 있어야 기록 단계에 들어간다
        fake, "run", _with_log_text(fake.run)
    )
    await runner.run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason
    assert "리뷰 단계 오류: RuntimeError" in task.blocked_reason
    with sf() as s:
        assert list(s.scalars(select(Verification)))


def _with_log_text(run: Any) -> Any:
    async def wrapped(request: AgentRequest) -> AgentResult:
        result: AgentResult = await run(request)
        return result.model_copy(update={"log_text": "x"})

    return wrapped


async def test_claude_records_the_model_that_did_most_of_the_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5회차 A (AC-07.5): 보조 모델이 먼저 나와도 주 모델을 기록한다."""
    from agentflow.agents.claude_code import ClaudeCodeAdapter

    usage = {
        "helper-small": {"inputTokens": 50, "outputTokens": 5},
        "main-large": {"inputTokens": 900, "outputTokens": 400, "cacheReadInputTokens": 3000},
    }
    monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", "ok_review")
    monkeypatch.setenv("FAKE_CLAUDE_MODEL_USAGE", json.dumps(usage))
    cli = [PY, str(Path(__file__).resolve().parents[1] / "fixtures" / "fake_claude.py")]
    request = AgentRequest(
        run_id=1, task_id="T-1", role=A, prompt=json.dumps({"commit_sha": "abc"}),
        output_schema=ReviewOutput.model_json_schema(), workdir=str(tmp_path),
    )  # fmt: skip
    out = await ClaudeCodeAdapter(executable=cli, log_dir=tmp_path / "l").run(request)
    assert out.model == "main-large"


# ------------------------------------------------------------- 6회차 지적
def test_unreadable_file_in_shared_git_changes_fingerprint_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 A high: 공유 .git의 읽을 수 없는 파일이 지문 계산을 죽이지 않고 지문을 바꾼다.
    root는 권한 000도 읽으므로 읽기 오류를 흉내 낸다."""
    repo = make_sample_repo(tmp_path / "r", install_hook=False)
    manager = WorktreeManager(repo, tmp_path / "wt")
    wt = manager.prepare("T-001", 3)
    before = manager.integrity_fingerprint(wt)
    planted = manager.common_dir / "zzz"
    planted.write_text("x")
    real_read = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == planted:
            raise PermissionError(13, "Permission denied")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    after = manager.integrity_fingerprint(wt)
    assert after != before


async def test_fingerprint_failure_after_implementer_is_a_security_hold(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 A high: 구현 뒤 지문 계산이 예외로 끝나면 실행 루프가 죽지 않고 보안 보류한다.
    죽으면 고아 복구 뒤 다음 실행이 변조된 .git에서 git을 부른다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})
    workspace = runner._config.workspace  # pyright: ignore[reportPrivateUsage]
    assert workspace is not None
    real = workspace.integrity_fingerprint
    calls = {"n": 0}

    def flaky(wt: Any) -> str:
        calls["n"] += 1
        if calls["n"] >= 2:  # 구현 직후부터
            raise PermissionError(13, "Permission denied")
        return real(wt)

    monkeypatch.setattr(workspace, "integrity_fingerprint", flaky)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason and ".git" in task.hold_reason
    assert fake.calls(A) == 0  # 리뷰 전에 멈췄다


async def test_reviewer_error_text_reaches_db_only_after_the_round(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """6회차 B (AC-07.2 v3): 실패한 리뷰 호출의 오류 본문(CLI 출력 일부)은 상대 리뷰가 끝나기
    전에 DB에 들어가지 않는다. 회차가 끝나면 실제 사유로 바뀐다."""
    seeded = seed(sf)
    crash = FakeReply(None, status=AgentResultStatus.ERROR, exit_code=1, error="CLI 출력 SECRET-77")
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [crash, review()], B: [review()]})
    seen: list[list[str | None]] = []

    @dataclass
    class Peeking:
        name: str = "fake"
        is_fake_adapter: bool = True

        async def run(self, request: AgentRequest) -> AgentResult:
            await asyncio.sleep(0.3)  # A의 실패 호출이 끝난 뒤
            with sf() as s:
                seen.append([a.error for a in s.scalars(select(Attempt))])
            return await fake.run(request)

    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    adapters: dict[AgentRole, Any] = {IMPL: fake, A: fake, B: Peeking()}
    await TaskRunner(sf, adapters, config).run_project(seeded.project_id)
    assert only_task(sf).status == "verified"
    assert seen and not any(e and "SECRET-77" in e for e in seen[0])
    with sf() as s:
        errors = [a.error for a in s.scalars(select(Attempt).where(Attempt.role == "reviewer_a"))]
    assert any(e and "SECRET-77" in e for e in errors)


async def test_review_error_and_tamper_in_same_round_is_still_a_hold(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 B (AC-09.2 v3): 리뷰 단계 오류가 있어도 변조 확인을 건너뛰지 않는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    box: list[Path] = []

    def touch(_req: AgentRequest) -> None:
        (box[0] / "planted.txt").write_text("x\n")

    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[touch]),
                                                 B: fake})  # fmt: skip
    box.append(repo)

    def boom(*_args: Any) -> None:
        raise RuntimeError("시험: 리뷰 기록 실패")

    monkeypatch.setattr(runner, "_flush_review_logs", boom)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason and "사용자 저장소" in task.hold_reason
    # 검사 직전 감시도 같은 변조를 잡지만, 사유가 어느 단계에서 감지했는지 정확해야 한다
    assert task.hold_reason.startswith("리뷰 중")
    with sf() as s:
        assert "check:pytest" not in {v.check_type for v in s.scalars(select(Verification))}


async def test_log_flush_failure_does_not_hide_a_tamper_hold(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6회차 A: 변조로 멈추는 중에 로그 기록이 실패해도 보안 보류가 일반 오류로 바뀌지 않는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    box: list[Path] = []

    def tamper(req: AgentRequest) -> None:
        assert req.workdir
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 복사본 변경\n")
        (box[0] / "planted.txt").write_text("x\n")

    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: Tagged(fake, before=[tamper]),
                                                 B: fake})  # fmt: skip
    box.append(repo)

    def boom(*_args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "_flush_review_logs", boom)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason


async def test_guard_runs_between_checks(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """6회차 B: 앞 검사(pytest)가 실행한 코드가 복사본 밖을 바꾸면, 다음 검사의 복사본을
    풀려고 git을 부르기 전에 보안 보류한다."""
    target = tmp_path / "textkit" / "planted_by_test.txt"
    attack = f"from pathlib import Path\nPath({str(target)!r}).write_text('x')\n"
    later = CheckSpec("lint", [PY, "-c", "raise SystemExit(0)"], 30)
    fake = FakeAdapter({IMPL: [writes({**GOOD_IMPL, "tests/unit/test_planted.py": attack})],
                        A: [review()], B: [review()]})  # fmt: skip
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake},
                               checks=[ACCEPTANCE, later])  # fmt: skip
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason and "검사 중" in task.hold_reason
    with sf() as s:
        kinds = {v.check_type for v in s.scalars(select(Verification))}
    assert "check:lint" not in kinds
    assert "check:pytest" in kinds  # 7회차 B (AC-08.1): 이미 실행한 검사의 증거는 남는다


async def test_workspace_gate_blocks_when_tools_are_not_installed(
    sf: sessionmaker[Session], tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """6회차 B (AC-08.3): 실제 작업 공간의 표준 게이트에서, 도구가 없는 인터프리터면 차단된다.
    시스템 파이썬 위치에 기대지 않고 도구 없는 가상환경을 직접 만든다."""
    venv = tmp_path_factory.mktemp("bare") / "venv"
    subprocess.run([PY, "-m", "venv", "--without-pip", str(venv)], check=True)  # noqa: S603
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    seeded = seed(sf, reqs=[RequirementSpec("S-01", "slugify", ["AC-1"])],
                  tasks=[TaskSpec("T-001", "slugify", ["S-01"])], repo_path=str(repo))  # fmt: skip
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    config = RunnerConfig(
        checks=python_quality_checks(str(venv / "bin" / "python")), workdir=tmp_path,
        evidence_dir=tmp_path / "e", workspace=WorktreeManager(repo, tmp_path / "wt"),
        allowed_paths=["textkit/**", "tests/unit/**"],
    )  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"


# ------------------------------------------------------------- 7회차 지적
async def test_security_hold_halts_other_tasks_of_the_project(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """7회차 B (AC-09.2 v3): 한 작업이 보안 보류되면 같은 저장소의 다른 작업도 git을 부르지
    않게 실행을 멈춘다. 보류가 남아 있으면 다음 실행도 아무 작업을 시작하지 않는다."""
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    seeded = seed(
        sf,
        reqs=[RequirementSpec("S-01", "slugify", ["AC-1"])],
        tasks=[TaskSpec("T-001", "첫 작업", ["S-01"]), TaskSpec("T-002", "둘째 작업", ["S-01"])],
        repo_path=str(repo),
    )
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})

    def touch(_req: AgentRequest) -> None:
        with (repo / ".git" / "config").open("a") as f:
            f.write("[core]\n\tfsmonitor = /tmp/evil\n")

    config = RunnerConfig(
        checks=[ACCEPTANCE], workdir=tmp_path, evidence_dir=tmp_path / "ev",
        workspace=WorktreeManager(repo, tmp_path / "wt"),
        allowed_paths=["textkit/**", "tests/unit/**"],
        required_checks=["pytest"], allow_reduced_checks=True,
    )  # fmt: skip
    runner = TaskRunner(sf, {IMPL: fake, A: Tagged(fake, before=[touch]), B: fake}, config)
    await runner.run_project(seeded.project_id)
    assert fake.calls(IMPL) == 1, "둘째 작업은 시작하지 않아야 한다"
    with sf() as s:
        held = [t.key for t in s.scalars(select(Task)) if t.hold_reason]
    assert held == ["T-001"]
    await runner.run_project(seeded.project_id)  # 사람이 풀기 전 다시 실행
    assert fake.calls(IMPL) == 1


async def test_check_log_write_failure_does_not_stop_other_checks(tmp_path: Path) -> None:
    """7회차 B (AC-08.1, AC-09.2): 로그를 못 써도 다음 검사는 돌고, 증거 없는 결과는 통과가
    아니다."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")  # 디렉터리를 만들 수 없는 위치
    ok = [CheckSpec(n, [PY, "-c", "raise SystemExit(0)"], 30) for n in ("one", "two")]
    results = await run_checks(ok, tmp_path, blocker / "logs")
    assert [(r.name, r.passed, r.log_path) for r in results] == [
        ("one", False, None), ("two", False, None),
    ]  # fmt: skip


async def test_review_log_write_failure_still_invalidates_tampered_call(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """7회차 B (AC-07.4): 리뷰 로그를 못 써도 복사본을 바꾼 호출은 무효로 남는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})

    def tamper(req: AgentRequest) -> None:
        assert req.workdir
        (Path(req.workdir) / "textkit" / "slug.py").write_text("# 복사본 변경\n")

    emitting = _LogText(Tagged(fake, before=[tamper]))
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: emitting, B: fake})
    real_write = Path.write_text

    def write_text(self: Path, *args: Any, **kw: Any) -> int:
        if "review-logs" in str(self):
            raise OSError(28, "No space left on device")
        return real_write(self, *args, **kw)

    monkeypatch.setattr(Path, "write_text", write_text)
    await runner.run_project(pid)
    assert only_task(sf).status == "verified"  # 재실행한 리뷰로 회복
    with sf() as s:
        first = s.scalars(
            select(Attempt).where(Attempt.role == "reviewer_a").order_by(Attempt.id)
        ).first()
        reviews = [r.valid for r in s.scalars(
            select(Review).where(Review.role == "reviewer_a").order_by(Review.id))]  # fmt: skip
        failed_logs = list(
            s.scalars(select(Event).where(Event.event_type == "review_log_write_failed"))
        )
    assert first is not None and first.status == "failed"
    assert reviews == [False, True]
    assert failed_logs  # 로그를 못 쓴 사실은 사라지지 않는다


@dataclass
class _LogText:
    inner: Any
    name: str = "fake"
    is_fake_adapter: bool = True

    async def run(self, request: AgentRequest) -> AgentResult:
        result: AgentResult = await self.inner.run(request)
        return result.model_copy(update={"log_text": "리뷰 원문"})


async def test_reviewer_copies_in_fix_round_hold_nothing_from_earlier_reviews(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """7회차 B, 10회차 B (AC-07.2 v4): 첫 회차와 수정 회차 모두 두 리뷰어의 작업 공간 복사본이
    파일 목록, 내용, 권한까지 같고, 이전 리뷰의 결과가 어느 파일에도 들어 있지 않다."""
    find_a = {"severity": "high", "description": "작업공간표식 ALPHA-5531"}
    find_b = {"severity": "high", "description": "작업공간표식 BRAVO-6642"}
    contents: dict[tuple[int, AgentRole], dict[str, str]] = {}
    counter: dict[AgentRole, int] = {A: 0, B: 0}

    def record(role: AgentRole) -> Any:
        def hook(req: AgentRequest) -> None:
            assert req.workdir
            root = Path(req.workdir)
            counter[role] += 1
            # 파일 목록, 내용, 권한을 함께 본다. 디렉터리도 권한을 비교한다 (10회차 B, AC-07.2 v4)
            contents[(counter[role], role)] = {
                str(q.relative_to(root)): (
                    f"{oct(q.lstat().st_mode)}|"
                    + (q.read_text(errors="replace") if q.is_file() and not q.is_symlink() else "")
                )
                for q in root.rglob("*")
            }

        return hook

    fake = FakeAdapter({
        IMPL: [writes(GOOD_IMPL), writes({**GOOD_IMPL, "textkit/slug.py":
                                          GOOD_IMPL["textkit/slug.py"] + "# 수정\n"})],
        A: [review("changes_requested", [find_a]), review()],
        B: [review("changes_requested", [find_b]), review()],
    })  # fmt: skip
    runner, pid, _ = ws_runner(sf, tmp_path, {
        IMPL: fake, A: Tagged(fake, before=[record(A), record(A)]),
        B: Tagged(fake, before=[record(B), record(B)]),
    })  # fmt: skip
    await runner.run_project(pid)
    assert only_task(sf).status == "verified"
    assert contents[(1, A)] == contents[(1, B)]  # 첫 회차도 같은 입력이다
    second_a, second_b = contents[(2, A)], contents[(2, B)]
    assert second_a == second_b
    assert any("수정" in v for v in second_a.values())  # 2회차 수정본이 양쪽에 들어 있다
    blob = "\n".join(second_a.values())
    assert "ALPHA-5531" not in blob and "BRAVO-6642" not in blob


async def test_guard_baseline_failure_blocks_instead_of_crashing(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """7회차 A, 9회차 B: 리뷰 전 감시 기준을 못 잡으면(git 오류 등) 실행 루프가 죽지 않고,
    변조 여부를 알 수 없으므로 보안 보류한다 (AC-09.2 v3 예외)."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake})

    def broken(_wt: Any) -> Any:
        raise GitError("시험: git status 실패")

    monkeypatch.setattr(runner, "_tamper_guard", broken)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason
    assert "감시 기준 준비 실패" in task.blocked_reason
    assert task.hold_reason and "변조 의심" in task.hold_reason
    assert fake.calls(A) == 0


# ------------------------------------------------------------- 8회차 지적
async def test_cross_model_is_not_claimed_when_a_reviewer_was_never_called(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8회차 B (AC-07.5): 한쪽 리뷰어가 호출되지 않은 회차는 교차 모델로 기록하지 않는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    other = Tagged(fake, name="codex_cli")  # 어댑터 이름이 다르면 원래는 교차 모델이다
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e")
    runner = TaskRunner(sf, {IMPL: fake, A: fake, B: other}, config)  # type: ignore[dict-item]
    calls = {"n": 0}

    def export(_sha: str) -> Path | None:
        calls["n"] += 1
        if calls["n"] == 1:  # 먼저 준비하는 리뷰어 한쪽만 실패
            raise GitError("시험: 복사본 준비 실패")
        return None

    monkeypatch.setattr(runner, "_export", export)
    await runner.run_project(seeded.project_id)
    with sf() as s:
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    payload = json.loads(ev.payload_json)
    assert (payload["cross_model"], payload["cross_model_basis"]) == (False, "reviewer_not_called")
    assert len(payload["adapters"]) == 1


async def test_review_feedback_is_kept_when_the_round_ends_in_an_environment_block(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """8회차 B (AC-09.1): 리뷰 결함과 도구 누락이 겹쳐 차단되어도 결함은 저장되어, 사람이
    차단을 풀고 다시 실행할 때 구현 에이전트가 받는다."""
    seeded = seed(sf)
    finding = {"severity": "high", "description": "차단 뒤에도 전달될 결함 GAMMA-3310"}
    fake = FakeAdapter(
        {IMPL: [implementer_ok()], A: [review("changes_requested", [finding])], B: [review()]}
    )
    ghost = CheckSpec("ghost", [PY, "-m", "agentflow_no_such_tool_xyz"], 30)
    config = RunnerConfig(checks=[ghost], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"
    assert task.last_feedback_json and "GAMMA-3310" in task.last_feedback_json


async def test_suppression_scan_failure_still_runs_reviews_and_checks(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8회차 B (AC-09.2): 억제 목록을 못 구해도 두 리뷰와 검사 전체를 실행하고, 억제 검사는
    실패로 남는다 (모르면 통과시키지 않는다)."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: fake, A: fake, B: fake}, max_fix_retries=0)

    def broken(*_args: Any) -> Any:
        raise GitError("시험: git diff 실패")

    monkeypatch.setattr(runner, "_scan_suppressions", broken)
    await runner.run_project(pid)
    assert only_task(sf).status != "verified"
    assert fake.calls(A) >= 1 and fake.calls(B) >= 1
    with sf() as s:
        rows = {v.check_type: v.status for v in s.scalars(select(Verification))}
    assert rows["check:pytest"] == "passed"
    assert rows["check:suppressions"] == "failed"


async def test_cancelled_check_kills_its_process_group(tmp_path: Path) -> None:
    """8회차 A: 실행이 취소되어도 구현 코드를 돌리던 검사 프로세스를 남기지 않는다."""
    pid_file = tmp_path / "pid"
    script = (
        "import os, sys, time; "
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    )
    task = asyncio.create_task(run_check(CheckSpec("slow", [PY, "-c", script], 120), tmp_path))
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    stat = Path(f"/proc/{pid}/stat")
    # 컨테이너의 PID 1이 거두지 않으면 좀비(Z)로 남을 수 있다. 실행 중(R, S)이면 안 된다
    assert not stat.exists() or stat.read_text().split()[2] == "Z"


# ------------------------------------------------------------- 9회차 지적
async def test_check_findings_survive_a_missing_tool_in_the_same_round(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """9회차 B (AC-09.1): 도구 누락과 다른 검사의 코드 결함이 같은 회차에 나와도, 그 결함은
    저장되어 차단을 풀고 다시 실행할 때 구현 에이전트가 받는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    failing = CheckSpec("lint", [PY, "-c", "print('DELTA-4471'); raise SystemExit(1)"], 30)
    ghost = CheckSpec("ghost", [PY, "-m", "agentflow_no_such_tool_xyz"], 30)
    config = RunnerConfig(checks=[failing, ghost], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"
    assert task.last_feedback_json and "검사 실패: lint" in task.last_feedback_json
    assert "DELTA-4471" in task.last_feedback_json


def test_symlink_pair_cannot_escape_the_copy_together(tmp_path: Path) -> None:
    """9회차 A: 하나씩은 안을 가리키지만 함께 쓰면 밖을 가리키는 링크 조합을 거절한다."""
    repo = tmp_path / "r"
    (repo / "q").mkdir(parents=True)
    (repo / "a.txt").write_text("x\n")
    (repo / "q" / "b").symlink_to("d/../..")  # 쓰는 시점에는 q/d가 없어 안을 가리킨다
    (repo / "q" / "d").symlink_to("..")
    run_git(["init", "-q", "-b", "main"], repo)
    run_git(["add", "-A"], repo)
    run_git(["-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "-m", "l"], repo)
    sha = run_git(["rev-parse", "HEAD"], repo).strip()
    manager = WorktreeManager(repo, tmp_path / "wt")
    with pytest.raises(GitError, match="링크"):
        manager.export(sha)


def test_venv_interpreter_inside_the_workspace_is_refused(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """9회차 A: 가상환경의 python은 시스템 python을 가리키는 링크라도, 가상환경이 작업 공간
    안에 있으면 받지 않는다. 그 가상환경의 site-packages는 구현 에이전트가 바꿀 수 있다."""
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    venv = repo / ".venv"
    subprocess.run([PY, "-m", "venv", "--without-pip", str(venv)], check=True)  # noqa: S603
    python = venv / "bin" / "python"
    assert python.resolve() != python.absolute()  # 링크다
    fake = FakeAdapter({})
    config = RunnerConfig(checks=python_quality_checks(str(python)), workdir=tmp_path,
                          evidence_dir=tmp_path / "e",
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    with pytest.raises(ValueError, match="작업 공간 안"):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


def test_allow_unisolated_is_recorded_in_run_config(tmp_path: Path) -> None:
    """9회차 A: 격리 없이 돈 실행인지가 실행 설정 기록에 남는다."""
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path,
                          allow_unisolated=True)  # fmt: skip
    assert config.snapshot()["allow_unisolated"] is True


# ------------------------------------------------------------- 10회차 지적
def _nothing(_req: AgentRequest) -> None:
    return None


def _cyclic_links(req: AgentRequest) -> None:
    assert req.workdir
    d = Path(req.workdir) / "textkit" / "loop"
    d.mkdir(parents=True, exist_ok=True)
    (d / "a").symlink_to("b")
    (d / "b").symlink_to("a")
    (d / "c").symlink_to("a")


def test_cyclic_symlinks_fail_the_export_as_git_error(tmp_path: Path) -> None:
    """10회차 B: 순환 링크(a -> b, b -> a, c -> a)는 RuntimeError가 아니라 복사본 준비 실패
    (GitError)로 끝난다. 실행기는 GitError만 역할별, 검사별 실패로 바꿔 기록한다."""
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "f.txt").write_text("x\n")
    for name, to in (("a", "b"), ("b", "a"), ("c", "a")):
        (repo / name).symlink_to(to)
    run_git(["init", "-q", "-b", "main"], repo)
    run_git(["add", "-A"], repo)
    run_git(["-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "-m", "l"], repo)
    sha = run_git(["rev-parse", "HEAD"], repo).strip()
    with pytest.raises(GitError, match="내보내기 실패"):
        WorktreeManager(repo, tmp_path / "wt").export(sha)


async def test_cyclic_symlinks_in_fix_round_block_after_every_check_is_recorded(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """10회차 B (AC-09.2): 정상 수정본이 수정 요청을 받은 뒤 순환 링크가 든 수정본이 오면,
    리뷰는 복사본 준비 실패로 기록되고, 설정된 검사는 모두 실패 행으로 남은 뒤 사유와 함께
    차단된다. 실행이 예외로 끝나지 않는다."""
    finding = {"severity": "high", "description": "고칠 것"}
    second = {**GOOD_IMPL, "textkit/slug.py": GOOD_IMPL["textkit/slug.py"] + "# 수정\n"}
    fake = FakeAdapter({
        IMPL: [writes(GOOD_IMPL), writes(second)],
        A: [review("changes_requested", [finding]), review()],
        B: [review(), review()],
    })  # fmt: skip
    lint = CheckSpec("lint", [PY, "-c", "pass"], 30)
    runner, pid, _ = ws_runner(sf, tmp_path, {IMPL: Tagged(fake, before=[_nothing, _cyclic_links]),
                                              A: fake, B: fake},
                               checks=[lint, ACCEPTANCE])  # fmt: skip
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason
    assert "복사본" in task.blocked_reason
    by_sha = checks_by_sha(sf)
    assert len(by_sha) == 2  # 첫 수정본(통과)과 순환 링크 수정본
    assert {"check:lint": "failed", "check:pytest": "failed"} in by_sha.values()
    assert {"check:lint": "passed", "check:pytest": "passed"} in by_sha.values()


def test_check_names_that_collide_as_log_paths_are_refused(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """10회차 B (AC-08.1): `./ruff`처럼 다른 검사와 같은 로그 파일이 되는 이름은 설정에서
    거절한다. 대소문자만 다른 이름(대소문자 구분 없는 파일 시스템)도 거절한다."""
    fake = FakeAdapter({})
    for bad in ("./ruff", "Ruff", "../x", "a/b", ""):
        config = RunnerConfig(
            checks=[PASSING_CHECK, CheckSpec(bad, [PY, "-c", "pass"], 30)],
            workdir=tmp_path, evidence_dir=tmp_path / "e",
        )  # fmt: skip
        with pytest.raises(ValueError, match="검사 이름 형식"):
            TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


async def test_check_with_unsafe_name_never_passes(tmp_path: Path) -> None:
    """10회차 B (AC-08.1): 실행기 밖에서 불러도 형식 밖의 이름은 로그를 쓰지 않고 통과가 아니다."""
    result = await run_check(CheckSpec("./x", [PY, "-c", "pass"], 30), tmp_path, tmp_path / "l")
    assert not result.passed and result.log_path is None
    assert not (tmp_path / "x.log").exists() and not (tmp_path / "l").exists()


async def test_check_failure_is_kept_when_its_version_lookup_also_fails(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """10회차 B (AC-09.1): 검사가 결함을 보고하며 실패하고 버전 조회도 실패하면, 환경 오류로
    차단하되 그 검사의 결함은 저장되어 차단을 푼 뒤 구현 에이전트가 받는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    e2e = CheckSpec("e2e", [PY, "-c", "print('ECHO-8812'); raise SystemExit(1)"], 30,
                    version_argv=[PY, "-c", "raise SystemExit(3)"])  # fmt: skip
    config = RunnerConfig(checks=[e2e], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"
    assert task.last_feedback_json and "검사 실패: e2e" in task.last_feedback_json
    assert "ECHO-8812" in task.last_feedback_json


async def test_passing_check_without_version_is_not_reported_as_a_code_finding(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """10회차 B: 반대로 검사 자체는 통과했고 버전만 확인하지 못했으면 환경 오류일 뿐이다.
    구현 에이전트에게 코드 결함으로 보내지 않는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    e2e = CheckSpec("e2e", [PY, "-c", "pass"], 30, version_argv=[PY, "-c", "raise SystemExit(3)"])
    config = RunnerConfig(checks=[e2e], workdir=tmp_path, evidence_dir=tmp_path / "e")
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status == "blocked" and task.blocked_reason == "필수 검사 도구 없음"
    assert not task.last_feedback_json or "검사 실패: e2e" not in task.last_feedback_json


def test_config_planted_above_the_copies_later_stops_the_next_export(tmp_path: Path) -> None:
    """10회차 A: 생성 뒤 복사본의 부모에 검사 도구 설정이 생기면(앞 검사가 실행한 코드),
    다음 내보내기를 거절한다. 생성 때 한 번만 보면 수정 회차의 게이트가 그 설정을 읽는다."""
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    sha = run_git(["rev-parse", "HEAD"], repo).strip()
    manager = WorktreeManager(repo, tmp_path / "wt", export_root=tmp_path / "exports")
    manager.export(sha)
    (tmp_path / "exports" / "ruff.toml").write_text("exclude = ['*']\n")
    with pytest.raises(GitError, match="상위에 검사 도구 설정"):
        manager.export(sha)


async def test_check_output_secrets_are_masked_in_saved_feedback(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """10회차 A (CLAUDE.md 6): 검사 출력의 비밀값은 DB의 피드백과 구현 에이전트 입력에서
    가려진다."""
    seeded = seed(sf)
    token = "ghp_" + "Z" * 30
    fake = FakeAdapter({IMPL: [implementer_ok(), implementer_ok()], A: [review(), review()],
                        B: [review(), review()]})  # fmt: skip
    leaky = CheckSpec("lint", [PY, "-c", f"print('{token}'); raise SystemExit(1)"], 30)
    config = RunnerConfig(checks=[leaky], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          max_fix_retries=1)  # fmt: skip
    prompts: list[str] = []
    impl = Tagged(fake, before=[lambda r: prompts.append(r.prompt)] * 2)  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType, reportUnknownArgumentType]
    await TaskRunner(sf, {IMPL: impl, A: fake, B: fake}, config).run_project(seeded.project_id)  # type: ignore[dict-item]
    task = only_task(sf)
    assert task.last_feedback_json and "검사 실패: lint" in task.last_feedback_json
    assert token not in task.last_feedback_json and "REDACTED" in task.last_feedback_json
    assert len(prompts) == 2 and "검사 실패: lint" in prompts[1]
    assert token not in prompts[1]


# ------------------------------------------------------------- 11회차 지적
@dataclass
class RealLooking:
    """is_fake=False를 돌려주는 시험 스텁. 격리 없이 돌면 증거가 실제로 남는지 본다."""

    inner: FakeAdapter
    name: str = "real-looking"
    usage: dict[str, Any] | None = None

    async def run(self, request: AgentRequest) -> AgentResult:
        result = await self.inner.run(request)
        update: dict[str, Any] = {"is_fake": False, "adapter": self.name}
        if self.usage is not None:
            update["usage"] = self.usage
        return result.model_copy(update=update)


async def test_unisolated_run_never_produces_real_evidence(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """11회차 B (AC-08.1, 08.3): 실제 어댑터로 작업 공간 없이(allow_unisolated) 돌면 필수 도구
    검증을 건너뛰므로, 그 결과는 verified여도 실제 증거로 기록되지 않는다."""
    seeded = seed(sf)
    stub = RealLooking(FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]}))
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          allow_unisolated=True)  # fmt: skip
    await TaskRunner(sf, {IMPL: stub, A: stub, B: stub}, config).run_project(seeded.project_id)
    assert only_task(sf).status == "verified"
    with sf() as s:
        rows = list(s.scalars(select(Verification)))
    assert rows and all(v.is_fake for v in rows)


@pytest.mark.parametrize(
    ("checks", "message"),
    [([], "비어 있음"), ([PASSING_CHECK, CheckSpec("e2e", [], 30, version_argv=[PY, "-V"])],
                       "실행 명령이 빈 검사")],
)  # fmt: skip
def test_empty_check_list_or_empty_command_is_refused(
    sf: sessionmaker[Session], tmp_path: Path, checks: list[CheckSpec], message: str
) -> None:
    """11회차 B (AC-08.3, 09.2): 검사가 하나도 없거나 실행 명령이 빈 검사는 설정에서 거절한다.
    빈 검사 목록은 검사 없이 통과했고, 빈 명령은 실행 중 예외로 나머지 검사를 건너뛰었다."""
    fake = FakeAdapter({})
    config = RunnerConfig(checks=checks, workdir=tmp_path, evidence_dir=tmp_path / "e")
    with pytest.raises(ValueError, match=message):
        TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config)


async def test_empty_command_check_fails_without_raising(tmp_path: Path) -> None:
    """11회차 B (AC-09.2): 실행기 밖에서 빈 명령 검사를 돌려도 예외 없이 실패로 끝나고,
    뒤 검사는 실행된다."""
    results = await run_checks(
        [CheckSpec("e2e", [], 30), CheckSpec("lint", [PY, "-c", "pass"], 30)], tmp_path,
        tmp_path / "l",
    )  # fmt: skip
    assert [(r.name, r.passed) for r in results] == [("e2e", False), ("lint", True)]
    assert results[0].log_path is not None


async def test_reviewer_usage_keeps_only_numbers(sf: sessionmaker[Session], tmp_path: Path) -> None:
    """11회차 B (AC-07.2): 리뷰어 usage는 회차 중에 저장되므로 숫자만 남긴다. CLI 응답이
    usage에 넣은 문자열은 DB에 들어가지 않는다."""
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    usage = {"input_tokens": 7, "note": "USAGE-MARK-3391", "nested": {"cached": 2, "s": "x"},
             "flag": True, "items": ["USAGE-MARK-3391"]}  # fmt: skip
    a = RealLooking(fake, name="fake", usage=usage)
    a_fake = Tagged(fake)  # 나머지는 Fake 그대로
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          allow_unisolated=True)  # fmt: skip
    await TaskRunner(sf, {IMPL: a_fake, A: a, B: a_fake}, config).run_project(seeded.project_id)
    with sf() as s:
        stored = [x.usage_json for x in s.scalars(select(Attempt)) if x.role == "reviewer_a"]
    assert stored == [json.dumps({"input_tokens": 7, "nested": {"cached": 2}})]


async def test_fake_reviews_make_isolated_evidence_fake(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """ADR-0008 (11회차 대응으로 위치 이동): 작업 공간과 표준 검사 네 개로 돌아도, 리뷰가 Fake면
    구현이 실제여도 증거는 Fake다. 격리 없는 실행은 항상 Fake라서 이 규칙은 여기서 시험한다."""
    from test_worktree import seed_sample

    from agentflow.testing.sample_repo import ALLOWED_PATHS

    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    impl = RealLooking(fake)
    repo = make_sample_repo(tmp_path / "textkit", install_hook=False)
    config = RunnerConfig(checks=python_quality_checks(PY), workdir=tmp_path,
                          evidence_dir=tmp_path / "ev", allowed_paths=ALLOWED_PATHS,
                          workspace=WorktreeManager(repo, tmp_path / "wt"))  # fmt: skip
    pid = seed_sample(sf, repo)
    await TaskRunner(sf, {IMPL: impl, A: fake, B: fake}, config).run_project(pid)  # type: ignore[dict-item]
    assert only_task(sf).status == "verified"
    with sf() as s:
        rows = list(s.scalars(select(Verification)))
    assert {v.check_type for v in rows} >= {"check:ruff", "check:pyright", "check:bandit",
                                           "check:pytest"}  # fmt: skip
    # 경로 검사 행은 리뷰 전에 구현 결과만으로 기록하므로 구현의 Fake 여부를 따른다
    judged = [v for v in rows if v.check_type != "check:allowed_paths"]
    assert any(v.check_type == "task_verified" for v in judged)
    assert all(v.is_fake for v in judged)


async def test_failed_check_without_exit_code_does_not_pass(
    sf: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """11회차 A: 종료 코드를 얻지 못한 실패 결과(도구 없음이 아님)도 게이트를 통과하지 않는다."""
    import agentflow.orchestration.runner as runner_module
    from agentflow.quality.checks import CheckResult

    async def no_code(specs: list[CheckSpec], *_a: Any) -> list[CheckResult]:
        return [CheckResult(specs[0].name, False, None, True, False, 0, "멈춤")]

    monkeypatch.setattr(runner_module, "run_checks", no_code)
    seeded = seed(sf)
    fake = FakeAdapter({IMPL: [implementer_ok()], A: [review()], B: [review()]})
    config = RunnerConfig(checks=[PASSING_CHECK], workdir=tmp_path, evidence_dir=tmp_path / "e",
                          max_fix_retries=0)  # fmt: skip
    await TaskRunner(sf, {IMPL: fake, A: fake, B: fake}, config).run_project(seeded.project_id)
    task = only_task(sf)
    assert task.status != "verified"
    assert task.last_feedback_json and "종료 코드 없음" in task.last_feedback_json
