# 요구사항 추적표 및 진행률

- 기준선: **baseline_version 4** (2026-12-10 승인, 사용자 결정 D10. v3은 D9, v2는 D7). 이전 버전 수치와 섞지 않는다 (AC-13.6)
- 마지막 갱신: 2026-12-09, M3 교차 모델 리뷰 1회차(AF-07, 08, 09) 대응과 실제 실행 재수행
- 검증 절차: PRD §5.2 + [ADR-0004](adr/0004-bootstrap-verification.md) (부트스트랩 기간: 독립 리뷰 2개. M3부터 리뷰 B는 Codex로 교차 모델, D8)

## 진행률

```text
검증 진행률 = 100 × 검증된 요구사항 가중치 합 / 승인된 기준선 가중치 합
```

| 지표 | 값 | 비고 |
|---|---|---|
| 검증 진행률 (v4) | **40.0% (6/15)** | AF-01, 02, 03, 04, 06, 13 (v4 이월 확인, 검증 기록 6) |
| 참고: v1 최종 | 20.0% (3/15) | AF-03, 04, 13. v2 승인으로 대체됨. v2에서 다시 검증함 |
| 부분 증거가 있는 요구사항 | 5개 | AF-05, 07, 08, 09, 10 (진행률에 미포함) |
| blocked 요구사항 | 0 | Codex 연결 완료 (D8) |

## 요구사항별 상태 (v4)

| ID | 요구사항 | 상태 | 증거 / 남은 일 |
|---|---|---|---|
| AF-01 | 프로젝트 등록 | **verified** | 검증 기록 4 (296517f) |
| AF-02 | 요구사항 기준선 | **verified** | 검증 기록 2. 이후 변경된 코드는 이 AC의 경로를 바꾸지 않음, 296517f에서 게이트 통과 |
| AF-03 | 작업 계획 및 DAG | **verified** | 검증 기록 4 (296517f) |
| AF-04 | 상태 영속화 | **verified** | 검증 기록 2. 296517f에서 게이트 통과 (스키마 지문, 전이 트리거 시험 포함) |
| AF-05 | 에이전트 어댑터 | in_progress | Fake, Claude, Codex 어댑터와 공통 계약 테스트, 실제 실행. AC-05.3(보고서, 대시보드의 Fake 구분)이 M5라 그때 판정 |
| AF-06 | 구현 격리 | **verified** | 검증 기록 4 (296517f) |
| AF-07 | 독립 리뷰 A/B | in_progress | 교차 모델 리뷰 1회차 지적 반영(3a68cc8). 실제 교차 모델 실행 증거: `docs/evidence/m3/real-run-20261209T152037Z` (D9 대응 후, 복사본을 프로젝트 밖에서 실행. 이전 081245Z는 상위 pyproject 오염 가능성이 있어 대체. 판정 패턴은 같았음). 2회차 리뷰 대기 |
| AF-08 | 자동 검증 | in_progress | 네 도구, 버전, 로그. 도구별 실패 fixture를 실제 TaskRunner로 시험. 도구 가로채기 우회(B6) 차단. 2회차 리뷰 대기 |
| AF-09 | 수정 루프 | in_progress | 실제 수정 루프 관찰: 심은 결함 → 두 리뷰와 pytest가 탐지 → 실제 Claude가 2회 수정 → verified. 회차마다 리뷰 A/B와 검사 전체 기록. 2회차 리뷰 대기 |
| AF-10 | 복구 및 중복 방지 | in_progress | heartbeat, 고아 복구, SIGKILL 복구(1지점) 구현. 리뷰에서 AC-10.3, 10.4, 10.5 미충족 판정 (검증 기록 4의 AF-10 목록, M4) |
| AF-11 | 실행 제어 | pending | 에이전트 타임아웃만 |
| AF-12 | 안전한 통합 | pending | 실제 Git 통합 없음 (M4) |
| AF-13 | 진행률 산정 | **verified** | 검증 기록 2. 296517f에서 게이트 통과 |
| AF-14 | 대시보드 | pending | 진행률 API만 |
| AF-15 | 최종 보고서 및 학습 기록 | pending | |

## 검증 기록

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
| K21 | AC-10.3 문구(작업 단위)와 구현(작업, 역할 단위)의 차이. 리뷰 병렬 실행과 충돌 | AF-10 리뷰 A, B | M4 착수 시 사용자 결정 후보 |
| K23 | 리뷰어가 파일 시스템으로 다른 기록(이전 회차 로그, DB)을 읽을 수 있음 (Codex read-only도 전체 읽기 가능) | M3 리뷰 A, 교차 리뷰 5회차 A, B | **일부 해소 (D9)**: 같은 회차의 리뷰 출력은 회차가 끝난 뒤에만 디스크에 쓰고 역할별로 분리. 이전 회차 기록 읽기는 OS 격리 필요, M6 전 결정. AC-07.2는 v3에서 입력 독립으로 해석 고정 |
| K22 | 리뷰 간 불일치가 결함이 아니라 수용 기준 해석 차이일 때도 "엄격한 쪽"이 자동으로 이겨, 사람 판단 없이 기준 해석이 정해짐 (M3 실제 실행 2회차: "숫자"의 범위) | M3 실제 실행 관찰 | PRD §7 "해결할 수 없으면 사람이 결정"에 맞춰 해석 불일치 신호를 따로 올리는 경로 검토 (M5 대시보드와 함께) |

| K24 | `required_checks`가 검사 이름만 확인. `CheckSpec("pytest", ["true"])` 같은 설정도 통과 | M3 교차 리뷰 A6 (low), 2, 3회차 B | **해소 (3회차)**: 네 도구 하한, 버전 명령 의무, 필수 이름은 같은 이름 모듈을 실행기로 돌리는 표준 형태만. 낮추려면 `allow_reduced_checks` 명시(기록됨) |
| K25 | 검사(pytest)가 실행한 구현 코드가 복사본 밖 홈 디렉터리 설정(`~/.config/ruff` 등)을 바꾸면 다음 회차 정적 검사에 영향 | M3 교차 리뷰 3회차 대응 중 분석 | OS 격리(K23과 같은 축). 같은 회차는 pytest를 마지막에 두어 차단 |
| K26 | pytest는 구현 코드를 같은 프로세스에서 실행하므로 `atexit`의 `os._exit(0)` 같은 코드로 종료 코드를 위조할 수 있음. 설정 파일과 훅 경로는 막았지만 종료 코드만으로 테스트 통과를 증명할 수 없음 | M3 교차 리뷰 4회차 A 분석 | **D9 Q4로 M4 범위**: 수용 테스트를 분리된 감독 프로세스에서 돌리고 결과를 별도 채널로 받는다. 그때까지 알려진 한계 |
| K27 | 리뷰 복사본의 기준 지문을 내보내기 뒤 따로 계산해, 그 사이 같은 사용자 프로세스의 쓰기가 기준에 흡수될 수 있음 | M3 교차 리뷰 9회차 A (medium) | 리뷰어는 읽기 전용. 같은 사용자 격리는 K23과 함께 (M6 전 OS 격리 결정) |
| K28 | 로그 쓰기 실패를 검사 실패로 분류(재시도 예산 소모), 스냅샷 실패 시 이전 피드백 덮어씀, 수정 회차 작업 공간 비교 테스트가 바이트와 모드를 안 봄 | M3 교차 리뷰 9회차 A, B (low) | 잘못된 통과로 이어지지 않음. M4 정리 작업 |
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
