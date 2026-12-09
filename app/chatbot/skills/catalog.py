"""INDIG 내부 카탈로그 시맨틱 검색 스킬."""

from typing import Literal

from app.recommender import service as recommender_service
from app.server.auth import get_current_user_uuid
from ..agent import skill


_TARGET_TYPE_TO_CARD_PREFIX: dict[str, str] = {
    "ARTIST": "artist",
    "CONCERT": "concert",
    "PHYSICAL_ALBUM": "album",
    "GOODS": "goods",
}


@skill("분위기에 맞는 인디 음악·공연을 찾고 있어요")
async def semantic_search_catalog(
    query: str,
    categories: list[Literal["artists", "physical-albums", "goods", "concerts"]] | None = None,
    size: int = 5,
) -> dict:
    """사용자의 기분·상황·분위기·장르 자연어 키워드로 INDIG 내 아티스트, 음반, 굿즈, 공연을 시맨틱 검색한다.

    주의: 반환 항목은 목록 카드 요약 정보이므로, 아티스트 소개(bio)·멤버·상세 설명·수록곡·옵션·가격·재고·공연 라인업/유의사항 등
    구체적인 상세 정보를 답해야 할 때는 반드시 item_id로 get_catalog_detail을 추가 호출하라.
    화면 카드 클릭 시에는 각 항목의 `card_target`(예: `card:/album/52`)을 그대로 사용하라.
    예: 사용자가 '기분 우울할 때 들을 만한 아티스트 추천해줘'라고 물으면
    query='우울, 회복, 안정, 비, 잔잔한', categories=['artists']로 호출하라.
    """
    user_uuid = get_current_user_uuid().strip() or None
    capped_size = max(1, min(int(size or 5), 10))
    res = await recommender_service.semantic_search(
        query=query,
        categories=categories,
        size=capped_size,
        user_uuid=user_uuid,
    )
    if not res.items:
        return {
            "items": [],
            "degraded": res.degraded,
            "message_for_ai": "INDIG 내부 카탈로그에서 조건에 맞는 항목을 찾지 못했다. 필요하면 웹 검색을 보조로 활용하거나 다른 키워드로 안내하라.",
        }
    return {
        "query": res.query,
        "degraded": res.degraded,
        "items": [
            {
                "item_id": it.item_id,
                "target_type": it.target_type,
                "card_target": f"card:/{_TARGET_TYPE_TO_CARD_PREFIX.get(it.target_type, 'artist')}/{it.item_id}",
                "score": it.score,
                "reason": it.reason_text,
                "data": it.data,
            }
            for it in res.items
        ],
    }
