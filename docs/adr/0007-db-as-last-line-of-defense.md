# ADR-0007 핵심 불변 조건을 DB 제약으로도 강제하고 WAL을 켠다

- 상태: accepted
- 날짜: 2026-12-08

## 문제

"승인된 기준선은 바뀌지 않는다", "같은 작업에 활성 실행은 하나", "같은 스냅샷은 한 번만 통합" 같은 규칙을 어디서 지킬 것인가. 애플리케이션 코드에서만 검사하면 다른 코드 경로(직접 SQL, 나중에 추가될 API, 버그)가 규칙을 우회할 수 있다.

## 선택지

1. 서비스 계층에서만 검사
2. DB 제약에서만 검사
3. **둘 다 (채택)**: 서비스 계층은 친절한 오류 메시지를, DB는 최종 보장을 맡는다.

## 선택 이유와 구현

| 규칙 | 서비스 계층 | DB |
|---|---|---|
| 승인 기준선 불변 (AC-02.2) | `BaselineImmutableError` | `BEFORE UPDATE/DELETE/INSERT` 트리거, 내용 열만 대상 (status 열은 제외) |
| 기준선 상태 전이 (v2 리뷰 1회차 반영) | `approve_baseline` | `draft→approved`, `approved→superseded`만 허용하는 트리거. 없으면 status를 `draft`로 되돌려 요구사항 불변 트리거를 두 단계로 우회할 수 있었다 |
| 승인 기준선 1개 (AC-02.4) | 승인 시 이전 것을 superseded로 | 부분 고유 인덱스 `WHERE status='approved'` |
| 활성 attempt 1개 (AC-10.3) | 실행 루프가 순차 처리 | 부분 고유 인덱스 `(task_id, role) WHERE status IN ('intent','running')` |
| 통합 1회 (AC-10.4) | 마커 조회 후 건너뜀 | `UNIQUE(task_id, commit_sha)` |
| FK (AC-04.4) | - | 연결마다 `PRAGMA foreign_keys=ON` |
| 상태 전이 (AC-04.3, 리뷰 1회차 high 반영) | `transition()` | 전이 표에서 (이전, 다음) 상태 쌍을 생성한 `BEFORE UPDATE OF status` 트리거, 초기 상태 `pending` 강제 트리거 |

활성 attempt 제약을 `(task_id)`가 아니라 `(task_id, role)`로 둔 이유: 리뷰 A와 B는 같은 작업에 대해 동시에 실행되어야 한다. "작업 단위 실행권"은 M4에서 별도 lease로 다룬다.

WAL: 파일 DB에 `journal_mode=WAL`과 `busy_timeout=5000`을 켰다. 대시보드(읽기)와 워커(쓰기)가 동시에 DB를 쓰게 되므로, 읽기가 쓰기를 막지 않는 WAL이 맞다. 실제 경합 테스트는 M4에서 한다 (PRD §8).

## 반례 / 실패 가능성

- 트리거는 SQLite 방언이다. 다른 DB로 옮기면 다시 써야 한다. MVP 범위에서는 SQLite만 쓰므로 받아들인다.
- 트리거 조건이 너무 넓으면 정상 동작(요구사항 status 갱신)까지 막는다. 이를 막는 테스트를 따로 두었다.

## 실제 검증 결과

- 서비스 계층을 우회한 raw SQL 6종(UPDATE 3종, DELETE, INSERT, 기준선 해시 변경)이 모두 `baseline_immutable`로 거절됨 (`test_db_trigger_blocks_raw_sql_change_after_approval`).
- 승인 후에도 status 열 갱신은 허용됨 (`test_requirement_status_can_still_change_after_approval`).
- 뮤테이션 점검에서 통합 중복 방지 코드를 지웠을 때, 애플리케이션 검사가 사라졌는데도 `UNIQUE` 제약이 `IntegrityError`로 중복 통합을 막았다. 두 겹 방어가 실제로 작동한 사례다.

- (리뷰 1회차 후) 처음에는 상태 전이를 이 표에 넣지 않았다. 리뷰 B가 "ADR-0007은 DB가 마지막 방어선이라 하면서 상태 전이는 관례로만 지킨다"고 지적했고, 실제로 내 테스트 코드가 불법 전이를 직접 대입하고 있었다. 트리거를 넣자 그 테스트들이 곧바로 실패했다.

## 배운 점

규칙을 코드로만 지키면 "그 코드를 지나간 경우"에만 지켜진다. 데이터 자체에 규칙을 걸면 경로와 무관하게 지켜진다. 대신 DB 오류 메시지는 사용자에게 친절하지 않으므로, 앞단의 검사도 함께 둔다.
