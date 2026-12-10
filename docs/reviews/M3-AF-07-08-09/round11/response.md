# M3 교차 모델 리뷰 11회차 대응 (commit 7448f55 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 2, low 3), 리뷰 B: Codex (`changes_requested`, AC 위반 high 2, AC 위반 표시 medium 1, medium 1).
D10 규칙: AC 위반으로 표시된 지적은 고치고 다시 받는다. 그 밖의 지적은 작은 fail-open 하나만 고치고 알려진 이슈로 기록한다.

## AC 위반 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-08.1, 08.3: 실제 어댑터를 `allow_unisolated`로 작업 공간 없이 돌리면 필수 도구 검증을 모두 건너뛰고, `checks=[]`면 검사 없이 verified | B high | 코드 확인 (설정 검증이 `workspace`가 있을 때만, `_validate`의 반복문이 비면 통과) | 작업 공간 없이 돈 실행의 증거는 구현과 리뷰가 실제여도 Fake로 기록. 빈 검사 목록은 설정에서 거절 | `test_unisolated_run_never_produces_real_evidence`, `test_empty_check_list_or_empty_command_is_refused` / "R11 격리 없는 실행을 실제 증거로", "R11 빈 검사 목록 허용" |
| AC-09.2: 실행 명령이 빈 검사가 실행 중 `IndexError`로 나머지 검사와 결과 저장을 건너뜀 | B high | 코드 확인 (`create_subprocess_exec(*[])`) | 설정에서 거절하고, 실행기 밖에서 불려도 예외 없이 실패로 기록 | `test_empty_check_list_or_empty_command_is_refused`, `test_empty_command_check_fails_without_raising` / "R11 빈 명령 검사 허용", "R11 빈 명령 예외 전파" |
| AC-07.2: 리뷰어 usage가 회차 중에 그대로 DB에 저장되어 CLI 응답의 문자열이 들어갈 수 있음 | B medium (AC 위반 표시) | 코드 확인 (어댑터가 usage 사전을 그대로 전달) | usage는 숫자 값만 남긴다(중첩 사전은 따라가고 문자열, 목록, 참거짓은 버림) | `test_reviewer_usage_keeps_only_numbers` / "R11 usage 문자열 저장" |

## 테스트 변경 (사유)

- `tests/e2e/test_vertical_slice.py`의 진행률 시험 2개는 격리 없이 돈 실제 스텁의 결과가 실제 증거로 계산되는 빈틈에 기대고 있었다. 이번 수정으로 그 결과는 Fake가 된다. 같은 계산 규칙(분자 포함, 무효화와 연쇄 무효화 시 제외)을 Fake 쪽 가중치로 단언하고, 실제 진행률이 0이라는 새 규칙을 함께 단언한다. 진행률 계산 규칙 자체는 `tests/integration/test_progress.py`가 증거 행을 직접 만들어 계속 시험한다.
- `tests/fixtures/crash_child.py`, `test_run_task_on_task_that_left_ready_returns_quietly`는 검사 단계에 도달하지 않는 시험이라 `checks=[]`를 썼다. 빈 목록이 거절되므로 통과용 검사 하나를 넣었다. 단언은 그대로다.
- 변형 "리뷰 Fake 여부 무시"가 격리 없는 실행의 새 규칙에 가려 놓침이 되었다. 작업 공간과 표준 검사 네 개로 도는 `test_fake_reviews_make_isolated_evidence_fake`를 추가해 다시 잡았다. 경로 검사 행은 리뷰 전에 구현 결과만으로 기록하는 설계라 구현의 Fake 여부를 따른다(판정 증거인 `task_verified`와 검사 행은 Fake).

## 작은 fail-open (수정)

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| 종료 코드 없이 실패한 결과(도구 없음 아님)는 결함에도 환경 오류에도 들어가지 않아 통과로 끝날 수 있음 | A low | 실패한 검사가 하나라도 있는데 결함 목록이 비면 그 검사를 결함으로 만든다 | `test_failed_check_without_exit_code_does_not_pass` / "R11 종료 코드 없는 실패를 통과로" |

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 스냅샷 실패 시 이전 회차 피드백 덮어씀 | A medium | K28 (9, 10, 11회차 반복 지적). M4 정리 |
| `git status`가 공유 index를 다시 써 거짓 보안 보류 가능 | A medium (추론, 미재현) | K31. 결과는 안전 쪽(멈춤). `GIT_OPTIONAL_LOCKS=0`은 실제 동작 확인 후 적용(CLAUDE.md 4) |
| 리뷰어 장애가 구현 피드백 결함으로 들어감 | A low | K31 |
| 버전 조회 프로세스의 프로세스 그룹 정리 | A low | K31 |
| 차단 결함이 있으면 비차단 결함은 구현 피드백에서 빠짐 | B medium (AC 위반 아님) | K31. AC는 비차단 결함 전달 범위를 정하지 않는다 |

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross11` 참고
- 변형: R11과 "리뷰 Fake 여부 무시" 7/7 잡힘. 전체 142개는 커밋 뒤 다시 돌려 증거로 남긴다
