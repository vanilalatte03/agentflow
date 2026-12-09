# M3 첫 교차 모델 리뷰 대응 (commit d34a1df 대상, AF-05, 07, 08, 09)

리뷰 A: Claude Code, 리뷰 B: **Codex** (AgentFlow 자신의 요구사항에 대한 첫 교차 모델 리뷰).
판정: A `changes_requested` (차단 1), B `changes_requested` (차단 12). 같은 모델 둘이 리뷰하던 때보다 지적의 양과 각도가 크게 달랐다.

| 지적 | 출처 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|
| AC-05.2: 출력이 계약과 맞지 않아도 attempt가 succeeded | B | 출력 검증 실패 시 attempt를 failed로 | `test_invalid_output_marks_attempt_failed` / "무효 출력 attempt를 성공으로" |
| AC-05.3: Fake 구분이 보고서와 대시보드에 없음 | B | **미처리**: 보고서와 대시보드는 M5 (AF-14, 15). AF-05는 M5까지 in_progress | - |
| AC-05.4: JSON 비밀 필드 미마스킹, 사용량이 마스킹과 크기 제한 없이 DB에 | B | JSON 필드 패턴 추가, 사용량 마스킹과 8KB 제한 | `test_json_secret_fields_are_redacted` |
| AC-05.5: Claude의 429만으로는 차단 분류 안 됨 | B | 429 추가 | `test_claude_429_is_blocked` / "429 한도 초과 미분류" |
| AC-05.6: Codex smoke test 승인 근거가 문서에 없음 | B | 구현 계획에 D8로 기록 | - |
| AC-07.4: 복사본 변경 감지 후에도 리뷰 행이 valid | A, B | 리뷰 행과 attempt를 무효로 기록 | `test_reviewer_writing_to_snapshot_copy_invalidates_review` / "리뷰 중 복사본 변경 무시" |
| AC-07.4: 실행 권한 변경 미감지 | A, B | 트리 해시에 파일 모드 포함 | `test_tree_hash_detects_mode_change` / "파일 모드 변경 무시" |
| AC-07.2: 두 리뷰어가 같은 쓰기 가능한 복사본을 동시에 씀 | A, B | 리뷰어마다 별도 복사본, 각자 전후 해시 | `test_each_reviewer_gets_its_own_copy` |
| 리뷰어 실행 오류가 구현 예산을 소모 | A | 리뷰어만 1회 재실행 | `test_reviewer_error_retries_reviewer_only` / "리뷰어 재실행 제거" |
| 리뷰어 하나의 예외 시 다른 리뷰어가 계속 실행 | A | `asyncio.TaskGroup` | `test_reviewer_exception_cancels_the_other_reviewer` |
| AC-08.1, 08.3: 필수 검사가 빠진 설정으로 통과 가능 | B | 작업 공간 실행은 pytest, ruff, pyright, bandit 필수 | `test_missing_required_check_is_refused` / "필수 검사 누락 허용" |
| AC-08.1: 같은 SHA 재검사 시 로그 덮어씀 | B | 검사마다 고유 로그 디렉터리 | `test_recheck_of_same_sha_keeps_previous_logs` |
| 검사 시간 초과 시 손자 프로세스 방치 | A | 프로세스 그룹 종료, 수집 대기 제한 | `test_check_timeout_kills_grandchildren` / 변형 1 |
| `python -m 도구`의 모듈 없음이 일반 실패로 | A | 도구 없음으로 분류 (재시도 대신 차단) | `test_python_module_missing_is_tool_missing` / 변형 1 |
| AC-09.1: 재개된 실행에서 피드백 유실 | B | 피드백을 DB에 저장하고 재개 시 불러옴 | `test_feedback_survives_runner_restart` / "재개 시 피드백 유실" |
| AC-09.2: 리뷰가 결함을 찾으면 그 수정본의 자동 검증을 건너뜀 | B | 모든 수정본에 검사 실행, 리뷰 결함과 검사 결과를 함께 피드백 | `test_checks_run_even_when_reviews_request_changes` / "리뷰 실패 시 검사 결과 누락" |
| 어댑터 이름만으로 Fake 판정 | A | 명시적 `is_fake_adapter` 속성 | `test_real_adapter_named_fake_is_still_refused` |
| 리뷰어가 파일 시스템으로 다른 리뷰어의 로그를 읽을 수 있음 | A | **미처리 (K23)**: 같은 OS 사용자로 도는 한계. OS 격리 필요 | - |
| 공통 계약 테스트가 차단, 시간 초과까지 공유하지 않음 | A | **미처리 (low)**, 어댑터별 테스트로 확인 중 | - |
| Codex의 일시적 error 이벤트도 실패 처리 (불확실) | A | **관찰 대기**: 실제로 그런 이벤트를 본 적 없음 | - |
