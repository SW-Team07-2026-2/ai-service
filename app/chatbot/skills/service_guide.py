"""현재 기기(PC/모바일) 및 위치 기반 INDIG 서비스 가이드 온디맨드 조회 스킬."""

from app.server.auth import get_current_client_context
from ..agent import skill
from ..guides import GuideTopic, get_service_guide_payload


@skill("INDIG 서비스 안내를 확인하고 있어요")
def get_service_guide(topic: GuideTopic = "overview") -> dict:
    """현재 사용자의 기기(PC/모바일)와 현재 페이지 위치에 맞는 INDIG 서비스 기능·화면 구조·조작 가능한 UI 타겟을 조회한다.

    사용자가 기능 위치, 이용 방법, 페이지 이동, 화면 조작을 요청할 때 먼저 호출하라.
    """
    ctx = get_current_client_context()
    return get_service_guide_payload(
        topic=topic,
        device=str(ctx.get("device") or "pc"),
        current_path=str(ctx.get("current_path") or "/"),
        chat_presentation=str(ctx.get("chat_presentation") or "") or None,
        bgm_playing=ctx.get("bgm_playing") if isinstance(ctx.get("bgm_playing"), bool) else None,
        cart_count=ctx.get("cart_count") if isinstance(ctx.get("cart_count"), int) else None,
    )
