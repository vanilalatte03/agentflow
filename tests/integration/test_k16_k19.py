"""비차단 이슈 K16~K19 회귀 테스트 (K10 재리뷰 지적)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentflow.domain.plan import PlanValidationError, TaskSpec, validate_plan
from agentflow.git.repo import GitError, WorktreeManager, run_git
from agentflow.testing.sample_repo import make_sample_repo
from conftest import requirement_specs, seed


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_sample_repo(tmp_path / "textkit", install_hook=False)


@pytest.fixture
def manager(repo: Path, tmp_path: Path) -> WorktreeManager:
    return WorktreeManager(repo, tmp_path / "runtime" / "worktrees")


# ------------------------------------------------------------- K16
def test_keys_differing_only_by_case_are_rejected() -> None:
    with pytest.raises(PlanValidationError, match="대소문자"):
        validate_plan([TaskSpec("T-1", "a", ["R-01"]), TaskSpec("t-1", "b", ["R-01"])], ["R-01"])


def test_db_rejects_case_insensitive_duplicate_key(sf: sessionmaker[Session]) -> None:
    seeded = seed(sf, reqs=requirement_specs(1))
    with sf() as s, pytest.raises(IntegrityError):
        s.execute(
            text("INSERT INTO tasks (project_id, baseline_id, key, title, status, retry_count, "
                 "updated_at) VALUES (:p, :b, 't-001', 'x', 'pending', 0, CURRENT_TIMESTAMP)"),
            {"p": seeded.project_id, "b": seeded.baseline_id},
        )  # fmt: skip


# ------------------------------------------------------------- K17
def test_fingerprint_ignores_lock_files_and_vanishing_files(
    repo: Path, manager: WorktreeManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = manager.prepare("T-001", 1)
    first = manager.integrity_fingerprint(wt)
    lock = repo / ".git" / "index.lock"
    lock.write_text("")  # 사용자의 동시 git 작업 중 잠깐 생기는 잠금 파일
    assert manager.integrity_fingerprint(wt) == first
    lock.unlink()

    real = Path.read_bytes

    def flaky(self: Path) -> bytes:
        if self.name == "HEAD" and self.parent == repo / ".git":
            raise FileNotFoundError(self)  # 읽는 사이 사라진 파일
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", flaky)
    manager.integrity_fingerprint(wt)  # 예외 없이 계산된다


# ------------------------------------------------------------- K18
def test_export_ignores_git_location_env_and_planted_fsmonitor(
    repo: Path, manager: WorktreeManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = run_git(["rev-parse", "HEAD"], repo).strip()
    marker = tmp_path / "EVIL_RAN"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    script.chmod(0o755)
    run_git(["config", "core.fsmonitor", str(script)], repo)
    other = make_sample_repo(tmp_path / "other", install_hook=False)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    exported = manager.export(sha)
    assert (exported / "textkit" / "slug.py").exists()
    assert not marker.exists()


# ------------------------------------------------------------- K19
def test_unregistered_directory_is_not_reused(repo: Path, manager: WorktreeManager) -> None:
    (manager.root / "v1-T-001").mkdir(parents=True)
    (manager.root / "v1-T-001.base").write_text(run_git(["rev-parse", "HEAD"], repo).strip())
    with pytest.raises(GitError, match="등록되지 않은"):
        manager.prepare("T-001", 1)


def test_worktree_on_unexpected_branch_is_not_reused(repo: Path, manager: WorktreeManager) -> None:
    wt = manager.prepare("T-001", 1)
    run_git(["checkout", "-q", "-b", "elsewhere"], wt.path)
    with pytest.raises(GitError, match="기대한 브랜치"):
        manager.prepare("T-001", 1)


def test_deleted_worktree_directory_is_reattached_to_existing_branch(
    repo: Path, manager: WorktreeManager
) -> None:
    wt = manager.prepare("T-001", 1)
    (wt.path / "textkit" / "new.py").write_text("X = 1\n")
    snap = manager.snapshot(wt, "work")
    shutil.rmtree(wt.path)  # 런타임 디렉터리만 지워진 상황
    again = manager.prepare("T-001", 1)
    assert again.base_sha == wt.base_sha
    assert run_git(["rev-parse", "HEAD"], again.path).strip() == snap.sha  # 이전 작업 이어감
