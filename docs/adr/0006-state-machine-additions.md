# ADR-0006 PRD 상태도에 없던 전이 추가 (11개, 2026-12-11에 1개 더해 12개)

- 상태: accepted (구현 판단, 사용자 검토 대상)
- 날짜: 2026-12-08

## 문제

PRD §6 상태도를 표로 옮기고 실행 루프를 만들어 보니, 상태도로 표현할 수 없는 실패가 생겼다.

1. 구현 에이전트가 정상 종료했지만 출력이 스키마와 맞지 않는 경우. 상태도에서 RUNNING을 나가는 길은 "스냅샷 생성"과 "환경 문제" 둘뿐이다.
2. 리뷰어 CLI의 인증이 만료된 경우. REVIEWING에서 나가는 길은 "리뷰 종료"와 "수정 필요" 둘뿐이다.
3. 검사 도구(예: pyright)가 설치되지 않은 경우. VALIDATING에서 나가는 길은 "통과"와 "검증 실패" 둘뿐이다.
4. AC-03.4(`[추가]`, 승인됨): 선행 작업이 무효화되면 ready였던 후속 작업을 되돌려야 한다.

## 선택지

- A. 기존 전이에 끼워 맞춘다: 출력 오류는 "환경 문제"로, 리뷰어 인증 만료는 "수정 필요"로, 도구 미설치는 "검증 실패"로.
- B. **전이를 추가한다 (채택)**.

## 선택 이유

A는 의미를 왜곡한다.
- 출력 형식 오류는 재시도로 고쳐질 수 있는 일시적 문제인데 "환경 문제"로 보내면 바로 BLOCKED가 된다.
- 리뷰어 인증 만료를 "수정 필요"로 보내면 구현 에이전트가 고칠 수 없는 문제로 재시도 예산을 다 쓰고, 코드에 결함이 있었던 것처럼 기록된다.
- 도구 미설치를 "검증 실패"로 보내면 같은 이유로 재시도 3번을 낭비한다. PRD §6은 "환경 오류는 무한 재시도하지 않는다"고 정한다.

추가한 전이:

| 전이 | 이유 |
|---|---|
| RUNNING --IMPLEMENTATION_FAILED--> RETRY_WAIT | 출력 오류는 재시도 대상 |
| READY --DEPENDENCY_INVALIDATED--> PENDING | AC-03.4 |
| REVIEWING --ENVIRONMENT_ERROR--> BLOCKED | 리뷰어 인증, 한도 문제 |
| VALIDATING --ENVIRONMENT_ERROR--> BLOCKED | 검사 도구 미설치 |
| INTEGRATING --DEPENDENCY_INVALIDATED--> PENDING | (기준선 v2 후 추가) 실행 중 선행 무효화 감지. 재시도 예산을 쓰지 않는다 |
| RETRY_WAIT --DEPENDENCY_INVALIDATED--> PENDING | (같은 이유) 재시도 대기 중 선행 무효화 |
| RUNNING, REVIEWING, VALIDATING, INTEGRATING --ORPHAN_RECOVERED--> PENDING | (2026-12-09) 실행 루프가 죽어 heartbeat가 끊긴 작업 복구 (ADR-0010) |
| BLOCKED --DEPENDENCY_INVALIDATED--> PENDING | (같은 이유) AC-03.4 v2 "모든 후속 작업을 pending으로". 이전 차단 사유는 이벤트에 남긴다 |
| RUNNING --INTEGRATION_RESUMED--> INTEGRATING | (2026-12-11, AF-10 AC-10.4) 통합은 끝났지만 VERIFIED 기록 전에 실행이 죽은 작업. 재시작한 실행이 선점 직후 통합 마커(integrated)를 보고, 다시 구현하거나 통합하지 않고 기록만 마친다. INTEGRATING을 거치므로 VERIFIED로 가는 길은 여전히 통합 통과 하나다 |

## 반례 / 실패 가능성

- 리뷰어 출력이 깨진 경우(인증 문제가 아니라 형식 문제)는 여전히 CHANGES_REQUESTED로 가서 구현 에이전트의 재시도 예산을 쓴다. 구현자 잘못이 아닌데 구현자가 다시 돈다. M3에서 "리뷰어만 다시 실행"하는 경로를 검토한다.
- 무효화 후 선행 작업이 없는 작업은 곧바로 READY가 된다. 무효화 자체가 재실행 요청이 되는 셈이다. 사람이 원인을 보기 전에 자동 재실행되는 것이 맞는지는 M4에서 다시 본다.

- (리뷰 1, 2회차 후 추가) 실행 도중 선행 작업이 무효화되면 후속 작업이 INTEGRATION_FAILED를 거쳐 재시도 예산을 쓰는 문제(K2)가 있었다. 기준선 v2 리뷰에서 두 리뷰어 모두 이를 AC-03.4 v2 위반으로 판정했고, 무효화 전용 전이 3개를 추가해 해소했다.
- BLOCKED 작업을 선행 무효화로 PENDING에 보내면 '사람이 봐야 하는' 표시가 사라진다. 차단 원인(예: 인증 만료)이 남아 있으면 다시 실행될 때 같은 이유로 다시 BLOCKED가 되므로 정보가 영구히 사라지지는 않는다. 이전 차단 사유는 이벤트 payload에 남긴다.

## 실제 검증 결과

- `tests/unit/test_states.py::test_table_matches_prd_diagram_plus_documented_additions`가 표 전체 = PRD 전이 14개 + 이 ADR의 12개임을 고정한다. 이 ADR 없이 전이가 늘면 테스트가 실패한다.
- 모든 (상태, 이벤트) 조합 중 표에 없는 것이 모두 거절됨을 확인 (2026-12-11 기준 162개 중 136개) (`test_illegal_transitions_rejected`).
- VERIFIED로 들어가는 길은 통합 통과 하나뿐임을 확인 (`test_verified_is_only_reached_through_integration`).

## 배운 점

설계 그림(상태도)은 성공 경로를 중심으로 그려지기 쉽다. 실패 경로는 코드를 실제로 짜면서 "이 오류는 어디로 가야 하나"를 하나씩 물어야 드러난다. 그리고 실패를 분류하는 기준은 "누가 고칠 수 있는가"(재시도로 해결되는가, 사람이 필요한가)였다.
