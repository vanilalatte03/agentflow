# M4 AF-10 교차 리뷰 1회차 대응 (commit e2ebb0d 대상)

리뷰 A: Claude Code (`changes_requested`, high 1, medium 2, low 2). 리뷰 B: Codex (`changes_requested`, AC 위반 high 7, medium 1).
D13(사용자 결정): AF-07, 08, 09에 썼던 D11 기준을 AF-10에도 적용한다. 잘못된 통과나 실제 중복 실행으로 이어지는 지적만 고치고 2회차를 받는다.

## 고친 지적

| 지적 | 출처 | 근거 확인 | 수정 | 시험 |
|---|---|---|---|---|
| 소유권을 잃은 실행이 다음 READY 작업을 계속 선점하고, 회수된 failed 기록을 끝날 때 덮어씀 | A high | `_claim`이 자기 실행 상태를 보지 않음. `run_project` 반복이 계속됨. 수정 전 코드에서 시험이 실패(구현 호출 3회) | `_claim`은 자기 실행 행(`status == running`)을 갱신해 쓰기 잠금을 잡고, 갱신된 행이 없으면 작업 행을 건드리지 않고 진다. 소유권을 잃으면 실행 전체를 멈추고, `_finish_run`은 failed를 덮어쓰지 않는다 | `test_revoked_run_cancels_in_flight_call_and_claims_nothing_more`, `test_revoked_run_claim_writes_nothing` |
| 회수된 실행의 외부 호출(에이전트 프로세스)이 계속 돌아 새 소유자와 겹침 | B high, A high 5단계 | 펜싱은 DB 쓰기만 막음. 수정 전 코드에서 구현 호출이 취소되지 않음 | 작업을 별도 asyncio 작업으로 돌리고, heartbeat가 실행 상태와 선점한 작업의 소유자를 확인해 잃었으면 그 작업을 취소한다. 어댑터와 검사는 취소되면 하위 프로세스 그룹을 끝낸다(기존 동작) | 위 첫 시험 (heartbeat 0.05초, 회수 후 호출 취소 확인) |
| 리뷰 중 소유권을 잃으면 일반 리뷰 오류로 바뀌어 검사까지 실행 | A medium | `except* Exception`이 `OwnershipLostError`를 삼킴. 수정 전 코드에서 검사 표식 파일이 생김 | `except* OwnershipLostError`를 먼저 잡아 리뷰 뒤에 다시 던진다 | `test_ownership_lost_during_review_runs_no_checks` |
| 같은 SHA의 superseded 마커가 재통합 없이 integrated로 되살아남 | A low | 잘못된 통과에 해당 (새 선행 기준에서 통합하지 않은 결과가 verified로 갈 수 있음) | integrated, verified만 건너뛰고 superseded는 지우고 다시 통합한다 | `test_superseded_marker_with_same_sha_is_integrated_again` |
| 소유권을 잃은 실행이 작업에 연결된 `ownership_lost` 이벤트를 남김 | B high, A low | AC-10.3 v5 문구("작업 기록을 바꾸지 못한다") 위반 | 이벤트를 실행에만 연결하고 작업 ID는 payload에 둔다 | 기존 시험 2개 수정 (아래) |
| 리뷰 A/B 동시 실행 시험이 DB 행을 직접 넣을 뿐 실제로 겹쳐 돌리지 않음 | B high | 시험 보강. 수정 전 코드에서도 통과 (동작은 이미 맞았음) | 두 리뷰어가 어댑터 안에서 서로를 기다리게 하고, 그 순간 다른 세션으로 두 역할의 running attempt를 확인 | `test_reviewers_a_and_b_actually_overlap` |

### 시험 변경 사유

`test_m4_af10_ownership.py`의 `test_run_that_lost_ownership_cannot_write`와 `test_reclaimed_task_is_finished_by_the_new_owner_only`는 `ownership_lost` 이벤트가 작업에 연결되어 있기를 기대했다. B5 지적대로 그 기록 자체가 AC-10.3 v5 위반이라, 작업에 연결된 이벤트가 없고 실행에 연결된 이벤트 하나가 있음(payload에 작업 ID)을 보도록 바꿨다. 약화가 아니라 기준을 더 엄격하게 따르는 변경이다.

## 알려진 이슈로 기록 (D13, K36)

| 지적 | 출처 | 근거 확인 (끝 상태) |
|---|---|---|
| 품질 검사 프로세스에는 실행 전 attempt 의도 기록이 없음 (AC-10.1) | B high | 검사 중 죽으면 재시작 실행이 검사를 처음부터 다시 돌린다. 검사 결과는 같은 수정본에 대해 다시 계산되므로 잘못된 통과는 없다. K34(검사가 REVIEWING에서 돈다)와 같은 계열 |
| 복구가 attempt를 읽은 뒤 쓰기 전에 다른 연결이 성공으로 끝내면 낡은 값으로 실패 덮어쓰기 가능 (AC-10.2) | B high | 미재현(추론). 일어나도 결과는 작업 재실행이라 멈추는 쪽이다. 복구는 lease가 만료된 attempt만 대상으로 한다 |
| 선점에 진 실행이 작업 행 `updated_at`을 갱신, RETRY_WAIT 전환이 펜스 밖 (AC-10.3) | B high | `updated_at` 갱신은 이번에 없앴다(잠금을 자기 실행 행으로 잡음). RETRY_WAIT에서 READY로 가는 전환은 펜스 밖이지만 그 뒤 선점이 조건부라 한 실행만 이긴다 |
| intent 마커를 사람이 확정할 수단이 없어 보류가 풀려도 다시 막힘 | A medium | 중복 통합은 없고 작업이 막힌 채로 남는다. 확정 수단은 M5 대시보드에서 만든다 |
| `_call_agent`의 취소 처리에서 펜스 쓰기가 실패하면 CancelledError가 OwnershipLostError로 바뀜 | A low | 이번 수정으로 소유권 상실이 실행 전체를 멈추므로, 취소가 바뀌어도 실행은 이어지지 않는다 |
| SIGKILL 시험이 통합 효과 직후 구간과 attempt lease만 만료되는 경로를 따로 보지 않음 | B medium, B high | 시험 보강. 두 경로는 `test_m4_af10_integration_marker.py`, `test_m4_af10_leases.py`가 같은 프로세스 안에서 확인한다 |

### 의도적으로 보수적인 선택

heartbeat는 "선점한 작업의 소유자가 바뀌었다"를 발견하면 그 작업만이 아니라 실행 전체를 멈춘다. 정상 실행이 멈출 수 있는 경우는 "회수로 실패 처리됨"과 같은 상황뿐이고, 멈추면 다른 실행이 이어받는다. 겹쳐 실행되는 쪽보다 멈추는 쪽이 안전하다.
