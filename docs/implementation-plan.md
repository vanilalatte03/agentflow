# 구현 계획

- 기준: [`requirements.md`](requirements.md) baseline_version 1 (approved 2026-12-08)
- 현재 단계: **M1 진행 중**
- 갱신 원칙: 단계가 바뀌거나 계획이 틀렸음이 드러날 때마다 갱신하고, 틀린 이유를 남긴다.

## 1. 마일스톤과 요구사항 매핑

| 단계 | 내용 | 주로 다루는 요구사항 | 통과 조건 (PRD §12) | 상태 |
|---|---|---|---|---|
| M0 | 환경 점검, 기준선 초안, 아키텍처 기록 | (기반) | 실행 환경 보고서, 승인된 기준선 | 완료 (2026-12-08) |
| M1 | 수직 슬라이스: FakeAdapter, 단일 작업, SQLite, 상태 머신 | AF-02, 03, 04, 05(Fake), 13 | 성공, 실패 작업이 처음부터 끝까지 실행 | 대기 |
| M2 | Claude 어댑터, worktree, 안전한 subprocess | AF-01, 05(Claude), 06 | 격리된 샘플 저장소에서 실제 구현, 테스트 | 대기 |
| M3 | 리뷰 A/B, Codex 연결, 품질 게이트, 수정 루프 | AF-05(Codex), 07, 08, 09 | 심어 놓은 결함 탐지 후 수정, 재검증 | 대기 |
| M4 | lease/heartbeat, pause/resume/stop, 통합 | AF-10, 11, 12 | 강제 종료, 재실행 테스트, 중복 반영 없음 | 대기 |
| M5 | SSE, 진행률, 대시보드, 보고서 | AF-13, 14, 15 | 0에서 100%까지 검증 흐름 실제 시연 | 대기 |
| M6 | 샘플 프로젝트 E2E, 제한 사항 기록 | 전체 | 기준선 전체 증거, 최종 게이트 통과 | 대기 |

한 요구사항이 여러 단계에 걸치는 경우(AF-05, AF-13 등) 마지막 단계에서야 `verified`가 될 수 있다. 중간 단계에서는 "부분 증거"로만 기록하고 진행률에 넣지 않는다.

## 2. 제안: 첫 수직 슬라이스 (M1)

### 목표

외부 CLI 없이, 작업 하나가 `pending`에서 `verified`까지 가는 경로와 실패해서 `blocked`로 가는 경로를 실제 SQLite에 기록하며 끝까지 실행한다.

### 범위

| 모듈 | 내용 |
|---|---|
| `domain/states.py` | 작업 상태 enum, 전이 표, `transition(state, event)` 순수 함수. 표에 없는 전이는 예외 |
| `domain/models.py` | Pydantic: `AgentRequest`, `AgentResult`, `ReviewResult`, `Finding` (PRD §7 스키마) |
| `persistence/` | SQLAlchemy 모델 (PRD §8 엔티티), FK 활성화, 작업당 활성 attempt 1개 부분 고유 인덱스 |
| `agents/fake.py` | 시나리오 기반 FakeAdapter. 모든 결과에 `is_fake=True` |
| `orchestration/runner.py` | 단일 작업 실행: 구현 → 리뷰 A/B → 검증 → (M1에서는 Git 없는) 통합 마커 → verified. 실패 시 retry_wait, 한도 초과 시 blocked |
| `progress.py` | 진행률 계산 (내림 표시) |

M1에서 하지 않는 것: 실제 CLI, Git worktree, API 서버, 대시보드, 동시성.

### 구체적인 테스트

| 테스트 | 확인 내용 | 관련 AC |
|---|---|---|
| `test_state_machine_table` | 전이 표의 모든 합법 전이 허용, 그 외 모든 (상태, 이벤트) 조합 거절 | AC-04.3 |
| `test_verified_invalidation` | `verified → pending` 무효화 전이와 진행률 하락 | AC-13.4 |
| `test_fk_enforced` | FK 위반 삽입이 실패 | AC-04.4 |
| `test_single_active_attempt` | 같은 작업에 활성 attempt 두 번째 삽입이 DB 제약으로 실패 | AC-10.3 (부분) |
| `test_baseline_immutable_after_approval` | 승인 후 요구사항 수정이 거절됨 | AC-02.2 |
| `test_dag_cycle_rejected` | 자기 순환, 3노드 순환 거절과 경로 표시 | AC-03.2 |
| `test_dependent_not_ready` | 선행 미검증 시 후속 작업이 ready가 아님 | AC-03.3 |
| `test_fake_contract_schema` | 스키마 불일치, JSON 파싱 실패 결과가 성공이 아님 | AC-05.2 |
| `test_fake_flag_visible` | FakeAdapter 결과에 `is_fake` 기록 | AC-05.3 |
| `test_e2e_happy_path` | 작업 1개가 verified까지, Event 순서와 Attempt 기록 확인 | AC-04.1 |
| `test_e2e_fix_loop` | 리뷰 B high 결함 1회 후 수정 통과, retry_count=1, 재시도 시 리뷰, 검증 전체 재실행 | AC-09.2 (부분) |
| `test_e2e_retry_exhausted` | 계속 실패하면 3회 후 blocked, 진행률 분자 제외 | AC-09.3, AC-13.2 |
| `test_review_parse_failure_not_pass` | 리뷰 출력 파싱 실패가 통과로 처리되지 않음 | PRD §7 |
| `test_restart_restores_state` | DB를 닫고 새 엔진으로 열어 같은 상태 복원 | AC-04.2 |
| `test_progress_floor` | 199/200 표시가 100%가 아님 | AC-13.3 |

### 예상 결과

M1이 끝나도 `verified`가 되는 요구사항은 없을 가능성이 높다. AF-04, AF-13은 M1 범위로 상당 부분 충족되지만 ADR-0004의 리뷰 절차와 통합 조건이 남기 때문이다. M1의 산출물은 "부분 증거"이며 진행률은 0%로 유지될 수 있다. 이것은 정상이다.

## 3. 사용자 결정 항목

2026-12-08 사용자가 D1~D6을 모두 제안대로 승인했다.

| ID | 결정 | 제안 (= 승인된 결정) | 이유 |
|---|---|---|---|
| D1 | 실행 환경 분리 (ADR-0003) | 개발, Fake 테스트는 클라우드, 실제 장시간 실행은 로컬 | 클라우드 컨테이너는 회수됨 |
| D2 | Claude Code 실제 smoke test 실행 | 짧은 프롬프트 1~2회, `--max-budget-usd` 지정 | AF-05 증거. 구독 사용량 소모 |
| D3 | Codex 인증 | 사용자 로컬에서 로그인 후 M3에서 연결. 그 전까지 Reviewer B는 별도 Claude 세션 | 이 컨테이너에는 인증 수단이 없고 API 키는 과금 대상 |
| D4 | 개발 기간 검증 절차 (ADR-0004) | 수동 부트스트랩 리뷰 2세션, M3 이후 dogfooding | DoD를 처음부터 지키기 위함 |
| D5 | GitHub private 저장소 | 사용자가 빈 private 저장소 `agentflow` 생성 → 연결 후 push | 이 세션의 GitHub 토큰으로는 저장소 생성 불가 |
| D6 | 기준선 v1 승인 | `[추가]` 3건 포함 승인 또는 수정 지시 | M1 착수 조건 |

## 4. 위험 목록

| 위험 | 가능성 | 영향 | 대응 |
|---|---|---|---|
| 구독 한도 도달로 장시간 실행 중단 | 높음 | 실행 정지 | `paused` 상태로 분류, 재개 가능 설계 (AC-05.5) |
| CLI 출력 형식 변경 | 중간 | 어댑터 파손 | 버전 기록, 계약 테스트 |
| 같은 모델 두 리뷰의 공통 맹점 | 중간 | 결함 누락 | 교차 모델 리뷰, 심어 둔 결함 발견률 측정 (PRD §14.1) |
| SQLite 동시 쓰기 lock | 중간 | 상태 기록 실패 | WAL 검토, 실제 경합 테스트 (PRD §8) |
| 리뷰어가 파일을 수정 | 낮음~중간 | 스냅샷 오염 | 복사본 + 실행 전후 해시 비교 (AC-07.4) |
