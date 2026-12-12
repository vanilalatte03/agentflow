# M4 AF-10 교차 리뷰 3회차 대응 (commit a3cbcc1 대상)

리뷰 A: Claude Code (`pass`, medium 4, low 1). 리뷰 B: Codex (`changes_requested`, AC 위반 high 5).
D13 기준: 잘못된 통과나 실제 중복 실행으로 이어지는 지적만 고친다.

## 고친 지적

| 지적 | 출처 | 근거 확인 | 수정 | 시험 (수정 전 코드에서) |
|---|---|---|---|---|
| 옛 오케스트레이터가 멈춰 있으면(SIGSTOP) 그 자식 에이전트가 계속 돌고, 회수 뒤 새 실행의 에이전트와 같은 작업 공간에서 겹침 | A medium, B high | 부모 사망 신호는 부모가 죽을 때만 오고, lease 자기 차단과 heartbeat 취소는 멈춘 부모 안에서 돌지 않는다 | 에이전트를 띄우면 프로세스 그룹과 시작 시각을 attempt에 남긴다(`pgid`, `proc_start`). 고아 복구는 attempt를 닫기 전에 그 그룹 전체를 SIGKILL로 끝내고 `orphan_process_killed`를 남긴다 | `test_recovery_kills_the_orphan_process_group_before_reclaiming` (실패), `test_runner_records_the_process_group_on_the_attempt` (실패), `test_adapters_report_spawned_process` (실패) |
| SIGKILL 뒤 직계 자식은 끝나도 손자 프로세스가 남음 | B high | `PR_SET_PDEATHSIG`는 상속되지 않는다 | 위와 같은 수정. 손자도 같은 프로세스 그룹이라 그룹 종료로 함께 끝난다 (그룹을 다시 벗어난 손자는 K38) | 위 첫 시험이 손자 종료를 확인 |
| 살아 있는 실행이 재시도하려고 READY로 돌린 작업을 다른 실행이 선점해 정상 실행이 멈춤 | A medium | 선점 조건이 상태뿐이었다. 중복 실행은 없지만 2회차의 "살아 있는 실행의 재시도 대기는 건드리지 않는다"가 READY 순간에 깨진다 | 선점은 소유자가 없거나 자신이거나 죽은 실행일 때만 한다 | `test_live_runs_ready_task_is_not_taken` (실패) |
| 소유자 없는 재시도 대기를 재시도한 실행과 선점한 실행이 다를 수 있고, 남의 재시도 대기 앞에서도 `updated_at`을 씀 | B high | fail-closed(카운터 중복)지만 같은 함수라 함께 고쳤다 | 재시도를 맡은 실행이 같은 트랜잭션에서 소유자가 된다. 잠금은 0행 UPDATE로 잡아 작업 행을 쓰지 않는다 | `test_ownerless_retry_is_owned_by_the_run_that_retries`, `test_retry_of_another_live_run_writes_nothing` (실패) |

PID 재사용 안전장치: 기록한 시작 시각과 지금 그 PID의 시작 시각이 다르면 끝내지 않는다 (`test_recovery_leaves_a_reused_pid_alone`. 수정 전 코드는 아무것도 끝내지 않으므로 이 시험은 수정 전에도 통과한다).

## 알려진 이슈로 기록 (D13)

| 지적 | 출처 | 기록 |
|---|---|---|
| 품질 검사에 실행 전 의도 기록이 없고 결과를 일괄 저장 | B high, A medium (확신 낮음) | K36 (이미 기록). 검사는 같은 수정본에 대해 다시 계산되므로 잘못된 통과가 없다 |
| SIGKILL 시험이 attempt lease 만료와 재시작 동시 선점을 직접 보지 않음 | B high (1, 2회차와 같은 지적) | K36, K37. 각각 별도 시험이 확인한다 |
| intent 마커를 사람이 확정할 수단 없음 | A medium | K36. M5 대시보드 |
| 고아 판정이 회수하는 쪽 설정(run_lease_sec)에 달려 있고 설정 검증이 없음. 대체된 기준선 작업의 활성 attempt는 남음 | A low | K38 |
| 품질 검사 프로세스는 attempt가 없어 그룹 종료 대상이 아님 | 이번 수정의 한계 | K38. 검사는 리뷰, 검사용 복사본에서 돌고 부모 사망 신호로 직계는 끝난다 |
| 에이전트가 띄운 손자가 다시 `setsid`로 그룹을 벗어나면 그룹 종료로 끝나지 않음 | 이번 수정의 한계 | K38 (K33과 같은 계열, M6 OS 격리) |
| 시작 시각 대조와 그룹 종료는 /proc가 있는 Linux에서만 동작 | 이번 수정의 한계 | K38 |
