# 기준선 v2 리뷰 4회차 대응 (commit 238ef45 대상)

판정: 리뷰 A `changes_requested` (medium 1건 AC-01.2 위반 표시), 리뷰 B `pass`. 통과 아님.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| 없는 사용자 홈(`~x`), 너무 긴 경로, 접근 불가, git 시간 초과가 500 (AC-01.2) | A | medium (AC 위반) | 경로 연산의 OSError, RuntimeError, ValueError를 등록 오류 코드로. `run_git`이 프로세스 오류와 시간 초과를 GitError로 | `test_unreachable_paths_are_registration_errors`, `test_bad_requirements_path_is_registration_error`, `test_git_timeout_becomes_git_error` / "경로 오류를 500으로" |
| AC-02.4 테스트가 인덱스가 아니라 다른 트리거에 막혀, 인덱스를 지워도 통과 | B | medium | 모든 트리거를 통과하는 경로로 두 번째 approved를 시도해 인덱스만 막도록 테스트 재작성 | `test_partial_unique_index_blocks_second_approved_baseline` / "승인 기준선 1개 인덱스 제거" |
| 작업 공간 없이 실제 어댑터가 현재 디렉터리에서 돌 수 있는 기본값, 허용 경로 기본값 `**` | B | medium | fail-closed: 실제 어댑터는 작업 공간 필수 (테스트 스텁만 `allow_unisolated`), 허용 경로 기본값은 빈 목록 | `test_real_adapter_without_workspace_is_refused` / "격리 없는 실제 어댑터 허용" |
| 요구사항이 없는 기준선 승인 시 진행률 0으로 나눔, `is_complete`가 참 | A | medium | 빈 기준선 승인 거부, 분모 0 처리, `is_complete`는 분모가 양수일 때만 | `test_empty_baseline_cannot_be_approved`, `test_zero_denominator_is_not_complete_and_does_not_crash` |
| 통합 뒤 기록 직전 무효화 시 통합 마커와 병합 잔존 | A, B | medium/low | **미처리 (K3)**. 실제 통합기(AF-12, M4)에서 "통합 브랜치 되돌리기"와 함께 설계한다 | - |
| 프로세스가 죽어 중간 상태에 남은 후속 작업 | A, B | low | **미처리 (K8)**. AF-10 lease 복구(M4) | - |
| 무효화 함수가 쓰기 잠금 없이 상태를 읽음 | A | low | 첫 문장을 쓰기로 해 잠금 후 다시 읽음 | `test_double_invalidation_is_rejected_without_duplicate_events` |
| 다른 요구사항이 의존하는 draft 요구사항 삭제 가능 | A | low | 의존하는 요구사항이 있으면 409 `has_dependents` | `test_deleting_requirement_with_dependents_is_refused` |

뮤테이션 점검 38/38.
