# 요구사항 추적표 및 진행률

- 기준선: **baseline_version 5** (2026-12-11 승인, 사용자 결정 D12. v4는 D10, v3은 D9, v2는 D7). 이전 버전 수치와 섞지 않는다 (AC-13.6)
- 마지막 갱신: 2026-12-10, M3 교차 모델 리뷰 18회차 대응, AF-07, 08, 09 verified (D11)
- 검증 절차: PRD §5.2 + [ADR-0004](adr/0004-bootstrap-verification.md) (부트스트랩 기간: 독립 리뷰 2개. M3부터 리뷰 B는 Codex로 교차 모델, D8)

## 진행률

```text
검증 진행률 = 100 × 검증된 요구사항 가중치 합 / 승인된 기준선 가중치 합
```

| 지표 | 값 | 비고 |
|---|---|---|
| 검증 진행률 (v5) | **60.0% (9/15)** | AF-01, 02, 03, 04, 06, 07, 08, 09, 13 (v5 이월 확인, 검증 기록 8) |
| 참고: v1 최종 | 20.0% (3/15) | AF-03, 04, 13. v2 승인으로 대체됨. v2에서 다시 검증함 |
| 부분 증거가 있는 요구사항 | 2개 | AF-05, 10 (진행률에 미포함) |
| blocked 요구사항 | 0 | Codex 연결 완료 (D8) |

## 요구사항별 상태 (v5)

| ID | 요구사항 | 상태 | 증거 / 남은 일 |
|---|---|---|---|
| AF-01 | 프로젝트 등록 | **verified** | 검증 기록 4 (296517f) |
| AF-02 | 요구사항 기준선 | **verified** | 검증 기록 2. 이후 변경된 코드는 이 AC의 경로를 바꾸지 않음, 296517f에서 게이트 통과 |
| AF-03 | 작업 계획 및 DAG | **verified** | 검증 기록 4 (296517f) |
| AF-04 | 상태 영속화 | **verified** | 검증 기록 2. 296517f에서 게이트 통과 (스키마 지문, 전이 트리거 시험 포함) |
| AF-05 | 에이전트 어댑터 | in_progress | Fake, Claude, Codex 어댑터와 공통 계약 테스트, 실제 실행. AC-05.3(보고서, 대시보드의 Fake 구분)이 M5라 그때 판정 |
| AF-06 | 구현 격리 | **verified** | 검증 기록 4 (296517f) |
| AF-07 | 독립 리뷰 A/B | **verified** | 교차 모델 리뷰 1회차 지적 반영(3a68cc8). 실제 교차 모델 실행 증거: `docs/evidence/m3/real-run-20261209T152037Z` (D9 대응 후, 복사본을 프로젝트 밖에서 실행. 이전 081245Z는 상위 pyproject 오염 가능성이 있어 대체. 판정 패턴은 같았음). 검증 기록 7 (D11 기준, 18회차) |
| AF-08 | 자동 검증 | **verified** | 네 도구, 버전, 로그. 도구별 실패 fixture를 실제 TaskRunner로 시험. 도구 가로채기 우회(B6) 차단. 검증 기록 7 (D11 기준, 18회차) |
| AF-09 | 수정 루프 | **verified** | 실제 수정 루프 관찰: 심은 결함 → 두 리뷰와 pytest가 탐지 → 실제 Claude가 2회 수정 → verified. 회차마다 리뷰 A/B와 검사 전체 기록. 검증 기록 7 (D11 기준, 18회차) |
| AF-10 | 복구 및 중복 방지 | in_progress | M4 구현: 소유권 펜싱과 동시 선점(AC-10.3 v5, b61fa5b), attempt lease 기준 고아 식별(AC-10.2, 608964d), 통합 마커 상태와 재개(AC-10.4, 6b2ca21), 다섯 지점 SIGKILL 재시작 시험(AC-10.5, 8e5c73e). 변형 177/177(e2ebb0d). 교차 리뷰 1회차 changes_requested: D13 기준으로 소유권 상실 시 실행 중단과 외부 호출 취소, superseded 재통합, 소유권 상실 기록 분리, 리뷰 A/B 동시 시험을 고침([`reviews/M4-AF-10/round1/response.md`](reviews/M4-AF-10/round1/response.md)). 남은 fail-closed 지적은 K36. 2회차 changes_requested: 복구 첫 문장 쓰기 잠금, lease 자기 차단, 부모 사망 시 자식 종료(Linux), superseded 같은 SHA 통합 거절, 재시도 대기 중 중단 복구([`reviews/M4-AF-10/round2/response.md`](reviews/M4-AF-10/round2/response.md)). 남은 지적은 K37. 3회차 A pass, B changes_requested: 고아 복구가 남은 프로세스 그룹을 끝냄(멈춘 부모, 손자), 살아 있는 실행의 재시도 작업 보호([`reviews/M4-AF-10/round3/response.md`](reviews/M4-AF-10/round3/response.md)). 남은 지적은 K38. 4회차 A pass, B changes_requested: 대표가 수거된 그룹의 손자 종료, 재사용 verified 마커의 증거 갱신, 회수된 실행의 재시도 대기 쓰기 차단, 남이 쥔 작업의 바쁜 대기 제거([`reviews/M4-AF-10/round4/response.md`](reviews/M4-AF-10/round4/response.md)). 5회차 A pass, B changes_requested: 닫힌 attempt 뒤의 프로세스 종료, 대체된 기준선의 만료 attempt 정리, 버전 조회 보호([`reviews/M4-AF-10/round5/response.md`](reviews/M4-AF-10/round5/response.md)). 남은 것은 K36~K39 |
| AF-11 | 실행 제어 | pending | 에이전트 타임아웃만 |
| AF-12 | 안전한 통합 | pending | 실제 Git 통합 없음 (M4) |
| AF-13 | 진행률 산정 | **verified** | 검증 기록 2. 296517f에서 게이트 통과 |
| AF-14 | 대시보드 | pending | 진행률 API만 |
| AF-15 | 최종 보고서 및 학습 기록 | pending | |

## 검증 기록

### 8. 기준선 v5 이월 확인: AF-01, 02, 03, 04, 06, 07, 08, 09, 13 (2026-12-11)

- v5에서 바뀐 것은 AC-10.3 문구뿐이다 (D12). AF-10은 아직 verified가 아니다. 위 9개 요구사항의 AC 문구는 v4와 같다.
- v5 커밋(D12 반영)에서 전체 게이트를 다시 통과시켜 이월을 확인했다. 기록 5, 6과 같은 방식이다.

### 7. AF-07, 08, 09 (2026-12-10, D11 기준)

교차 모델 리뷰 18회차 ([`reviews/M3-AF-07-08-09/round18/`](reviews/M3-AF-07-08-09/round18/response.md), 대상 commit 7c40329, 코드는 82d64c9와 같음). 리뷰 A(Claude)는 pass, 리뷰 B(Codex)는 changes_requested였다. 남은 지적은 모두 차단 쪽 실패, 기록 누락, 시험 보강이라 D11(사용자 결정)에 따라 알려진 이슈(K29, K34)로 기록하고 verified로 올렸다. 자동 리뷰 판정(`decision.json`의 `gate_passed: false`)이 아니라 사용자 결정 기준을 적용한 결과임을 분명히 적어 둔다.

| 항목 | 증거 |
|---|---|
| 게이트 | 82d64c9 통과 (`runtime/evidence/m3cross17`), 이 기록 커밋에서 다시 통과 (`runtime/evidence/m3cross18`) |
| 뮤테이션 | [`evidence/m3/mutation-check-cross-r17.txt`](evidence/m3/mutation-check-cross-r17.txt) 157/157 |
| 실제 교차 모델 실행 | `docs/evidence/m3/real-run-20261209T152037Z` |
| 리뷰 이력 | `docs/reviews/M3-AF-07-08-09/round1`~`round18` |

판정에서 남긴 판단: 리뷰 A의 K29 지적(에이전트 CLI 설정 파일로 훅 심기)은 실행 격리 문제로 분류했다. 그 파일을 넣은 수정본은 허용 경로 위반으로 게이트에서 실패하지만, 훅이 `-p` 모드에서 실행된다면 구현 에이전트의 Bash 금지를 우회한다. 사용자에게 보고했고 M4 첫 작업이다.

### 6. 기준선 v4 이월 확인: AF-01, 02, 03, 04, 06, 13 (2026-12-10)

- v4에서 바뀐 것은 AC-07.2의 해석 문장뿐이다 (D10). 위 6개 요구사항의 AC 문구는 v3과 같다.
- v4 커밋(D10 반영)에서 전체 게이트를 다시 통과시켜 이월을 확인했다. 기록 5와 같은 방식이다.

### 5. 기준선 v3 이월 확인: AF-01, 02, 03, 04, 06, 13 (2026-12-09)

- v3에서 바뀐 요구사항은 AF-07(AC-07.2 해석 고정)과 AF-09(AC-09.2 보안 보류 예외)뿐이다. 위 6개 요구사항의 AC 문구는 v2와 같다.
- AC-13.6에 따라 v2 수치를 그대로 합치지 않고, v3 커밋(이 기록을 담은 커밋, D9 대응)에서 전체 게이트(pytest, ruff, pyright, bandit)를 다시 통과시켜 이월을 확인했다. 독립 리뷰는 다시 받지 않았다. AC 문구와 그 AC를 시험하는 테스트가 그대로이기 때문이다.
- 이 판단(리뷰 없는 이월)은 사용자에게 보고하고 이의가 있으면 되돌린다.

### 4. AF-01, 03, 06 재검증과 AF-10 시도 (2026-12-09)

K16~K19, 보안 hold, 고아 복구 변경 후 리뷰 ([`reviews/v2-AF-01-03-06-10/round1/`](reviews/v2-AF-01-03-06-10/round1/), commit 296517f). 차단 결함 5건이 모두 AF-10에 귀속되어 요구사항별로 판정했다. AF-01, 03, 06은 재검증 통과, AF-10은 미충족 (M4).

| 항목 | 증거 |
|---|---|
| 게이트 | [`evidence/m2/gate-296517f/`](evidence/m2/gate-296517f/summary.txt) pytest 417 passed, dirty=no |
| 뮤테이션 | [`evidence/m2/mutation-check-296517f.txt`](evidence/m2/mutation-check-296517f.txt) 52/52 |
| 경과 | K19 재리뷰 1회차 high 1 (기준 SHA 메타 조작), 2회차 high 1 (보안 차단 자동 해제) + AC 위반 1 (죽은 실행의 작업) |

### 3. K10 보안 수정 후 재검증: AF-01, 03, 06 (2026-12-09)

변경(git 호출 방어, 공유 .git 지문 비교, 작업 키 검증)이 닿는 요구사항만 다시 리뷰했다. 변경이 닿지 않는 AF-02, 04, 13은 같은 커밋에서 전체 게이트가 통과한 것으로 증거를 이어 간다.

| DoD 항목 | 결과 | 증거 |
|---|---|---|
| 두 리뷰 | 충족 (commit 272b8e6) | [`reviews/v2-K10-AF-01-03-06/round1/`](reviews/v2-K10-AF-01-03-06/round1/) A pass, B pass |
| 게이트 | 충족 | [`evidence/m2/gate-272b8e6/`](evidence/m2/gate-272b8e6/summary.txt) pytest 386 passed, dirty=no |
| 뮤테이션 | 41/41 | [`evidence/m2/mutation-check-k10.txt`](evidence/m2/mutation-check-k10.txt) |
| 실제 실행 | 오탐 없이 verified, 수용 테스트 독립 재실행 8 passed | [`evidence/m2/real-run-20261209T013100Z/`](evidence/m2/real-run-20261209T013100Z/) |

### 2. 기준선 v2: AF-01, 02, 03, 04, 06, 13 (2026-12-08)

| DoD 항목 (PRD §5.2) | 결과 | 증거 |
|---|---|---|
| 수용 기준에 대응하는 실제 검증 증거 | 충족 | 아래 AC별 테스트, 실제 실행 1건 |
| 최신 commit에 대한 두 리뷰 완료 | 충족 (commit c728782) | [`reviews/v2-AF-01-02-03-04-06-13/round5/`](reviews/v2-AF-01-02-03-04-06-13/round5/) A pass, B pass, 복사본 변경 없음 |
| Blocker/High, 수용 기준 위반 없음 | 충족 | 1~4회차의 차단 결함은 모두 수정 후 해소 (회차별 `response.md`) |
| 자동 테스트와 정적 분석 통과 | 충족 | [`evidence/m2/gate-c728782/`](evidence/m2/gate-c728782/summary.txt): pytest 375 passed, Ruff, Pyright strict(src, tests, scripts), Bandit, dirty=no |
| 테스트가 결함을 잡는지 | 추가 확인 | [`evidence/m2/mutation-check-27b4442.txt`](evidence/m2/mutation-check-27b4442.txt) 38/38. 27b4442에서 c728782까지 src, tests 변경 없음 |
| 실제 에이전트 실행 | 참고 증거 | [`evidence/m2/real-run-20261208T142244Z/`](evidence/m2/real-run-20261208T142244Z/) (리뷰 수정 전 코드 기준 실행이라 DoD 증거로는 쓰지 않음) |

리뷰 경과: 1회차 high 2 (rename 우회 등), 2회차 AC 위반 1 (실행 중 후속 작업 차단), 3회차 high 1 (기준선 버전 역행), 4회차 AC 위반 1 (경로 오류 500), 5회차 통과. 리뷰 총 10회, 정가 환산 약 10달러 (구독 청구액 아님, 추정).

한계: 두 리뷰 모두 Claude(같은 모델)이며 교차 모델 검증은 하지 않았다.

AC별 주요 테스트:

| AC | 테스트 (파일) |
|---|---|
| AC-01.1~3 | `test_api.py` 등록, 조회, 오류 코드, 정규화와 중복. `test_review_v2_round1_fixes.py`, `round3`, `round4`의 경로 오류 테스트 |
| AC-02.1~4 | `test_persistence.py`, `test_api.py`, `test_review_v2_round2_fixes.py`(기준선 이동, 원본 해시), `round3`(버전 역행), `round4`(`test_partial_unique_index_blocks_second_approved_baseline`) |
| AC-03.1~4 | `test_plan.py`, `test_planning.py`(연쇄 무효화), `test_review_round1_fixes.py`, `test_review_v2_round1_fixes.py`, `round2`(실행 중 후속 작업) |
| AC-04.1~4 | `test_vertical_slice.py`, `test_review_round1_fixes.py`(별도 프로세스 재시작, 전이 트리거), `test_states.py` |
| AC-06.1~3 | `test_worktree.py`, `test_review_v2_round1_fixes.py`(rename 우회), `round2`(export-ignore, hook, 사용자 저장소 변경) |
| AC-13.1~6 | `test_progress.py`, `test_progress_format.py`, `test_vertical_slice.py`, `test_review_round1_fixes.py` |

### 1. 기준선 v1: AF-03, 04, 13 (2026-12-08, 대체됨)

[`reviews/M1-AF-03-04-13/`](reviews/M1-AF-03-04-13/), commit 40d6939. v2 승인으로 위 기록 2로 대체되었다.

## 알려진 비차단 이슈

| # | 내용 | 출처 | 계획 |
|---|---|---|---|
| K10 | 구현 에이전트가 공유 `.git`에 쓰면 AgentFlow의 git 호출로 명령 실행 가능 | v2 5회차 A (medium) | **해소 (2026-12-09)**: ADR-0009 추가 결정, 재리뷰 기록 3 |
| K11 | 선행 무효화로 pending이 될 때 재시도 예산 초기화가 경로마다 다름 (invalidate_task는 초기화, 실행 루프 경로는 유지) | v2 5회차 A, B (medium) | 다음 작업: 모든 경로에서 같은 규칙 |
| K8 | 프로세스가 죽어 중간 상태에 남은 작업 | v2 3~5회차 | **해소 (2026-12-09)**: heartbeat와 고아 복구 (ADR-0010) |
| K3 | 통합 뒤 기록 직전 무효화 시 통합 마커 잔존, 읽기 일관성, `database is locked`가 500 | v2 2~5회차 | M4 (AF-12, 동시성) |
| K9 | linked worktree나 submodule 경로로 같은 저장소 중복 등록 | v2 3회차 B | M5 전 |
| K12 | 작업 키가 git 브랜치 이름 규칙을 어김 | v2 5회차 A | **해소**: `.lock`, 끝의 `.` 거절 |
| K13 | draft 요구사항 수정 후 source_hash 재계산, 이력 없음 | v2 5회차 A | M5 |
| K14 | `run_git`이 GIT_DIR 등 환경 변수를 물려받음 | v2 5회차 B | **해소**: 위치 관련 환경 변수 제거 |
| K15 | 요구사항 id 열 변경이 트리거에 빠짐, 무효화 시 전체 의존성 조회 | v2 5회차 B | 다음 작업 |
| K6 | 작업 완료율에 Fake 작업 포함 | M1 | M5 |
| K16 | 대소문자만 다른 작업 키 충돌 | K10 재리뷰 B | **해소**: 계획 검증과 DB 인덱스(lower(key)) |
| K17 | 지문 계산 중 잠금 파일, 사라진 파일 | K10 재리뷰 A | **해소**: `*.lock` 제외, 사라진 파일 건너뜀 |
| K18 | `export`가 안전 설정을 거치지 않음 | K10 재리뷰 A | **해소**: `run_git_bytes` |
| K19 | worktree 재사용 시 등록, 브랜치 확인 없음 | K10 재리뷰 A, B | **해소**: 등록과 브랜치 확인, 디렉터리만 사라진 경우 재연결 |
| K20 | 게이트가 같은 SHA의 경로 검사 통과 기록을 요구하지 않음 | K10 재리뷰 B | M3 |
| K21 | AC-10.3 문구(작업 단위)와 구현(작업, 역할 단위)의 차이. 리뷰 병렬 실행과 충돌 | AF-10 리뷰 A, B | **해소 (D12)**: 기준선 v5에서 문구 변경. 작업당 실행 소유권 하나, (작업, 역할)당 활성 attempt 하나 |
| K23 | 리뷰어가 파일 시스템으로 다른 기록(이전 회차 로그, DB)을 읽을 수 있음 (Codex read-only도 전체 읽기 가능) | M3 리뷰 A, 교차 리뷰 5회차 A, B | **일부 해소 (D9)**: 같은 회차의 리뷰 출력은 회차가 끝난 뒤에만 디스크에 쓰고 역할별로 분리. 이전 회차 기록 읽기는 OS 격리 필요, M6 전 결정. AC-07.2는 v3에서 입력 독립으로 해석 고정 |
| K22 | 리뷰 간 불일치가 결함이 아니라 수용 기준 해석 차이일 때도 "엄격한 쪽"이 자동으로 이겨, 사람 판단 없이 기준 해석이 정해짐 (M3 실제 실행 2회차: "숫자"의 범위) | M3 실제 실행 관찰 | PRD §7 "해결할 수 없으면 사람이 결정"에 맞춰 해석 불일치 신호를 따로 올리는 경로 검토 (M5 대시보드와 함께) |

| K24 | `required_checks`가 검사 이름만 확인. `CheckSpec("pytest", ["true"])` 같은 설정도 통과 | M3 교차 리뷰 A6 (low), 2, 3회차 B | **해소 (3회차)**: 네 도구 하한, 버전 명령 의무, 필수 이름은 같은 이름 모듈을 실행기로 돌리는 표준 형태만. 낮추려면 `allow_reduced_checks` 명시(기록됨) |
| K25 | 검사(pytest)가 실행한 구현 코드가 복사본 밖 홈 디렉터리 설정(`~/.config/ruff` 등)을 바꾸면 다음 회차 정적 검사에 영향 | M3 교차 리뷰 3회차 대응 중 분석 | OS 격리(K23과 같은 축). 같은 회차는 pytest를 마지막에 두어 차단 |
| K26 | pytest는 구현 코드를 같은 프로세스에서 실행하므로 `atexit`의 `os._exit(0)` 같은 코드로 종료 코드를 위조할 수 있음. 설정 파일과 훅 경로는 막았지만 종료 코드만으로 테스트 통과를 증명할 수 없음 | M3 교차 리뷰 4회차 A 분석 | **D9 Q4로 M4 범위**: 수용 테스트를 분리된 감독 프로세스에서 돌리고 결과를 별도 채널로 받는다. 그때까지 알려진 한계 |
| K27 | 리뷰 복사본의 기준 지문을 내보내기 뒤 따로 계산해, 그 사이 같은 사용자 프로세스의 쓰기가 기준에 흡수될 수 있음 | M3 교차 리뷰 9회차 A (medium) | 리뷰어는 읽기 전용. 같은 사용자 격리는 K23과 함께 (M6 전 OS 격리 결정) |
| K28 | 로그 쓰기 실패를 검사 실패로 분류(재시도 예산 소모), 스냅샷 실패 시 이전 피드백 덮어씀, 수정 회차 작업 공간 비교 테스트가 바이트와 모드를 안 봄 | M3 교차 리뷰 9회차 A, B (low) | 잘못된 통과로 이어지지 않음. M4 정리 작업 (피드백 덮어쓰기는 11회차 A도 다시 지적, 3회째). 비교 테스트는 10회차에 두 회차 모두 내용과 권한을 보도록 보강(해소). 피드백 덮어쓰기는 10회차 A가 다시 지적, 12회차 A도 지적(경로 위반은 12회차 수정으로 이 경로를 더 타지 않음). 15회차 A가 다시 지적(출력 오류는 15회차 수정으로 파일이 바뀐 경우 이 경로를 더 타지 않음), 같은 회차 A는 환경 오류 차단 시 이번 회차 결함이 없으면 이전 피드백이 남는 경로도 지적 |
| K29 | 리뷰어와 구현 에이전트 CLI가 작업 폴더의 에이전트 설정(`.claude/settings.json`, `.mcp.json`, `.codex/`)을 읽어 훅과 MCP 서버 명령을 실행할 수 있음 | M3 교차 리뷰 10회차 A, 18회차 A (기록 정정) | **해소 (2026-12-11, M4)**: 실제 동작 확인 결과 Claude `-p`는 심은 훅 4종과 MCP 서버를 모두 실행, Codex는 신뢰하지 않은 프로젝트 설정을 무시 ([증거](evidence/m4/k29-agent-settings-probe.md)). Claude 어댑터에 `--setting-sources user --strict-mcp-config`, 금지 경로에 `.claude`, `.mcp.json`, `.codex` 추가. 실제 CLI 회귀 시험과 변형 5개 |
| K30 | 하트비트 루프의 DB 예외가 잡히지 않아 하트비트가 조용히 멈추고, 끝날 때 그 예외가 `_finish_run`을 건너뜀 | M3 교차 리뷰 10회차 A (medium) | **해소 (2026-12-11, 608964d)**: 예외가 나도 루프를 계속 돌고 실패 횟수만 센다. 실패가 lease를 넘게 이어지면 고아 판정과 소유권 회수가 그 실행을 멈춘다 |
| K31 | 11회차 남은 지적: `git status`가 공유 index를 다시 써 거짓 보안 보류가 날 수 있음(추론, 미재현, fail-closed), 리뷰어 장애 결함이 구현 피드백에 섞임, 버전 조회 프로세스가 프로세스 그룹 정리를 안 함, 차단 결함이 있으면 비차단 결함은 구현 피드백에 안 들어감 | M3 교차 리뷰 11회차 A (medium 1, low 2), B (medium, AC 위반 아님) | 잘못된 통과로 이어지지 않음. M4 정리 작업. index 재작성은 `GIT_OPTIONAL_LOCKS=0` 실제 동작 확인 후 적용. 비차단 결함 누락은 12회차 B가 AC-09.1 위반으로 다시 올려 수정(해소) |
| K32 | 12회차 남은 지적: pytest 대상 코드가 도구 없음 표식과 127을 흉내 내면 실패가 환경 오류로 기록됨, 리뷰어가 상대 복사본에 쓰면 당한 쪽만 무효, Codex 모델 값은 요청값, `allow_unisolated`에서 필수 검사 하한 미적용(증거는 Fake), `_validate`의 guard가 이벤트 루프에서 동기 실행. 13회차 A 추가: 리뷰 복사본 이전 지문을 스냅샷 트리와 대조하지 않음, 검사 인터프리터 site-packages 미감시, `_validate`의 예상 밖 예외 안전망 없음, UTF-8이 아닌 링크 대상에서 지문 계산 실패(보안 보류). 15회차 A가 guard 동기 실행을 다시 지적(하트비트가 멈춰 임대 초과 시 고아 복구 가능) | M3 교차 리뷰 12회차 A (low 5), 13회차 A (medium 2, low 2) | 잘못된 통과로 이어지지 않음. M4 정리 작업. 복사본 간 쓰기는 K23(OS 격리) 범위 |
| K33 | 검사가 띄운 프로세스가 `setsid`로 프로세스 그룹을 벗어나 검사 뒤에도 살아남아, 마지막 감시 이후 공유 `.git`이나 작업 공간을 바꾸면 다음 회차의 git 호출과 기준 재설정에 흡수될 수 있음 | M3 교차 리뷰 14회차 A (medium, 코드 읽기, 미재현) | 같은 사용자 격리(K23, K25) 범위. M6 OS 격리 결정에서 함께 다룬다. 그 전에는 다음 회차 시작 시 git 호출 전에 기준을 잡는 순서 변경을 검토 |
| K34 | 16회차 B의 fail-closed AC 위반: 구현 에이전트가 파일을 고친 뒤 BLOCKED를 내면 그 수정본의 리뷰와 검사 없이 차단(AC-09.2), 통합 실패로 수정 회차가 열리면 두 리뷰의 비차단 결함이 피드백에서 빠짐(AC-09.1). 16회차 B low: 독립 입력 테스트가 링크 대상과 바이너리 바이트를 비교하지 않음. 16회차 A low: 구현 호출 전후 `_user_repo_state()` 예외가 실행을 'running'으로 남김, 검사 전체가 REVIEWING 상태에서 실행됨 | M3 교차 리뷰 16회차 A (low 2), B (AC 위반 high 2, low 1). 17회차 B가 AC 위반 high 2건을 그대로 다시 지적, B low(수정 회차 복사본 독립성 시험 없음) 추가. 17회차 A low: 리뷰어 하나의 예상 밖 예외가 상대의 완료된 리뷰 행을 남기지 않음(fail-closed). 18회차 B: 사전 지문 예외도 같은 누락(high), 복사본 생성 실패 시 리뷰와 검사 없이 차단(high), 통합 실패 비차단 결함 누락 재지적(medium), 독립 입력 시험 재지적(low). 18회차 A: 스냅샷 없는 회차가 이전 피드백을 덮어씀(medium), AC-08.3 시험의 `/usr/bin/python3.12` 의존(low) | D11 기준에서 잘못된 통과로 이어지지 않음(모두 차단 쪽 실패 또는 기록 누락). M4 정리 작업 |
| K35 | 리뷰어 프롬프트에 기준 SHA와 변경 목록(diff)이 없어, 리뷰어는 이번 수정본이 무엇을 지우거나 약화시켰는지(예: 단위 테스트 삭제, .py가 아닌 입력 파일) 알 수 없음 | M3 교차 리뷰 17회차 A (medium) | 잘못된 통과를 직접 만들지는 않지만 리뷰가 잡을 수 있는 범위를 줄인다. 수용 테스트는 금지 경로로 보호됨. M4에서 두 리뷰어에게 같은 변경 목록을 주는 방식으로 검토 (AC-07.2 입력 독립과 함께) |
| K36 | AF-10 리뷰 1회차의 fail-closed 지적: 품질 검사에 실행 전 attempt 의도 기록 없음(AC-10.1), 복구의 읽기 뒤 쓰기 사이 경합(AC-10.2, 미재현), RETRY_WAIT 전환이 펜스 밖(선점은 여전히 하나), intent 마커를 사람이 확정할 수단 없음, 취소 처리 중 펜스 실패가 CancelledError를 바꿈, SIGKILL 시험의 통합 효과 구간과 attempt lease만 만료되는 경로 보강 | M4 AF-10 교차 리뷰 1회차 A, B | D13 기준 알려진 이슈. intent 확정은 M5 대시보드, 검사 의도 기록은 K34와 함께 |
| K37 | AF-10 리뷰 2회차의 남은 지적: 통합기 예외 시 실행이 running으로 남음(복구는 됨), 취소 처리 중 펜스 쓰기 실패, SIGKILL 시험의 세부 시점 보강, 부모 사망 보호(PR_SET_PDEATHSIG)가 Linux 전용, 이벤트 루프가 막히면 lease 자기 차단도 멈춤 , 무효화 뒤 같은 SHA가 다시 오면 verified 마커를 재사용해 새 선행 기준에서 다시 통합하지 않음(Fake 실행에서만, 4회차 A) | M4 AF-10 교차 리뷰 2회차 A, B와 대응 중 분석 | 통합기 예외는 AF-12, macOS 자식 정리는 M6 OS 격리 |
| K38 | AF-10 리뷰 3회차의 남은 지적과 수정 한계: 고아 판정이 회수하는 쪽 run_lease_sec에 달려 있고 설정 검증 없음, 대체된 기준선 작업의 활성 attempt 잔존(5회차에 해소), 품질 검사 프로세스는 그룹 종료 대상이 아님, 그룹을 다시 벗어난 손자는 끝나지 않음, 시작 시각 대조와 그룹 종료는 Linux 전용 | M4 AF-10 교차 리뷰 3회차 A와 대응 중 분석 | 설정 검증은 M5 전, 나머지는 M6 OS 격리 |
| K39 | AF-10 리뷰 5회차: 이벤트 루프의 동기 단계(git worktree 준비, 스냅샷 커밋, 지문 계산)가 run_lease_sec보다 길면 heartbeat가 멈춰 살아 있는 실행이 회수되고 옛 실행의 git 작업이 겹칠 수 있음(미재현), 다른 호스트나 PID 네임스페이스가 같은 DB를 쓰면 프로세스 그룹 대조가 틀릴 수 있음 | M4 AF-10 교차 리뷰 5회차 A | 동기 단계는 사용자 판단 대기. 다중 호스트는 지원 범위 밖 |
해소된 이슈: K1(D7로 해소), K2(무효화 전용 전이), K4(스키마 지문), K5 일부(기준선 상태 전이), K7(기준선 이동, 삽입 제한).

리뷰 오탐 기록: M1 2회차 A, v2 3회차 B가 "재시작 테스트가 같은 프로세스/이력 미확인"이라 지적했으나 별도 프로세스 테스트가 이미 있었다.

## 기반 작업 기록 (진행률에 포함하지 않음)

| 날짜 | 작업 | 증거 |
|---|---|---|
| 2026-12-08 | M0 환경 조사, 게이트, 기준선 v1 | [`environment-report.md`](environment-report.md), [`evidence/m0/`](evidence/m0/) |
| 2026-12-08 | Claude CLI smoke test 2회 | [`evidence/smoke/`](evidence/smoke/) |
| 2026-12-08 | M1 수직 슬라이스 | [`evidence/m1/`](evidence/m1/) |
| 2026-12-08 | 사용자 결정 D7, 기준선 v2 | [`requirements.md`](requirements.md) 변경 이력 |
| 2026-12-08 | M2 실제 구현 에이전트, 샘플 저장소 실제 실행 | [`evidence/m2/`](evidence/m2/) |
