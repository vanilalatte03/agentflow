# K16~K19 재리뷰 2회차 대응 (commit 5026a57 대상, AF-03, 06)

판정: 리뷰 A `changes_requested` (high 1, medium 1에 AC-03.4 위반 표시), 리뷰 B `pass`. 통과 아님.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 / 뮤테이션 |
|---|---|---|---|---|
| 연쇄 무효화가 보안 차단까지 사람 확인 없이 풀어 버림 | A | high | `hold_reason`: pending이 되어도 ready가 되지 않음, 사람이 해제 (ADR-0010) | `test_security_hold_survives_invalidation_until_released`, `test_tamper_block_sets_hold` / 2개 |
| 실행 루프가 죽으면 진행 중 후속 작업이 pending으로 돌아가지 않음, lease를 읽는 코드 없음 | A (AC 위반), B (위반 아님) | medium | heartbeat와 소유 실행 기록, 시작 시와 무효화 시 고아 복구 (ADR-0010, AF-10 앞당김) | `test_run_project_recovers_orphan_and_finishes`, `test_invalidation_recovers_inflight_descendant_of_dead_run`, `test_sigkill_mid_agent_call_is_recovered_by_next_run`, `test_live_owner_is_not_recovered` / 2개 |
| 선행이 무효화 뒤 다른 SHA로 재검증되면(ABA) 후속 작업이 옛 전제로 verified | A | low | 선점 시점 선행 SHA를 기록 직전에 대조 | `test_predecessor_reverified_with_new_sha_forces_redo` / "선행 ABA 무시" |
| workspace 없으면 경로 검사 없음, `allow_unisolated` 공개 플래그 | A | low | 설계상 테스트 전용. 실제 어댑터는 생성자가 막는다 (K20 관련) | - |
| `logs`라는 이름의 작업 브랜치가 지문에서 빠짐 | B | low | 최상위와 `worktrees/*/logs`만 제외 | `test_branch_named_logs_is_in_fingerprint` |
| 작업 2개의 브랜치, worktree 분리 테스트 없음 | B | low | 추가 | `test_two_tasks_get_separate_branches_and_worktrees` |
| REVIEWING 중 무효화 경로 테스트, 다중 작업 요구사항 진행률 테스트 | B | low | 다중 작업은 기존 `test_requirement_with_partly_fake_evidence_is_not_real`. REVIEWING 경로는 실행 루프의 같은 확인 지점을 지난다 | - |
| 사용자 저장소의 gitignore 경로 쓰기는 감지 못함 | B | low | 알려진 한계 (ADR-0009, OS 격리 필요) | - |

뮤테이션 점검 52/52. AF-10의 수용 기준을 함께 충족했을 가능성이 있어 다음 리뷰에 포함한다.
