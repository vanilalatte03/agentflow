# CLAUDE.md: 구현 에이전트 작업 원칙

이 저장소에서 일하는 구현 에이전트(Claude Code 등)가 따라야 할 규칙이다. 사용자는 제품 책임자이며 설계 판단, 검증, 학습을 맡는다. 구현은 에이전트가 맡는다.

## 기준 문서

- 기획: `docs/PRD.md` (원본, 수정하지 않는다)
- 기준선: `docs/requirements.md` (승인 후 변경은 `baseline_version`을 올린다)
- 진행 상황: `docs/traceability.md`
- 계획: `docs/implementation-plan.md`
- 설계 결정: `docs/adr/`
- 학습: `docs/learning-log.md`

## 반드시 지킬 것

1. 실행하지 않은 테스트, FakeAdapter 결과, 모의 실행을 실제 성공으로 보고하지 않는다.
2. 요구사항 상태를 `verified`로 바꾸려면 PRD §5.2와 ADR-0004의 조건을 모두 충족해야 한다. 구현 에이전트는 자기 변경을 스스로 `verified`로 판정하지 않는다.
3. 테스트가 실패하면 테스트를 지우거나 약화시키지 않는다. 수용 테스트를 고쳐야 하면 사유를 커밋 메시지와 추적표에 남긴다.
4. 확인되지 않은 CLI 플래그나 구독 조건을 가정하지 않는다. 도움말 확인과 실제 동작 확인을 구분해 적는다.
5. subprocess는 인자 배열로만 실행한다. shell 문자열을 조합하지 않는다.
6. 비밀값, `.env`, 인증 토큰은 출력, 로그, 커밋에 넣지 않는다.

## 사용자 승인이 필요한 일

권한 확대, 외부 비용 발생(실제 CLI 호출 포함), 파괴적 변경, 원격 push, force push, 저장소 밖 파일 변경, 기준선, 기획 변경. 그 외 일상 구현은 승인된 범위 안에서 진행한다.

## 작업 순서

1. 작업할 요구사항과 AC를 `docs/requirements.md`에서 확인한다.
2. 테스트를 먼저 또는 함께 작성한다. 각 테스트 docstring에 대응 AC를 적는다.
3. 구현한다.
4. `./scripts/quality_gate.sh runtime/evidence/<이름>`으로 전체 게이트를 실행한다. 게이트와 커밋은 반드시 `&&`로 연결하고, 게이트 판정을 파이프(`| tail` 등) 뒤에서 읽지 않는다 (M1 사고 기록).
5. 요구사항을 verified로 올리려면 깨끗한 커밋에서 `uv run python scripts/bootstrap_review.py <label> <round> <AF-ID...>`로 독립 리뷰 2개를 받는다 (ADR-0004). 리뷰 지적은 근거를 확인한 뒤 반영한다.
6. 핵심 규칙을 바꾸면 `scripts/mutation_check.py`에 변형을 추가하고 실행한다.
7. 주요 설계 선택이 있으면 `docs/adr/`에 ADR을 추가한다.
8. `docs/traceability.md`와 `docs/learning-log.md`를 갱신한다.
9. 커밋한다. 커밋 메시지에 관련 요구사항 ID를 넣는다.

## 명령

```bash
uv sync --python 3.12          # 의존성 설치
uv run pytest -q               # 테스트 (실제 CLI 테스트는 -m real_cli로 별도 실행)
./scripts/quality_gate.sh      # 전체 품질 게이트, 결과는 runtime/evidence/ 아래
```

## 문서 작성

- 한국어로 쓴다.
- 결정은 `문제 → 선택지 → 선택 이유 → 반례/실패 → 실제 검증 결과 → 배운 점` 형식.
- 실험 전 예측과 실험 결과 수치를 구분한다.
