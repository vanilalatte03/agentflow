# M4 AF-10 교차 리뷰 2회차 대응 (commit fa291b8 대상)

리뷰 A: Claude Code (`changes_requested`, AC 위반 high 1, medium 1, low 1). 리뷰 B: Codex (`changes_requested`, AC 위반 high 7, medium 1).
D13 기준: 잘못된 통과나 실제 중복 실행으로 이어지는 지적만 고친다.

## 고친 지적

| 지적 | 출처 | 근거 확인 | 수정 | 시험 (수정 전 코드에서 실패 여부) |
|---|---|---|---|---|
| 복구가 SELECT 먼저, 잠금은 첫 UPDATE에서. 동시에 재시작한 두 실행 중 하나가 낡은 읽기로 다른 실행이 방금 선점한 작업과 새 attempt를 빼앗아 두 구현이 겹침 | A high, B high (같은 원인: lease를 읽은 뒤 덮어쓰기) | pysqlite는 DML 직전에야 BEGIN을 보낸다. 0행 UPDATE도 쓰기 잠금을 잡는다는 것을 sqlite3로 직접 확인 | `take_write_lock`: 복구 트랜잭션의 첫 문장으로 0행 UPDATE를 보내 잠금을 잡고 세션 값을 버린 뒤 읽는다 | `test_recovery_takes_the_write_lock_before_reading` (실패) |
| 회수가 커밋된 직후 새 실행이 시작하면, 옛 실행은 다음 heartbeat까지 외부 호출을 계속함 | B high | 회수는 옛 실행의 heartbeat가 `run_lease_sec` 동안 없을 때만 일어난다. 그런데 옛 실행은 갱신 실패를 알면서도 계속 돌았다 | lease 자기 차단: heartbeat가 갱신에 실패한 채 `run_lease_sec`의 절반이 지나면 스스로 멈추고 진행 중인 호출을 취소한다. 다른 실행은 lease 전체가 지나야 회수하므로 둘이 겹치지 않는다 | `test_run_stops_itself_when_heartbeat_cannot_renew` (실패) |
| 오케스트레이터가 SIGKILL되면 새 세션으로 띄운 에이전트 CLI와 검사 프로세스가 살아남음 | B high | 정리 코드는 부모의 예외 처리에서만 돈다. 대조 실험에서 보호 없는 자식이 부모 SIGKILL 뒤에도 살아 있음을 확인 | `agentflow/procguard.py`: Linux에서 자식이 `PR_SET_PDEATHSIG`로 SIGKILL을 받게 한다. Claude, Codex 어댑터와 검사 실행에 붙였다 | `test_child_in_new_session_dies_with_sigkilled_parent` (대조군 포함), `test_agents_and_checks_spawn_with_the_parent_death_guard` (실패) |
| 같은 SHA의 superseded 마커를 다시 통합 (AC-10.4 중복 통합) | B high | 1회차 A4 대응(되살리지 말고 다시 통합)이 만든 문제. A4(잘못된 통과)와 B(중복 통합)가 서로 반대를 요구 | 둘 다 하지 않는다. 통합 실패로 돌리고 `integration_refused`를 남겨 새 수정본을 요구한다. 실제 작업 공간에서는 선행이 바뀌면 SHA도 바뀌므로 이 경로는 SHA를 에이전트가 보고하는 Fake 실행에서만 생긴다 | `test_superseded_marker_with_same_sha_is_neither_revived_nor_reintegrated` (실패) |
| 재시도 대기를 커밋한 직후 SIGKILL되면 작업이 RETRY_WAIT에 영원히 남음 | B high | RETRY_WAIT는 IN_FLIGHT가 아니고 스케줄러는 READY만 고른다. 잘못된 통과는 아니지만 AF-10의 핵심(재시작 후 이어서 진행)이 깨진다 | 복구가 죽은 실행의 RETRY_WAIT 작업은 상태를 두고 소유권만 거둔다. 스케줄러는 소유자 없는 RETRY_WAIT도 고른다 | `test_retry_wait_of_a_dead_run_is_resumed_by_the_next_run` (실패) |
| 선점 이력이 없는 실행도 RETRY_WAIT 작업의 상태, 카운터, 이벤트를 바꿈 | B high | 위 수정과 같은 곳. 카운터를 두 번 올려 일찍 차단될 수 있다(fail-closed) | `_retry_or_block`은 소유자가 자신이거나 없을 때만 진행한다 | `test_retry_wait_of_a_live_run_is_left_alone` (실패) |
| 선점이 작업 행의 조건부 갱신이 아님 (기준선 문구) | B high | SQLite 쓰기 잠금으로 직렬화되어 결과는 같았다. 문구와 맞추는 비용이 작다 | `UPDATE tasks SET owner_run_id=? WHERE id=? AND status='ready' RETURNING id` | 기존 8개 연결 동시 선점 시험, 변형 |

위 표의 RETRY_WAIT 두 건과 조건부 갱신은 엄밀히는 D13의 "잘못된 통과나 중복 실행"에 들지 않는다. 같은 코드를 고치는 김에 비용이 작아 함께 고쳤다.

## 시험 변경 사유

`test_m4_af10_round1_fixes.py`의 `test_superseded_marker_with_same_sha_is_integrated_again`은 1회차에 "다시 통합한다"를 기대했다. 2회차 B 지적대로 그 기대 자체가 AC-10.4 위반이라, 같은 이름으로 고치지 않고 지운 뒤 `test_m4_af10_round2_fixes.py`에 "되살리지도 다시 통합하지도 않는다"를 기대하는 시험을 새로 넣었다. 기존 시험 파일에 이동 사유를 주석으로 남겼다.

## 알려진 이슈로 기록 (D13, K37)

| 지적 | 출처 | 근거 확인 (끝 상태) |
|---|---|---|
| 통합기가 False 대신 예외를 던지면 intent 마커를 남긴 채 실행 루프를 빠져나가 실행이 running으로 남음 | A medium | 다음 실행이 고아로 복구하고 intent 마커를 사람 확인으로 넘긴다. 중복 통합 없음. 실제 Git 통합기(AF-12)를 만들 때 예외 처리를 넣는다 |
| 취소 처리 중 펜스 쓰기가 실패하면 attempt가 활성으로 남을 수 있음 | A low (확신 낮음) | 지금은 소유권 상실이 늘 `_recover_one`을 거쳐 활성 attempt가 먼저 닫힌다 |
| SIGKILL 시험이 어댑터 진입 직후와 반환 뒤 결과 커밋 전 시점을 따로 보지 않음 | B medium | 시험 보강. 두 시점 모두 의도 attempt가 이미 커밋된 상태라 복구 경로는 같다 |
| SIGKILL 시험이 attempt lease 만료 복구와 재시작 시 동시 선점을 보지 않음 | B high | 시험 보강. 각각 `test_m4_af10_leases.py`, `test_m4_af10_ownership.py`가 확인한다. 실제 자식 프로세스 종료는 이번에 `procguard` 시험으로 확인 |
| `PR_SET_PDEATHSIG`는 Linux 전용. macOS에서는 부모 SIGKILL 뒤 자식이 남을 수 있음 | 이번 수정의 한계 | 남은 자식은 lease 자기 차단과 무관하게 돈다. M6 OS 격리(K23 계열)에서 다룬다 |
| 이벤트 루프가 동기 작업으로 막히면 lease 자기 차단도 돌지 않음 | 이번 수정의 한계 | 오케스트레이터의 동기 호출은 짧은 DB 작업뿐이고 긴 작업은 `to_thread`로 돈다 |
