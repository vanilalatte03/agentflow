"""M0 툴체인 점검용 최소 테스트.

이 테스트는 기능 요구사항(AF-xx)의 증거가 아니다.
pytest가 패키지를 import할 수 있는지만 확인한다.
"""

import agentflow


def test_package_importable() -> None:
    assert agentflow.__version__ == "0.0.1"
