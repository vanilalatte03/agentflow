# M4 AF-10 교차 리뷰 4회차 대응 (commit 6f1aab3 대상)

리뷰 A: Claude Code (`pass`, medium 4, low 2). 리뷰 B: Codex (`changes_requested`, AC 위반 high 4).
D13 기준: 잘못된 통과나 실제 중복 실행으로 이어지는 지적만 고친다.

## 고친 지적

| 지적 | 출처 | 근거 확인 | 수정 | 시험 (수정 전 코드에서) |
|---|---|---|---|---|
| SIGKILL 뒤 그룹 대표가 먼저 수거되면 같은 그룹의 손자를 남긴 채 작업을 넘김 | B high | 대표의 /proc 항목이 사라지면 시작 시각 대조에서 빠졌다 | 대표가 없어도 그 그룹 ID의 프로세스가 남아 있으면 그룹을 끝낸다. 커널은 쓰이고 있는 그룹 ID를 새 PID로 내주지 않으므로 남의 그룹이 아니다. 대표 자리에 시작 시각이 다른 프로세스가 있으면 여전히 건드리지 않는다 | `test_recovery_kills_grandchildren_after_the_leader_is_gone` (실패) |
| 재사용한 verified 마커가 옛 회차의 Fake 여부와 선행 스냅샷을 유지해, 재개가 이번 Fake 결과를 실제 증거로 기록할 수 있음 | A medium | 잘못된 통과(ADR-0008 증거 표시)에 해당 | 다시 통합하지는 않되(AC-10.4), Fake 여부, 실행, 선행 스냅샷을 이번 회차 값으로 바꾼다 | `test_reused_verified_marker_takes_this_rounds_evidence` (실패) |
| 회수된 실행이 선점 전 경로에서 재시도 대기의 상태, 카운터, 소유자, 이벤트를 바꿈 | B high (직접 재현), A low | 선점은 여전히 하나지만 AC-10.3 v5 문구("잃은 실행은 쓰지 못한다") 위반. 비용이 작다 | `_retry_or_block`도 `_claim`처럼 자기 실행이 running인지 같은 트랜잭션에서 확인한다 | `test_revoked_run_does_not_touch_retry_wait` (실패) |
| 살아 있는 다른 실행이 쥔 READY 작업을 쉬지 않고 다시 골라 쓰기 잠금을 계속 잡고 뒤 작업을 굶김 | A medium | AC 위반은 아니지만 3회차 수정이 만든 결함이라 고쳤다 | 선점에 진 작업은 같은 실행 안에서 다시 고르지 않는다 | `test_task_held_by_a_live_run_does_not_starve_the_others` (수정 전에는 20초 시간 초과로 실패) |
| 그룹 종료 확인 대기가 attempt당 최대 2초라 쓰기 잠금을 오래 쥘 수 있음 | A low | busy_timeout 5초 | 대기를 0.5초로 줄였다 | 변형으로 확인하지 않음 (시간 조정) |

## 알려진 이슈 (D13, 새 K 없음)

| 지적 | 출처 | 기록 |
|---|---|---|
| 품질 검사에 실행 전 의도 기록 없음 | B high (1~4회차 같은 지적), A medium | K36 |
| SIGKILL 시험이 attempt lease 만료와 재시작 동시 선점을 직접 보지 않음 | B high (1~4회차 같은 지적) | K36, K37 |
| intent 마커를 사람이 확정할 수단 없음 | A medium | K36 (M5) |
| 같은 SHA가 무효화 뒤 다시 오면 새 선행 기준에서 다시 통합하지 않음 (verified 마커 재사용) | A medium | 작업 공간 모드에서는 선행이 바뀌면 새 SHA가 나온다. SHA를 에이전트가 보고하는 Fake 실행에서만 생기고, 이번에 Fake 표시는 바로잡았다. K37에 더함 |
