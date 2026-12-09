"""에이전트 입출력 계약 (PRD §3.3, §7).

외부(LLM/CLI)에서 들어오는 출력은 전부 이 모델로 검증한 뒤에만 사용한다.
`extra="forbid"`로 예상하지 못한 필드도 오류로 본다.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AgentRole(StrEnum):
    PLANNER = "planner"
    IMPLEMENTER = "implementer"
    REVIEWER_A = "reviewer_a"
    REVIEWER_B = "reviewer_b"


REVIEWER_ROLES: tuple[AgentRole, AgentRole] = (AgentRole.REVIEWER_A, AgentRole.REVIEWER_B)


class Severity(StrEnum):
    BLOCKER = "blocker"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


BLOCKING_SEVERITIES: frozenset[Severity] = frozenset({Severity.BLOCKER, Severity.HIGH})


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105  # nosec B105 (비밀번호가 아니라 리뷰 판정 값)
    CHANGES_REQUESTED = "changes_requested"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Finding(_Strict):
    severity: Severity
    requirement_id: str | None = None
    file: str | None = None
    line: int | None = None
    description: str = Field(min_length=1)
    evidence: str | None = None
    suggested_test: str | None = None
    violates_acceptance_criteria: bool = False
    """수용 기준 위반이면 심각도와 무관하게 차단한다 (PRD §7)."""


class ReviewOutput(_Strict):
    role: AgentRole
    task_id: str
    commit_sha: str = Field(min_length=1)
    verdict: Verdict
    findings: list[Finding] = Field(default_factory=lambda: list[Finding]())


class ImplementationOutput(_Strict):
    task_id: str
    commit_sha: str | None = None
    """에이전트가 보고한 SHA. 작업 공간(worktree)을 쓸 때는 무시하고
    오케스트레이터가 만든 스냅샷 SHA를 쓴다 (ADR-0009)."""
    summary: str
    changed_files: list[str] = Field(default_factory=lambda: list[str]())


class AgentRequest(_Strict):
    run_id: int
    task_id: str
    role: AgentRole
    prompt: str
    allowed_paths: list[str] = Field(default_factory=lambda: list[str]())
    readonly_refs: list[str] = Field(default_factory=lambda: list[str]())
    output_schema: dict[str, Any]
    timeout_sec: float = 1200.0
    model: str | None = None
    workdir: str | None = None
    """에이전트를 실행할 디렉터리 (구현: 작업 worktree)."""
    defer_log: bool = False
    """참이면 로그를 디스크에 쓰지 않고 결과의 log_text로 돌려준다. 리뷰 회차가 끝나기 전에
    상대 리뷰어가 이 리뷰 출력을 읽지 못하게 하기 위함이다 (D9 Q1, AC-07.2)."""


class AgentResultStatus(StrEnum):
    COMPLETED = "completed"
    """프로세스가 정상 종료했다. 출력이 올바른지는 아직 모른다."""
    ERROR = "error"
    """일시적일 수 있는 실행 오류 (비정상 종료, 타임아웃 등)."""
    BLOCKED = "blocked"
    """인증 만료, 한도 초과, CLI 미설치 등 재시도로 해결되지 않는 문제 (AC-05.5)."""


class AgentResult(_Strict):
    status: AgentResultStatus
    raw_output: str | None
    """CLI가 돌려준 원문. 파싱은 validate_output()에서 한다."""
    exit_code: int | None = None
    error: str | None = None
    duration_ms: int = 0
    adapter: str
    model: str | None = None
    cli_version: str | None = None
    usage: dict[str, Any] | None = None
    log_path: str | None = None
    log_text: str | None = None
    """defer_log 요청일 때 아직 쓰지 않은 로그 본문 (마스킹, 크기 제한 적용됨)."""
    is_fake: bool
    """FakeAdapter 결과 여부. 보고서와 대시보드에서 실제 실행과 구분하는 데 쓴다 (AC-05.3)."""
