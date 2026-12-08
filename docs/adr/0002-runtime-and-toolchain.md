# ADR-0002 Python 3.12 + uv, Pyright strict

- 상태: accepted
- 날짜: 2026-12-08

## 문제

PRD는 Python 3.12를 지정했다. 컨테이너의 기본 Python은 3.13이고 3.12도 설치되어 있다. 의존성 설치와 버전 고정 방식, 타입 검사 강도를 정해야 한다.

## 선택지

| 항목 | 선택지 |
|---|---|
| 패키지 관리 | pip + requirements.txt / Poetry / **uv** |
| 타입 검사 | Pyright basic / **Pyright strict** / mypy |
| Python | 3.13(기본) / **3.12(PRD)** |

## 선택 이유

- uv: `uv.lock`으로 재현 가능한 설치, 설치 속도, `--python 3.12` 지정이 한 줄로 끝난다. 실제로 PyPI 접근과 3.12 가상환경 생성을 확인했다.
- Pyright strict: 이 프로젝트는 상태 머신과 외부 출력 파싱이 핵심이다. `Any`가 새어 나오는 곳이 곧 검증되지 않은 외부 입력이 들어오는 곳이므로, 엄격 모드로 경계를 드러낸다.
- Python 3.12: PRD를 그대로 따른다. `requires-python = ">=3.12,<3.13"`로 고정해 다른 버전에서 우연히 통과하는 일을 막는다.

## 반례 / 실패 가능성

- Pyright strict는 SQLAlchemy, FastAPI 일부 API에서 오탐성 경고를 낼 수 있다. 무시 주석이 늘어나면 그 위치와 이유를 기록한다.
- uv는 비교적 새로운 도구이며 이 컨테이너에서 `UV_NATIVE_TLS` 폐기 경고가 나온다 (동작에는 영향 없음, 게이트 스크립트에서 `UV_SYSTEM_CERTS`로 대체).

## 실제 검증 결과

2026-12-08: `uv sync --python 3.12` 성공. pytest 9.2.0, Ruff 0.17.6, Pyright 1.1.414, Bandit 1.9.4 전부 실행되어 종료 코드 0. 의도적 실패 테스트 추가 시 게이트가 `overall=fail`, exit 1. 증거: [`../evidence/m0/`](../evidence/m0/).

## 배운 점

도구 선택은 "설치되는가"가 아니라 "실패를 실패로 보고하는가"까지 확인해야 끝난다. 그래서 M0에서 게이트의 음성 검증(일부러 실패시키기)을 함께 했다.
