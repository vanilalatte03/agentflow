# M3 교차 모델 리뷰 3회차 대응 (commit 19c21ad 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`changes_requested`, high 1, medium 1, low 3), 리뷰 B: Codex (`changes_requested`, AC 위반 5건 포함 6건).
처음으로 두 리뷰어가 같은 high 결함을 독립적으로 찾았다.

## 먼저 재현한 것

- **검사 간 오염 (A high, B high)**: 네 도구가 쓰기 가능한 복사본 하나에서 pytest부터 차례로 돌았다. 구현 에이전트가 `tests/conftest.py`에서 `pyproject.toml`에 `[tool.ruff] exclude`를 덧붙이자, 원본에 F401이 있는데도 ruff가 통과하고 작업이 **verified**가 되었다. 회귀 테스트를 "검사들이 복사본 공유" 변형에서 돌려 확인했다.
- 처음 쓴 공격 테스트는 이 변형에서도 통과했다. 공격용 conftest 자체가 ruff 규칙에 걸려 ruff가 실패했기 때문이다. 즉 테스트가 공격을 시험하지 못했다. 공격 코드가 자기 흔적(`tests`)까지 제외하도록 고친 뒤, 변형에서 실패하고 수정 코드에서 통과하는 것을 확인했다.

## 처리 표

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| AC-08.1: pytest가 실행한 구현 코드가 복사본을 고쳐 뒤 도구를 속임 | A, B | 검사마다 스냅샷을 새로 풀어 쓰고 지움. 표준 묶음은 정적 검사를 먼저, pytest를 마지막에 | `test_code_run_by_pytest_cannot_weaken_later_checks` (pytest를 일부러 먼저 둠) / "R3 검사들이 복사본 공유" |
| 검사 뒤 공유 `.git`, 사용자 저장소, worktree 확인 없음 | A | 검사 직후 감시. 변경이면 다음 git 호출 전에 보안 보류, 리뷰 무효 | `test_check_touching_outside_its_copy_is_held` / "R3 검사 후 감시 제거" |
| AC-07.3: `"false"` 문자열을 bool로 변환해 유효 리뷰로 저장 | B | 출력 검증을 strict JSON 검증으로 | `test_review_output_types_are_not_coerced` / "R3 느슨한 타입 변환" |
| AC-07.4: 재호출 직전 변조 감지 시 끝난 호출이 succeeded로 남음 | B | 이 수정본의 모든 리뷰 호출 ID를 모아, 보류 시 함께 무효로 | `test_tamper_before_retry_invalidates_finished_review_calls` / "R3 재호출 전 변조 시 끝난 호출 유효" |
| AC-08.1, 08.3: 필수 이름에 다른 명령을 붙이면 하한 우회 | B (K24) | 필수 네 검사는 실행기로 같은 이름의 모듈을 돌리고 같은 인터프리터로 그 버전을 묻는 표준 형태여야 함 | `test_required_name_must_run_the_standard_tool` / "R3 필수 이름 명령 위조 허용" |
| AC-09.2: 리뷰 재호출용 복사본 준비 실패 시 검사 생략 | B | 보안 사유가 아니면 검사를 실행한 뒤 차단 | `test_cancelled_reviewer_attempt_is_not_left_running`에 검사 기록 단언 추가 / "R3 복사본 준비 실패 시 검사 생략" |
| 출력 문구만으로 도구 없음 판정 (테스트 출력과 섞임) | A (low) | 실행기 전용 종료 코드 127과 표식으로. `python -m`은 출력이 그 한 줄일 때만 | `test_test_output_mentioning_missing_module_is_not_tool_missing` / "R3 출력 문구로 도구 없음 판정" |
| 취소 시 리뷰 복사본이 남음 | A (low) | `try/finally`로 삭제 | (기존 복사본 삭제 테스트) |
| Fake 어댑터 타임아웃이 실제 실행으로 기록 | A (low) | 어댑터의 Fake 표시를 따름 | `test_fake_reviewer_timeout_is_recorded_as_fake` / "R3 Fake 타임아웃을 실제로" |
| AC-08.1: E2E 성공 경로의 종료 코드, 버전, 로그 테스트 없음 | B (medium) | 네 도구와 E2E를 함께 둔 정상 실행 시험 | `test_configured_e2e_check_records_exit_version_and_log` |

## 바꾼 기존 테스트와 변형

- `test_clean_repo_passes_every_tool_and_records_versions`: 기대 순서를 `ruff, pyright, bandit, pytest`로. 순서 자체가 이번 수정의 일부다.
- 순서에 기대던 테스트 3곳을 이름으로 고르게 바꿨다 (단언 내용은 같음).
- 기존 변형 3개의 대상 문자열을 새 코드에 맞췄다: "작업 worktree에서 검사"(검사 위치를 스냅샷이 아닌 곳으로), "모듈 없음을 일반 실패로", "R2 변조 후 리뷰 유효 유지".

## 남은 한계 (K25)

검사마다 새 복사본을 쓰지만, pytest가 실행한 구현 코드는 같은 OS 사용자 권한으로 복사본 밖(예: `~/.config/ruff`)에 쓸 수 있다. 같은 회차에서는 pytest를 마지막에 두어 막지만, 다음 회차의 정적 검사에는 닿을 수 있다. 공유 `.git`, 사용자 저장소, worktree는 감시하지만 홈 디렉터리 설정은 감시하지 않는다. K23과 같은 축의 문제로, 근본 대책은 검사를 별도 OS 사용자나 컨테이너에서 돌리는 것이다.
