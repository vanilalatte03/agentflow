# M3 교차 모델 리뷰 대응 (commit 91b548e 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 4, low 4), 리뷰 B: Codex (`changes_requested`, AC 위반 7건 포함 9건).
같은 커밋을 두고 Claude는 통과, Codex는 수정 요구였다. 한쪽만 있었다면 아래 B6 우회 경로는 그대로 남았다.

## 먼저 재현한 것

리뷰 지적을 그대로 믿지 않고 위험이 큰 것부터 직접 재현했다.

- **B6 (게이트 우회)**: 테스트가 실패하는 저장소에 `raise SystemExit(0)`만 있는 `pytest.py`를 두고 표준 검사를 돌렸다.
  수정 전 결과는 `pytest passed=True exit=0`. 진짜 pytest 대신 저장소 파일이 실행되어 게이트가 통과했다.
  구현 에이전트가 허용 경로 안에 이 파일 하나만 만들면 자동 검증 전체를 무력화할 수 있었다.
  수정 후 같은 저장소에서 `passed=False exit=1`, 버전 `pytest 9.2.0`.

## 처리 표

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-08.3: `python -m 도구`가 저장소의 같은 이름 모듈을 실행 | B6 | `python -I -B -c 실행기` 방식으로 변경. `-I`라서 현재 디렉터리가 모듈 경로에서 빠지고, 실행기는 도구를 찾은 뒤 저장소 경로를 모듈 경로 **맨 뒤**에 붙인다. 버전 조회는 빈 임시 디렉터리에서 `-I`로 | `test_repo_cannot_shadow_the_test_tool`, `test_missing_tools_are_tool_missing_even_if_repo_shadows_them` / "B6 저장소 경로를 맨 앞에", "B6 격리 모드 제거" |
| AC-09.2: 수정 회차 리뷰어 BLOCKED 시 자동 검증 생략 | B8 | 리뷰어 차단이어도 그 수정본 검사 전체를 기록한 뒤 차단 | `test_reviewer_blocked_on_fix_round_still_runs_every_check` / "B8 리뷰어 차단 무시" |
| AC-07.4: 루트, 하위 디렉터리 권한 변경 미감지 | B2 | 루트와 디렉터리 권한을 지문에 포함 | `test_tree_hash_detects_root_and_subdir_mode_change`, `test_reviewer_changing_its_copy_root_mode_invalidates_that_review` / "B2 디렉터리 권한 무시", "B2 루트 권한 무시" |
| AC-07.4: FIFO, 읽기 불가 파일에서 멈춤 또는 예외 | A3 | `lstat` 기반, 일반 파일만 읽음, 링크 미추적, 오류는 지문에 표시. 호출부도 예외를 변경으로 처리 | `test_tree_hash_does_not_block_on_fifo_or_follow_links` |
| AC-07.5: 같은 어댑터, 다른 모델을 교차로 기록 안 함 | B3 | 어댑터가 다르거나, 두 모델 ID가 모두 확인되고 다르면 교차. 판정 근거(`cross_model_basis`)도 기록 | `test_cross_model_recorded_for_same_adapter_with_different_models` / "B3 모델 차이를 교차로 안 봄" |
| AC-08.1: 버전 조회 종료 코드 미확인, 빈 버전으로 통과 | B4 | 0이 아니거나 비면 버전 없음. 버전 없음은 도구 없음으로 판정해 게이트 실패 | `test_unverifiable_tool_version_fails_the_check` (2건) / "B4 버전 조회 종료 코드 무시", "B4 버전 없음을 통과로" |
| AC-08.2: fixture가 `run_checks`만 시험, 오케스트레이터 게이트는 미시험 | B5 | 실제 `TaskRunner`에 네 도구 설정으로 fixture 4개를 각각 실행. 그 도구만 failed, 나머지 passed, 로그와 버전 존재, 작업 미검증 확인 | `test_runner_gate_fails_on_each_single_tool_fixture` (4건) |
| AC-09.1: 결함 없는 `changes_requested`면 빈 지시로 재시도 | B7 | 그 사실을 high 결함으로 피드백에 넣음 | `test_changes_requested_without_findings_still_gives_feedback` / "B7 빈 수정 요청 통과" |
| AC-07.2: 입력 검사 테스트가 문자열 하나만 확인 | B1 | A, B가 서로 다른 표식 결함을 낸 뒤, 회차별 두 리뷰 입력을 필드 단위로 비교. 같은 회차 A=B, 회차 간 `commit_sha` 외 동일 | `test_reviewer_inputs_carry_nothing_from_earlier_reviews` |
| AC-09.2: 회차별 전체 검증을 입증하는 테스트와 증거 부족 | B9 | 회차별 SHA마다 두 리뷰와 모든 검사가 있는지 시험. 실제 실행 증거는 수정 전 코드(d34a1df)로 만든 것이라 현재 코드로 다시 실행 | `test_every_round_runs_both_reviews_and_every_check`, 실제 실행 재수행 |
| AF-07: 리뷰 단계에 공유 `.git`, 사용자 저장소 검사 없음 | A1 | 스냅샷 직후 기준을 잡고, 리뷰어 재시도용 내보내기 전과 리뷰 후에 확인. 변경 시 git을 더 부르지 않고 보안 보류 | `test_reviewer_touching_shared_git_or_user_repo_is_held` (2건) / "A1 리뷰 후 공유 .git 검사 제거" |
| AF-07: TaskGroup 취소 시 상대 리뷰어 attempt가 running으로 남음 | A2 | 취소 시 failed와 사유를 기록하고 취소를 다시 던짐 | `test_cancelled_reviewer_attempt_is_not_left_running` / "A2 취소된 시도 방치" |
| AC-08.1: 실행 권한 없는 도구가 실행기를 죽임, 로그 없음 | A4 | `OSError` 전체를 도구 없음으로, 로그 기록 | `test_non_executable_tool_is_tool_missing_with_log` / "A4 실행 권한 없음 미처리" |
| AC-08.3 테스트가 시스템 파이썬 위치에 의존 | A5 | 테스트 안에서 `venv --without-pip`로 도구 없는 환경을 만듦 | `test_missing_tools_are_tool_missing_even_if_repo_shadows_them` |
| `required_checks`가 이름만 확인 | A6 | **미처리 (K24)**: 설정은 사용자가 쓰는 신뢰 영역이고 에이전트가 바꿀 수 없음. 증거에 명령을 남기는 방안 검토 | - |
| AC-07.5 증거가 추적표에 없음 | A7 | 추적표에 실제 교차 모델 실행 증거 경로를 기록 (재실행 후 갱신) | - |
| 통합 실패 피드백 미저장 | A8 | 다른 실패 경로처럼 저장 | `test_integration_failure_feedback_is_persisted` / "A8 통합 실패 피드백 미저장" |

## 남은 한계

- A1 수정은 리뷰어가 다른 리뷰어 실행 중에 공유 `.git`을 바꾸고, 그 사이 다른 리뷰어의 재시도 내보내기가 먼저 일어나는 좁은 경쟁을 완전히 막지는 못한다. 재시도 직전 검사로 창을 좁혔고, 근본 대책은 리뷰어 OS 격리(K23과 같은 축)다.
- 실행기 방식은 대상 인터프리터가 Python 3.4 이상(`-I`)이어야 한다. 표준 검사 묶음은 대상 저장소와 같은 파이썬을 쓰는 것을 전제로 한다.

## 변형 점검

이번 수정분 변형 17개를 먼저 돌렸을 때 16개가 잡혔다. 놓친 하나("B6 저장소 안 도구 허용")는 실행기의 "도구 위치가 저장소 안이면 거부" 분기였다. 확인해 보니 `-I`가 현재 디렉터리를 이미 경로에서 빼므로 도달할 수 없는 분기였다. 그 분기를 지우고, 변형은 실제 방어선(`-I`)을 겨누게 바꿨다 ("B6 격리 모드 제거", 잡힘). 전체 결과는 `docs/evidence/m3/mutation-check-cross-r1.txt`.
