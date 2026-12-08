# 리뷰 1회차 대응 (commit fe0d6df 대상)

판정: 리뷰 A `changes_requested` (high 1, medium 5, low 1), 리뷰 B `changes_requested` (high 1, medium 3, low 4).
규칙(PRD §7)상 AF-03, AF-04, AF-13 모두 verified 불가. 아래와 같이 처리했다.

| 지적 | 출처 | 심각도 | 처리 | 회귀 테스트 |
|---|---|---|---|---|
| RETRY/UNBLOCK 경로가 선행 작업 검사를 우회 (AC-03.3) | A | high | 재시도 시 같은 트랜잭션에서 준비 상태 재계산, `unblock_task` 추가, 통합 직전 선행 작업 재확인 | `test_prerequisite_invalidated_during_run_blocks_successor_verification`, `test_unblock_with_unverified_prerequisite_goes_pending` |
| 불법 전이를 저장 계층에서 막지 않음 (AC-04.3) | B (A는 medium) | high | 전이 표에서 상태 쌍을 생성하는 `BEFORE UPDATE` 트리거, 초기 상태 트리거. 테스트의 직접 대입도 합법 경로 도우미로 교체 | `test_db_rejects_illegal_transition_via_raw_sql`, `test_trigger_pairs_match_transition_table`, `test_db_rejects_non_pending_initial_status` |
| 진행률이 최신 증거 1건만 봄, 과거 SHA 증거 사용 가능 (AF-13) | A, B | medium | 매핑된 모든 작업이 VERIFIED이고 각 작업의 현재 `verified_sha` 증거가 있을 때만 인정, 하나라도 Fake면 Fake | `test_requirement_with_partly_fake_evidence_is_not_real`, `test_stale_evidence_for_old_sha_is_ignored` |
| verified 처리가 여러 트랜잭션에 나뉨, 재시작 시 준비 상태 미복구 (AF-04) | A | medium | `_mark_verified` 단일 트랜잭션, `run_project` 시작 시 준비 상태 재계산 | `test_verified_write_is_atomic`, `test_run_project_recovers_stale_readiness` |
| 재시작 테스트가 같은 프로세스, 이력 미확인 (AC-04.2) | B | medium | 별도 파이썬 프로세스에서 DB를 열어 작업 필드와 Run/Attempt/Event/Review/Verification 수 비교 | `test_full_history_restored_in_new_process` |
| 대체된 기준선의 작업도 실행됨, 작업 키 재사용 불가 | A, B | medium | 실행, 완료 판정, 준비 상태 계산을 승인된 기준선으로 한정. 고유 제약을 `(baseline_id, key)`로 | `test_superseded_baseline_tasks_are_not_run` |
| 계획의 중복 항목이 DB 오류로 나옴 | A, B | low | `PlanValidationError`로 거절 | `test_duplicate_entries_rejected_as_plan_error` |
| 순환 경로가 실제 간선을 따르는지 미검증, 다중 선행 반례 없음 | B | low | 테스트 추가 | `test_cycle_path_follows_real_edges`, `test_successor_waits_for_all_predecessors` |
| 작업 완료율 표시에 내림 규칙 없음 (AC-13.5) | B | low | `Progress.task_display` | `test_task_display_uses_floor` |
| **무효화가 전이되지 않음** (이미 VERIFIED인 후속 작업은 그대로) | A, B | medium | **미처리. 사용자 결정 D7로 올림.** AC-03.4 문구(ready 후속 작업)는 충족 | - |
| **충돌 후 intent/running attempt가 남아 재실행 불가** | A | medium | **미처리. AF-10(M4) 범위.** runner docstring에 M1 한계로 명시 | - |

뮤테이션 점검: 위 수정 5곳에 결함을 다시 심었을 때 모두 테스트가 실패함 (14/14, `scripts/mutation_check.py`).
