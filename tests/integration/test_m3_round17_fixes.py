"""M3 교차 리뷰 17회차 지적 회귀 테스트 (D11 기준: 잘못된 통과로 이어지는 지적만 수정).

근거: docs/reviews/M3-AF-07-08-09/round17/response.md
"""

from __future__ import annotations

from pathlib import Path

from agentflow.quality.checks import python_quality_checks, run_checks
from conftest import PY


async def test_ignore_file_cannot_hide_code_from_ruff(tmp_path: Path) -> None:
    """17회차 A(AC-08.1, D11 잘못된 통과): 허용 경로에 넣은 .ignore나 .gitignore로 Ruff가
    결함 있는 파일을 건너뛰게 만들 수 없다."""
    ruff = [s for s in python_quality_checks(PY) if s.name == "ruff"]
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "core.py").write_text("import os\n")  # F401
    (tmp_path / "pkg" / "ok.py").write_text("x = 1\n")
    (tmp_path / "pkg" / ".ignore").write_text("core.py\n")
    (tmp_path / ".gitignore").write_text("pkg/core.py\n")
    [result] = await run_checks(ruff, tmp_path)
    assert not result.passed and result.exit_code == 1
    assert "F401" in result.output_tail
