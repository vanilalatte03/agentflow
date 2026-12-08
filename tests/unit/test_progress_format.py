"""진행률 표시. AC-13.3: 반올림 때문에 100%가 먼저 나오지 않는다."""

from __future__ import annotations

import pytest

from agentflow.reporting.progress import floor_percent_display


@pytest.mark.parametrize(
    ("num", "den", "expected"),
    [
        (0, 15, "0.0%"),
        (9, 15, "60.0%"),
        (1, 3, "33.3%"),
        (2, 3, "66.6%"),  # 반올림이면 66.7
        (199, 200, "99.5%"),
        (1999, 2000, "99.9%"),  # 반올림이면 100.0
        (9999, 10000, "99.9%"),
        (15, 15, "100.0%"),
    ],
)
def test_floor_display(num: int, den: int, expected: str) -> None:
    assert floor_percent_display(num, den) == expected


def test_hundred_only_when_all_verified() -> None:
    for den in range(1, 500):
        for num in range(den):
            assert floor_percent_display(num, den) != "100.0%"
