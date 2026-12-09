"""M3 실제 실행: 심은 결함을 실제 리뷰어가 찾고, 실제 구현 에이전트가 고치는지 본다.

- 구현 1회차: 결함을 심은 코드(앞뒤 하이픈을 지우지 않음)를 쓰는 가짜 구현 (is_fake=True로 기록).
- 구현 2회차부터: 실제 Claude Code (리뷰나 게이트의 피드백을 받아 수정).
- 리뷰 A: 실제 Claude Code, 리뷰 B: 실제 Codex (교차 모델).
- 검사: pytest, Ruff, Pyright, Bandit (python_quality_checks).
- 사용자 구독 사용량(Claude, Codex)을 쓴다 (2026-12-09 사용자 승인: M3 진행).

사용법: uv run python scripts/m3_real_run.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.agents.codex import CodexAdapter
from agentflow.domain.models import AgentRequest, AgentResult, AgentResultStatus, AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import WorktreeManager, run_git
from agentflow.orchestration.planning import approve_baseline, create_baseline, create_tasks
from agentflow.orchestration.projects import register_project
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.db import init_db, make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Event, Review, Run, Task, Verification
from agentflow.quality.checks import python_quality_checks
from agentflow.reporting.progress import compute_progress
from agentflow.testing.sample_repo import (
    ALLOWED_PATHS,
    hook_marker,
    make_sample_repo,
    requirements_text,
)

ROOT = Path(__file__).resolve().parent.parent

S01 = RequirementSpec(
    "S-01",
    "textkit.slug.slugify(text: str) -> str를 구현한다.",
    [
        "AC-S01.1 영문 대문자는 소문자로 바꾼다.",
        "AC-S01.2 한글 음절(가~힣)과 숫자, 영문자는 그대로 둔다.",
        "AC-S01.3 그 밖의 문자(공백, 문장부호, 기호)가 하나 이상 이어지면 하이픈 하나로 바꾼다.",
        "AC-S01.4 결과의 앞뒤 하이픈은 제거한다.",
        "AC-S01.5 남는 문자가 없으면 빈 문자열을 돌려준다.",
        "AC-S01.6 단위 테스트를 tests/unit/에 추가한다.",
    ],
)

# 심은 결함: AC-S01.4(앞뒤 하이픈 제거)와 AC-S01.5를 어긴다. 단위 테스트도 그 결함을 덮는다.
PLANTED = {
    "textkit/slug.py": (
        '"""URL용 slug 생성."""\n\nimport re\n\n\ndef slugify(text: str) -> str:\n'
        '    return re.sub(r"[^0-9A-Za-z가-힣]+", "-", text).lower()\n'
    ),
    "tests/unit/test_slug.py": (
        "from textkit.slug import slugify\n\n\ndef test_basic() -> None:\n"
        '    assert slugify("Hello World") == "hello-world"\n'
    ),
}


class PlantedThenReal:
    """1회차는 결함을 심은 코드를 쓰고(가짜로 표시), 이후는 실제 Claude에 맡긴다."""

    name = "planted_then_claude"

    def __init__(self, real: ClaudeCodeAdapter) -> None:
        self.real = real
        self.calls = 0

    async def run(self, request: AgentRequest) -> AgentResult:
        self.calls += 1
        if self.calls > 1:
            return await self.real.run(request)
        if request.workdir is None:
            raise RuntimeError("작업 공간 없이 결함을 심을 수 없음")
        for rel, body in PLANTED.items():
            path = Path(request.workdir) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        out: dict[str, Any] = {
            "task_id": request.task_id,
            "summary": "결함을 심은 구현 (시험용)",
            "changed_files": [],
        }
        return AgentResult(
            status=AgentResultStatus.COMPLETED,
            raw_output=json.dumps(out),
            adapter="planted_defect",
            is_fake=True,
        )


async def main() -> int:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    work = ROOT / "runtime" / "m3-real" / stamp
    evidence = ROOT / "docs" / "evidence" / "m3" / f"real-run-{stamp}"
    work.mkdir(parents=True)
    repo = make_sample_repo(work / "textkit")
    (repo / "REQUIREMENTS.md").write_text(requirements_text())
    run_git(["add", "REQUIREMENTS.md"], repo)
    owner = ["-c", "user.name=Sample Owner", "-c", "user.email=owner@example.invalid"]
    run_git([*owner, "commit", "--no-verify", "-q", "-m", "docs"], repo)
    hook_marker(repo).unlink(missing_ok=True)

    engine = make_engine(work / "agentflow.db")
    init_db(engine)
    sf = make_session_factory(engine)
    with sf.begin() as s:
        project = register_project(s, "textkit", str(repo), "REQUIREMENTS.md")
        baseline = create_baseline(s, project.id, (repo / "REQUIREMENTS.md").read_bytes(), [S01])
        approve_baseline(s, baseline.id)
        create_tasks(s, baseline.id, [TaskSpec("T-001", "slugify 구현", ["S-01"])])
        project_id = project.id

    logs = work / "agent-logs"
    claude = ClaudeCodeAdapter(log_dir=logs, max_budget_usd=2.0)
    implementer = PlantedThenReal(claude)
    codex = CodexAdapter(log_dir=logs)
    config = RunnerConfig(
        checks=python_quality_checks(sys.executable, timeout_sec=300),
        workdir=work,
        evidence_dir=work / "check-logs",
        max_fix_retries=2,
        agent_timeout_sec=900,
        workspace=WorktreeManager(repo, work / "worktrees"),
        allowed_paths=ALLOWED_PATHS,
    )
    adapters = {
        AgentRole.IMPLEMENTER: implementer,
        AgentRole.REVIEWER_A: claude,
        AgentRole.REVIEWER_B: codex,
    }
    runner = TaskRunner(sf, adapters, config)  # type: ignore[arg-type]
    print(f"[m3] 작업 디렉터리: {work}", flush=True)
    run_id = await runner.run_project(project_id)

    summary = collect(sf, run_id, project_id, repo, work)
    evidence.mkdir(parents=True)
    (evidence / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    wt = work / "worktrees" / "v1-T-001"
    target = summary["task"]["verified_sha"] or summary["task"]["snapshot_sha"]
    if target:
        (evidence / "final.diff").write_text(run_git(["diff", summary["base_sha"], target], wt))
    shutil.copytree(logs, evidence / "agent-logs")
    if (work / "check-logs").exists():
        shutil.copytree(work / "check-logs", evidence / "check-logs")
    brief = {k: summary[k] for k in ("task", "rounds", "progress", "totals")}
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    print(f"[m3] 증거: {evidence}")
    return 0 if summary["task"]["status"] == "verified" else 1


def collect(
    sf: sessionmaker[Session], run_id: int, project_id: int, repo: Path, work: Path
) -> dict[str, Any]:
    with sf() as s:
        task = s.scalars(select(Task)).one()
        attempts = list(s.scalars(select(Attempt).order_by(Attempt.id)))
        reviews = list(s.scalars(select(Review).order_by(Review.id)))
        verifs = list(s.scalars(select(Verification).order_by(Verification.id)))
        events = list(s.scalars(select(Event).where(Event.task_id == task.id).order_by(Event.id)))
        progress = compute_progress(s, project_id)
        run = s.get_one(Run, run_id)
        # 회차별: 스냅샷 SHA, 각 리뷰 판정과 결함 요약, 검사 결과
        rounds: list[dict[str, Any]] = []
        for e in events:
            body = json.loads(e.payload_json)
            if e.event_type == "task_snapshot_created":
                rounds.append({"sha": body["sha"], "reviews": {}, "checks": {}})
        for r in reviews:
            for rd in rounds:
                if rd["sha"] == r.expected_sha:
                    findings: list[dict[str, Any]] = json.loads(r.findings_json)
                    rd["reviews"][r.role] = {
                        "adapter": r.adapter,
                        "verdict": r.verdict,
                        "valid": r.valid,
                        "invalid_reason": r.invalid_reason,
                        "findings": [
                            {
                                "severity": f["severity"],
                                "ac_violation": f.get("violates_acceptance_criteria"),
                                "description": f["description"][:300],
                            }
                            for f in findings
                        ],
                    }
        for v in verifs:
            for rd in rounds:
                if rd["sha"] == v.commit_sha and v.check_type.startswith("check:"):
                    rd["checks"][v.check_type[6:]] = {"status": v.status, "version": v.tool_version}
        costs: list[float] = []
        for a in attempts:
            usage: dict[str, Any] = json.loads(a.usage_json) if a.usage_json else {}
            cost = usage.get("estimated_list_cost_usd")
            if isinstance(cost, int | float):
                costs.append(float(cost))
        cross = [json.loads(e.payload_json) for e in events if e.event_type == "reviews_recorded"]
        return {
            "run": {"id": run.id, "status": run.status},
            "base_sha": (work / "worktrees" / "v1-T-001.base").read_text().strip(),
            "task": {
                "status": task.status,
                "retry_count": task.retry_count,
                "snapshot_sha": task.snapshot_sha,
                "verified_sha": task.verified_sha,
                "blocked_reason": task.blocked_reason,
            },
            "task_path": [
                json.loads(e.payload_json).get("to")
                for e in events
                if e.event_type.startswith("task_")
            ],
            "rounds": rounds,
            "cross_model": [c.get("cross_model") for c in cross],
            "attempts": [
                {
                    "role": a.role,
                    "status": a.status,
                    "adapter": a.adapter,
                    "is_fake": a.is_fake,
                    "model": a.model,
                    "error": a.error,
                    "usage": json.loads(a.usage_json) if a.usage_json else "unknown",
                }
                for a in attempts
            ],
            "progress": {"display": progress.display, "fake": progress.fake_verified_weight},
            "user_repo_clean": run_git(["status", "--porcelain"], repo) == "",
            "repo_hook_ran": hook_marker(repo).exists(),
            "totals": {
                "agent_calls": len(attempts),
                "claude_estimated_list_cost_usd": round(sum(costs), 4) if costs else "unknown",
                "codex_cost": "unknown (출력에 비용 정보 없음)",
                "cost_note": "Claude 값은 정가 환산 추정치(costBasis=list). 구독 청구액 아님",
            },
        }


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
