# M3 교차 모델 리뷰 2회차 대응 (commit f2c4e52 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 4, low 2), 리뷰 B: Codex (`changes_requested`, AC 위반 3건 포함 7건).
1회차(17건, AC 위반 7건)보다 줄었다. 이번에도 두 리뷰어의 지적은 거의 겹치지 않았고, 겹친 하나(어댑터 예외)는 A가 "구현 예산 낭비", B가 "검사 생략"이라는 다른 결과를 근거로 들었다.

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-07.4: 리뷰 후 공유 상태 변경을 감지해 차단해도 저장된 리뷰가 valid로 남음 | B | 그 수정본의 리뷰 행과 시도를 무효로 바꿈 | `test_reviewer_touching_shared_git_or_user_repo_is_held` (3건) / "R2 변조 후 리뷰 유효 유지" |
| AC-07.4: 리뷰어가 구현 worktree에 쓰면 감지 못함 | A | 감시에 구현 worktree 지문 추가 | 같은 테스트의 `impl_worktree` / "R2 구현 worktree 변경 무시" |
| AC-08.1, 08.3: 필수 검사 목록을 비우거나 버전 명령을 빼면 통과 | B (1회차 A6, K24) | 네 도구를 하한으로 고정. 모든 검사에 버전 명령 의무. 낮추려면 `allow_reduced_checks`를 명시해야 하고 실행 설정 기록에 남음 | `test_required_checks_cannot_be_reduced_by_config` / "R2 필수 검사 하한 제거", "R2 버전 명령 없는 검사 허용" |
| AC-09.2: 어댑터의 GitError 외 예외로 실행 중단, 검사 생략 | A, B | 어댑터 예외는 실행 오류 결과로 변환. 리뷰어는 재시도 경로를 탐 | `test_reviewer_adapter_exception_blocks_without_crashing` / "R2 어댑터 예외 전파" |
| 리뷰어가 두 번 실패하면 구현 재시도 예산을 쓰고 차단 사유가 틀림 | A | 재시도 후에도 실행 오류나 변조면 리뷰어 환경 실패로 차단. 차단 전에 검사 전체는 실행 | `test_reviewer_error_twice_does_not_spend_implementer_budget` / "R2 리뷰어 2회 실패를 구현 결함으로" |
| 내보낸 복사본을 지우지 않음 | A | 리뷰와 검사 후 삭제 | `test_review_copies_are_removed_after_use` / "R2 리뷰 복사본 방치" |
| 동기 git과 해시가 이벤트 루프를 막음 | A (low) | `asyncio.to_thread` | (동작 동일, 기존 테스트) |
| 리뷰어가 다른 리뷰어 로그를 읽을 수 있음 | A | **미처리 (K23)**: OS 격리 필요 | - |
| AC-08.2: 네 fixture 실행 로그 미제출 | B | `docs/evidence/m3/ac-08-2-fixtures.txt` | - |
| AC-09.1: 피드백 테스트가 설명 문자열만 봄 | B (low) | 구현 입력의 `review_feedback` 필드를 하나씩 비교 | `test_feedback_reaches_implementer_as_structured_fields` |
| AC-09.3: 기본 한도 3을 직접 시험 안 함 | B (low) | 설정 없이 한도 3, 구현 호출 4회 확인 | `test_default_retry_limit_is_three` |
| AC-07.2: 작업 공간 입력은 비교 안 함 | B (low) | 같은 회차 두 리뷰어 복사본의 지문이 같고, 파일 목록이 스냅샷 추적 파일과 같음 | `test_reviewer_workspace_inputs_are_identical_snapshots` |

## 바꾼 기존 테스트 (CLAUDE.md 규칙 3)

- `test_reviewer_exception_cancels_the_other_reviewer` → `test_reviewer_adapter_exception_blocks_without_crashing`. 어댑터 예외가 실행 밖으로 전파되던 동작 자체가 이번 지적 대상이었다. TaskGroup 취소 경로는 `test_cancelled_reviewer_attempt_is_not_left_running`이 계속 시험한다.
- `test_reviewer_tampering_twice_requests_changes`: 결과를 "수정 요청, 구현 재시도 1회"에서 "리뷰어 환경 실패로 차단, 구현 재시도 0회"로 바꿨다. 통과하지 않는다는 핵심과 두 리뷰가 모두 무효라는 점은 그대로 단언한다.
- `test_feedback_survives_runner_restart`: "실행 루프가 죽는 상황"을 어댑터 예외로 흉내 내던 것을 루프 안 예외(프롬프트 생성)로 바꿨다. 시험하는 내용(재개 시 피드백 유지)은 같다.
- 작업 공간 시험 헬퍼 3곳에 `allow_reduced_checks=True`를 넣었다. 이 시험들은 수용 테스트 실행만 본다.

## 변형 점검

2회차 변형 7개와 대상 문자열을 고친 기존 변형 1개, 8/8 잡힘. 전체 81개 결과는 `docs/evidence/m3/mutation-check-cross-r2.txt`.
