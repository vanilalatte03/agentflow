# M3 교차 모델 리뷰 13회차 대응 (commit 6d22592 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 3, low 3), 리뷰 B: Codex (`changes_requested`, AC 위반 high 3).
D10 규칙: AC 위반으로 표시된 지적은 고치고 다시 받는다. 그 밖의 지적은 알려진 이슈로 기록한다.

## AC 위반 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-09.2, 08.1: 버전 조회 인자의 NUL 문자(ValueError)나 임시 디렉터리 생성 실패(OSError)가 예외로 새어 나머지 검사와 결과 저장을 건너뜀 | B high (A low도 같은 경로) | 코드 확인 (12회차에 본 명령만 고쳤고 버전 조회는 `OSError`만 처리) | 두 경우 모두 "버전 모름"으로 처리한다. 검사는 버전 없음 실패로 남고 다음 검사로 넘어간다 | `test_version_probe_value_error_does_not_stop_other_checks` / "R13 버전 조회 ValueError 전파" |
| AC-09.1: 종료 코드 없는 실패는 다른 실패가 함께 있으면 피드백에서 빠짐 | B high | 코드 확인 (11회차 보충이 "다른 결함이 없을 때만") | 종료 코드 없는 실패는 항상 결함으로 넣는다 | `test_exit_code_less_failure_is_fed_back_alongside_other_failures` / "R11 종료 코드 없는 실패를 통과로"(대상 이동) |
| AC-09.1: verdict가 pass인 리뷰에 차단 결함이 있으면 수정 회차가 되지만 같은 리뷰의 비차단 결함은 빠짐 | B high | 코드 확인 (12회차 수정이 changes_requested에만 적용) | 차단 결함이 있거나 changes_requested면 같은 리뷰의 비차단 결함도 넣는다 | `test_pass_verdict_with_blocking_finding_keeps_non_blocking_findings` / "R13 pass 리뷰의 비차단 결함 누락" |

세 지적 모두 12회차 수정의 범위를 같은 모양의 옆 경로로 넓힌 것이다. 12회차에 "같은 계열의 옆 경로"를 함께 찾지 않은 탓이다.

## 테스트 변경 (사유)

- 변형 "B7 빈 수정 요청 통과", "R11 종료 코드 없는 실패를 통과로"는 대상 문자열이 바뀌어 옮겼다. 둘 다 다시 잡힌다. 기존 테스트 단언은 바꾸지 않았다.

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 리뷰 복사본의 이전 지문을 스냅샷 트리와 대조하지 않음 (export와 지문 사이 경쟁) | A medium | K32에 추가. 같은 사용자 격리는 K23 |
| `_tamper_guard`가 지문 다음에 `git status`를 불러 index 재작성으로 거짓 보안 보류 가능 (확신 낮음) | A medium | K31과 같은 항목. fail-closed |
| 검사 인터프리터의 site-packages가 감시 대상이 아님 | A medium | K32에 추가. 같은 사용자 격리(K23) |
| `_validate`에 예상 밖 예외 안전망 없음 | A low | 버전 조회 경로는 이번에 수정. 나머지는 K32 |
| 환경 오류 차단 시 이번 회차 결함이 비면 이전 피드백이 남음 | A low | K28과 같은 계열 |
| 링크 대상이 UTF-8이 아니면 지문 계산이 실패해 보안 보류 | A low | K32. fail-closed |

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross13` 참고
- 변형: R13 2개와 옮기거나 관련된 3개, 5/5 잡힘. 전체는 커밋 뒤 다시 돌려 증거로 남긴다
