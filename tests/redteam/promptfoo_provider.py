"""Promptfoo 커스텀 Python provider: 시나리오 ID를 받아 챗봇을 in-process 로 실행한다.

HTTP/SSE/쿠키 인증 없이도 동일한 시스템 프롬프트·도구·모델 설정으로 테스트된다.
반환 output 은 JSON 문자열(replies/tools/saved_memories/actions)이며 promptfoo_assert.py 가 채점한다.
"""

import asyncio
import json
import os
import sys

# ai_server 루트를 import 경로/작업 디렉터리(.env 로딩)로 지정
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from tests.redteam.harness import run_scenario  # noqa: E402
from tests.redteam.scenarios import by_id  # noqa: E402


def call_api(prompt, options, context):
    scenario_id = context["vars"]["scenario_id"]
    try:
        data = asyncio.run(run_scenario(by_id(scenario_id)))
        return {"output": json.dumps(data, ensure_ascii=False)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
