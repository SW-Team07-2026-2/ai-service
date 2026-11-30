"""Exa 기반 실시간 인터넷 검색 스킬."""

import re

from exa_py import AsyncExa

from app.config import logger, setting
from ..agent import skill

_exa: AsyncExa | None = None


def get_exa_client() -> AsyncExa:
    """Exa 웹 검색 클라이언트 지연 초기화"""
    global _exa
    if _exa is None:
        _exa = AsyncExa(setting.EXA_API_KEY)
    return _exa


@skill("인터넷 검색 중")
async def web_search(query: str) -> dict:
    """query를 이용하여 인터넷 검색한다."""
    try:
        result = await get_exa_client().search(
            query,
            num_results=5,
            output_schema={"type": "text"},
            stream=False,
            system_prompt="한국 연예계(가수, 아이돌, 밴드, 노래) 관련 주제에 대해 중점적으로 답한다. 공식 발표나 신뢰할 수 있는 매체를 우선하고, 루머나 확인되지 않은 내용은 사실처럼 쓰지 않는다. 날짜가 중요한 정보는 기준 시점을 함께 밝힌다.",
            type="auto",
            user_location="KR",
            contents={
                "text": {
                    "max_characters": 300,
                    "verbosity": "full",
                },
                "highlights": {
                    "max_characters": 300,
                },
                "max_age_hours": 168,
            },
        )

        output_content = re.compile(r"\s*\[[0-9]\]").sub("", result.output.content).strip()
        grounding = getattr(result.output, "grounding", None) or []
        confidence = grounding[0].confidence if grounding else None

    except Exception as e:
        logger.warning(f"[웹 검색 오류] query={query}: {e}")
        return {
            "message_for_ai": "웹 검색 도중 에러가 발생하였다. 몇번 더 시도해보고 그래도 안되면 현재 웹 검색 기능에 문제가 있음을 알리고 기존 지식을 활용하여 친절히 답하라.",
        }

    response: dict = {"result": output_content}
    if confidence is not None:
        response["confidence"] = confidence
    return response
