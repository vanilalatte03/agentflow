# M3 교차 모델 리뷰 7회차 대응 (commit 1cf1a32 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 1, low 2), 리뷰 B: Codex (`changes_requested`, high 3, medium 2).
B의 지적은 모두 "실패를 처리하는 도중의 실패"와 "보류의 범위"였다.

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-09.2 v3: 한 작업의 보안 보류 뒤 다른 작업이 같은 저장소에서 git 호출 | B high | 보류가 하나라도 있으면 실행을 멈추고, 풀기 전에는 새 실행도 시작하지 않음 (ADR-0010 추가 결정) | `test_security_hold_halts_other_tasks_of_the_project` / "R7 보안 보류 중 다른 작업 실행" |
| AC-09.2: 검사 로그 쓰기 실패로 검증 전체 중단 | B high | 로그 쓰기 실패는 그 검사의 증거 없음(통과 아님)으로 처리하고 다음 검사 진행 | `test_check_log_write_failure_does_not_stop_other_checks` / "R7 검사 로그 실패로 검증 중단", "R7 로그 없는 검사 통과" |
| AC-07.4: 리뷰 로그 기록 실패 시 변조된 호출이 succeeded로 남음 | B high | 리뷰 로그 쓰기 실패는 이벤트로 남기고 판정과 무효 기록을 계속 | `test_review_log_write_failure_still_invalidates_tampered_call` / "R7 리뷰 로그 실패로 무효 기록 중단" |
| AC-08.1: 검사 사이 보류 시 이미 실행한 검사 증거 누락 | B medium | 보류를 돌려주기 전에 실행한 결과를 저장 | `test_guard_runs_between_checks`에 단언 추가 / "R7 보류 전 검사 증거 버림" |
| AC-07.2: 수정 회차 작업 공간 내용의 독립성 미시험 | B medium | 수정 회차 두 리뷰어 복사본의 모든 파일 내용이 같고 이전 리뷰 표식이 없음을 확인 | `test_reviewer_copies_in_fix_round_hold_nothing_from_earlier_reviews` |
| 리뷰 전 감시 기준 준비 중 git 오류로 실행 루프 중단 | A low | 차단하고 사유 기록 | `test_guard_baseline_failure_blocks_instead_of_crashing` / "R7 감시 기준 오류로 죽음" |
| pytest 종료 코드만으로 통과 판정 (`os._exit(0)`) | A medium | **미처리 (K26, D9 Q4로 M4)** | - |
| 구현 코드가 실행기 "도구 없음" 표식과 종료 코드 127을 흉내 내면 환경 오류로 분류 | A low | **미처리, 기록**: 결과가 통과가 아니라 차단이라 안전하다. 재시도 예산과 사유가 부정확해지는 문제는 K26의 감독 프로세스(M4)에서 함께 다룬다 | - |

변형 "R4 복사본 실패 시 남은 검사 중단"의 대상 문자열을 이번 수정(로그 쓰기 실패 처리)에 맞췄다.
