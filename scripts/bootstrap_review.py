"""ADR-0004 부트스트랩 리뷰: 독립 Claude 세션 2개로 요구사항을 리뷰한다.

AgentFlow의 자동 리뷰 루프(M3)가 생기기 전까지 쓰는 수동 절차를 스크립트로 고정한 것이다.

- 대상 commit을 git archive로 별도 디렉터리에 풀어 읽기 전용 스냅샷을 만든다.
  docs/reviews/는 제외한다 (이전 회차의 다른 리뷰어 결과를 보지 못하게).
- 리뷰 A(코드 정확성)와 리뷰 B(요구사항 충족, 테스트 품질)를 별도 프로세스로 동시에 실행한다.
  두 리뷰는 같은 요구사항, 같은 스냅샷을 받고 서로의 결과를 받지 않는다.
- 도구는 Read, Grep, Glob만 허용하고, 실행 전후 스냅샷 해시를 비교한다.
- 결과는 ReviewOutput 스키마로 다시 검증한 뒤 docs/reviews/<label>/<round>/에 저장한다.

실제 CLI를 호출하므로 사용자 구독 사용량을 쓴다 (사용자 결정 D4로 승인된 절차).
사용법: uv run python scripts/bootstrap_review.py <label> <round> AF-03 AF-04 ...
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast

from agentflow.agents.codex import final_agent_message, to_strict_schema
from agentflow.agents.redact import redact
from agentflow.domain.gate import check_review_identity, evaluate_reviews
from agentflow.domain.models import AgentRole, ReviewOutput

ROOT = Path(__file__).resolve().parent.parent
CLAUDE = shutil.which("claude") or "claude"
CODEX = shutil.which("codex") or "codex"
GIT = shutil.which("git") or "git"

FOCUS = {
    "reviewer_a": "코드 정확성, 설계, 예외 처리, 동시성, 보안. "
    "실제로 잘못 동작하는 경로를 찾는 데 집중하라.",
    "reviewer_b": "위 수용 기준(AC) 하나하나가 코드와 테스트로 실제 충족되는지, 테스트가 약하거나 "
    "빠진 반례, 누락된 수용 기준. AC별로 판단하라.",
}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["role", "task_id", "commit_sha", "verdict", "findings"],
    "properties": {
        "role": {"type": "string", "enum": ["reviewer_a", "reviewer_b"]},
        "task_id": {"type": "string"},
        "commit_sha": {"type": "string"},
        "verdict": {"type": "string", "enum": ["pass", "changes_requested"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "description"],
                "properties": {
                    "severity": {"type": "string", "enum": ["blocker", "high", "medium", "low"]},
                    "requirement_id": {"type": ["string", "null"]},
                    "file": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"]},
                    "description": {"type": "string"},
                    "evidence": {"type": ["string", "null"]},
                    "suggested_test": {"type": ["string", "null"]},
                    "violates_acceptance_criteria": {"type": "boolean"},
                },
            },
        },
    },
}


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def requirement_sections(snapshot: Path, ids: list[str]) -> str:
    text = (snapshot / "docs/requirements.md").read_text()
    out: list[str] = []
    for rid in ids:
        m = re.search(rf"### {rid} .*?(?=\n### |\n## )", text, re.S)
        if m is None:
            raise SystemExit(f"요구사항을 찾지 못함: {rid}")
        out.append(m.group(0))
    return "\n\n".join(out)


def build_prompt(
    role: str, sha: str, task_id: str, reqs: str, gate_note: str, baseline_version: str
) -> str:
    return f"""당신은 AgentFlow 프로젝트의 독립 리뷰어({role})다.
현재 디렉터리는 commit {sha}의 읽기 전용 스냅샷이다.
다른 리뷰어가 있지만 그 결과는 볼 수 없고, 구현자의 설명도 받지 않는다. 파일을 수정하지 마라.

리뷰 대상 요구사항 (승인된 기준선 v{baseline_version}):
{reqs}

관련 코드: src/agentflow/ 전체. 관련 테스트: tests/ 전체. 설계 배경: docs/adr/, docs/PRD.md §5~§8.
{gate_note}

리뷰 초점: {FOCUS[role]}

규칙:
- 심각도: blocker/high = 해당 요구사항을 verified로 인정하면 안 되는 결함. medium/low = 개선 사항.
- 수용 기준을 위반하면 심각도와 무관하게 violates_acceptance_criteria=true.
- 추측이 아니라 파일과 줄 번호를 근거로 적어라. 확신이 없으면 그렇게 적어라.
- 위 요구사항 범위 밖의 결함은 requirement_id=null, severity는 최대 medium으로.
- 출력: role="{role}", task_id="{task_id}", commit_sha="{sha}", verdict, findings.
"""


async def run_reviewer(role: str, prompt: str, cwd: Path) -> dict[str, Any]:
    argv = [
        CLAUDE, "-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
        "--tools", "Read,Grep,Glob", "--permission-mode", "plan",
        "--no-session-persistence", "--max-budget-usd", "5",
    ]  # fmt: skip
    last_error = ""
    for attempt in (1, 2):  # 일시적 실패에 한해 한 번만 다시 시도한다
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=1200)
        if proc.returncode == 0:
            return json.loads(out)
        # 실패 원인을 남긴다 (stderr가 비어 있고 stdout에만 원인이 있는 경우가 있었다)
        last_error = redact(
            f"exit={proc.returncode} stderr={err.decode()[-400:]} stdout={out.decode()[-800:]}"
        )
        print(f"[review] {role} 시도 {attempt} 실패: {last_error}", file=sys.stderr, flush=True)
        await asyncio.sleep(10)
    raise RuntimeError(f"{role} 실패: {last_error}")


async def run_reviewer_codex(role: str, prompt: str, cwd: Path) -> dict[str, Any]:
    """리뷰 B를 Codex로 (교차 모델, M3). 읽기 전용 샌드박스, 엄격 스키마.

    결과를 Claude 쪽과 같은 모양({"structured_output": ...})으로 맞춰 돌려준다.
    """
    with tempfile.TemporaryDirectory(prefix="review-codex-") as tmp:
        schema_file = Path(tmp) / "schema.json"
        schema_file.write_text(json.dumps(to_strict_schema(ReviewOutput.model_json_schema())))
        argv = [
            CODEX, "exec", "--json", "--ephemeral", "--sandbox", "read-only",
            "--skip-git-repo-check", "-C", str(cwd), "--output-schema", str(schema_file),
            "-",  # -o 파일 대신 stdout 이벤트에서 최종 메시지를 읽는다 (6회차 A, B)
        ]  # fmt: skip
        last_error = ""
        for attempt in (1, 2):
            started = time.monotonic()
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=1200)
            final = final_agent_message(out.decode(errors="replace"))
            if proc.returncode == 0 and final and final.strip():
                usage: Any = None
                for line in out.decode(errors="replace").splitlines():
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict):
                        event = cast(dict[str, Any], ev)
                        if event.get("type") == "turn.completed":
                            usage = event.get("usage")
                return {
                    "structured_output": json.loads(final),
                    "_adapter": "codex_cli",
                    "_tools": "codex exec --sandbox read-only",
                    "_usage": usage,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "total_cost_usd": "unknown",
                }
            last_error = redact(
                f"exit={proc.returncode} stderr={err.decode()[-400:]} stdout={out.decode()[-800:]}"
            )
            print(f"[review] {role}(codex) 시도 {attempt} 실패: {last_error}", file=sys.stderr,
                  flush=True)  # fmt: skip
            await asyncio.sleep(10)
        raise RuntimeError(f"{role}(codex) 실패: {last_error}")


async def run_both(prompts: dict[str, str], cwd: Path) -> list[dict[str, Any]]:
    """리뷰 A는 Claude, 리뷰 B는 Codex (AGENTFLOW_REVIEW_B=claude면 둘 다 Claude)."""
    use_codex = os.environ.get("AGENTFLOW_REVIEW_B", "codex") == "codex"
    jobs = [
        run_reviewer_codex(r, prompts[r], cwd)
        if (r == "reviewer_b" and use_codex)
        else run_reviewer(r, prompts[r], cwd)
        for r in prompts
    ]
    return list(await asyncio.gather(*jobs))


def main(label: str, round_name: str, req_ids: list[str]) -> int:
    sha = subprocess.run(  # noqa: S603
        [GIT, "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(  # noqa: S603
        [GIT, "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    if dirty:
        raise SystemExit("작업 트리가 깨끗하지 않음: 커밋된 스냅샷만 리뷰한다")
    # 게이트 결과는 Git 제외 경로에서 commit SHA로 찾는다 (docs에 쓰면 트리가 더러워진다).
    gate_file = ROOT / "runtime/evidence" / f"gate-{sha[:12]}" / "summary.txt"
    gate_note = ""
    if gate_file.exists():
        gate_note = "이 commit의 품질 게이트 결과(별도 실행):\n" + gate_file.read_text()
    out_dir = ROOT / "docs/reviews" / label / round_name
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "snapshot"
        snapshot.mkdir()
        archive = subprocess.run(  # noqa: S603
            [GIT, "archive", sha], cwd=ROOT, capture_output=True, check=True
        ).stdout
        subprocess.run(  # noqa: S603
            [shutil.which("tar") or "tar", "-x", "-C", str(snapshot)], input=archive, check=True
        )
        shutil.rmtree(snapshot / "docs/reviews", ignore_errors=True)
        before = tree_hash(snapshot)
        reqs = requirement_sections(snapshot, req_ids)
        task_id = f"{label}"
        version_match = re.search(
            r"\| baseline_version \| \**(\d+)", (snapshot / "docs/requirements.md").read_text()
        )
        version = version_match.group(1) if version_match else "?"
        prompts = {r: build_prompt(r, sha, task_id, reqs, gate_note, version) for r in FOCUS}
        raw = asyncio.run(run_both(prompts, snapshot))
        after = tree_hash(snapshot)

    parsed: dict[AgentRole, Any] = {}
    for (role, prompt), out in zip(prompts.items(), raw, strict=True):
        review = ReviewOutput.model_validate(out["structured_output"])
        identity_problem = check_review_identity(review, AgentRole(role), task_id, sha)
        parsed[AgentRole(role)] = identity_problem or review
        record = {
            "_meta": {
                "commit_sha": sha,
                "adapter": out.get("_adapter", "claude_code_cli"),
                "models": list(out.get("modelUsage", {})) or ["unknown"],
                "cross_model": len({o.get("_adapter", "claude_code_cli") for o in raw}) > 1,
                "tools": out.get("_tools", "Read,Grep,Glob"),
                "codex_usage_tokens": out.get("_usage"),
                "permission_mode": "plan",
                "snapshot_unchanged": before == after,
                "excluded_from_snapshot": ["docs/reviews/"],
                "num_turns": out.get("num_turns"),
                "duration_ms": out.get("duration_ms"),
                "estimated_list_cost_usd": out.get("total_cost_usd"),
                "note": "비용은 정가 환산(costBasis=list), 구독 청구액 아님",
            },
            "review": review.model_dump(mode="json"),
        }
        (out_dir / f"{role}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2))
        (out_dir / f"prompt-{role}.txt").write_text(prompt)

    decision = evaluate_reviews(parsed)
    summary = {
        "commit_sha": sha,
        "requirements": req_ids,
        "snapshot_unchanged": before == after,
        "gate_passed": decision.passed and before == after,
        "reasons": decision.reasons,
    }
    (out_dir / "decision.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["gate_passed"] else 1


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1], sys.argv[2], sys.argv[3:]))
