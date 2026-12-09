"""CodexAdapter 계약 테스트용 가짜 `codex` 실행 파일.

이벤트 모양은 2026-12-09 실제 smoke test(docs/evidence/smoke/codex-smoke-*.json)를 따른다.
시나리오는 FAKE_CODEX_SCENARIO, 받은 argv/stdin/cwd 기록은 FAKE_CODEX_RECORD.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, cast


def emit(obj: dict[str, Any]) -> None:
    print(json.dumps(obj), flush=True)


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("codex-cli 9.9.9-fake")
        return 0
    prompt = sys.stdin.read()
    rec = os.environ.get("FAKE_CODEX_RECORD")
    schema_path = argv[argv.index("--output-schema") + 1]
    if rec:
        Path(rec).write_text(json.dumps({
            "argv": argv, "stdin": prompt, "cwd": os.getcwd(),
            "schema": json.loads(Path(schema_path).read_text()),
        }))  # fmt: skip
    last = Path(argv[argv.index("-o") + 1]) if "-o" in argv else None
    scenario = os.environ.get("FAKE_CODEX_SCENARIO", "ok_review")
    start = prompt.find("{")
    data: dict[str, Any] = {}
    if start >= 0:
        try:
            data = cast(dict[str, Any], json.loads(prompt[start:]))
        except json.JSONDecodeError:
            data = {}
    task: dict[str, Any] = data.get("task") or {}
    role = "reviewer_b" if "reviewer_b" in prompt.split("\n", 1)[0] else "reviewer_a"
    emit({"type": "thread.started", "thread_id": "fake"})
    emit({"type": "turn.started"})
    usage = {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20}
    if scenario in ("ok_review", "bad_schema"):
        body: dict[str, Any] = (
            {"role": role, "task_id": task.get("id", "T-1"),
             "commit_sha": data.get("commit_sha", ""), "verdict": "pass", "findings": []}
            if scenario == "ok_review" else {"unexpected": True}
        )  # fmt: skip
        if last is not None:
            last.write_text(json.dumps(body, ensure_ascii=False))
        emit(
            {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(body)}}
        )
        emit({"type": "turn.completed", "usage": usage})
        return 0
    if scenario == "auth":
        sys.stderr.write("Error: Not logged in. Run `codex login`.\n")
        return 1
    if scenario == "limit":
        emit({"type": "error", "message": "You've hit your usage limit. Try again later."})
        emit({"type": "turn.failed", "error": {"message": "usage limit"}})
        return 1
    if scenario == "crash":
        sys.stderr.write("panic: internal\n")
        return 101
    if scenario == "no_final":
        emit({"type": "turn.completed", "usage": usage})
        return 0
    if scenario == "hang":
        time.sleep(60)
        return 0
    sys.stderr.write(f"unknown scenario {scenario}\n")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
