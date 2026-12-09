# ADR-0005 실제 CLI 호출 계약

- 상태: **proposed (smoke test 후 확정)**
- 날짜: 2026-12-08

## 문제

`AgentAdapter.run(request) -> AgentResult` 계약을 Claude Code CLI와 Codex CLI 위에 구현해야 한다. PRD §0.7은 "확인되지 않은 플래그를 가정하지 않는다"고 정한다.

## 선택지

1. 각 CLI의 SDK(라이브러리) 사용: 프로그램적 제어가 쉽지만 별도 인증, 과금 경로가 될 수 있다.
2. **CLI를 subprocess로 호출 (제안)**: 사용자의 기존 CLI 인증을 그대로 쓰고, PRD의 "인자 배열 subprocess" 원칙과 맞다.

## 도움말로 확인한 플래그로 구성한 초안

아래는 2026-12-08 `--help` 출력으로 존재를 확인한 플래그만 사용한다. 실제 동작은 smoke test로 확인 전이다.

구현 에이전트 (Claude Code 2.1.339):

```text
claude -p --output-format json --json-schema <schema>
       --permission-mode acceptEdits --tools <허용 도구 목록>
       --no-session-persistence --model <설정값>
       (cwd = 작업 worktree)
```

리뷰어 (Claude Code, 읽기 전용 의도):

```text
claude -p --output-format json --json-schema <review-schema>
       --permission-mode plan --tools Read,Grep,Glob
       --no-session-persistence
       (cwd = 리뷰 전용 복사본)
```

리뷰어 B (Codex CLI 0.174.0, 로그인 후):

```text
codex exec --json --output-schema <file> -o <last-message-file>
           --sandbox read-only --ephemeral -C <리뷰 전용 복사본>
```

공통 규칙:

- 프롬프트는 인자가 아니라 stdin으로 전달한다 (인자 길이 제한, 프로세스 목록 노출 회피).
- CLI가 스키마를 강제하더라도 AgentFlow가 Pydantic으로 다시 검증한다. 실패는 실행 오류.
- 리뷰어는 도구 제한에 더해 실행 전후 작업 공간 해시를 비교한다 (PRD §7, CLI 권한 설정만 믿지 않는다).

## 선택 이유

PRD가 기존 인증 환경 활용을 목표로 하므로 CLI 경로가 맞다. 각 CLI가 JSON 출력과 스키마 옵션을 제공함을 도움말로 확인했다.

## 반례 / 실패 가능성

- CLI 출력 형식은 버전마다 바뀔 수 있다. 대응: 증거에 CLI 버전을 기록하고, 계약 테스트를 버전 고정 fixture로 유지한다.
- 이미 Claude Code 세션 안에서 하위 `claude -p`를 실행할 때 동작이 다를 수 있다 (미확인).
- Codex `read-only` 샌드박스는 커널 기능에 의존해 컨테이너에서 실패할 수 있다 (미확인).

## 실제 검증 결과

- Claude Code: 2026-12-08 smoke test 2회 성공 (환경 보고서 §2.1). `--output-format json`과 `--json-schema`가 기대대로 동작했고 `structured_output` 필드를 어댑터의 1차 입력으로 쓴다. 이 필드가 없거나 `is_error: true`이거나 `subtype`이 `success`가 아니면 실행 오류로 처리한다.
- 비용 필드는 `costBasis: "list"`인 정가 환산값이므로 `estimated_list_cost_usd`로 이름을 바꿔 저장하고 실제 비용으로 표시하지 않는다.
- Codex: 2026-12-09 사용자 기기 코드 로그인 후 smoke test 3회 성공 (환경 보고서 §6). 확정한 호출: `codex exec --json --ephemeral --sandbox read-only --skip-git-repo-check -C <복사본> --output-schema <엄격 스키마> -o <파일> -`, 프롬프트는 stdin. 비용과 모델 이름은 출력에 없어 `unknown`으로 기록한다.
- (M2) `src/agentflow/agents/claude_code.py`로 구현. 초안과 달라진 점: 역할 지시를 `--append-system-prompt`로 분리 (두 리뷰어의 작업 입력을 같게 유지), 구현자 도구에서 Bash 제외 (ADR-0009), 타임아웃 시 프로세스 그룹 전체 종료. 실제 실행 1건에서 구현 1회, 리뷰 2회 모두 `structured_output`을 정상 반환했다 (`docs/evidence/m2/`).
- 여전히 미확인: 구독 한도 도달 시 출력. 현재는 메시지 패턴으로 BLOCKED를 추정한다.

## 배운 점

"플래그가 도움말에 있다"와 "그 플래그가 내 환경에서 기대대로 동작한다"는 다른 수준의 사실이다. 문서에 두 수준을 구분해 적는다.
