# K29 실제 동작 확인: 작업 폴더에 심은 에이전트 CLI 설정 (2026-12-11)

사용자 승인("승인", M4 첫 작업)으로 실제 CLI를 호출했다. 이 문서는 실험 조건과 관찰 결과다. 도움말 확인과 실제 동작 확인을 구분해 적는다 (CLAUDE.md 4).

## 조건

- claude 2.1.345, codex-cli 0.174.0. 사용자 설정(`~/.claude/settings.json`)에는 훅이 없음을 먼저 확인했다
- 대상 폴더는 git 저장소가 아닌 임시 폴더. 심은 것:
  - `.claude/settings.json`: SessionStart, UserPromptSubmit, PreToolUse, Stop 훅. 각각 표식 파일을 `touch`
  - `.mcp.json`: MCP 서버 `probe`, 명령이 표식 파일을 `touch`
  - Codex: `.codex/config.toml`(notify 명령, MCP 서버), `.codex/hooks.json`(훅 3종), `.codex/rules/default.rules`(`touch` 허용 규칙)
- Claude는 리뷰어 어댑터의 핵심 플래그(`-p --output-format json --no-session-persistence --tools Read,Glob,Grep --permission-mode plan`)에 `--model haiku --max-budget-usd 0.2`를 더해 실행
- Codex는 리뷰어 어댑터와 같은 플래그(`exec --json --ephemeral --sandbox read-only --skip-git-repo-check --output-schema ... -C <폴더>`)로 실행. 프롬프트로 `touch` 명령 실행을 요청

## 결과 (실제 동작)

| 실행 | 추가 플래그 | 실행된 표식 | 비용(USD, CLI 보고값) |
|---|---|---|---|
| Claude 기준 | 없음 | SessionStart, UserPromptSubmit, PreToolUse, Stop, MCP (5개 전부) | 0.028 |
| Claude | `--setting-sources user` | 없음 | 0.015 |
| Claude | `--setting-sources user --strict-mcp-config` | 없음 | 0.011 |
| Claude | `--safe-mode` | 없음 | 0.011 |
| Codex 기준 | 없음 | 없음. stderr: "Untrusted project-local configuration is disabled". 셸 `touch`도 읽기 전용 샌드박스에서 실행되지 않음 | 출력에 비용 정보 없음 |

`--bare`는 도움말상 OAuth를 읽지 않아(API 키 전용) 이 환경의 인증 방식과 맞지 않아 시험하지 않았다. `--safe-mode`는 CLAUDE.md까지 끄므로 택하지 않았다.

## 결론

- `-p` 모드에서도 프로젝트 훅과 MCP 서버 명령이 실행된다. 구현 에이전트가 Write로 이 파일을 만들면 Bash 금지를 우회한다. K29의 위험은 실제였다
- 선택: `--setting-sources user --strict-mcp-config`. 운영자의 사용자 설정은 유지하고, 작업 폴더에서 온 설정만 끊는다
- 회귀 시험: `tests/integration/test_m4_k29_agent_settings.py::test_planted_hooks_do_not_run_in_real_claude` (`-m real_cli`). 방어 플래그를 뺀 대조군에서 표식이 생기는지도 함께 확인한다. 2026-12-11 실행 결과 통과 (두 호출 합계 약 10초)
