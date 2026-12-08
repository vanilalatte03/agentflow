#!/usr/bin/env bash
# 품질 게이트: pytest, Ruff(lint/format), Pyright, Bandit을 모두 실행하고
# 각 도구의 버전, 종료 코드, 출력 로그를 증거 디렉터리에 저장한다.
# 하나라도 실패하면 0이 아닌 코드로 끝난다. 도구가 없으면 실패로 본다 (PRD §7).
set -u
OUT_DIR="${1:-runtime/evidence/gate-$(date -u +%Y%m%dT%H%M%SZ)}"
# 증거 파일을 만들기 전에 작업 트리 상태를 확인한다. 그렇지 않으면 이 스크립트가
# 만든 증거 파일 때문에 깨끗한 커밋도 dirty로 기록된다.
DIRTY=$(test -n "$(git status --porcelain 2>/dev/null)" && echo yes || echo no)
mkdir -p "$OUT_DIR"
export UV_SYSTEM_CERTS="${UV_SYSTEM_CERTS:-${UV_NATIVE_TLS:-}}"; unset UV_NATIVE_TLS
SUMMARY="$OUT_DIR/summary.txt"
{
  echo "date_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "commit=$(git rev-parse --verify -q HEAD || echo none)"
  echo "dirty=$DIRTY"
  echo "python=$(uv run -q python --version 2>&1)"
} > "$SUMMARY"
overall=0
run_check() {
  local name="$1"; shift
  local version_cmd="$1"; shift
  local ver; ver=$(eval "$version_cmd" 2>&1 | tail -1)
  "$@" > "$OUT_DIR/$name.log" 2>&1
  local code=$?
  echo "$name exit=$code version=\"$ver\"" >> "$SUMMARY"
  [ $code -ne 0 ] && overall=1
}
run_check pytest       "uv run pytest --version"  uv run pytest -q
run_check ruff_lint    "uv run ruff --version"    uv run ruff check .
run_check ruff_format  "uv run ruff --version"    uv run ruff format --check .
run_check pyright      "uv run pyright --version" uv run pyright
run_check bandit       "uv run bandit --version | head -1" uv run bandit -q -c pyproject.toml -r src
echo "overall=$( [ $overall -eq 0 ] && echo pass || echo fail )" >> "$SUMMARY"
cat "$SUMMARY"
exit $overall
