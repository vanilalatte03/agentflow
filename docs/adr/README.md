# 아키텍처 결정 기록 (ADR)

각 결정은 `문제 → 선택지 → 선택 이유 → 반례/실패 → 실제 검증 결과 → 배운 점` 순서로 적는다 (PRD §14.2).
"실제 검증 결과"에는 실행한 것만 적고, 아직 실행하지 않았으면 `미검증`으로 둔다.

| 번호 | 제목 | 상태 | 결정 주체 |
|---|---|---|---|
| [0001](0001-evidence-based-progress.md) | 진행률은 검증 증거로만 산정한다 | accepted (PRD 원칙) | 사용자 |
| [0002](0002-runtime-and-toolchain.md) | Python 3.12 + uv, Pyright strict | accepted | 구현 담당 |
| [0003](0003-execution-environments.md) | 개발 환경과 장시간 실행 환경의 분리 | accepted | 사용자 (D1) |
| [0004](0004-bootstrap-verification.md) | AgentFlow 개발 기간의 검증 절차 (부트스트랩 문제) | accepted | 사용자 (D4) |
| [0005](0005-cli-invocation-contract.md) | 실제 CLI 호출 계약 | proposed (Claude 구현, 실제 실행 검증됨) | Codex 연결 후 확정 |
| [0006](0006-state-machine-additions.md) | PRD 상태도에 없던 전이 11개 추가 | accepted | 구현 담당 (사용자 검토 대상) |
| [0007](0007-db-as-last-line-of-defense.md) | 핵심 불변 조건을 DB 제약으로도 강제, WAL | accepted | 구현 담당 |
| [0008](0008-fake-evidence-excluded-from-progress.md) | Fake 증거는 진행률 분자에서 제외 | accepted | 구현 담당 (PRD §3.3 적용) |
| [0009](0009-snapshot-ownership-and-isolation.md) | 스냅샷은 오케스트레이터가 만들고, 검증은 풀어 낸 복사본에서 | accepted | 구현 담당 |
| [0010](0010-hold-lease-heartbeat.md) | 보안 hold, 실행 heartbeat와 고아 작업 복구 | accepted | 구현 담당 |

상태 값: `proposed`(제안), `accepted`(채택), `superseded`(대체됨), `rejected`(기각).
