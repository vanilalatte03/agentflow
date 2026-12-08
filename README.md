# AgentFlow

요구사항 기반 멀티 에이전트 자율 개발 오케스트레이터 (입사 전 학습용 개인 프로젝트, MVP 개발 중).

사용자가 기획서와 대상 Git 저장소를 지정하면, 요구사항을 작업으로 나누고 구현 → 독립 리뷰 2개 → 자동 검증 → 수정을 반복하며, 에이전트의 자기 평가가 아니라 **검증 증거**로 진행률을 산정한다.

## 현재 상태

| 항목 | 상태 |
|---|---|
| 단계 | M1 (수직 슬라이스) 완료, M2 착수 전 |
| 기준선 | v1 approved (2026-12-08) |
| 검증 진행률 | 20.0% (3/15): AF-03, AF-04, AF-13 |
| 실행 가능한 기능 | FakeAdapter 기반 단일 작업 실행 루프 (구현, 리뷰 A/B, 검사, 통합 마커, 진행률). 실제 CLI 어댑터와 API, 대시보드는 아직 없음 |

자세한 내용은 [`docs/traceability.md`](docs/traceability.md).

## 문서 안내

| 문서 | 내용 |
|---|---|
| [`docs/PRD.md`](docs/PRD.md) | 최초 기획서 원본 |
| [`docs/environment-report.md`](docs/environment-report.md) | M0 실행 환경 조사 결과와 기획서와의 충돌 |
| [`docs/requirements.md`](docs/requirements.md) | MVP 기준선 AF-01~15와 세분화된 수용 기준 |
| [`docs/traceability.md`](docs/traceability.md) | 요구사항-테스트-증거 추적표, 진행률 |
| [`docs/implementation-plan.md`](docs/implementation-plan.md) | 마일스톤 계획, 첫 수직 슬라이스 제안, 사용자 결정 목록 |
| [`docs/adr/`](docs/adr/) | 설계 결정 기록 |
| [`docs/learning-log.md`](docs/learning-log.md) | 학습 개념 목록과 단계별 학습 기록 |
| [`CLAUDE.md`](CLAUDE.md) | 구현 에이전트 작업 원칙 |

## 개발 환경

```bash
uv sync --python 3.12
./scripts/quality_gate.sh              # pytest, Ruff, Pyright strict, Bandit
uv run python scripts/mutation_check.py  # 심은 결함을 테스트가 잡는지 확인
```

## 제한 사항 (MVP)

- Git worktree는 변경 추적을 위한 분리일 뿐 보안 샌드박스가 아니다. 구현 에이전트는 사용자와 같은 OS 권한으로 실행된다.
- 작업 공간은 대상 저장소 밖(`runtime/`)에 만들지만, `git worktree`의 특성상 대상 저장소의 `.git`에 worktree 메타데이터와 `agentflow/v<N>/<작업>` 브랜치가 생긴다. 사용자 작업 트리와 기존 브랜치는 건드리지 않는다. 커밋되지 않은 사용자 변경이 있으면 작업을 시작하지 않는다.
- 구현 에이전트에는 Bash를 주지 않는다. 테스트와 정적 분석은 오케스트레이터가 스냅샷 복사본에서 실행한다.
- 원격 push, 운영 배포, 자동 병합은 하지 않는다.
- 장시간 실행은 호스트가 켜져 있고 인증, 구독 한도가 유지될 때만 가능하다. 절전 중 실행을 가정하지 않는다.
- AI가 만든 코드의 무결성을 보장하지 않는다. 진행률 100%는 합의한 수용 기준 충족을 뜻할 뿐이다.
