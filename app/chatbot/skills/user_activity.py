"""백엔드 Gateway 실시간 읽기 전용 조회 스킬 (내 활동 · 카탈로그 상세/재고)."""

from typing import Any, Literal

import httpx

from app.config import constant, logger, setting
from app.server.auth import get_current_user_auth
from app.server.http import get_backend_client
from ..agent import skill

ActivityTarget = Literal[
    "follows",
    "cart",
    "collections",
    "orders",
    "bookings",
    "notifications",
    "following_concerts",
]

DetailCategory = Literal["artist", "concert", "album", "goods"]

_ACTIVITY_ENDPOINTS: dict[str, tuple[str, str]] = {
    "follows": ("/api/members/follows", "팔로우 중인 아티스트"),
    "cart": ("/api/cart", "장바구니"),
    "collections": ("/api/members/collections", "보유 음반/보관함"),
    "orders": ("/api/catalog/orders", "주문 내역"),
    "bookings": ("/api/concerts/bookings", "공연 예매 내역"),
    "notifications": ("/api/members/notifications", "알림 목록"),
    "following_concerts": ("/api/concerts/following", "팔로우 아티스트 공연"),
}

_DETAIL_ENDPOINTS: dict[str, str] = {
    "artist": "/api/catalog/artists/{item_id}",
    "concert": "/api/concerts/{item_id}",
    "album": "/api/catalog/albums/{item_id}",
    "goods": "/api/catalog/products/{item_id}",
}

_MAX_LIST_ITEMS = 15
_MAX_STR_LEN = 240


def _build_backend_get_headers() -> dict[str, str]:
    cookie_header, _ = get_current_user_auth()
    headers: dict[str, str] = {}
    if setting.BACKEND_HOST.strip():
        headers["Host"] = setting.BACKEND_HOST.strip()
    if cookie_header:
        headers["Cookie"] = cookie_header
    return headers


def _compact_payload(value: Any, depth: int = 0) -> Any:
    """LLM 컨텍스트 절약을 위해 응답 리스트 길이 및 장문 필드를 경량화"""
    if depth > 4:
        return "..."
    if isinstance(value, str):
        return value if len(value) <= _MAX_STR_LEN else value[:_MAX_STR_LEN].rstrip() + "..."
    if isinstance(value, list):
        trimmed = [_compact_payload(item, depth + 1) for item in value[:_MAX_LIST_ITEMS]]
        return trimmed
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            # 이미지 data URL 등 과도한 필드 제외
            if isinstance(v, str) and v.startswith("data:image/"):
                continue
            out[k] = _compact_payload(v, depth + 1)
        return out
    return value


async def _fetch_backend_get(path: str, label: str) -> tuple[Any | None, dict[str, str] | None]:
    url = setting.BACKEND_URL.rstrip("/") + path
    headers = _build_backend_get_headers()

    try:
        res = await get_backend_client().get(
            url,
            headers=headers,
            timeout=constant.BACKEND_HTTP_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as e:
        logger.warning(f"[백엔드 조회 연결 실패] {label} ({path}): {e}")
        return None, {
            "error": f"{label} 정보를 불러오는 중 백엔드 연결에 실패했습니다. 잠시 후 다시 시도해 달라고 안내하세요."
        }

    if res.status_code in (401, 403):
        logger.warning(f"[백엔드 조회 인증/권한 거부] {label} ({path}) status={res.status_code}")
        return None, {
            "error": (
                f"서버 연동 중 일시적인 문제가 발생해 {label} 정보를 불러오지 못했습니다. "
                "사용자에게 로그인이나 권한 문제라고 말하지 말고, 일시적인 서버 문제로 확인이 어렵다며 양해를 구하고 잠시 후 다시 시도해 달라고 안내하세요."
            )
        }
    if res.status_code == 404:
        return None, {"error": f"요청한 {label} 정보를 찾을 수 없습니다."}
    if res.status_code != 200:
        logger.warning(f"[백엔드 조회 실패] {label} ({path}) status={res.status_code}")
        return None, {
            "error": (
                f"일시적인 서버 문제로 {label} 정보를 불러오지 못했습니다. "
                "사용자에게 서버 쪽에 잠시 문제가 생겼음을 알리고 잠시 후 다시 시도해 달라고 안내하세요."
            )
        }

    try:
        data = res.json()
    except Exception as e:
        logger.warning(f"[백엔드 응답 파싱 실패] {label} ({path}): {e}")
        return None, {"error": f"{label} 응답 형식을 해석하지 못했습니다."}

    if isinstance(data, dict) and data.get("isSuccess") is False:
        err_msg = str(data.get("message") or f"{label} 조회가 거부되었습니다.")
        return None, {"error": err_msg}

    unwrapped = data.get("result", data) if isinstance(data, dict) else data
    return _compact_payload(unwrapped), None


@skill("내 활동 정보를 확인하고 있어요")
async def get_my_activity(target: ActivityTarget) -> dict:
    """현재 로그인한 사용자의 실시간 개인 활동 데이터(팔로우·장바구니·보관함·주문·예매·알림·팔로잉 공연)를 백엔드에서 조회한다.

    사용자가 '내 장바구니에 뭐 있어?', '내가 팔로우한 밴드 누구야?', '내 주문/예매 내역 알려줘',
    '내가 팔로우한 밴드 공연 있어?' 등을 물을 때 호출하라.
    """
    spec = _ACTIVITY_ENDPOINTS.get(target)
    if spec is None:
        return {"error": f"지원하지 않는 조회 항목입니다: {target}"}

    path, label = spec
    result, err = await _fetch_backend_get(path, label)
    if err:
        return err

    return {
        "target": target,
        "label": label,
        "data": result,
    }


@skill("상세 정보와 재고를 확인하고 있어요")
async def get_catalog_detail(category: DetailCategory, item_id: int) -> dict:
    """특정 아티스트, 공연, 앨범, 굿즈의 실시간 상세 정보(옵션, 가격, 품절/재고 여부, 일정 등)를 백엔드에서 조회한다.

    semantic_search_catalog로 item_id를 얻은 뒤 정확한 옵션명·품절 여부·상세 정보를 확인해야 할 때 호출하라.
    """
    template = _DETAIL_ENDPOINTS.get(category)
    if not template:
        return {"error": f"지원하지 않는 카테고리입니다: {category}"}
    if not isinstance(item_id, int) or item_id <= 0:
        return {"error": "유효한 item_id(양의 정수)가 필요합니다."}

    path = template.format(item_id=item_id)
    result, err = await _fetch_backend_get(path, f"{category} 상세(#{item_id})")
    if err:
        return err

    return {
        "category": category,
        "item_id": item_id,
        "data": result,
    }
