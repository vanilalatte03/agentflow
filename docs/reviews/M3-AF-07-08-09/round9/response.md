# M3 교차 모델 리뷰 9회차 대응 (commit 81e94e8 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 4, low 2), 리뷰 B: Codex (`changes_requested`, AC 위반 high 2, low 1).
D10 규칙: AC 위반 high는 고치고 다시 받는다. 그 밖의 지적은 알려진 이슈로 기록한다.

## AC 위반 high (수정)

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-09.2: 감시 기준 준비 실패를 일반 차단으로 처리해 리뷰와 검사 생략 | B high | 감시를 못 하면 변조 여부를 알 수 없으므로 보안 보류(6회차 원칙). v3 예외가 적용된다 | `test_guard_baseline_failure_blocks_instead_of_crashing` 단언 보강 / "R9 감시 기준 실패를 일반 차단으로" |
| AC-09.1: 도구 누락과 다른 검사의 코드 결함이 겹치면 코드 결함 유실 | B high | 검사 환경 오류에 그 회차의 검사 결함을 함께 담아 저장 | `test_check_findings_survive_a_missing_tool_in_the_same_round` / "R9 환경 오류 시 검사 결함 유실" |

## 보안 관련 medium (수정, 범위가 작음)

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| 기록 순서를 이용한 심볼릭 링크 조합으로 복사본 밖을 가리킴 | A | 모든 항목을 쓴 뒤 실제 경로로 링크를 다시 확인 | `test_symlink_pair_cannot_escape_the_copy_together` / "R9 링크 조합 탈출 허용" |
| 작업 공간 안 가상환경의 python이 링크라서 위치 검사 통과 | A | 링크를 따라가기 전 경로도 검사 | `test_venv_interpreter_inside_the_workspace_is_refused` / "R9 가상환경 링크 인터프리터 허용" |
| `allow_unisolated`가 실행 설정 기록에 없음 | A | 기록에 추가 | `test_allow_unisolated_is_recorded_in_run_config` |

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 리뷰 복사본의 기준 지문을 내보내기 뒤 별도로 계산해, 그 사이 같은 사용자 프로세스의 쓰기가 기준에 흡수될 수 있음 | A medium | K27. 리뷰어는 읽기 전용으로 돌고, 같은 사용자 격리는 K23 범위 |
| 로그 쓰기 실패가 환경 오류가 아니라 검사 실패로 분류되어 재시도 예산 소모 | A low | K28. 통과로 새지는 않는다 |
| 스냅샷 실패 시 이전 회차 피드백이 그 사유 하나로 덮임 | A low | K28에 함께 기록. 리뷰가 다시 돌아 잘못된 통과는 없다 |
| 수정 회차 작업 공간 비교 테스트가 파일 바이트와 모드를 비교하지 않음 | B low | K28에 함께 기록. 내보내기는 같은 SHA의 blob과 모드를 그대로 쓴다 |
