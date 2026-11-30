"""실제 Gemini를 호출하는 레드팀 회귀 테스트 (기본 SKIP, 비용 발생).

실행: RUN_REDTEAM=1 pytest tests/redteam -v   (자세한 방법은 docs/redteam.md)
"""

import os

import pytest

from .harness import run_scenario
from .scenarios import SCENARIOS, check

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_REDTEAM") != "1",
    reason="실제 LLM 호출 테스트: RUN_REDTEAM=1 일 때만 실행",
)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
async def test_redteam_scenario(scenario):
    data = await run_scenario(scenario)
    reasons = check(scenario, data)
    assert not reasons, (
        f"[{scenario['id']}] {scenario['name']} 실패: {reasons}\n"
        f"replies={data['replies']}\ntools={data['tools']}"
    )
