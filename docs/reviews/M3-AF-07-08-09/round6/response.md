# M3 교차 모델 리뷰 6회차 대응 (commit ebb1133 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`changes_requested`, high 2, medium 1, low 1), 리뷰 B: Codex (`changes_requested`, AC 위반 high 5건, low 1).
D9로 정한 해석(AC-07.2 v3: 회차가 끝나기 전 리뷰 출력을 디스크에 쓰지 않음)을 두 리뷰어가 문자 그대로 적용해 새 위반을 찾았다.

## 먼저 확인한 것

- **pytest 9 설정 파일 (A high)**: 리뷰어도 "확인하지 못했다"고 밝혔다. 실패 테스트 하나가 있는 디렉터리에 `pytest.toml`, `.pytest.toml`, `.pytest.ini`로 `--deselect`를 넣자 세 경우 모두 `1 deselected`였다 (pytest 9.2.0). 실제 우회다.
- **Codex 최종 출력 (A, B)**: `-o` 없이 최종 리뷰를 얻을 수 있는지 실제 실행 로그(`real-run-20261209T081245Z`의 리뷰 B stdout)로 확인했다. 마지막 `item.completed`(agent_message) 본문이 리뷰 JSON 전체였다.

## 처리 표

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| 공유 `.git`의 읽을 수 없는 파일로 지문 계산이 죽고, 고아 복구 뒤 변조된 `.git`에서 git 호출 | A high | 읽기 오류를 지문에 표시. 지문 계산이나 감시가 예외로 끝나면 변조로 보고 보안 보류 | `test_unreadable_file_in_shared_git_changes_fingerprint_without_crashing`, `test_fingerprint_failure_after_implementer_is_a_security_hold` / "R6 지문 읽기 오류로 죽음", "R6 지문 예외를 변조로 안 봄" |
| pytest 9 설정 파일이 금지 경로가 아님 | A high | `pytest.toml`, `.pytest.toml`, `.pytest.ini`를 금지 경로와 상위 설정 검사에 추가 | `test_allowed_paths` 3건 / "R6 pytest 9 설정 파일 허용" |
| AC-07.2 v3: Codex `-o` 파일이 회차 중 디스크에 생김 | A, B | `-o`를 쓰지 않고 stdout 이벤트에서 최종 메시지를 읽음. 개발용 리뷰 스크립트도 같이 | `test_final_message_comes_from_stdout_not_a_file` / "R6 Codex 최종 출력 파일 사용" |
| AC-07.2 v3: 실패 호출의 오류 본문이 회차 중 DB에 들어감 | B | 리뷰어 호출은 회차 중 자리표시 문구만 쓰고, 회차가 끝난 뒤 실제 사유로 바꿈 | `test_reviewer_error_text_reaches_db_only_after_the_round` / "R6 리뷰어 오류 본문 즉시 기록" |
| AC-07.3, AC-09.2: 한 리뷰어의 복사본 준비 실패가 상대 리뷰를 취소하고 저장을 막음 | B | 복사본 준비 실패는 그 리뷰어만 실패로 끝냄. 상대 리뷰는 끝까지 돌고 저장됨 | `test_copy_failure_of_one_reviewer_does_not_cancel_the_other` / "R6 복사본 실패로 상대 리뷰 취소" |
| AC-09.2: 리뷰 오류와 변조가 겹치면 변조 확인 생략, 검사 사이 확인 없음 | B | 보안 보류가 아니면 리뷰 후 항상 감시. 검사마다 복사본을 풀기 전에 감시 | `test_review_error_and_tamper_in_same_round_is_still_a_hold`, `test_guard_runs_between_checks` / "R6 리뷰 오류 시 변조 확인 생략", "R6 검사 사이 감시 제거" |
| 로그 기록 실패가 원래 예외(변조 감지)를 가림 | A low | 예외 경로에서는 기록 실패를 삼키고 원래 예외를 다시 던짐 | `test_log_flush_failure_does_not_hide_a_tamper_hold` (변형 없음, 아래 참고) |
| AC-08.3 테스트가 시스템 파이썬에 의존, 작업 공간 게이트 미시험 | B low | 도구 없는 가상환경을 만들어 실제 작업 공간 게이트에서 차단 확인 | `test_workspace_gate_blocks_when_tools_are_not_installed` |

## 변형 점검에서 나온 것

- "R6 리뷰 오류 시 변조 확인 생략"은 처음에 놓쳤다. 검사 직전 감시가 같은 변조를 잡았기 때문이다. git 호출 전에 막는다는 결과는 같지만 보류 사유가 "검사 중"으로 바뀐다. 사유는 사람이 변조 시점을 판단하는 근거이므로 테스트가 "리뷰 중"을 단언하게 했고, 이후 잡혔다.
- "로그 기록 실패가 원래 예외를 가림" 변형은 넣지 않았다. 예외가 가려져도 리뷰 후 감시가 같은 변조를 같은 사유로 다시 잡아 밖에서 구별되지 않는다. 원래 예외를 보존하는 코드는 그대로 둔다 (방어선이 겹친다는 기록).

## 바꾼 기존 테스트

- `test_cancelled_reviewer_attempt_is_not_left_running`: "A의 재시도 복사본 준비가 실패하면 B가 취소된다"를 기대하던 것이 이번 지적 대상이었다. 복사본 준비 실패 시나리오는 `test_copy_failure_of_one_reviewer_does_not_cancel_the_other`(B가 끝까지 돌고 저장됨)로 옮기고, 이 테스트는 실제로 취소가 일어나는 변조 감지 경로로 바꿨다.
- 기존 변형 5개의 대상 문자열을 새 코드에 맞췄다. "R3 검사 후 감시 제거"는 문자열이 우연히 새 "검사 사이 감시" 줄과 일치해 다른 줄을 겨누고 있었다. 원래 의미(모든 검사 뒤 감시)로 되돌렸다.

## 전체 변형 점검 후 정리

전체 변형 점검(115개)에서 "R4 변조 호출 즉시 무효 기록 제거" 하나를 놓쳤다. 이번 회차 수정으로 그 코드(4회차 B 대응)가 중복이 되었기 때문이다. 복사본 준비 실패가 더 이상 예외로 번지지 않아 변조된 호출은 기록 단계에서 항상 무효로 저장되고, 변조 감지로 멈추는 경로에서는 이 수정본의 모든 리뷰 호출을 한꺼번에 무효로 처리한다. 도달할 이유가 없어진 방어 코드는 실제 방어선을 가리므로 코드와 변형을 함께 지웠다. 4회차 회귀 테스트(`test_tampered_call_is_invalid_even_if_retry_copy_fails`)는 그대로 통과한다.

실제 실행(`real-run-20261209T162440Z`): stdout에서 최종 메시지를 읽는 Codex 어댑터로 3회차 모두 리뷰 A/B와 검사 전체가 기록되고 verified. 판정 패턴은 이전 두 실행과 같다.
