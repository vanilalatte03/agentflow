"""M2 실제 실행: 샘플 저장소(textkit)에서 실제 Claude Code CLI로 작업 하나를 끝까지 돌린다.

- 구현자, 리뷰 A, 리뷰 B 모두 실제 Claude CLI (교차 모델 아님). FakeAdapter는 쓰지 않는다.
- 사용자 구독 사용량을 쓴다 (2026-12-08 사용자가 M2 실제 호출 승인).
- 비용 상한: 수정 재시도 최대 2회, 호출당 --max-budget-usd 2, 호출당 타임아웃 15분.
- 결과는 docs/evidence/m2/real-run-<시각>/에 요약 JSON, diff, 마스킹된 로그로 저장한다.

사용법: uv run python scripts/m2_real_run.py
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

from agentflow.agents.claude_code import ClaudeCodeAdapter
from agentflow.domain.models import AgentRole
from agentflow.domain.plan import RequirementSpec, TaskSpec
from agentflow.git.repo import WorktreeManager, run_git
from agentflow.orchestration.planning import approve_baseline, create_baseline, create_tasks
from agentflow.orchestration.projects import register_project
from agentflow.orchestration.runner import RunnerConfig, TaskRunner
from agentflow.persistence.db import init_db, make_engine, make_session_factory
from agentflow.persistence.schema import Attempt, Event, Review, Run, Task, Verification
from agentflow.quality.checks import CheckSpec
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


async def main() -> int:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    work = ROOT / "runtime" / "m2-real" / stamp
    evidence = ROOT / "docs" / "evidence" / "m2" / f"real-run-{stamp}"
    work.mkdir(parents=True)
    repo = make_sample_repo(work / "textkit")
    (repo / "REQUIREMENTS.md").write_text(requirements_text())
    run_git(["add", "REQUIREMENTS.md"], repo)
    owner = ["-c", "user.name=Sample Owner", "-c", "user.email=owner@example.invalid"]
    run_git(
        [*owner, "-c", "commit.gpgsign=false", "commit", "--no-verify", "-q", "-m", "docs"], repo
    )
    hook_marker(repo).unlink(missing_ok=True)

    engine = make_engine(work / "agentflow.db")
    init_db(engine)
    sf = make_session_factory(engine)
    with sf.begin() as s:
        project = register_project(s, "textkit", str(repo), "REQUIREMENTS.md")
        baseline = create_baseline(s, project.id, requirements_text(), [S01])
        approve_baseline(s, baseline.id)
        create_tasks(s, baseline.id, [TaskSpec("T-001", "slugify 구현", ["S-01"])])
        project_id = project.id

    adapter = ClaudeCodeAdapter(log_dir=work / "agent-logs", max_budget_usd=2.0)
    checks = [
        CheckSpec("pytest", [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], 300),
        CheckSpec("ruff", [sys.executable, "-m", "ruff", "check", "--no-cache", "."], 120),
    ]
    config = RunnerConfig(
        checks=checks,
        workdir=work,
        evidence_dir=work / "check-logs",
        max_fix_retries=2,
        agent_timeout_sec=900,
        workspace=WorktreeManager(repo, work / "worktrees"),
        allowed_paths=ALLOWED_PATHS,
    )
    runner = TaskRunner(sf, {r: adapter for r in AgentRole}, config)
    print(f"[m2] 작업 디렉터리: {work}", flush=True)
    run_id = await runner.run_project(project_id)

    summary = collect(sf, run_id, project_id, repo, work)
    evidence.mkdir(parents=True)
    (evidence / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    task = summary["task"]
    if task["verified_sha"] or task["snapshot_sha"]:
        wt = work / "worktrees" / "v1-T-001"
        target = task["verified_sha"] or task["snapshot_sha"]
        diff = run_git(["diff", summary["base_sha"], target], wt)
        (evidence / "final.diff").write_text(diff)
    logs = evidence / "agent-logs"
    shutil.copytree(work / "agent-logs", logs)
    if (work / "check-logs").exists():
        shutil.copytree(work / "check-logs", evidence / "check-logs")
    print(
        json.dumps(
            {k: summary[k] for k in ("task", "progress", "totals")}, ensure_ascii=False, indent=2
        )
    )
    print(f"[m2] 증거: {evidence}")
    return 0 if task["status"] == "verified" else 1


def collect(sf: Any, run_id: int, project_id: int, repo: Path, work: Path) -> dict[str, Any]:
    with sf() as s:
        task = s.scalars(select(Task)).one()
        attempts = list(s.scalars(select(Attempt).order_by(Attempt.id)))
        reviews = list(s.scalars(select(Review).order_by(Review.id)))
        verifs = list(s.scalars(select(Verification).order_by(Verification.id)))
        events = list(s.scalars(select(Event).order_by(Event.id)))
        progress = compute_progress(s, project_id)
        run = s.get_one(Run, run_id)
        base = (work / "worktrees" / "v1-T-001.base").read_text().strip()
        costs: list[float] = []
        for a in attempts:
            usage: dict[str, Any] = json.loads(a.usage_json) if a.usage_json else {}
            cost = usage.get("estimated_list_cost_usd")
            if isinstance(cost, int | float):
                costs.append(float(cost))
        log_files = sorted((work / "agent-logs").glob("*.log"))
        return {
            "run": {"id": run.id, "status": run.status},
            "base_sha": base,
            "task": {
                "status": task.status,
                "retry_count": task.retry_count,
                "snapshot_sha": task.snapshot_sha,
                "verified_sha": task.verified_sha,
                "blocked_reason": task.blocked_reason,
            },
            "attempts": [
                {
                    "id": a.id,
                    "role": a.role,
                    "status": a.status,
                    "adapter": a.adapter,
                    "model": a.model,
                    "usage": json.loads(a.usage_json) if a.usage_json else "unknown",
                    "is_fake": a.is_fake,
                    "exit_code": a.exit_code,
                    "error": a.error,
                    "seconds": (a.ended_at - a.started_at).total_seconds() if a.ended_at else None,
                }
                for a in attempts
            ],
            "reviews": [
                {
                    "role": r.role,
                    "valid": r.valid,
                    "verdict": r.verdict,
                    "commit_sha": r.commit_sha,
                    "invalid_reason": r.invalid_reason,
                    "findings": json.loads(r.findings_json),
                    "is_fake": r.is_fake,
                }
                for r in reviews
            ],
            "verifications": [
                {
                    "check": v.check_type,
                    "status": v.status,
                    "sha": v.commit_sha,
                    "exit_code": v.exit_code,
                    "is_fake": v.is_fake,
                }
                for v in verifs
            ],
            "task_path": [
                json.loads(e.payload_json).get("to")
                for e in events
                if e.event_type.startswith("task_") and e.task_id == task.id
            ],
            "progress": {"display": progress.display, "fake": progress.fake_verified_weight},
            "user_repo_clean": run_git(["status", "--porcelain"], repo) == "",
            "repo_hook_ran": hook_marker(repo).exists(),
            "totals": {
                "agent_calls": len(attempts),
                "log_files": len(log_files),
                "estimated_list_cost_usd": round(sum(costs), 4) if costs else "unknown",
                "cost_note": "정가 환산 추정치(costBasis=list). 구독 청구액 아님",
            },
        }


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
