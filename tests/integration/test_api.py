"""HTTP API: 프로젝트 등록 (AF-01), 기준선 (AF-02의 API 계층)."""

# 이 starlette 버전의 TestClient는 httpx 타입을 노출하지 못해 Pyright strict가 모든 호출을
# Unknown으로 본다 (실행 시 폐기 경고와 같은 원인). 이 테스트 파일에서만 Unknown 경고를 끈다.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from agentflow.api.app import DEFAULT_HOST, create_app, server_host
from agentflow.testing.sample_repo import make_sample_repo


@pytest.fixture
def client(sf: sessionmaker[Session]) -> TestClient:
    return TestClient(create_app(sf))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = make_sample_repo(tmp_path / "textkit", install_hook=False)
    (r / "docs").mkdir()
    (r / "docs" / "requirements.md").write_text("# 요구사항\n")
    return r


def register(
    client: TestClient, repo_path: str, req: str = "docs/requirements.md"
) -> httpx.Response:
    return client.post(
        "/projects", json={"name": "textkit", "repo_path": repo_path, "requirements_path": req}
    )


# ------------------------------------------------------------------ AF-01
def test_register_and_get_project(client: TestClient, repo: Path) -> None:
    """AC-01.1: 정상 저장소와 문서로 등록하면 201, 같은 값으로 조회된다."""
    res = register(client, str(repo))
    assert res.status_code == 201
    body = res.json()
    assert body["repo_path"] == str(repo.resolve())
    assert body["requirements_path"] == str((repo / "docs" / "requirements.md").resolve())
    got = client.get(f"/projects/{body['id']}")
    assert got.status_code == 200
    assert got.json() == body


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("missing_path", "path_not_found"),
        ("not_git", "not_a_git_repository"),
        ("missing_doc", "requirements_not_found"),
        ("doc_is_dir", "requirements_not_found"),
    ],
)
def test_invalid_registrations_are_distinguishable(
    client: TestClient, repo: Path, tmp_path: Path, case: str, code: str
) -> None:
    """AC-01.2: 잘못된 경로는 서로 구분되는 오류 코드로 거절된다."""
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "req.md").write_text("x")
    args = {
        "missing_path": (str(tmp_path / "nope"), "req.md"),
        "not_git": (str(plain), "req.md"),
        "missing_doc": (str(repo), "docs/none.md"),
        "doc_is_dir": (str(repo), "docs"),
    }[case]
    res = register(client, *args)
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == code


def test_paths_are_normalized_and_duplicates_rejected(
    client: TestClient, repo: Path, tmp_path: Path
) -> None:
    """AC-01.3: 심볼릭 링크와 하위 디렉터리를 정규화해 같은 저장소의 중복 등록을 막는다."""
    assert register(client, str(repo)).status_code == 201
    link = tmp_path / "link-to-repo"
    link.symlink_to(repo, target_is_directory=True)
    for alias in (str(link), str(repo / "textkit"), f"{repo}/./textkit/..", str(repo) + "/"):
        res = register(client, alias)
        assert res.status_code == 409, alias
        assert res.json()["detail"]["code"] == "duplicate_project"


def test_unknown_project_is_404(client: TestClient) -> None:
    assert client.get("/projects/999").status_code == 404


# ------------------------------------------------------------------ AF-02 (API 계층)
def _baseline(client: TestClient, pid: int) -> dict[str, object]:
    res = client.post(
        f"/projects/{pid}/baselines",
        json={
            "source_text": "원본",
            "requirements": [
                {
                    "external_id": "S-01",
                    "description": "slugify",
                    "acceptance_criteria": ["AC-S01.1"],
                    "weight": 2,
                }
            ],
        },
    )
    assert res.status_code == 201
    return res.json()


def test_baseline_roundtrip_and_immutability_via_api(client: TestClient, repo: Path) -> None:
    """AC-02.1, AC-02.2 (API 계층): 승인 전에는 수정 가능, 승인 후에는 409."""
    pid = register(client, str(repo)).json()["id"]
    b = _baseline(client, pid)
    assert (b["version"], b["status"]) == (1, "draft")
    assert client.get(f"/projects/{pid}/requirements").status_code == 404  # 승인 전

    assert client.post(f"/baselines/{b['id']}/approve").json()["status"] == "approved"
    reqs = client.get(f"/projects/{pid}/requirements").json()
    assert reqs["baseline_version"] == 1
    (r,) = reqs["requirements"]
    assert (r["external_id"], r["weight"], r["acceptance_criteria"]) == ("S-01", 2, ["AC-S01.1"])

    res = client.patch(f"/requirements/{r['id']}", json={"description": "몰래 수정"})
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "baseline_immutable"
    again = client.get(f"/projects/{pid}/requirements").json()["requirements"][0]
    assert again["description"] == "slugify"


def test_draft_requirement_can_be_patched(
    client: TestClient, repo: Path, sf: sessionmaker[Session]
) -> None:
    """승인 전(draft) 요구사항은 수정할 수 있다. 409가 '항상 거절'이 아님을 확인하는 반례."""
    from sqlalchemy import select

    from agentflow.persistence.schema import Requirement

    pid = register(client, str(repo)).json()["id"]
    b = _baseline(client, pid)
    with sf() as s:
        rid = s.scalars(select(Requirement.id).where(Requirement.baseline_id == b["id"])).one()
    res = client.patch(f"/requirements/{rid}", json={"description": "다듬은 설명"})
    assert res.status_code == 200
    with sf() as s:
        assert s.get_one(Requirement, rid).description == "다듬은 설명"


def test_approve_is_idempotent_and_superseded_is_conflict(client: TestClient, repo: Path) -> None:
    """중복 제어 요청은 멱등 (PRD §9.1). 대체된 기준선을 다시 승인하면 409."""
    pid = register(client, str(repo)).json()["id"]
    b1 = _baseline(client, pid)
    first = client.post(f"/baselines/{b1['id']}/approve").json()
    assert client.post(f"/baselines/{b1['id']}/approve").json() == first
    b2 = _baseline(client, pid)
    assert b2["version"] == 2
    client.post(f"/baselines/{b2['id']}/approve")
    res = client.post(f"/baselines/{b1['id']}/approve")
    assert res.status_code == 409
    assert client.get(f"/projects/{pid}/requirements").json()["baseline_version"] == 2


def test_progress_endpoint(client: TestClient, repo: Path) -> None:
    pid = register(client, str(repo)).json()["id"]
    assert client.get(f"/projects/{pid}/progress").status_code == 404
    b = _baseline(client, pid)
    client.post(f"/baselines/{b['id']}/approve")
    body = client.get(f"/projects/{pid}/progress").json()
    assert body["display"] == "0.0% (0/2)"


def test_server_binds_localhost_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """PRD §9.1: 기본 서버는 127.0.0.1에서만 접근 가능."""
    monkeypatch.delenv("AGENTFLOW_HOST", raising=False)
    assert DEFAULT_HOST == "127.0.0.1"
    assert server_host() == "127.0.0.1"
