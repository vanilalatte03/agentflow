"""AgentAdapter 공통 계약 (PRD §3.3, AF-05).

어댑터는 CLI를 실행해 원문을 돌려줄 뿐이고, 그 원문이 올바른지는 validate_output()이
판단한다. 이렇게 나누면 어떤 어댑터든 같은 검증 경로를 지나게 되어
"이 어댑터만 파싱이 느슨하다"는 일이 생기지 않는다.
"""

from __future__ import annotations

import json
from typing import Protocol

from pydantic import BaseModel, ValidationError

from agentflow.domain.models import AgentRequest, AgentResult, AgentResultStatus


class AgentAdapter(Protocol):
    name: str

    async def run(self, request: AgentRequest) -> AgentResult: ...


class OutputValidationError(Exception):
    """에이전트 출력이 계약과 맞지 않음. 성공이 아니라 실행 오류로 다룬다 (AC-05.2)."""


def validate_output[M: BaseModel](result: AgentResult, model: type[M]) -> M:
    """AgentResult 원문을 JSON으로 파싱하고 model 스키마로 검증한다.

    실행 자체가 정상 종료가 아니거나, 원문이 없거나, JSON이 아니거나,
    스키마와 다르면 전부 OutputValidationError다.
    """
    if result.status is not AgentResultStatus.COMPLETED:
        raise OutputValidationError(f"실행이 정상 종료되지 않음: {result.status.value}")
    if result.raw_output is None or not result.raw_output.strip():
        raise OutputValidationError("출력이 비어 있음")
    try:
        data: object = json.loads(result.raw_output)
    except RecursionError as exc:
        # 깊게 중첩된 JSON은 디코더가 RecursionError를 던진다. 역할 단위 실패로 격리한다
        # (15회차 A, AC-07.3)
        raise OutputValidationError("JSON 파싱 실패: 중첩이 너무 깊음") from exc
    except ValueError as exc:
        # JSONDecodeError뿐 아니라 너무 긴 정수(int 자릿수 한도) 같은 ValueError도
        # 역할 단위 검증 실패로 바꾼다. 상대 리뷰를 취소하지 않기 위함 (12회차 B)
        msg = exc.msg if isinstance(exc, json.JSONDecodeError) else type(exc).__name__
        raise OutputValidationError(f"JSON 파싱 실패: {msg}") from exc
    del data  # JSON 문법만 먼저 확인한다
    try:
        # strict: "false" 같은 문자열을 bool로 바꾸는 느슨한 변환을 하지 않는다 (AC-07.3, 3회차 B)
        return model.model_validate_json(result.raw_output, strict=True)
    except ValidationError as exc:
        raise OutputValidationError(f"스키마 불일치: {exc.error_count()}개 오류") from exc
    except ValueError as exc:  # 검증기 밖에서 나는 값 오류도 실행 예외로 새지 않게 한다
        raise OutputValidationError(f"스키마 불일치: {type(exc).__name__}") from exc
