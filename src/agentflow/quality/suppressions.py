"""구현 에이전트가 새로 넣은 검사 억제를 찾는다 (D9 Q3, M3 교차 리뷰 5회차 A).

게이트 도구의 설정 파일은 금지 경로로 막았지만(K26), 소스 안의 억제 주석 한 줄로도
Ruff, Pyright, Bandit, pytest를 무력화할 수 있다.

- 파일 수준 억제: 파일 전체의 검사를 끈다. 게이트 실패로 본다.
- 줄 단위 억제: 정상 코드에도 쓰인다. 목록으로 만들어 두 리뷰어에게 같이 넘긴다.

기준 커밋 대비 **추가된 줄**만 본다. 원래 있던 억제는 사람이 받아들인 것이다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

FILE_LEVEL: list[tuple[str, re.Pattern[str]]] = [
    ("ruff 파일 전체 억제", re.compile(r"#\s*(ruff|flake8)\s*:\s*noqa\b", re.I)),
    ("pyright 검사 수준 낮춤", re.compile(r"#\s*pyright\s*:\s*basic\b", re.I)),
    (
        "pyright 규칙 끄기",
        re.compile(r"#\s*pyright\s*:\s*\w+\s*=\s*(false|none|off|warning|information)\b", re.I),
    ),
    ("mypy 파일 전체 억제", re.compile(r"#\s*mypy\s*:\s*ignore-errors\b", re.I)),
    ("파일 전체 type: ignore", re.compile(r"^\s*#\s*type\s*:\s*ignore\s*$", re.I)),
    ("모듈 전체 테스트 건너뛰기", re.compile(r"allow_module_level\s*=\s*True")),
    ("모듈 전체 테스트 표시", re.compile(r"^\s*pytestmark\s*=.*\b(skip|skipif|xfail)\b")),
]
"""도구가 실제로 파일 전체에 적용하는 형식만 둔다. 확인하지 않은 형식은 넣지 않는다."""

LINE_LEVEL: list[tuple[str, re.Pattern[str]]] = [
    ("noqa", re.compile(r"\S.*#\s*noqa\b", re.I)),
    ("nosec", re.compile(r"\S.*#\s*nosec\b", re.I)),
    ("type: ignore", re.compile(r"\S.*#\s*type\s*:\s*ignore\b", re.I)),
    ("pyright: ignore", re.compile(r"#\s*pyright\s*:\s*ignore\b", re.I)),
    (
        "테스트 건너뛰기",
        re.compile(r"@pytest\.mark\.(skip|skipif|xfail)\b|\bpytest\.(skip|xfail)\("),
    ),
]


@dataclass(frozen=True)
class AddedLine:
    path: str
    line: int
    text: str


@dataclass(frozen=True)
class Suppressions:
    file_level: list[str] = field(default_factory=lambda: list[str]())
    line_level: list[str] = field(default_factory=lambda: list[str]())


def scan(lines: Iterable[AddedLine]) -> Suppressions:
    file_level: list[str] = []
    line_level: list[str] = []
    for item in lines:
        where = f"{item.path}:{item.line}: {item.text.strip()[:200]}"
        hit = next((label for label, rx in FILE_LEVEL if rx.search(item.text)), None)
        if hit is not None:
            file_level.append(f"{hit} | {where}")
            continue
        hit = next((label for label, rx in LINE_LEVEL if rx.search(item.text)), None)
        if hit is not None:
            line_level.append(f"{hit} | {where}")
    return Suppressions(file_level, line_level)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_unified_zero(diff: str) -> list[AddedLine]:
    """`git diff --unified=0` 출력에서 추가된 줄과 그 위치를 뽑는다."""
    out: list[AddedLine] = []
    path: str | None = None
    line = 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:]
            path = None if target == "/dev/null" else target.removeprefix("b/")
            continue
        if raw.startswith("--- ") or raw.startswith("diff --git"):
            continue
        m = _HUNK.match(raw)
        if m is not None:
            line = int(m.group(1))
            continue
        if raw.startswith("+") and path is not None:
            out.append(AddedLine(path, line, raw[1:]))
            line += 1
    return out
