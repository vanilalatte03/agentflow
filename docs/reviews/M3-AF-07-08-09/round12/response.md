# M3 교차 모델 리뷰 12회차 대응 (commit 79ff484 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 1, low 5), 리뷰 B: Codex (`changes_requested`, AC 위반 high 4, AC 위반 표시 medium 1).
D10 규칙: AC 위반으로 표시된 지적은 고치고 다시 받는다. 그 밖의 지적은 알려진 이슈로 기록한다.

## AC 위반 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-08.1, 09.2: 검사 인자에 NUL 문자가 있으면 `create_subprocess_exec`가 `ValueError`를 던져 나머지 검사와 결과 저장을 건너뜀 | B high | 재현 (Python 3.12, `OSError`만 처리) | 실행 준비 실패를 `ValueError`까지 넓혀 "도구 실행 불가" 실패로 기록하고 다음 검사로 넘어간다 | `test_check_with_nul_argument_fails_without_raising` / "R12 NUL 인자 예외 전파" |
| AC-09.2: 수정본이 허용 경로 밖을 바꾸면 리뷰 A/B와 검사 전체를 건너뜀 | B high | 코드 확인 (ADR-0009 초판의 "리뷰 전 사전 게이트") | 경로 위반 수정본도 리뷰와 검사 전체를 실행하고, 위반을 HIGH 결함으로 넣어 게이트에서 실패시킨다. ADR-0009 결정을 바꿨다 | `test_editing_acceptance_tests_fails_the_snapshot`(단언 변경) / "R12 경로 위반 수정본 통과" |
| AC-09.2, 07.3: 5,000자리 정수가 든 리뷰 출력은 `JSONDecodeError`가 아니라 `ValueError`라서 역할 단위 실패가 되지 않고 상대 리뷰를 취소함 | B high | 재현 (int 자릿수 한도) | 파싱의 `ValueError` 전체를 출력 검증 실패로 바꾼다 | `test_huge_integer_json_is_a_validation_failure`, `test_huge_integer_review_invalidates_only_that_role` / "R12 긴 정수 JSON 오류 전파" |
| AC-09.1: `changes_requested` 리뷰에 차단 결함이 있으면 같은 리뷰의 비차단 결함이 피드백에서 빠짐 | B medium (AC 위반 표시) | 코드 확인 (11회차에는 AC 위반 아님으로 표시되어 K31에 기록했던 항목) | 차단 결함 뒤에 비차단 결함도 한 번씩 넣는다 | `test_changes_requested_keeps_blocking_and_non_blocking_findings` / "R12 비차단 결함 피드백 누락" |

## AC 위반 지적이지만 근거가 맞지 않음

| 지적 | 출처 | 근거 확인 | 처리 |
|---|---|---|---|
| AC-07.5: 같은 Codex 어댑터에 다른 모델을 지정해도 결과의 `model`이 None이라 교차 모델이 false | B high | 코드 확인: `codex.py`의 `run()` 마지막 줄이 요청한 모델(`-m`)을 결과에 넣는다. 리뷰어는 `_interpret`만 보았다 | 코드는 바꾸지 않았다. 실제 `CodexAdapter`와 가짜 `codex` 실행 파일로 두 역할을 돌리는 시험을 추가해 모델 맵과 `cross_model=True, basis=model`을 확인했다 (`test_codex_reviewers_with_different_models_are_cross_model`). 모델 값이 CLI 출력이 아니라 요청값이라는 점은 A low로 따로 기록(K32) |

## 테스트 변경 (사유)

- `tests/integration/test_worktree.py::test_editing_acceptance_tests_fails_the_snapshot`는 "경로 위반 스냅샷은 리뷰 비용을 쓰지 않는다"(리뷰 A 호출 1회)를 단언했다. 12회차 B 지적(AC-09.2)으로 경로 위반 수정본도 리뷰와 검사 전체를 실행하도록 바꿨으므로, 두 수정본 모두 리뷰 A/B가 호출되고 pytest 결과가 두 SHA에 남는다는 단언으로 바꿨다. 경로 검사 결과(`failed`, `passed`)와 최종 verified 단언은 그대로다.
- 변형 "허용 경로 검사 제거", "A4 실행 권한 없음 미처리"는 대상 문자열이 바뀌어 새 코드에 맞게 옮겼다. 둘 다 다시 잡힌다.

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 스냅샷 실패 시 이전 회차 피드백 덮어씀 | A medium | K28 (9, 10, 11, 12회차 반복). 이번 수정으로 경로 위반은 이 경로를 더 타지 않는다. 남은 경우는 구현 출력 오류, 스냅샷 실패, 변경 없음 |
| pytest 대상 코드가 도구 없음 표식과 127을 흉내 내면 실패가 환경 오류로 기록됨 | A low | K32. fail-closed |
| 리뷰어 하나가 다른 리뷰어의 복사본에 쓰면 쓴 쪽이 아니라 당한 쪽이 무효 | A low | K32. 같은 OS 사용자 격리는 K23 |
| Codex 모델 값은 CLI 출력이 아닌 요청값 | A low | K32 |
| `allow_unisolated`일 때 필수 검사 하한을 보지 않음 | A low | K32. 그 증거는 11회차부터 항상 Fake |
| `_validate` 안 guard가 이벤트 루프에서 동기로 돈다 | A low | K32. 큰 저장소에서 heartbeat 지연 가능 |

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross12` 참고
- 변형: R12 4개와 옮긴 2개, 6/6 잡힘. 전체는 커밋 뒤 다시 돌려 증거로 남긴다
