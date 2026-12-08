"""뮤테이션 점검: 핵심 규칙에 일부러 결함을 심고 테스트가 실패하는지 확인한다.

테스트가 통과한다는 사실만으로는 테스트가 결함을 잡을 수 있는지 알 수 없다.
각 변형은 실행 후 원래 코드로 되돌린다. 결과는 표준 출력으로 낸다.
사용법: uv run python scripts/mutation_check.py
"""

import pathlib
import shutil
import subprocess

UV = shutil.which("uv") or "uv"
root = pathlib.Path(__file__).resolve().parent.parent
mutants = [
    (
        "src/agentflow/domain/gate.py",
        "return finding.severity in BLOCKING_SEVERITIES or finding.violates_acceptance_criteria",
        "return False",
        "high 결함 무시",
    ),
    (
        "src/agentflow/domain/gate.py",
        "if isinstance(review, InvalidReview):",
        "if False:",
        "무효 리뷰를 통과로 처리",
    ),
    (
        "src/agentflow/domain/gate.py",
        "    if review.commit_sha != expected_sha:\n",
        "    if False:\n",
        "스냅샷 SHA 검사 제거",
    ),
    (
        "src/agentflow/orchestration/runner.py",
        "exhausted = task.retry_count >= self._config.max_fix_retries",
        "exhausted = task.retry_count > self._config.max_fix_retries",
        "재시도 한도 1 초과 허용",
    ),
    (
        "src/agentflow/reporting/progress.py",
        "        if latest.is_fake:\n",
        "        if False:\n",
        "Fake 증거를 진행률에 포함",
    ),
    (
        "src/agentflow/reporting/progress.py",
        "tenths = (numerator * 1000) // denominator",
        "tenths = round(numerator * 1000 / denominator)",
        "내림 대신 반올림",
    ),
    (
        "src/agentflow/quality/checks.py",
        "passed = (not timed_out) and code == 0",
        "passed = code == 0 or timed_out",
        "타임아웃을 통과로",
    ),
    (
        "src/agentflow/persistence/db.py",
        '    cursor.execute("PRAGMA foreign_keys=ON")\n',
        "",
        "FK 끄기",
    ),
    (
        "src/agentflow/orchestration/runner.py",
        "        if done is None:\n",
        "        if True:\n",
        "통합 중복 방지 제거",
    ),
]
results = []
for path, old, new, desc in mutants:
    p = root / path
    orig = p.read_text()
    if orig.count(old) != 1:
        raise SystemExit(f"변형 대상이 정확히 한 번 있어야 함: {desc} ({orig.count(old)}회)")
    p.write_text(orig.replace(old, new))
    try:
        argv = [UV, "run", "-q", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
        r = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=300)  # noqa: S603
        killed = r.returncode != 0
        line = [ln for ln in r.stdout.splitlines() if "FAILED" in ln or "failed" in ln][:1]
    finally:
        p.write_text(orig)
    results.append((desc, "잡힘" if killed else "놓침", line[0][:110] if line else ""))
for x in results:
    print(" | ".join(x))
killed = sum(1 for x in results if x[1] == "잡힘")
print("killed", killed, "/", len(results))
raise SystemExit(0 if killed == len(results) else 1)
