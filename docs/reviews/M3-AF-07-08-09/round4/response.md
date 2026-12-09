# M3 교차 모델 리뷰 4회차 대응 (commit 59a689d 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 3, low 4), 리뷰 B: Codex (`changes_requested`, AC 위반 6건).
지적은 대부분 실패 경로의 경계 사례였다. 다만 A의 "게이트 설정 파일" 지적은 구조적인 한계를 드러냈다.

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-07.4: 복사본을 바꾼 호출이 재시도 복사본 준비 실패 시 succeeded로 남음 | B | 변조 감지 즉시 그 호출을 무효로 기록 | `test_tampered_call_is_invalid_even_if_retry_copy_fails` / "R4 변조 호출 즉시 무효 기록 제거" |
| AC-07.5: Codex에 모델을 지정해도 기록 안 됨 | B | 요청한 모델(`-m`)을 결과에 기록 | `test_requested_model_is_recorded` / "R4 Codex 요청 모델 미기록" |
| AC-08.1: 필수 검사 인자를 `--version` 등으로 바꿔도 표준 검사로 인정 | A, B | 표준 묶음과 명령, 인자, 버전 명령이 정확히 같아야 함 | `test_required_check_with_non_standard_args_is_refused` (2건) / "R4 필수 검사 인자 미비교" |
| AC-08.1: 같은 이름 검사 둘이면 로그가 덮임 | B | 이름 중복 거부 | `test_duplicate_check_names_are_refused` / "R4 검사 이름 중복 허용" |
| AC-09.2: 검사 중 복사본 준비 실패 시 나머지 생략, 결과 미저장 | A, B | 그 검사만 실패와 로그로 남기고 나머지는 실행. 전부 저장한 뒤 차단 | `test_copy_failure_mid_validation_keeps_other_checks_and_evidence` / "R4 복사본 실패 시 남은 검사 중단" |
| 리뷰어 출력 형식 오류가 구현 결함으로 처리되어 예산 소모 | A | 형식 오류, 신원 불일치도 리뷰어만 재실행. 계속 틀리면 리뷰어 실패로 차단 | `test_malformed_review_twice_does_not_spend_implementer_budget`, `test_malformed_review_once_is_retried_and_passes` / "R4 리뷰 출력 오류 재시도 안 함", "R4 무효 리뷰를 구현 결함으로" |
| 게이트 도구 설정과 pytest 훅이 금지 경로가 아님 | A | `conftest.py`, `pyproject.toml`, `setup.cfg`, `tox.ini`, `pytest.ini`, `ruff.toml`, `pyrightconfig.json`, `.bandit`, `sitecustomize.py`, `*.pth`를 항상 금지. 바꿔야 하면 사람이 한다 | `test_allowed_paths` 7건 추가 / "R4 conftest 쓰기 허용" |
| 취소 시 내보내기 스레드가 만든 복사본이 남음 | A (low) | 취소되어도 내보내기 완료를 기다려 지움 | (시험 없음, low) |
| AC-09.3 실행 기록 미제출 | B | `docs/evidence/m3/ac-09-3-retry-limit.txt` | - |
| 리뷰어가 로그와 DB를 읽을 수 있음 | A | **미처리 (K23)** | - |
| 검사가 도는 동안 상태가 REVIEWING | A (low) | **미처리**: 상태 기계는 리뷰 판정 뒤에 VALIDATING으로 간다. 리뷰 결과와 무관하게 검사를 돌리게 바꾼 뒤 생긴 관찰성 문제. 상태 기계 변경은 M4 AF-10 작업과 함께 검토 | - |

## 구조적 한계 (K26)

게이트 설정 파일을 금지해도, pytest는 구현 코드를 같은 프로세스에서 실행한다. 테스트 모듈이 `atexit`에 `os._exit(0)`을 걸면 실패한 테스트가 있어도 종료 코드는 0이 된다. 종료 코드만으로 "테스트 통과"를 증명할 수 없다. 이번에는 쉬운 경로(설정 파일, 훅)를 닫았고, 남은 경로는 두 리뷰어의 코드 리뷰에 기대고 있다. 근본 대책 후보는 다음과 같으며, 사용자 결정이 필요하다.

1. 사람이 소유한 수용 테스트를 구현 코드와 분리된 프로세스에서 돌리고, 결과를 종료 코드가 아니라 별도 채널(예: 테스트 러너가 아닌 감독 프로세스가 수집하는 결과 파일)로 받는다.
2. 검사를 별도 OS 사용자나 컨테이너에서 돌린다 (K23, K25와 같은 축).

## 바꾼 기존 테스트와 변형

- 3회차 공격 테스트 2개는 `conftest.py`가 금지되어 방어 지점까지 가지 못하게 되었다. 같은 공격을 일반 테스트 모듈의 모듈 수준 코드로 옮겼다 (pytest가 수집하며 import하므로 공격은 똑같이 실행된다).
- "R2 리뷰어 2회 실패를 구현 결함으로" 변형은 같은 줄을 일반화한 "R4 무효 리뷰를 구현 결함으로"로 대체했다.
- "R3 검사들이 복사본 공유" 변형을 새 코드에 맞게 다시 만들었다. 이제 공격 테스트가 "작업이 verified가 됨"으로 이 변형을 직접 잡는다.
