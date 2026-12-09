"""ClaudeCodeAdapter 계약 테스트용 가짜 `claude` 실행 파일.

출력 봉투(envelope)의 모양은 2026-12-08 실제 smoke test 출력
(docs/evidence/smoke/claude-smoke-2.json)에서 필요한 키만 따왔다.
시나리오는 환경 변수 FAKE_CLAUDE_SCENARIO로 고른다.
FAKE_CLAUDE_RECORD가 있으면 받은 argv와 stdin, cwd를 JSON으로 기록한다.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast


def envelope(
    structured: object | None, *, is_error: bool = False, subtype: str = "success", result: str = ""
) -> str:
    body: dict[str, object] = {
        "type": "result",
        "subtype": subtype,
        "is_error": is_error,
        "result": result,
        "num_turns": 2,
        "total_cost_usd": 0.0123,
        "usage": {"input_tokens": 10, "output_tokens": 20},
        "modelUsage": json.loads(
            os.environ.get("FAKE_CLAUDE_MODEL_USAGE")
            or '{"fake-model-1": {"costUSD": 0.0123, "costBasis": "list"}}'
        ),
    }
    if structured is not None:
        body["structured_output"] = structured
    return json.dumps(body)


def main() -> int:
    if sys.argv[1:] == ["--version"]:
        print("9.9.9 (Fake Claude)")
        return 0
    prompt = sys.stdin.read()
    record = os.environ.get("FAKE_CLAUDE_RECORD")
    if record:
        Path(record).write_text(
            json.dumps({"argv": sys.argv[1:], "stdin": prompt, "cwd": os.getcwd()})
        )
    scenario = os.environ.get("FAKE_CLAUDE_SCENARIO", "ok_review")
    try:
        parsed: Any = json.loads(prompt)
    except json.JSONDecodeError:
        parsed = {}
    data: dict[str, Any] = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
    task: dict[str, Any] = data.get("task") or {}
    task_id = str(task.get("id", "T-1"))

    if scenario == "ok_review":
        print(
            envelope(
                {
                    "role": os.environ.get("FAKE_CLAUDE_ROLE", "reviewer_a"),
                    "task_id": task_id,
                    "commit_sha": data.get("commit_sha", ""),
                    "verdict": "pass",
                    "findings": [],
                }
            )
        )
        return 0
    if scenario == "ok_impl":
        target = Path.cwd() / "textkit" / "added.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("VALUE = 1\n")
        print(envelope({"task_id": task_id, "summary": "파일 추가", "changed_files": []}))
        return 0
    if scenario == "bad_schema":
        print(envelope({"unexpected": True}))
        return 0
    if scenario == "auth":
        print(
            envelope(
                None, is_error=True, subtype="error", result="Not logged in. Please run /login"
            )
        )
        return 1
    if scenario == "limit":
        sys.stderr.write("Claude AI usage limit reached|1765200000\n")
        return 1
    if scenario == "crash":
        sys.stderr.write("internal failure\n")
        return 2
    if scenario == "not_json":
        print("hello, not json")
        return 0
    if scenario == "no_structured":
        print(envelope(None))
        return 0
    if scenario == "secret":
        sys.stderr.write("debug: key sk-ant-abcdefghijklmnopqrstuvwx token=supersecretvalue123\n")
        print(
            envelope(
                {
                    "role": "reviewer_a",
                    "task_id": task_id,
                    "commit_sha": data.get("commit_sha", ""),
                    "verdict": "pass",
                    "findings": [],
                }
            )
        )
        return 0
    if scenario == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        pid_file = os.environ.get("FAKE_CLAUDE_CHILD_PID")
        if pid_file:
            Path(pid_file).write_text(str(child.pid))
        time.sleep(60)
        return 0
    sys.stderr.write(f"unknown scenario {scenario}\n")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
