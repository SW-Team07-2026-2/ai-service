"""
INDIG 서비스 구조 · 기기별(PC / Mobile) UX 가이드 및 UI 타겟 통합 레지스트리.
카테고리/도메인별 모듈(navigation, catalog, mypage, commerce)을 조합하여
get_service_guide 스킬과 control_ui 스킬에 일관된 명세를 공급한다.
"""

from typing import Any, Literal

from .catalog import CATALOG_GUIDE, CATALOG_TARGETS
from .commerce import CART_BOOKING_GUIDE, COMMERCE_TARGETS
from .mypage import MYPAGE_GUIDE, MYPAGE_TARGETS
from .navigation import (
    BGM_CHAT_GUIDE,
    DEVICE_NAVIGATION_GUIDE,
    NAVIGATION_TARGETS,
    OVERVIEW_GUIDE,
)

GuideTopic = Literal[
    "overview",
    "navigation",
    "catalog",
    "mypage",
    "cart_booking",
    "bgm_chat",
    "all",
]

UI_TARGETS: dict[str, dict[str, Any]] = {
    **NAVIGATION_TARGETS,
    **CATALOG_TARGETS,
    **MYPAGE_TARGETS,
    **COMMERCE_TARGETS,
}

ALLOWED_NAVIGATE_PATHS: tuple[str, ...] = (
    "/",
    "/artist",
    "/concert",
    "/album",
    "/goods",
    "/mypage",
    "/mypage/account",
    "/mypage/collection",
    "/mypage/order",
    "/mypage/ticket",
    "/mypage/address",
    "/cart",
    "/alert",
    "/terms",
)

_TOPIC_TEXTS: dict[str, str] = {
    "overview": OVERVIEW_GUIDE,
    "catalog": CATALOG_GUIDE,
    "mypage": MYPAGE_GUIDE,
    "cart_booking": CART_BOOKING_GUIDE,
    "bgm_chat": BGM_CHAT_GUIDE,
}


def get_targets_for_device(device: str, topic: GuideTopic = "all") -> list[dict[str, Any]]:
    """현재 기기와 토픽에 맞는 조작 가능한 data-ai-target 요약 목록 반환"""
    norm_device = "mobile" if str(device).lower() == "mobile" else "pc"
    include_all = topic in ("all", "overview")
    allowed_topics = {"navigation", topic} if not include_all else None

    return [
        {
            "target": target_id,
            "label": meta["label"],
            "actions": list(meta["actions"]),
            "safety": meta.get("safety", "safe"),
            "desc": meta["desc"],
        }
        for target_id, meta in UI_TARGETS.items()
        if norm_device in meta["devices"]
        and (allowed_topics is None or meta.get("topic") in allowed_topics)
    ]


def get_service_guide_payload(
    topic: GuideTopic = "overview",
    device: str = "pc",
    current_path: str = "/",
    chat_presentation: str | None = None,
    bgm_playing: bool | None = None,
    cart_count: int | None = None,
) -> dict[str, Any]:
    """현재 사용자 기기와 위치에 맞춘 서비스 가이드 및 조작 타겟 반환"""
    norm_device = "mobile" if str(device).lower() == "mobile" else "pc"
    resolved_path = current_path or "/"
    is_mobile_fullscreen = norm_device == "mobile" or chat_presentation == "fullscreen_pane"

    sections: dict[str, str] = {}
    if topic == "all":
        sections["navigation"] = DEVICE_NAVIGATION_GUIDE[norm_device]
        sections.update(_TOPIC_TEXTS)
    elif topic == "navigation":
        sections["navigation"] = DEVICE_NAVIGATION_GUIDE[norm_device]
    elif topic == "overview":
        sections["overview"] = OVERVIEW_GUIDE
        sections["navigation"] = DEVICE_NAVIGATION_GUIDE[norm_device]
    else:
        sections[topic] = _TOPIC_TEXTS.get(topic, OVERVIEW_GUIDE)
        sections["navigation"] = DEVICE_NAVIGATION_GUIDE[norm_device]

    if is_mobile_fullscreen:
        user_state: dict[str, Any] = {
            "device": norm_device,
            "current_screen": "딘디 챗봇 전용 전체 화면 (좌측 패널)",
            "background_main_path": resolved_path,
            "current_path": resolved_path,
            "screen_note": (
                f"모바일에서는 챗봇이 독립된 전체 화면 패널로 표시됩니다. "
                f"사용자가 현재 위치를 물으면 '지금은 딘디 챗봇 화면에 계시고, 닫고 돌아가면 {resolved_path} 화면'이라고 정확히 안내하세요."
            ),
        }
    else:
        user_state = {
            "device": norm_device,
            "current_screen": f"메인 화면({resolved_path}) + 우측 하단 챗봇 패널",
            "current_path": resolved_path,
        }
    if bgm_playing is not None:
        user_state["bgm_playing"] = bgm_playing
    if cart_count is not None:
        user_state["cart_count"] = cart_count

    return {
        "user_state": user_state,
        "guide": sections,
        "ui_targets": get_targets_for_device(norm_device, topic),
        "dynamic_targets": [
            "card:<키워드> (목록에서 해당 키워드 카드 클릭, 예: card:한로로 또는 card:first)",
            "chip:<라벨> (열린 필터 칩 또는 피드 탭 클릭, 예: chip:인디록, chip:서울, chip:인기)",
            "option:<라벨> (열린 드롭다운 옵션 클릭, 예: option:L, option:LP)",
        ],
        "navigate_paths": list(ALLOWED_NAVIGATE_PATHS),
    }


__all__ = [
    "ALLOWED_NAVIGATE_PATHS",
    "GuideTopic",
    "UI_TARGETS",
    "get_service_guide_payload",
    "get_targets_for_device",
]
