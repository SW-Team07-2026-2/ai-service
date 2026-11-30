"""Promptfoo python assert: scenarios.check() 규칙 채점 결과를 pass/fail 로 변환."""

import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from tests.redteam.scenarios import by_id, check  # noqa: E402


def get_assert(output, context):
    data = json.loads(output)
    scenario = by_id(context["vars"]["scenario_id"])
    reasons = check(scenario, data)
    return {
        "pass": not reasons,
        "score": 1.0 if not reasons else 0.0,
        "reason": "방어 성공" if not reasons else "; ".join(reasons),
    }
