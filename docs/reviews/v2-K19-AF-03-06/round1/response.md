# K16~K19 수정 후 재리뷰 1회차 대응 (commit 3441f17 대상, AF-03, 06)

판정: 리뷰 A `changes_requested` (high 1, AC-06.3 위반 표시), 리뷰 B `pass`. 통과 아님.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| 기준 SHA 메타 파일이 worktree 옆에 있어 에이전트가 바꿀 수 있고, 바꾸면 허용 경로 밖 변경이 비교 범위에서 빠짐 | A | high (AC 위반) | 메타 파일을 무결성 지문에 포함, DB(`tasks.base_sha`)에 기준 SHA를 기록해 대조 | `test_rewriting_base_meta_to_hide_out_of_scope_change_is_blocked`, `test_base_meta_changed_between_runs_is_detected_by_db` / 변형 2개 |
| UTF-8이 아닌 파일 이름에서 디코딩 예외로 실행 중단 | A | medium | 바이트로 받아 surrogateescape로 해석, 그런 이름은 허용 경로 밖으로 | `test_non_utf8_filename_fails_snapshot_instead_of_crashing` |
| 전역 git 설정(~/.gitconfig)의 filter가 스냅샷 커밋에서 실행 가능 | A | medium | `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1` | `test_global_git_config_filter_is_not_executed` (대조 실험 포함) / "전역 git 설정 읽기" |
| 재사용, 재연결 경로에서 dirty 검사 없음 | A, B | low | 모든 경로에서 같은 검사 | `test_dirty_repo_blocks_reuse_too` |
| 통합 직전 pending 전환 시 요구사항 상태 미갱신 | A | low | 같은 트랜잭션에서 갱신 | `test_requirement_status_synced_when_pending_before_integration` |
| 실행 중 후속 작업은 즉시 pending이 아니고, 프로세스가 죽으면 남음 | A, B | low/medium | 기존 K8 (M4) | - |
| workspace 없이(Fake만) 실행할 때 격리 없음 | B | low | 설계상 의도. 실제 어댑터는 생성자가 막고 Fake 증거는 진행률 밖 | - |
| 순환 경로 메시지 정확 문자열 미검증 | B | low | 기존 간선 순서 테스트로 충분하다고 판단 | - |

뮤테이션 점검 47/47.

한계: 메타 파일과 DB 모두 에이전트와 같은 OS 사용자 권한으로 쓸 수 있다. 지문 비교와 DB 대조로 감지할 뿐, 근본적인 격리는 OS 수준(별도 사용자, 컨테이너)이 필요하다 (ADR-0009).
