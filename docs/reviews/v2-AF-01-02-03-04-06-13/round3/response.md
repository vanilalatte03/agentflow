# 기준선 v2 리뷰 3회차 대응 (commit 9a7ee40 대상)

판정: 리뷰 A `pass` (medium 4, low 4, 차단 없음), 리뷰 B `changes_requested` (high 1). 통과 아님.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| 새 버전을 승인한 뒤 옛 draft를 승인하면 활성 기준선이 낮은 버전으로 되돌아감 (AC-02.3) | B | high | 서비스: 이미 승인된 최고 버전 이하이면 거절. DB: `trg_baseline_version_forward` | `test_older_draft_cannot_be_approved_after_newer`, `test_older_draft_approve_via_api_is_409` / 변형 2개 |
| 스키마 지문에 트리거가 하나도 들어가지 않음 | B (확신 없음) | medium | **직접 확인 결과 사실**: 트리거 0개. 리스너 탐색을 고침. 기존 테스트는 `user_version`만 바꿔 이 결함을 잡을 수 없었다 | `test_fingerprint_includes_every_trigger`, `test_fingerprint_changes_when_trigger_text_changes` / "지문에서 트리거 누락" |
| 원본 해시가 텍스트 기준 (CRLF 정규화), UTF-8이 아니면 500 | A, B | medium | 바이트로 읽고 해시, 비교도 바이트 | `test_source_hash_uses_raw_bytes` (CRLF, CP949) / "원본 해시를 텍스트로" |
| 상태를 읽은 뒤 다른 세션이 바꾸면 불법 전이 예외로 실행 루프가 죽음 | A | medium | `_claim`: 쓰기 잠금 후 READY 재확인, `_retry_or_block`: RETRY_WAIT 재확인 | `test_run_task_on_task_that_left_ready_returns_quietly` / "작업 선점 재확인 제거" |
| 무효화로 pending이 된 작업의 재시도 예산이 그대로라 첫 실패에 바로 차단 | A | medium | 예산 초기화 (unblock과 일관), 이전 값은 이벤트에 | `test_invalidation_sends_blocked_and_retry_wait_descendants_to_pending` (기대값 갱신) |
| 프로세스가 죽어 RUNNING에 남은 후속 작업은 무효화 뒤에도 pending이 안 됨 | A, B | medium/low | **미처리**. 고아 작업 복구(AF-10, M4)의 범위. 살아 있는 실행 루프의 모든 종료 경로는 pending으로 간다 | - |
| 통합 뒤 기록 직전 무효화 시 통합 마커 잔존 | A | low | **미처리** (K3, AF-12에서) | - |
| 진행률 계산이 여러 SELECT를 한 스냅샷에서 읽지 않음 | A | low | **미처리** (K3, M4 동시성) | - |
| 422 응답이 공통 오류 형식이 아님 | B | low | 검증 오류 처리기 추가 | `test_validation_errors_use_common_error_format` |
| NUL 문자 경로 | A | low | `path_not_found`로 거절 | `test_nul_in_path_is_rejected_not_500` |
| 작업 공간 루트가 대상 저장소 안이면 오염 | A | low | 생성 시 거부 | `test_workspace_root_inside_repo_is_refused` |
| linked worktree나 submodule 경로로 같은 저장소 중복 등록 가능 | B | low | **미처리**. AC-01.3이 다루는 정규화(심볼릭 링크, 하위 디렉터리)는 충족. 추적표 K9 | - |
| 재시작 테스트가 이력을 확인하지 않음 | B | low | **오탐**. 별도 프로세스에서 Run/Attempt/Event/Review/Verification 수를 대조하는 `test_full_history_restored_in_new_process`가 있다 (두 번째 같은 오탐) | - |

뮤테이션 점검 35/35.
