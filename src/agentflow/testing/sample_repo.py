"""샘플 대상 저장소(textkit)를 새 Git 저장소로 만든다.

pre-commit hook을 심어 두어, 오케스트레이터의 스냅샷 커밋이 저장소 hook을 실행하지 않는지
확인할 수 있게 한다. hook이 실행되면 저장소 밖의 표시 파일이 생긴다.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from agentflow.git.repo import run_git

TEMPLATE = Path(__file__).resolve().parents[3] / "examples" / "sample-textkit"
ALLOWED_PATHS = ["textkit/**", "tests/unit/**"]
_INIT_CONFIG = ["-c", "user.name=Sample Owner", "-c", "user.email=owner@example.invalid",
                "-c", "commit.gpgsign=false"]  # fmt: skip


def hook_marker(repo: Path) -> Path:
    return repo.parent / f"{repo.name}.HOOK_RAN"


def make_sample_repo(dest: Path, *, install_hook: bool = True) -> Path:
    if dest.exists():
        raise FileExistsError(dest)
    shutil.copytree(TEMPLATE / "repo", dest)
    run_git(["init", "-q", "-b", "main"], dest)
    run_git(["add", "-A"], dest)
    run_git([*_INIT_CONFIG, "commit", "-q", "-m", "initial: textkit skeleton"], dest)
    if install_hook:
        # pre-commit은 --no-verify로도 막히지만 post-commit은 막히지 않는다. 둘 다 심는다.
        for name in ("pre-commit", "post-commit"):
            hook = dest / ".git" / "hooks" / name
            hook.write_text(f"#!/bin/sh\necho {name} >> '{hook_marker(dest)}'\n")
            hook.chmod(0o755)
    return dest


def requirements_text() -> str:
    return (TEMPLATE / "requirements.md").read_text(encoding="utf-8")
