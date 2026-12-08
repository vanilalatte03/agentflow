# 요구사항 추적표 및 진행률

- 기준선: baseline_version 1, **approved (2026-12-08)**
- 마지막 갱신: 2026-12-08, M0

## 진행률

```text
검증 진행률 = 100 × 검증된 요구사항 가중치 합 / 승인된 기준선 가중치 합
```

| 지표 | 값 | 비고 |
|---|---|---|
| 검증 진행률 | **0% (0/15)** | 기준선 v1 승인됨 |
| 작업 완료율 | 0/0 | M1 계획 승인 후 작업 생성 |
| blocked 요구사항 | 0 | Codex 실제 연결은 사용자 로컬 로그인 후 M3에서 진행 (D3) |

## 요구사항별 상태

상태 값: `pending` → `in_progress` → `verified` / `failed` / `blocked`. 부분 증거는 상태를 바꾸지 않는다.

| ID | 요구사항 | 마일스톤 | 계획된 테스트 | 증거 | 리뷰 A | 리뷰 B | 상태 |
|---|---|---|---|---|---|---|---|
| AF-01 | 프로젝트 등록 | M2 | API 테스트 (AC-01.1~3) | - | - | - | pending |
| AF-02 | 요구사항 기준선 | M1 | DB/API 테스트 (AC-02.1~4) | - | - | - | pending |
| AF-03 | 작업 계획 및 DAG | M1 | 단위 테스트 (AC-03.1~4) | - | - | - | pending |
| AF-04 | 상태 영속화 | M1, M4 | 재시작 통합 테스트 (AC-04.1~4) | - | - | - | pending |
| AF-05 | 에이전트 어댑터 | M1~M3 | 계약 테스트, 실제 smoke test (AC-05.1~6) | - | - | - | pending |
| AF-06 | 구현 격리 | M2 | Git 통합 테스트 (AC-06.1~3) | - | - | - | pending |
| AF-07 | 독립 리뷰 A/B | M3 | 독립성, 스키마 테스트, 실제 리뷰 (AC-07.1~5) | - | - | - | pending |
| AF-08 | 자동 검증 | M3 | 실패 fixture 테스트 (AC-08.1~3) | - | - | - | pending |
| AF-09 | 수정 루프 | M3 | 실패→수정, 한도 초과 테스트 (AC-09.1~3) | - | - | - | pending |
| AF-10 | 복구 및 중복 방지 | M4 | 강제 종료, 복구 테스트 (AC-10.1~5) | - | - | - | pending |
| AF-11 | 실행 제어 | M4 | 프로세스 통합 테스트 (AC-11.1~4) | - | - | - | pending |
| AF-12 | 안전한 통합 | M4 | Git/E2E 테스트 (AC-12.1~4) | - | - | - | pending |
| AF-13 | 진행률 산정 | M1, M5 | 계산, 무효화 테스트 (AC-13.1~6) | - | - | - | pending |
| AF-14 | 대시보드 | M5 | API/UI E2E 테스트 (AC-14.1~4) | - | - | - | pending |
| AF-15 | 최종 보고서 및 학습 기록 | M5 | 보고서 테스트 (AC-15.1~3) | - | - | - | pending |

## 기반 작업 기록 (요구사항 진행률에 포함하지 않음)

| 날짜 | 작업 | 증거 |
|---|---|---|
| 2026-12-08 | 실행 환경 조사 (Git, Python, uv, Claude Code, Codex, GitHub) | [`environment-report.md`](environment-report.md), [`evidence/m0/cli-survey.txt`](evidence/m0/cli-survey.txt) |
| 2026-12-08 | 품질 게이트 스크립트 작성, 양성, 음성 검증 | [`evidence/m0/quality-gate-pass.txt`](evidence/m0/quality-gate-pass.txt), [`evidence/m0/quality-gate-negative.txt`](evidence/m0/quality-gate-negative.txt) |
| 2026-12-08 | 기준선 v1 초안, ADR 0001~0005, 구현 계획 | 이 저장소 `docs/` |
| 2026-12-08 | 사용자 결정 D1~D6 승인, GitHub private 저장소 연결 | `docs/implementation-plan.md` §3 |
