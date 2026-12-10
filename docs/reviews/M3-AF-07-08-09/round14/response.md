# M3 교차 모델 리뷰 14회차 대응 (commit 6d46e36 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 1, low 2), 리뷰 B: Codex (`changes_requested`, AC 위반 high 2, AC 위반 표시 medium 2).
D10 규칙: AC 위반으로 표시된 지적은 고치고 다시 받는다. 그 밖의 지적은 알려진 이슈로 기록한다.

## AC 위반 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-07.2: 리뷰어 usage의 키 이름과 모델 값은 CLI 응답에서 오는데, 상대 리뷰가 도는 동안 DB에 저장됨 | B high | 코드 확인 (11회차 수정은 숫자 값만 걸렀고 키 이름은 그대로) | 리뷰어의 usage와 모델은 로그, 오류 본문과 같이 회차가 끝난 뒤에 쓴다 | `test_reviewer_usage_and_model_are_written_after_the_round` / "R14 리뷰어 usage와 모델을 회차 중 저장" |
| AC-08.1, 09.2: 버전 조회 시간 초과 뒤 파이프를 물려받은 자식이 살아 있으면 `proc.wait()`가 끝나지 않아 검증이 멈춤 | B high (11회차 A low의 프로세스 그룹 지적도 같은 경로) | 재현 (asyncio는 파이프가 모두 닫혀야 wait를 끝낸다) | 버전 조회도 새 세션에서 띄우고 시간 초과 시 그룹 전체를 끈다. 그 뒤 기다림에도 10초 한도를 둔다. 시간 한도는 `VERSION_TIMEOUT_SEC`로 뺐다 | `test_version_probe_timeout_does_not_hang_on_inherited_pipe` / "R14 버전 조회 시간 초과 후 무한 대기" |
| AC-09.1: 수정 회차를 촉발하지 않은 리뷰의 비차단 결함, 검사만 실패했을 때 두 리뷰의 비차단 결함이 피드백에서 빠짐 | B medium (AC 위반 표시) | 코드 확인 (12, 13회차 수정이 촉발한 리뷰에만 적용) | 게이트가 두 리뷰의 비차단 결함 전체를 `advisory`로 모으고, 수정 회차가 되면 이유가 무엇이든(리뷰, 검사, 환경 오류) 차단 결함 뒤에 붙인다 | `test_pass_verdict_with_blocking_finding_keeps_non_blocking_findings`(단언 강화), `test_review_non_blocking_findings_reach_feedback_when_only_checks_fail` / "R13 pass 리뷰의 비차단 결함 누락"(대상 이동), "R14 검사 실패 시 리뷰 비차단 결함 누락" |
| AC-09.1: 종료 코드 없는 실패가 도구 없음이나 복사본 준비 실패와 겹치면 피드백에서 빠짐 | B medium (AC 위반 표시) | 코드 확인 (보충이 환경 오류 반환 뒤에 있었음) | 보충을 환경 오류 판정 앞으로 옮겼다 | `test_exit_code_less_failure_survives_environment_error` / "R11 종료 코드 없는 실패를 통과로"(대상 이동) |

피드백 누락은 12, 13, 14회차에 연달아 나왔다. 매번 지적된 분기 하나만 넓혔기 때문이다. 이번에는 "수정 회차가 되면 리뷰가 낸 결함은 전부 넘긴다"는 규칙 하나로 바꿔 분기별 처리를 없앴다.

## 테스트 변경 (사유)

- `test_pass_verdict_with_blocking_finding_keeps_non_blocking_findings`(13회차)는 두 리뷰에 같은 low 객체를 넣어 어느 리뷰의 결함이 전달됐는지 구별하지 못했다(14회차 B 지적). 서로 다른 객체로 바꾸고, B의 결함도 전달된다는 단언과 통과 시 피드백이 비어 있다는 단언을 더했다. 약화가 아니라 강화다.
- 변형 "R12 비차단 결함 피드백 누락", "R13 pass 리뷰의 비차단 결함 누락", "R11 종료 코드 없는 실패를 통과로", "D9 리뷰 로그를 회차 중에 씀"은 대상 문자열이 바뀌어 옮겼다. 모두 다시 잡힌다.

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 검사가 띄운 프로세스가 `setsid`로 빠져나가 마지막 감시 뒤에 공유 `.git`을 바꾸면, 다음 회차의 git 호출과 기준 재설정에 흡수됨 | A medium (코드 읽기, 미재현) | K33 신설. 같은 사용자 격리(K23, K25) 범위지만 이 경로를 명시해 둔다 |
| 스냅샷 실패 시 이전 피드백 덮어씀 | A low | K28 (반복 지적) |
| 실행기의 도구 없음 표식을 구현 코드가 흉내 냄 | A low | K32 (12회차와 같은 지적). fail-closed |

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross14` 참고
- 변형: R14 3개와 옮기거나 관련된 6개, 9/9 잡힘. 전체는 커밋 뒤 다시 돌려 증거로 남긴다
