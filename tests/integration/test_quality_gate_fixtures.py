"""AF-08 자동 검증: 도구별로 의도적으로 실패하는 시험 저장소 (AC-08.1, 08.2, 08.3).

깨끗한 패키지 하나와, 정확히 한 도구만 실패하도록 만든 변형 4개를 둔다.
각 변형에서 해당 도구만 실패해야 한다 (실패를 올바른 도구에 귀속시키는지).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from agentflow.quality.checks import python_quality_checks, run_checks

CLEAN = {
    "pkg/__init__.py": '"""시험 패키지."""\n',
    "pkg/core.py": ('"""핵심 함수."""\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n'),
    "tests/test_core.py": (
        "from pkg.core import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n"
    ),
    "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
}

# 변형: 이 파일들만 바꾸면 해당 도구 하나만 실패한다
BROKEN: dict[str, dict[str, str]] = {
    "pytest": {
        "pkg/core.py": '"""핵심 함수."""\n\n\ndef add(a: int, b: int) -> int:\n    return a - b\n',
    },
    "ruff": {
        "pkg/core.py": (
            '"""핵심 함수."""\n\nimport os\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n'
        ),  # F401 사용하지 않는 import
    },
    "pyright": {
        "pkg/extra.py": '"""타입 오류."""\n\nvalue: int = "not an int"\n',
    },
    "bandit": {
        "pkg/extra.py": (
            '"""보안 경고."""\n\nimport pickle\n\n\ndef load(data: bytes) -> object:\n'
            "    return pickle.loads(data)\n"
        ),  # B301
    },
}


def make_repo(root: Path, overrides: dict[str, str] | None = None) -> Path:
    files = {**CLEAN, **(overrides or {})}
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return root


async def test_clean_repo_passes_every_tool_and_records_versions(tmp_path: Path) -> None:
    """AC-08.1: 네 도구를 모두 실행하고 종료 코드, 버전, 로그 경로를 남긴다."""
    repo = make_repo(tmp_path / "clean")
    results = await run_checks(python_quality_checks(sys.executable), repo, tmp_path / "logs")
    # 대상 코드를 실행하는 pytest는 정적 검사 뒤에 둔다 (3회차 A)
    assert [r.name for r in results] == ["ruff", "pyright", "bandit", "pytest"]
    for r in results:
        assert r.passed, (r.name, r.output_tail[-300:])
        assert r.exit_code == 0
        assert r.tool_version and any(ch.isdigit() for ch in r.tool_version)
        assert r.log_path and Path(r.log_path).exists()


@pytest.mark.parametrize("broken_tool", list(BROKEN))
async def test_each_tool_fails_only_on_its_own_fixture(tmp_path: Path, broken_tool: str) -> None:
    """AC-08.2: 도구 하나씩 실패시키면 그 도구만 실패하고 게이트 전체는 통과하지 않는다."""
    repo = make_repo(tmp_path / broken_tool, BROKEN[broken_tool])
    results = await run_checks(python_quality_checks(sys.executable), repo)
    failed = {r.name for r in results if not r.passed}
    assert failed == {broken_tool}, {r.name: r.output_tail[-200:] for r in results}
    assert next(r for r in results if r.name == broken_tool).exit_code not in (0, None)


async def test_missing_tools_fail_the_gate(tmp_path: Path) -> None:
    """AC-08.3: 도구가 설치되지 않은 파이썬으로 실행하면 통과로 보지 않는다."""
    # PATH의 python3.12는 uv run 안에서 가상환경(도구 설치됨)을 가리킨다. 시스템 파이썬을 명시한다.
    bare = "/usr/bin/python3.12"
    if not Path(bare).exists():
        pytest.skip("시스템 python3.12 없음")
    probe = subprocess.run(  # noqa: S603
        [bare, "-c", "import pytest"], capture_output=True, check=False
    )
    assert probe.returncode != 0, "전제: 시스템 파이썬에는 pytest가 없어야 한다"
    repo = make_repo(tmp_path / "clean")
    results = await run_checks(python_quality_checks(bare), repo)
    missing = [r for r in results if not r.passed]
    assert missing, "도구가 없는 환경에서 게이트가 통과하면 안 된다"
    for r in missing:
        assert r.exit_code != 0


async def test_missing_executable_is_tool_missing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "clean")
    results = await run_checks(python_quality_checks(str(tmp_path / "no-python")), repo)
    assert all(r.tool_missing and not r.passed for r in results)
