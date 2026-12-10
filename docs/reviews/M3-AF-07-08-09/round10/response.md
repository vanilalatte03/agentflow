# M3 교차 모델 리뷰 10회차 대응 (commit cbf35af 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`pass`, medium 3, low 2), 리뷰 B: Codex (`changes_requested`, AC 위반 high 3, AC 위반 표시 medium 1).
D10 규칙: AC 위반 high는 고치고 다시 받는다. AC 위반으로 표시된 medium은 "AC 위반이 아닌 low, medium"이 아니므로 함께 처리했다. 그 밖의 지적은 범위가 작은 보안 항목만 고치고 나머지는 알려진 이슈로 기록한다.

## AC 위반 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-09.2: 순환 심볼릭 링크(a -> b, b -> a, c -> a)가 있으면 `Path.resolve()`가 `RuntimeError`를 던져 리뷰와 검사 루프가 예외로 끝남 | B high | 직접 재현 (`RuntimeError: Symlink loop`) | 내보내기에서 `RuntimeError`도 복사본 준비 실패(`GitError`)로 바꿈. 실행기는 기존대로 역할별, 검사별 실패로 기록하고 사유와 함께 차단 | `test_cyclic_symlinks_fail_the_export_as_git_error`, `test_cyclic_symlinks_in_fix_round_block_after_every_check_is_recorded` / "R10 순환 링크 예외 미처리" |
| AC-08.1: 검사 이름이 그대로 로그 파일 이름이 되어 `./ruff`가 `ruff.log`를 덮음 | B high | 코드 확인 (`log_dir / f"{name}.log"`, 중복 확인은 문자열 일치만) | 검사 이름을 `[a-z0-9][a-z0-9_-]{0,63}`로 제한. 실행기 설정에서 거절하고, 실행기 밖에서 불러도 로그를 쓰지 않고 통과로 보지 않음. 소문자만 허용해 대소문자 구분 없는 파일 시스템의 충돌도 막음 | `test_check_names_that_collide_as_log_paths_are_refused`, `test_check_with_unsafe_name_never_passes` / "R10 검사 이름 형식 미확인", "R10 경로 문자 이름 허용", "R10 로그 쓰기 이름 미확인" |
| AC-09.1: 검사가 결함을 보고하며 실패하고 버전 조회도 실패하면, 결과가 도구 없음으로 덮여 결함이 피드백에서 빠짐 | B high | 코드 확인 (`tool_missing=True` 덮어쓰기, 결함 목록이 `tool_missing` 제외) | `version_missing` 표시를 따로 두고, 실행 결과가 실패(종료 코드 0이 아님 또는 시간 초과)였으면 결함으로 전달. 환경 오류 차단은 그대로 | `test_check_failure_is_kept_when_its_version_lookup_also_fails`, `test_passing_check_without_version_is_not_reported_as_a_code_finding` / "R10 버전 조회 실패 시 검사 결함 유실", "R10 통과한 검사를 결함으로 전달" |
| AC-07.2 (v4): 두 리뷰어 복사본의 내용 동일성을 직접 시험하는 테스트가 2회차 내용만 보고 권한은 안 봄 | B medium (AC 위반 표시) | 테스트 확인. 7회차 테스트가 2회차 내용 비교는 하고 있었으나 첫 회차와 권한은 빠져 있음 | 첫 회차와 수정 회차 모두 파일 목록, 내용, 권한(디렉터리 포함)을 대조하고, 수정본이 양쪽에 들어 있는지 확인 | `test_reviewer_copies_in_fix_round_hold_nothing_from_earlier_reviews` 강화 |

변형 R9 "환경 오류 시 검사 결함 유실"은 조건문 모양이 바뀌어 대상 문자열을 옮겼다. R5 "복사본 상위 설정 허용"도 같은 이유로 생성자 쪽 줄로 좁혔다.

## 범위가 작은 보안 지적 (수정)

| 지적 | 출처 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|
| 복사본 상위의 도구 설정 확인을 생성 때 한 번만 함. pytest가 실행한 코드가 `export_root`에 `ruff.toml` 등을 심으면 다음 회차 게이트가 읽음 | A medium | 내보내기마다 다시 확인하고, 생기면 복사본 준비 실패로 차단 | `test_config_planted_above_the_copies_later_stops_the_next_export` / "R10 복사본 상위 설정 재확인 생략" |
| 검사 출력 끝부분을 가리지 않고 DB와 구현 에이전트 입력에 넣음 | A low | `redact` 적용 | `test_check_output_secrets_are_masked_in_saved_feedback` / "R10 검사 출력 비밀값 미마스킹" |

검사 로그 파일 자체(`runtime/evidence` 아래)는 원본 증거라 가리지 않는다. 그 위치는 커밋하지 않는다.

## 알려진 이슈로 기록 (D10)

| 지적 | 출처 | 기록 |
|---|---|---|
| 리뷰어 CLI가 복사본의 `.claude/settings.json`, `.mcp.json`, `.codex/`를 읽어 구현 에이전트가 심은 훅이 실행될 수 있음 | A medium (리뷰어 스스로 확신 없음) | K29. 기본 허용 경로에서는 막힘. CLI의 실제 동작을 확인하지 않은 채 플래그를 추가하지 않는다(CLAUDE.md 4) |
| 하트비트 루프 DB 예외 미처리 | A medium | K30. AF-10 범위 (M4) |
| 스냅샷 실패 시 이전 회차 피드백이 그 사유 하나로 덮임 | A low | K28 (9회차에 이미 기록). 리뷰가 다시 돌아 잘못된 통과는 없다 |

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross10` 참고
- 변형: R5, R9, R10 부분 점검 15/15 잡힘. 전체 136개는 커밋 뒤 다시 돌려 증거로 남긴다
