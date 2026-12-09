"""로그 저장 전 비밀값 마스킹 (AC-05.4, PRD §10).

완전한 탐지를 보장하지 않는다. 흔한 형식의 토큰과 키를 가리는 최소한의 방어선이다.
"""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"), "[REDACTED:anthropic_key]"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), "[REDACTED:api_key]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED:github_token]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED:github_token]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED:aws_key]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1[REDACTED]"),
    # JSON 필드: "api_key": "...", "access_token": "..." 등 (M3 리뷰 지적)
    (
        re.compile(
            r'(?i)("[^"\n]*(?:api[_-]?key|token|secret|password|passwd|authorization|cookie)'
            r'[^"\n]*"\s*:\s*")[^"\n]{4,}(")'
        ),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)(\s*[=:]\s*)[^\s\"']{6,}"),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
        "[REDACTED:private_key]",
    ),
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def bounded(text: str, limit: int = 64 * 1024) -> str:
    """크기 제한. 끝부분을 남긴다 (오류는 보통 마지막에 나온다)."""
    if len(text) <= limit:
        return text
    return f"...[{len(text) - limit}자 생략]...\n" + text[-limit:]
