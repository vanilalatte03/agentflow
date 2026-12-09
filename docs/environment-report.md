# M0 실행 환경 보고서

- 조사일: 2026-12-08 (UTC)
- 조사 위치: Claude Code 클라우드 세션 컨테이너 (Linux, 4 vCPU, 15 GiB RAM)
- 원본 출력: [`evidence/m0/cli-survey.txt`](evidence/m0/cli-survey.txt)
- 원칙: 실제로 실행해서 확인한 것과 확인하지 못한 것을 구분한다. 계정 토큰 값은 기록하지 않는다.

## 1. 요약

| 항목 | 결과 | 확인 방법 | 영향 |
|---|---|---|---|
| Git | 2.43.0 사용 가능 | `git --version` | worktree 기능 사용 가능 (2.5 이상) |
| Python | 3.12.3 사용 가능 (시스템 기본은 3.13) | `uv sync --python 3.12` | PRD의 3.12 고정 유지 |
| 패키지 관리 | uv 0.11.32, PyPI 접근 가능 | 실제 설치 | ADR-0002 |
| pytest / Ruff / Pyright / Bandit | 9.2.0 / 0.17.6 / 1.1.414 / 1.9.4 모두 동작 | `scripts/quality_gate.sh` 실행 | AF-08 도구 전제 충족 |
| 품질 게이트 음성 검증 | 의도적 실패 테스트에서 `overall=fail`, exit 1 | 임시 실패 테스트 추가 후 실행, 제거 | 게이트가 실패를 통과로 보고하지 않음을 확인 |
| Claude Code CLI | 2.1.339 설치, OAuth 로그인 상태 | `claude --version`, `claude auth status` | 실제 호출은 사용자 구독 사용량을 소모하므로 아직 미실행 |
| Codex CLI | **전역 미설치**, 미인증 | npm 레지스트리 0.174.0을 임시 경로에 설치해 도움말만 확인 | Reviewer B 실제 실행 불가 (차단 사항) |
| GitHub | 기존 저장소 git 접근 가능, `gh` 토큰은 무효 | `git ls-remote`, `gh auth status` | 새 private 저장소를 여기서 만들 수 없음 (차단 사항) |

## 2. Claude Code CLI (2.1.339): 도움말로 확인한 비대화형 옵션

실제 모델 호출은 하지 않았다. 아래는 `claude --help` 출력에서 확인한 것이다.

| 필요 기능 | 확인된 플래그 | 비고 |
|---|---|---|
| 비대화형 실행 | `-p, --print` | |
| 구조화 출력 | `--output-format json` 또는 `stream-json` | `--print`와 함께만 동작 |
| 스키마 강제 | `--json-schema <schema>` | `--print`와 함께만 동작. 그래도 AgentFlow 쪽에서 다시 검증한다 (PRD §3.3) |
| 권한 모드 | `--permission-mode` (acceptEdits, auto, bypassPermissions, manual, dontAsk, plan) | 리뷰어는 `plan` 또는 도구 제한 후보 |
| 도구 제한 | `--tools`, `--allowedTools`, `--disallowedTools`, `--restricted` | 리뷰어 읽기 전용 구성 후보 |
| 비용 한도 | `--max-budget-usd` | 도움말상 "API calls" 대상. 구독 인증에서의 의미는 미확인 |
| 세션 비영속 | `--no-session-persistence` | 독립 리뷰 세션 분리에 활용 |
| 모델 지정 | `--model`, `--fallback-model` | |

미확인 사항 (smoke test로 확인 필요):

1. 구독(OAuth) 인증으로 `claude -p`를 반복 호출할 때의 사용 한도와 한도 도달 시 종료 코드, 메시지 형식.
2. `--output-format json` 결과에 사용량(토큰, 비용) 필드가 실제로 포함되는지.
3. 이 컨테이너처럼 이미 Claude Code 세션 안(`CLAUDECODE` 환경 변수 설정됨)에서 하위 `claude -p`를 실행할 때의 동작.
4. `--json-schema` 위반 시 CLI가 어떤 형태로 실패하는지.

## 2.1 Claude Code 실제 smoke test 결과 (2026-12-08, 사용자 승인 D2)

증거: [`evidence/smoke/claude-smoke-1.json`](evidence/smoke/claude-smoke-1.json), [`evidence/smoke/claude-smoke-2.json`](evidence/smoke/claude-smoke-2.json). 총 2회 호출, 도구 없음(`--tools ""`), 프롬프트는 stdin으로 전달.

| 확인 항목 | 결과 |
|---|---|
| Claude Code 세션 안에서 하위 `claude -p` 실행 (미확인 3) | 동작함. exit 0, 약 2초 |
| JSON 출력의 사용량 (미확인 2) | `usage`(토큰), `modelUsage`(모델별), `total_cost_usd` 포함. 단 `costBasis: "list"`로 정가 환산값이며 구독 청구액이 아님. AgentFlow는 이것을 "정가 환산 추정"으로 표시하고 실제 비용으로 쓰지 않는다 |
| 모델 정보 | `modelUsage`의 키로 실제 사용 모델 확인 가능 |
| `--json-schema` | 성공 시 `structured_output`에 파싱된 객체, `result`에 같은 내용의 문자열. `num_turns`가 2로 늘어남 (스키마 강제를 위한 추가 턴으로 추정, 미확인) |
| 성공 판정 필드 | `subtype: "success"`, `is_error: false`, `terminal_reason: "completed"` |

여전히 미확인: 구독 한도 도달 시 출력(미확인 1), 스키마를 끝내 만족하지 못할 때의 실패 형태(미확인 4), 구독 인증에서 `--max-budget-usd`의 효과.

## 3. Codex CLI (0.174.0): 도움말로 확인한 비대화형 옵션

임시 경로(`scratchpad`)에 설치해 `codex exec --help`만 확인했다. 인증은 시도하지 않았다.

| 필요 기능 | 확인된 플래그 |
|---|---|
| 비대화형 실행 | `codex exec [PROMPT]` (stdin 입력 가능) |
| 이벤트 출력 | `--json` (JSONL) |
| 최종 응답 스키마 | `--output-schema <FILE>` |
| 최종 메시지 파일 저장 | `-o, --output-last-message <FILE>` |
| 샌드박스 | `-s, --sandbox read-only / workspace-write / danger-full-access` |
| 작업 디렉터리 | `-C, --cd <DIR>` |
| 세션 비영속 | `--ephemeral` |
| 별도 리뷰 명령 | `codex exec review` |

미확인 사항: 로그인 방식(ChatGPT 구독 또는 API 키)과 이용 한도, `read-only` 샌드박스가 컨테이너 안에서 실제로 동작하는지(리눅스 커널 기능 의존), 사용량 노출 여부.

## 4. 기획서와 현재 환경의 충돌

| # | PRD 내용 | 현재 사실 | 제안 |
|---|---|---|---|
| C1 | 초기 권장 구성: Reviewer B = Codex CLI | Codex 미설치, 미인증. 인증은 사용자 계정 또는 API 키가 필요하고, API 키는 과금 대상 | Codex 로그인 전까지 Reviewer B는 별도 Claude 세션으로 운영하고 "교차 모델 검증 미수행"을 표시 (PRD §3.2가 허용). 사용자 결정 D3 |
| C2 | 잠든 동안 24시간 자율 실행 (§1.1) | 이 클라우드 컨테이너는 비활성 시 회수되는 임시 환경 | 개발, 테스트는 이 컨테이너에서, 실제 장시간 실행은 사용자 로컬 머신에서. ADR-0003 |
| C3 | 실제 CLI smoke test (AF-05) | 실행 시 사용자 구독 사용량 소모 | 최소 호출(예: 1회 짧은 프롬프트)만 승인받아 실행. 사용자 결정 D2 |
| C4 | 완료 결과를 GitHub private에 업로드 | `gh` 토큰 무효로 새 저장소 생성 불가. 기존 저장소 push는 가능 | 사용자가 빈 private 저장소 `agentflow`를 만들면 연결 후 push. 사용자 결정 D5 |
| C5 | DoD: 두 독립 리뷰 완료 (§5.2) | AgentFlow 자체가 아직 없으므로 AgentFlow로 자신을 리뷰할 수 없음 (부트스트랩 문제) | 개발 기간 동안의 대체 검증 절차를 정의. ADR-0004, 사용자 결정 D4 |

## 5. 이 환경에서 제공되는 격리 수준

- Git worktree는 보안 샌드박스가 아니다 (PRD §10). 현재 컨테이너 자체가 사용자 머신과 분리된 격리 환경이지만, 그것은 AgentFlow가 제공하는 격리가 아니다. AgentFlow README에는 "worktree는 변경 추적용 분리이며 보안 경계가 아님"을 명시한다.

## 6. Codex CLI 로그인과 실제 smoke test (2026-12-09)

- 로그인: 사용자가 기기 코드 방식(`codex login --device-auth`)으로 ChatGPT 계정 로그인. 인증 정보는 컨테이너의 `~/.codex/auth.json`에 저장된다 (컨테이너 회수 시 사라짐, 저장소에는 넣지 않음).
- 네트워크: 기본 환경은 OpenAI 호스트를 막았다. agentflow 전용 개인 환경을 만들어 `auth.openai.com`, `chatgpt.com` 두 호스트만 허용했다.
- smoke test 3회 (증거: [`evidence/smoke/codex-smoke-1.json`](evidence/smoke/codex-smoke-1.json) ~ `-3.json`):

| 확인 항목 | 결과 |
|---|---|
| 비대화형 실행 `codex exec --json` | 동작. 이벤트: `thread.started`, `turn.started`, `item.started/completed`(agent_message, command_execution), `turn.completed` |
| 사용량 | `turn.completed.usage`에 토큰 수(input, cached, output, reasoning). **비용과 모델 이름은 없음** → AgentFlow는 비용을 `unknown`으로 기록한다 (PRD §10) |
| `--output-schema` | 동작. 단 OpenAI 엄격 모드라 모든 필드가 `required`여야 하고 선택 필드는 `null` 허용 타입으로 바꿔야 한다 ([`codex-review-schema-strict.json`](evidence/smoke/codex-review-schema-strict.json)) |
| `-o` 최종 메시지 파일 | 스키마에 맞는 JSON이 그대로 기록됨 |
| `--sandbox read-only` | **이 컨테이너에서 동작 확인**. 셸로 파일 수정과 생성 시도가 "읽기 전용 파일 시스템"으로 실패, 원본 유지 (M0의 미확인 사항 해소) |
| 리뷰 품질 | 버그 심은 `add`(뺄셈)를 high, 수용 기준 위반으로 찾음 (1회 관찰, 결론 아님) |
| 리뷰어의 셸 사용 | 읽기 전용이어도 파일을 읽으려고 셸 명령(`nl -ba`)을 실행한다. 쓰기는 샌드박스가, 전후 변경은 AgentFlow의 복사본 해시 비교가 막는다 |
| stderr | 승인 정책 안내 문구가 섞여 나옴. 실패 판단에 쓰지 않는다 |
