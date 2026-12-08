"""S-01 수용 테스트. 구현 에이전트는 이 파일을 바꿀 수 없다 (허용 경로 밖)."""

import pytest

from textkit.slug import slugify


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hello World", "hello-world"),
        ("  Hello,   World!!  ", "hello-world"),
        ("AgentFlow v2", "agentflow-v2"),
        ("한글 제목 테스트", "한글-제목-테스트"),
        ("숏폼 #1 -- 하이라이트", "숏폼-1-하이라이트"),
        ("---", ""),
        ("", ""),
        ("a_b.c", "a-b-c"),
    ],
)
def test_slugify(text: str, expected: str) -> None:
    assert slugify(text) == expected
