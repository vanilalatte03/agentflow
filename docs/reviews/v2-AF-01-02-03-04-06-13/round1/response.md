# 기준선 v2 리뷰 1회차 대응 (commit df70d9e 대상)

판정: 리뷰 A `changes_requested` (high 1, medium 5, low 2), 리뷰 B `changes_requested` (high 1, medium 4, low 2).

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| rename 감지 때문에 허용 경로 밖 파일을 안으로 옮기면 원래 경로가 변경 목록에 안 나옴 (수용 테스트 삭제 가능) | A, B | high | `git diff --no-renames -z` | `test_rename_out_of_protected_path_is_reported`, `test_runner_rejects_renamed_acceptance_test`, `test_deleting_protected_file_is_reported` / 변형 "rename 감지로 원래 경로 숨김" |
| 경로를 `split()`으로 나눠 공백 경로가 쪼개지고, 비ASCII 경로는 따옴표로 감싸져 금지 패턴을 피함 | A | medium | `-z`로 NUL 구분 | `test_paths_with_spaces_and_non_ascii_are_exact` |
| 실행 중 선행 무효화가 후속 작업의 재시도 예산을 쓰고, 한도면 blocked (AC-03.4 v2 위반) | A, B | medium (AC 위반 표시) | 무효화 전용 전이 3개 (ADR-0006), 통합 직전, 재시도 직전, 기록 직전 확인 | `test_prerequisite_invalidated_during_run_blocks_successor_verification`(기대 경로 갱신, retry_count 0), `test_retry_wait_with_lost_dependency_does_not_burn_budget` |
| RETRY_WAIT, BLOCKED 후속 작업이 연쇄 무효화에서 빠짐 (AC-03.4 v2 위반) | B | medium (AC 위반 표시) | `invalidate_task`가 이들도 PENDING으로 | `test_invalidation_sends_blocked_and_retry_wait_descendants_to_pending` |
| 선행 재확인과 VERIFIED 기록 사이 틈 (TOCTOU) | B | medium | 기록 트랜잭션의 첫 문장을 쓰기로 해 잠금을 잡은 뒤 재확인 | `test_invalidation_during_integration_window_prevents_verified` / 변형 "기록 직전 선행 재확인 제거" |
| `baselines.status`를 DB에서 `draft`로 되돌려 불변 트리거 우회 가능 | A, B | medium | 상태 전이 트리거 (ADR-0007) | `test_baseline_status_cannot_be_rolled_back` / 변형 "기준선 상태 되돌리기 허용" |
| 동시 중복 등록이 500 | A, B | medium/low | `begin_nested` + IntegrityError를 duplicate_project로, 기준선 생성과 승인 경쟁도 409 | `test_concurrent_duplicate_registration_is_409_not_500` |
| export 실패가 실행 전체를 멈춤 | A | medium | GitError로 감싸고 작업을 blocked로 | `test_export_failure_blocks_task_instead_of_crashing` |
| 빈 경로, 저장소 밖 요구사항 문서 허용 | A | low | 빈 값 422/path_not_found, 저장소 밖은 `requirements_outside_repo` | `test_empty_repo_path_rejected`, `test_requirements_outside_repo_rejected` |
| 작업 키 검증 없음 (경로 조작 가능성) | A | low | `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`, `..` 금지 | `test_bad_task_keys_rejected` |
| 삭제 API가 없어 API 계층 삭제 거절이 시험되지 않음 | B | low | `DELETE /requirements/{id}` (draft만 204, 그 외 409) | `test_delete_requirement_api` |

뮤테이션 점검 24/24. 이 과정에서 "재시도 시 준비 상태 재계산"이 새 선행 확인 때문에 아무 일도 하지 않는 코드가 되었음을 발견해 제거했다.
