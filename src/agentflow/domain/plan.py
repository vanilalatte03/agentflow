"""작업 계획 검증 (AF-03). DB와 무관한 순수 함수."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RequirementSpec:
    external_id: str
    description: str
    acceptance_criteria: list[str] = field(default_factory=lambda: list[str]())
    depends_on: list[str] = field(default_factory=lambda: list[str]())
    weight: int = 1


@dataclass(frozen=True)
class TaskSpec:
    key: str
    title: str
    requirement_ids: list[str]
    depends_on: list[str] = field(default_factory=lambda: list[str]())


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
"""작업 키는 브랜치 이름과 디렉터리 이름에 쓰인다. 경로 조작 문자를 허용하지 않는다."""


class PlanValidationError(Exception):
    pass


class CycleError(PlanValidationError):
    def __init__(self, cycle: list[str]) -> None:
        super().__init__("순환 의존성: " + " -> ".join(cycle))
        self.cycle = cycle


def find_cycle(graph: Mapping[str, Sequence[str]]) -> list[str] | None:
    """graph[a] = [b, ...]는 'a가 b에 의존'을 뜻한다. 순환이 있으면 경로(시작=끝)를 돌려준다.

    반복적 DFS를 쓴다. 작업 수가 많아도 재귀 깊이 제한에 걸리지 않게 하기 위함이다.
    """
    white, gray, black = 0, 1, 2
    color: dict[str, int] = dict.fromkeys(graph, white)
    for start in sorted(graph):
        if color[start] != white:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = [start]
        color[start] = gray
        while stack:
            node, idx = stack[-1]
            deps = graph.get(node, ())
            if idx < len(deps):
                stack[-1] = (node, idx + 1)
                nxt = deps[idx]
                state = color.get(nxt, white)
                if state == gray:
                    return [*path[path.index(nxt) :], nxt]
                if state == white:
                    color[nxt] = gray
                    stack.append((nxt, 0))
                    path.append(nxt)
            else:
                color[node] = black
                stack.pop()
                path.pop()
    return None


def validate_plan(tasks: Sequence[TaskSpec], requirement_ids: Iterable[str]) -> None:
    """AC-03.1(요구사항 매핑 필수)과 AC-03.2(순환 금지)를 검사한다."""
    known_reqs = set(requirement_ids)
    keys = [t.key for t in tasks]
    for key in keys:
        if (
            not _KEY.fullmatch(key)
            or ".." in key
            or key.endswith((".", ".lock"))  # git 브랜치 이름 규칙 (K12)
        ):
            raise PlanValidationError(
                f"작업 키 형식 오류: {key!r} (영문, 숫자, '.', '_', '-'만, 64자 이하)"
            )
    if len({k.lower() for k in keys}) != len(keys):
        # 대소문자만 다른 키는 macOS, Windows에서 같은 worktree 디렉터리가 된다 (K16)
        raise PlanValidationError("작업 키 중복 (대소문자 무시)")
    key_set = set(keys)
    for t in tasks:
        if len(set(t.requirement_ids)) != len(t.requirement_ids):
            raise PlanValidationError(f"{t.key}: 요구사항 매핑 중복")
        if len(set(t.depends_on)) != len(t.depends_on):
            raise PlanValidationError(f"{t.key}: 선행 작업 중복")
        if not t.requirement_ids:
            raise PlanValidationError(f"{t.key}: 요구사항 매핑이 없음")
        unknown = set(t.requirement_ids) - known_reqs
        if unknown:
            raise PlanValidationError(f"{t.key}: 기준선에 없는 요구사항 {sorted(unknown)}")
        missing = set(t.depends_on) - key_set
        if missing:
            raise PlanValidationError(f"{t.key}: 존재하지 않는 선행 작업 {sorted(missing)}")
    cycle = find_cycle({t.key: list(t.depends_on) for t in tasks})
    if cycle is not None:
        raise CycleError(cycle)
