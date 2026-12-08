# 요구사항 추적표 및 진행률

- 기준선: baseline_version 1, **approved (2026-12-08)**
- 마지막 갱신: 2026-12-08, M1 완료
- 검증 절차: PRD §5.2 + [ADR-0004](adr/0004-bootstrap-verification.md) (부트스트랩 기간: 독립 Claude 리뷰 2개, 교차 모델 검증 미수행)

## 진행률

```text
검증 진행률 = 100 × 검증된 요구사항 가중치 합 / 승인된 기준선 가중치 합
```

| 지표 | 값 | 비고 |
|---|---|---|
| 검증 진행률 | **20.0% (3/15)** | AF-03, AF-04, AF-13 |
| 부분 증거가 있는 요구사항 | 6개 | AF-02, 05, 07, 09, 10, 12 (진행률에 미포함) |
| blocked 요구사항 | 0 | Codex 실제 연결은 사용자 로컬 로그인 후 M3에서 진행 (D3) |

## 요구사항별 상태

상태 값: `pending` → `in_progress` → `verified` / `failed` / `blocked`. 부분 증거는 상태를 바꾸지 않는다.

| ID | 요구사항 | 마일스톤 | 상태 | 증거 / 남은 일 |
|---|---|---|---|---|
| AF-01 | 프로젝트 등록 | M2 | pending | 경로 검증, API 미구현 |
| AF-02 | 요구사항 기준선 | M1 | in_progress | AC-02.1, 02.3, 02.4 충족, AC-02.2는 서비스와 DB 계층만 (API 계층 미구현, M2/M5) |
| AF-03 | 작업 계획 및 DAG | M1 | **verified** | 아래 검증 기록 1 |
| AF-04 | 상태 영속화 | M1 | **verified** | 아래 검증 기록 1 |
| AF-05 | 에이전트 어댑터 | M1~M3 | in_progress | FakeAdapter와 출력 검증 계약 완료, Claude smoke 2회 기록. 실제 어댑터 코드(M2), Codex(M3), 마스킹(AC-05.4) 남음 |
| AF-06 | 구현 격리 | M2 | pending | |
| AF-07 | 독립 리뷰 A/B | M3 | in_progress | 오케스트레이터의 리뷰 입력 독립성, SHA 일치, 스키마 검증은 Fake로 시험됨. 부트스트랩 리뷰 스크립트로 실제 리뷰 4건 수행. 실행 전후 해시 비교는 스크립트에만 있고 오케스트레이터에는 없음 |
| AF-08 | 자동 검증 | M3 | pending | 실제 subprocess 검사, 도구 미설치, 타임아웃 실패 처리 완료. 대상 저장소의 pytest/Ruff/Pyright/Bandit 실행과 실패 fixture 저장소 남음 |
| AF-09 | 수정 루프 | M3 | in_progress | 구조화 피드백, 전체 재검증, 한도 초과 차단이 Fake로 시험됨. 실제 에이전트 수정 루프 남음 |
| AF-10 | 복구 및 중복 방지 | M4 | in_progress | 의도 선기록, 활성 attempt 제약, 통합 마커 완료. lease 만료 탐지, 강제 종료 테스트 남음 |
| AF-11 | 실행 제어 | M4 | pending | 에이전트 타임아웃만 구현 |
| AF-12 | 안전한 통합 | M4 | pending | 통합 실패 시 미완료 처리만 시험됨 (Git 없음) |
| AF-13 | 진행률 산정 | M1 | **verified** | 아래 검증 기록 1 |
| AF-14 | 대시보드 | M5 | pending | |
| AF-15 | 최종 보고서 및 학습 기록 | M5 | pending | |

## 검증 기록

### 1. AF-03, AF-04, AF-13 (2026-12-08)

| DoD 항목 (PRD §5.2) | 결과 | 증거 |
|---|---|---|
| 수용 기준에 대응하는 실제 검증 증거 | 충족 | 아래 AC별 테스트 표 |
| 최신 commit에 대한 두 리뷰 완료 | 충족 (commit 40d6939) | [`reviews/M1-AF-03-04-13/round2/`](reviews/M1-AF-03-04-13/round2/) 리뷰 A pass, 리뷰 B pass |
| Blocker/High 결함 없음 | 충족 | 1회차 high 2건은 수정 후 2회차에서 해소 ([1회차 대응표](reviews/M1-AF-03-04-13/round1/response.md)) |
| 자동 테스트와 정적 분석 통과 | 충족 | [`evidence/m1/gate-40d6939/`](evidence/m1/gate-40d6939/summary.txt) pytest 252 passed, Ruff, Pyright strict, Bandit 통과, dirty=no |
| 통합 브랜치(main)에서 통과, 증거와 현재 상태 일치 | 충족 | 40d6939 이후 커밋은 문서 변경만 |
| 테스트가 결함을 잡는지 | 추가 확인 | [`evidence/m1/mutation-check.txt`](evidence/m1/mutation-check.txt) 심은 결함 14/14 탐지 |

한계: 두 리뷰 모두 Claude(같은 모델)이며 교차 모델 검증은 수행하지 않았다. 리뷰는 코드를 읽고 판단했고 테스트 실행은 품질 게이트가 담당했다.

AC별 테스트:

| AC | 테스트 |
|---|---|
| AC-03.1 | `tests/unit/test_plan.py::test_task_without_requirement_rejected`, `test_unknown_requirement_rejected`, `test_duplicate_entries_rejected_as_plan_error` |
| AC-03.2 | `test_plan.py::test_self_cycle_rejected`, `test_three_node_cycle_reports_path`, `test_cycle_path_follows_real_edges`, `tests/integration/test_planning.py::test_cycle_rejected_and_nothing_saved` |
| AC-03.3 | `test_planning.py::test_dependent_not_ready_until_prerequisite_verified`, `test_review_round1_fixes.py::test_successor_waits_for_all_predecessors`, `test_prerequisite_invalidated_during_run_blocks_successor_verification`, `test_unblock_with_unverified_prerequisite_goes_pending`, `tests/e2e/test_vertical_slice.py::test_dag_runs_in_dependency_order` |
| AC-03.4 | `test_planning.py::test_invalidation_reverts_dependent_ready` |
| AC-04.1 | `test_vertical_slice.py::test_happy_path_end_to_end` (Run, Attempt, Event, Review, Verification 기록 확인) |
| AC-04.2 | `test_review_round1_fixes.py::test_full_history_restored_in_new_process` (별도 프로세스), `test_persistence.py::test_state_survives_restart`, `test_uncommitted_change_is_not_restored` |
| AC-04.3 | `tests/unit/test_states.py` (전 조합 144개), `test_review_round1_fixes.py::test_db_rejects_illegal_transition_via_raw_sql`, `test_trigger_pairs_match_transition_table`, `test_db_rejects_non_pending_initial_status` |
| AC-04.4 | `test_persistence.py::test_foreign_keys_are_enforced` |
| AC-13.1 | `test_vertical_slice.py::test_progress_counts_non_fake_and_drops_on_invalidation`, `test_progress.py::test_weights_are_respected` |
| AC-13.2 | `test_progress.py::test_non_verified_statuses_excluded`, `test_verified_without_evidence_not_counted`, `test_vertical_slice.py::test_retry_limit_exceeded_blocks` |
| AC-13.3 | `tests/unit/test_progress_format.py` (내림 표시, 100% 조기 표시 없음 전수 검사) |
| AC-13.4 | `test_vertical_slice.py::test_progress_counts_non_fake_and_drops_on_invalidation`, `test_review_round1_fixes.py::test_stale_evidence_for_old_sha_is_ignored` |
| AC-13.5 | `test_progress.py::test_task_rate_is_separate_from_requirement_progress`, `test_review_round1_fixes.py::test_task_display_uses_floor` |
| AC-13.6 | `test_progress.py::test_baseline_versions_are_not_mixed` |

## 알려진 비차단 이슈 (리뷰 2회차 medium/low)

| # | 내용 | 출처 | 처리 계획 |
|---|---|---|---|
| K1 | 연쇄 무효화: 선행이 무효화되어도 이미 VERIFIED인 후속 작업은 그대로 | 1, 2회차 A, B 공통 | **사용자 결정 D7** |
| K2 | 상류 무효화가 하류 작업의 재시도 예산을 소모하고, 한도에 닿으면 잘못된 사유로 blocked | 2회차 A, B 공통 | M4 (상태 표에 무효화 전용 경로 추가 검토) |
| K3 | 선행 재확인과 VERIFIED 기록 사이 틈(TOCTOU), SQLite 지연 BEGIN으로 읽기가 트랜잭션 밖 | 2회차 B, A | M4 동시성 작업과 함께 (`BEGIN IMMEDIATE` 검토) |
| K4 | 기존 DB 파일에는 새 트리거가 추가되지 않음 (마이그레이션 없음) | 2회차 A | M2 (스키마 버전 확인) |
| K5 | Run, Attempt 상태 전이는 DB에서 강제하지 않음 | 2회차 B | M4 (AF-11) |
| K6 | 작업 완료율에 Fake 작업도 포함 | 2회차 A | M5 대시보드에서 Fake 분리 표시 |
| K7 | 작업 간 기준선 일치 등 일부 불변식이 서비스 계층에만 있음 | 2회차 B | M2 |
| K8 | 충돌 후 intent/running attempt가 남아 재실행 불가 | 1회차 A | M4 (AF-10) |

리뷰 2회차 A의 "재시작 테스트가 같은 프로세스" 지적은 오탐이다. 별도 프로세스 테스트가 `tests/integration/test_review_round1_fixes.py`에 있다.

## 기반 작업 기록 (요구사항 진행률에 포함하지 않음)

| 날짜 | 작업 | 증거 |
|---|---|---|
| 2026-12-08 | 실행 환경 조사 | [`environment-report.md`](environment-report.md), [`evidence/m0/`](evidence/m0/) |
| 2026-12-08 | 품질 게이트 스크립트, 양성, 음성 검증 | [`evidence/m0/`](evidence/m0/) |
| 2026-12-08 | 사용자 결정 D1~D6 승인, GitHub private 저장소 연결 | `implementation-plan.md` §3 |
| 2026-12-08 | Claude Code CLI smoke test 2회 | [`evidence/smoke/`](evidence/smoke/) |
| 2026-12-08 | M1 수직 슬라이스 구현, 리뷰 2회, 수정 1회 | 이 문서 검증 기록 1 |
