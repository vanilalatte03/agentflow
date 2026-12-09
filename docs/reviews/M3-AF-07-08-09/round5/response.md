# M3 교차 모델 리뷰 5회차 분류 (commit bf40f02 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 4, low 2), 리뷰 B: Codex (`changes_requested`, AC 위반 high 4건).
이번 회차는 코드 결함보다 정책 결정이 필요한 지적이 대부분이라, 수정 전에 사용자 결정을 받는다.

## 사용자 결정이 필요한 것

| # | 지적 | 출처 | 쟁점 | 권장안 |
|---|---|---|---|---|
| Q1 | AC-07.2: 리뷰어가 공유 로그 디렉터리와 DB에서 상대 리뷰 결과를 읽을 수 있음 (K23) | B high, A medium | AC-07.2 문구는 "입력 내용 검사 테스트"인데 B는 실행 시 읽기 격리까지 요구한다. 완전한 해결은 OS 격리(별도 사용자, 컨테이너)뿐이다 | 지금: 역할별 로그 디렉터리를 작업 공간 밖으로 분리하고 리뷰 회차가 끝난 뒤에만 쓰기. AC-07.2는 "입력 독립"으로 해석을 고정하고, 실행 격리는 K23으로 M6 전 OS 격리 결정 |
| Q2 | AC-09.2 대 K10: 리뷰 중 공유 작업 공간 변조를 감지하면 검사를 생략하고 보안 보류 | B high | "수정본마다 검사 전체"(AC-09.2)와 "변조 의심 시 git을 더 부르지 않음"(K10)이 충돌한다. 검사하려면 git으로 스냅샷을 다시 풀어야 한다 | 보안 보류가 우선. 기준선 v3에서 AC-09.2에 "보안 보류 시 예외"를 명시 |
| Q3 | 구현 에이전트가 `# ruff: noqa`, `# pyright: basic`, `# nosec`, `# type: ignore`를 넣어 검사를 무력화 | A medium | 정상 코드도 억제 주석을 쓴다. 전부 금지할지, 새로 추가된 것만 게이트 결함으로 볼지, 기록만 할지 | 새로 추가된 파일 수준 억제(`# ruff: noqa`, `# pyright: basic` 등)는 게이트 실패, 줄 단위 억제는 리뷰어에게 목록으로 전달 |
| Q4 | K26: pytest 종료 코드 위조 (`atexit`의 `os._exit(0)`) | 4회차 A | 종료 코드만으로 통과를 증명할 수 없다 | 수용 테스트를 분리된 감독 프로세스에서 돌리고 결과를 별도 채널로 받기 (M4 범위로) |

## 결정 없이 고칠 수 있는 것 (다음 수정 회차에 반영 예정)

| 지적 | 출처 | 처리 예정 |
|---|---|---|
| 검사 복사본이 작업 공간 아래에 있어 상위 디렉터리의 `pyproject.toml`(실제 실행에서는 AgentFlow 자신의 설정)을 도구가 읽음 | A medium | 복사본을 어떤 프로젝트에도 속하지 않는 임시 디렉터리에 만들고, 실제 실행 증거를 다시 만든다. 실제 실행 증거가 오염되었을 가능성이 있다 |
| AC-08.1, 08.3: `allow_reduced_checks`를 실제 어댑터에서도 켤 수 있음 | B high | Fake가 아닌 어댑터가 하나라도 있으면 거부 |
| 인터프리터 경로를 `/bin/echo` 등으로 주면 표준 검사 판정 통과 | A medium | 표준 검사의 인터프리터가 실제 Python이고 작업 공간 밖 절대 경로인지 확인 |
| 무시된 파일 변경이 사용자 저장소 감시에 안 잡힘 | B high | `--ignored` 포함 상태 비교 (큰 저장소 비용 확인 필요) |
| `_review`의 기타 예외로 실행 루프 중단 | A low | 차단 사유 기록 후 종료 |
| Claude `modelUsage` 첫 키를 모델로 기록 | A low | 사용량이 가장 큰 모델을 기록 |

## 처리 결과 (D9 승인 후, 2026-12-09)

사용자가 Q1~Q4를 권장안대로 승인했다 (D9). 기준선 v3로 AC-07.2 해석과 AC-09.2 예외를 명시했다.

| 항목 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|
| Q1 리뷰 로그 | 리뷰어 요청에 `defer_log`. 어댑터는 로그를 쓰지 않고 본문을 돌려주고, 실행기가 두 리뷰어가 모두 끝난 뒤 역할별 디렉터리(`<evidence>/<작업>/review-logs/<역할>/`)에 쓴다 | `test_review_logs_are_written_only_after_the_round_per_role`, `test_codex_defer_log_writes_nothing_and_returns_text` / "D9 리뷰 로그 즉시 기록 요청", "D9 리뷰 로그를 회차 중에 씀" |
| Q2 보안 보류 예외 | 동작은 그대로, AC-09.2 v3 예외로 명시하고 시험으로 고정 | `test_security_hold_skips_checks_by_design` |
| Q3 검사 억제 | 스냅샷 직후 기준 커밋 대비 추가된 Python 줄을 검사. 파일 수준(`# ruff: noqa`, `# flake8: noqa`, `# pyright: basic`, `# pyright: 규칙=false`, `# mypy: ignore-errors`, 파일 전체 `# type: ignore`, 모듈 전체 테스트 건너뛰기)은 `check:suppressions` 실패. 줄 단위(`# noqa`, `# nosec`, `# type: ignore`, `# pyright: ignore`, 테스트 건너뛰기 표시)는 두 리뷰어 입력에 같은 목록으로 | `test_parse_and_scan_suppressions`, `test_file_level_suppression_fails_the_gate`, `test_line_level_suppression_goes_to_both_reviewers` / "D9 파일 수준 억제 통과", "D9 억제 목록 리뷰어 미전달" |
| Q4 종료 코드 위조 | K26으로 M4 범위 | - |
| 복사본이 프로젝트 설정을 읽음 | 복사본을 시스템 임시 디렉터리의 전용 폴더에 만들고, 상위에 도구 설정이 있으면 시작 거부 | `test_export_root_must_not_sit_under_tool_config` / "R5 복사본 상위 설정 허용", "R5 복사본을 작업 공간 아래에" |
| 축소 검사와 실제 어댑터 | 함께 쓰면 거부 | `test_reduced_checks_refused_with_real_adapter` / "R5 실제 어댑터에 축소 검사 허용" |
| 인터프리터 위조 | 표준 검사의 인터프리터는 작업 공간 밖 절대 경로이고 실제로 Python이어야 함 | `test_standard_checks_need_a_real_python_outside_the_workspace` / "R5 인터프리터 확인 제거" |
| 무시된 파일 변경 | `--ignored=matching`으로 목록을 받고 크기, 수정 시각, 권한을 지문에 포함 | `test_user_repo_state_sees_ignored_file_changes` / "R5 무시된 파일 감시 제거" |
| 리뷰 단계 기타 예외 | 사유를 남기고 검사 후 차단 | `test_unexpected_review_error_blocks_with_reason_after_checks` / "R5 리뷰 기타 예외 전파" |
| Claude 모델 기록 | 토큰을 가장 많이 쓴 모델 | `test_claude_records_the_model_that_did_most_of_the_work` / "R5 Claude 첫 모델 기록" |

억제 형식은 도움말이 아니라 실제 동작으로 확인한 것만 넣었다: `# ruff: noqa`, `# flake8: noqa`는 ruff가 파일 전체를 건너뛰었고, `# pyright: basic`은 strict 전용 오류 4개를 0개로 만들었고, `# pyright: reportAssignmentType=false`와 파일 첫 줄 `# type: ignore`는 오류 1개를 0개로 만들었다. 확인하지 못한 bandit 파일 수준 억제는 넣지 않았다.

기존 테스트 `test_review_copies_are_removed_after_use`는 복사본이 옮겨진 뒤에도 옛 위치를 확인해 아무것도 시험하지 않은 채 통과하고 있었다. 새 위치를 확인하도록 고쳤다.
