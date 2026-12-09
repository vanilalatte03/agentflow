"""D9(사용자 결정 Q1~Q4)와 M3 교차 리뷰 5회차 지적 회귀 테스트.

근거: docs/reviews/M3-AF-07-08-09/round5/response.md, docs/implementation-plan.md D9.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import ACCEPTANCE, Tagged, only_task, ws_runner
from test_worktree import GOOD_IMPL, writes

from agentflow.agents.codex import CodexAdapter
from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentResult, AgentRole, ReviewOutput
from agentflow.git.repo import GitError, WorktreeManager, run_git
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.schema import Attempt, Verification
from agentflow.quality.checks import python_quality_checks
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
