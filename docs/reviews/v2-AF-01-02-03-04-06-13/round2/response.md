# 기준선 v2 리뷰 2회차 대응 (commit 091e31b 대상)

판정: 리뷰 A `pass`이지만 medium 1건에 수용 기준 위반 표시 (규칙상 차단), 리뷰 B `pass`. 더 엄격한 판정을 따라 통과 아님.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| 실행 중이던 후속 작업이 무효화 뒤 환경 오류로 끝나면 BLOCKED에 머묾 (AC-03.4 v2) | A (AC 위반), B (확신 없음) | medium | `_block`이 같은 트랜잭션에서 선행을 확인해 PENDING으로 | `test_inflight_successor_ending_blocked_goes_pending_after_invalidation` / "차단 시 선행 상실 무시" |
| `git archive`가 `.gitattributes`의 export-ignore, export-subst를 따라 검증 복사본에서 파일을 빼거나 바꿀 수 있음 | A | medium | `ls-tree`와 `cat-file`로 blob을 그대로 기록, 객체 해시 대조, `.gitattributes`와 `.gitmodules`를 항상 금지 경로로 | `test_export_ignores_gitattributes_export_ignore` / "속성 파일 변경 허용" |
| 같은 SHA의 복사본 재사용으로 이전 쓰기가 섞일 수 있음 | A | medium | 부를 때마다 새 복사본. 리뷰 전후 트리 해시 비교, 검사는 별도 새 복사본 | `test_reviewer_writing_to_snapshot_copy_invalidates_review` / "리뷰 중 복사본 변경 무시" |
| 요구사항의 `baseline_id`를 승인된 기준선으로 옮기는 우회, 기준선을 approved로 직접 삽입 | A | medium | 이동 금지 트리거, 기준선 삽입은 draft만 | `test_requirement_cannot_move_to_another_baseline`, `test_baseline_cannot_be_inserted_as_approved` / "요구사항 기준선 이동 허용" |
| 통합과 기록 직전 재확인 사이에 무효화되면 통합 마커는 남음 | A | medium | **미처리**. 실제 Git 통합(AF-12, M4)에서 되돌림 설계와 함께 다룬다 (추적표 K3) | - |
| worktree add가 post-checkout hook을 실행, 기준 SHA 기록 전 실패 시 영구 차단 | A | low | 모든 git 호출에 `core.hooksPath=/dev/null`, 기준 SHA를 먼저 기록하고 실패 시 삭제 | `test_worktree_creation_does_not_run_post_checkout_hook`, `test_failed_worktree_add_leaves_no_stale_meta` / "저장소 hook 실행 허용" |
| 최상위 `*.pem`, `id_rsa`가 금지되지 않음, fnmatch의 `*`가 `/`를 넘음 | A, B | low | 자체 glob (`*`는 `/`를 넘지 않음, `**/`는 0개 이상 디렉터리) | `test_glob_semantics`, `test_always_forbidden_includes_top_level` |
| 원본 해시가 클라이언트 글 기준, 요구사항 의존성 미검증 | A | low | 등록 문서 내용으로 해시, 다르면 `source_mismatch`, 의존 ID 존재와 순환 검사 | `test_source_hash_comes_from_registered_document`, `test_requirement_dependencies_validated` |
| 기존 DB에 새 트리거가 설치되지 않음 (K4) | A | low | 스키마 지문을 `PRAGMA user_version`에 기록, 다르면 거부 | `test_schema_fingerprint_mismatch_is_refused` / "스키마 지문 검사 제거" |
| 제품 코드의 `create_project`가 경로 검증을 건너뜀 | B | low | `agentflow.testing.factories.create_project_unchecked`로 이동 | `test_unchecked_project_factory_is_not_in_product_code` |
| 에이전트가 절대 경로로 사용자 저장소를 바꾸면 감지 못함 | B | low | 구현 호출 전후 사용자 저장소 HEAD와 상태 비교, 다르면 차단 (되돌리지 않음) | `test_user_repo_change_during_implementation_blocks` / "사용자 저장소 변경 무시" |

뮤테이션 점검 30/30. 스냅샷 커밋 설정의 `core.hooksPath`는 모든 git 호출에 적용되면서 중복이 되어 제거했다.
