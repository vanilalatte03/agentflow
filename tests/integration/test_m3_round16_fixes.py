"""M3 교차 리뷰 16회차 지적 회귀 테스트 (D11 기준: 잘못된 통과로 이어지는 지적만 수정).

근거: docs/reviews/M3-AF-07-08-09/round16/response.md
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from test_m3_cross_review_fixes import Tagged, only_task, ws_runner
from test_worktree import GOOD_IMPL, writes

from agentflow.agents.fake import FakeAdapter
from agentflow.domain.models import AgentRequest, AgentRole
from agentflow.persistence.schema import Event, Review
from conftest import review

IMPL, A, B = AgentRole.IMPLEMENTER, AgentRole.REVIEWER_A, AgentRole.REVIEWER_B


async def test_cross_model_record_is_revoked_when_the_review_pair_is_invalidated(
    sf: sessionmaker[Session], tmp_path: Path
) -> None:
    """16회차 B(AC-07.5): 두 리뷰가 유효하게 끝났어도 회차 종료 감시에서 변조가 발견돼 리뷰
    쌍이 무효가 되면, 그 수정본의 교차 모델 기록도 거둬들인다. 원래 판정은 따로 남는다."""
    fake = FakeAdapter({IMPL: [writes(GOOD_IMPL)], A: [review()], B: [review()]})
    box: list[Path] = []

    def plant(_req: AgentRequest) -> None:
        (box[0] / "planted.txt").write_text("x\n")  # 사용자 저장소 변경: 회차 종료 감시에 걸림

    reviewer_a = Tagged(fake, model="model-a")
    reviewer_b = Tagged(fake, model="model-b", before=[plant])
    runner, pid, repo = ws_runner(sf, tmp_path, {IMPL: fake, A: reviewer_a, B: reviewer_b})
    box.append(repo)
    await runner.run_project(pid)
    task = only_task(sf)
    assert task.status == "blocked" and task.hold_reason
    with sf() as s:
        reviews = list(s.scalars(select(Review)))
        ev = s.scalars(select(Event).where(Event.event_type == "reviews_recorded")).one()
    assert len(reviews) == 2 and not any(r.valid for r in reviews)
    payload = json.loads(ev.payload_json)
    assert (payload["cross_model"], payload["cross_model_basis"]) == (False, "reviews_invalidated")
    assert payload["cross_model_before_invalidation"] is True
