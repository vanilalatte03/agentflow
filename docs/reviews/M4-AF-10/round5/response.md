# M4 AF-10 교차 리뷰 5회차 대응 (commit 7b7ec51 대상)

리뷰 A: Claude Code (`pass`, medium 3, low 3). 리뷰 B: Codex (`changes_requested`, AC 위반 high 5).
D13 기준: 잘못된 통과나 실제 중복 실행으로 이어지는 지적만 고친다.

## 고친 지적

| 지적 | 출처 | 근거 확인 | 수정 | 시험 (수정 전 코드에서) |
|---|---|---|---|---|
| 복구가 attempt를 닫은 뒤 옛 실행이 프로세스를 띄우면, 닫힌 행에 pgid를 쓰고 그 프로세스는 아무도 끝내지 않음 | A low, B high | 띄우기 직전 커밋과 실제 생성 사이의 좁은 틈. 복구는 닫힌 attempt를 다시 보지 않는다 | 기록은 활성 attempt에만 하는 조건부 UPDATE로 바꿨다. 이미 닫혔으면 띄운 실행이 그 그룹을 바로 끝낸다 | `test_spawn_after_the_attempt_was_closed_is_killed_by_its_own_run` (실패) |
| 기준선이 바뀐 뒤 죽은 attempt는 고아 판정에서 빠져 활성으로 남고, 그 프로세스 그룹도 끝나지 않음 | B high, 3회차 A low (K38) | 만료 attempt 조회가 현재 승인된 기준선의 작업만 봤다 | 프로젝트의 모든 기준선 작업을 본다 | `test_expired_attempt_of_a_superseded_baseline_is_closed` (실패) |
| 버전 조회 프로세스에 부모 사망 보호가 없음 | B high | `--version`은 곧 끝나 실제 겹침 피해는 작지만 비용이 작다 | Claude, Codex, 검사의 버전 조회에도 붙였다 | `test_every_spawn_carries_the_parent_death_guard` (실패) |

## 알려진 이슈 (D13)

| 지적 | 출처 | 기록 |
|---|---|---|
| 품질 검사에 실행 전 의도 기록이 없고 그룹을 남기지 않음 | B high (1~5회차 같은 지적), A medium | K36. 검사는 내보낸 복사본에서 돌고 직계는 부모 사망 신호로 끝난다 |
| SIGKILL 시험이 attempt 트랜잭션 경계와 복구 뒤 경합을 직접 보지 않음 | B high (1~5회차 같은 지적) | K36, K37 |
| intent 마커를 사람이 확정할 수단 없음. 보류가 실행 전체를 멈춘다 | A medium | K36 (M5 대시보드) |
| 이벤트 루프의 동기 단계(git worktree 준비, 스냅샷 커밋, 지문 계산)가 run_lease_sec보다 길면 heartbeat가 멈춰 살아 있는 실행이 회수되고, 옛 실행의 git 작업이 새 실행과 겹칠 수 있음 | A medium (미확인) | K39. 실제 중복 실행 경로라 D13 대상이지만, 재현하지 않았고 고치려면 heartbeat를 별도 스레드로 옮기거나 동기 단계를 모두 스레드로 보내야 한다. 사용자 판단으로 넘긴다 |
| heartbeat_sec, lease_sec, run_lease_sec 관계 검증 없음 | A low (3회차와 같은 지적) | K38 |
| 다른 호스트나 PID 네임스페이스가 같은 DB를 쓰면 그룹 ID 대조가 틀릴 수 있음 | A low | K39. 현재 배포는 한 호스트의 SQLite 하나다 |

## 검증

- 새 시험 3개는 고치기 전 코드에서 실패하고 고친 뒤 통과한다.
- 변형 AF10R5 6개를 추가했고 AF10, K30 계열 49개를 모두 잡았다 (`docs/evidence/m4/mutation-check-af10-r5.txt`). 첫 실행에서 검사 버전 조회 변형을 놓쳐 시험을 보강했고, 괄호가 깨진 변형 하나를 고쳐 두 개만 다시 돌렸다.
