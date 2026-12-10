# M3 교차 모델 리뷰 17회차 대응 (commit dfcbd39 대상, AF-07, 08, 09)

리뷰 A: Claude Code (`changes_requested`, high 1, medium 1, low 1), 리뷰 B: Codex (`changes_requested`, AC 위반 high 2, low 1).
D11 기준: 잘못된 통과로 이어지는 지적만 고치고 다시 받는다.

## 잘못된 통과로 이어지는 지적 (수정)

| 지적 | 출처 | 근거 확인 | 처리 | 회귀 테스트 / 변형 |
|---|---|---|---|---|
| AC-08.1: 구현 에이전트가 허용 경로에 `.ignore`를 넣으면 Ruff가 그 파일을 건너뛰어, 결함 있는 수정본의 `check:ruff`가 통과로 기록됨 | A high (AC 위반 표시 없음, 리뷰어가 D11의 잘못된 통과로 분류) | 재현 (ruff 0.17.6, .git 없는 디렉터리: `.ignore`가 있으면 F401을 건너뛰고 exit 0. `.gitignore`만으로는 건너뛰지 않음. `ruff check --help`에 `--no-respect-gitignore`가 있고, 붙이면 다시 F401 exit 1) | 표준 검사의 Ruff 명령에 `--no-respect-gitignore`를 붙인다. 금지 경로에 `.ignore`를 더하는 방식은 도구가 읽는 무시 파일 종류를 따라가야 해서 택하지 않았다 | `test_ignore_file_cannot_hide_code_from_ruff` / "R17 Ruff가 .ignore를 따라 파일을 건너뜀" |

테스트는 수정 전 코드에서 실패하고 수정 후 통과하는 것을 확인했다.

## 알려진 이슈로 기록 (D11)

| 지적 | 출처 | D11 판정 | 기록 |
|---|---|---|---|
| AC-09.2: 구현 에이전트가 파일을 고친 뒤 BLOCKED를 내면 리뷰와 검사 없이 차단 | B high (16회차와 같은 지적) | 차단으로 끝남 | K34 |
| AC-09.1: 통합 실패 수정 회차에서 비차단 결함 누락 | B high (16회차와 같은 지적) | 정보 누락 | K34 |
| 수정 회차 복사본 독립성 시험 없음 | B low | 시험 보강 | K34 |
| 리뷰어 프롬프트에 기준 SHA와 변경 목록이 없음 | A medium | 리뷰 범위 축소. 잘못된 통과를 직접 만들지 않음 | K35 신설 |
| 리뷰어 하나의 예상 밖 예외가 상대의 완료된 리뷰 행을 남기지 않음 | A low | 차단으로 끝남 | K34 |

## 같은 계열 점검

`.ignore` 지적은 "검사 도구가 대상 저장소의 파일을 설정으로 읽는다"는 1회차(`pytest.py`), 4회차(게이트 설정 파일), 6회차(pytest 9 설정 파일)와 같은 계열이다. 나머지 도구도 직접 확인했다. git이 없는 디렉터리에서 결함 파일을 `pkg/.ignore`, `pkg/.gitignore`, 최상위 `.ignore`, `.gitignore`에 모두 넣어도 Pyright 1.1.414(타입 오류 1건), Bandit 1.9.4(shell=True 포함 4건), pytest 9.2(실패 1건)는 그대로 결함을 찾았다. 도구를 올리면 다시 확인해야 한다.

## 테스트 변경 (사유)

- 기존 테스트는 바꾸지 않았다. 새 테스트 1개를 더했다.

## 검증

- 전체 테스트, Ruff, Pyright, 게이트: 커밋 메시지와 `runtime/evidence/m3cross17` 참고
- 변형: R17 1개. 전체는 커밋 뒤 다시 돌려 증거로 남긴다
