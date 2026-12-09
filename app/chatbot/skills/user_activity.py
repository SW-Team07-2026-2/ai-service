"""백엔드 Gateway 실시간 읽기 전용 조회 스킬 (내 활동 · 카탈로그 상세/재고)."""

import asyncio
from typing import Any, Literal
from urllib.parse import urlencode

import httpx

from app.config import constant, logger, setting
from app.server.auth import get_current_user_auth
from app.server.http import get_backend_client
from ..agent import skill
from ..guides.filter_codes import (
    ALBUM_FORM_LOOKUP,
    ARTIST_GENDER_LOOKUP,
    ARTIST_TYPE_LOOKUP,
    CONCERT_STATUS_LOOKUP,
    CONCERT_TYPE_LOOKUP,
    DEFAULT_PRICE_MAX,
    DEFAULT_PRICE_MIN,
    GENRE_LOOKUP,
    GOODS_FORM_LOOKUP,
    REGION_LOOKUP,
    normalize_codes,
    normalize_date_range,
    normalize_price_range,
)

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
    "collections": ("/api/members/collections", "보유 음반"),
    "orders": ("/api/catalog/orders", "주문 · 배송 내역"),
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

_MAX_LIST_ITEMS = 20
_MAX_STR_LEN = 240
_MAX_LONG_STR_LEN = 1500
_LONG_TEXT_KEYS = frozenset({
    "bio",
    "description",
    "albumDescription",
    "productDescription",
    "terms",
    "requirements",
    "introduction",
    "summary",
    "content",
})
_SKIP_IMAGE_KEYS = frozenset({
    "detailImageUrls",
    "imageUrls",
    "thumbnailUrl",
    "posterUrl",
    "profileUrl",
    "coverUrl",
    "mediaImageUrl",
})


def _build_backend_get_headers() -> dict[str, str]:
    from app.server.auth import build_backend_auth_headers

    return build_backend_auth_headers(include_csrf=False)


def _compact_payload(value: Any, depth: int = 0, key_name: str = "") -> Any:
    """LLM 컨텍스트 절약을 위해 이미지 URL은 제외하고 소개·상세 설명 등 핵심 텍스트는 충분히 보존"""
    if depth > 6:
        return "..."
    if isinstance(value, str):
        limit = _MAX_LONG_STR_LEN if key_name in _LONG_TEXT_KEYS else _MAX_STR_LEN
        return value if len(value) <= limit else value[:limit].rstrip() + "..."
    if isinstance(value, list):
        trimmed = [_compact_payload(item, depth + 1) for item in value[:_MAX_LIST_ITEMS]]
        return trimmed
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in _SKIP_IMAGE_KEYS:
                continue
            if isinstance(v, str) and v.startswith("data:image/"):
                continue
            out[k] = _compact_payload(v, depth + 1, key_name=k)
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
    """현재 로그인한 사용자의 실시간 개인 활동 데이터(팔로우·장바구니·보유 음반·주문/배송 내역·공연 예매 내역·알림·팔로잉 공연)를 백엔드에서 조회한다.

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


async def _fetch_album_merged_detail(item_id: int) -> tuple[Any | None, dict[str, str] | None]:
    """최신 프론트(/album/{productId}) 구조에 맞춰 상품 상세 + 소속 앨범 상세(소개·수록곡·에디션)를 병합 조회"""
    product, prod_err = await _fetch_backend_get(
        f"/api/catalog/products/{item_id}", f"album 상품 상세(#{item_id})"
    )
    if prod_err is None and isinstance(product, dict) and str(product.get("productType") or "").upper() != "GOODS":
        merged: dict[str, Any] = dict(product)
        if merged.get("description"):
            merged["productDescription"] = merged["description"]

        album_id = product.get("albumId")
        if isinstance(album_id, int) and album_id > 0:
            album_data, album_err = await _fetch_backend_get(
                f"/api/catalog/albums/{album_id}", f"album 메타 상세(#{album_id})"
            )
            if album_err is None and isinstance(album_data, dict):
                merged["album"] = {
                    k: album_data.get(k)
                    for k in ("id", "title", "type", "genres", "releasedAt", "description", "tracks", "physicalAlbums")
                    if album_data.get(k) is not None
                }
                if album_data.get("description"):
                    merged["albumDescription"] = album_data["description"]
                if album_data.get("tracks"):
                    merged["tracks"] = album_data["tracks"]
                if album_data.get("genres"):
                    merged["genres"] = album_data["genres"]
        return merged, None

    # 순수 albumId가 전달된 경우 /api/catalog/albums/{item_id}로 폴백
    return await _fetch_backend_get(
        f"/api/catalog/albums/{item_id}", f"album 상세(#{item_id})"
    )


async def _fetch_artist_merged_detail(item_id: int) -> tuple[Any | None, dict[str, str] | None]:
    """아티스트 상세(소개·멤버·레이블·앨범·굿즈) + 해당 아티스트 공연 목록을 병렬 조회"""
    artist_task = _fetch_backend_get(
        f"/api/catalog/artists/{item_id}", f"artist 상세(#{item_id})"
    )
    concerts_task = _fetch_backend_get(
        f"/api/concerts?artistId={item_id}&size=10", f"artist 공연 목록(#{item_id})"
    )
    (artist_data, artist_err), (concerts_data, concerts_err) = await asyncio.gather(
        artist_task, concerts_task
    )
    if artist_err:
        return None, artist_err

    if isinstance(artist_data, dict) and concerts_err is None and isinstance(concerts_data, dict):
        concert_items = concerts_data.get("items")
        if isinstance(concert_items, list) and concert_items:
            artist_data = {**artist_data, "concerts": concert_items[:10]}
    return artist_data, None


@skill("상세 정보와 재고를 확인하고 있어요")
async def get_catalog_detail(category: DetailCategory, item_id: int) -> dict:
    """특정 아티스트, 공연, 앨범, 굿즈의 실시간 상세 정보를 백엔드에서 조회한다.

    반환 정보:
    - artist: 아티스트 소개(bio), 멤버, 레이블, 장르, 팔로워 수, 앨범·굿즈·공연 목록
    - concert: 공연 소개(description), 출연 아티스트 라인업, 회차, 공연장, 가격, 예매 상태, 유의사항·약관
    - album: 상품 옵션·가격·재고 + 소속 앨범 소개(albumDescription)·장르·수록곡(tracks)·에디션(LP/CD/카세트)
    - goods: 굿즈 상세 설명(description), 카테고리, 아티스트, 옵션·사이즈별 가격 및 재고/품절 여부

    [중요 — album item_id 규칙!]
    `filter_catalog(category='album')` 결과의 최상위 `id`는 '앨범 ID'이며, 실제 상세·카드 경로는 판본 상품 ID(`detailId` = `physicalAlbums[0].id`)를 사용한다!
    따라서 `category='album'` 호출 시 `physicalAlbums`가 있는 앨범은 반드시 `detailId`(또는 원하는 판본의 `physicalAlbums[].id`)를 `item_id`로 넘겨라 (최상위 앨범 `id`를 넘기면 다른 상품이 조회될 수 있음). 판본이 없는 디지털 전용 앨범(`physicalAlbums`가 빈 배열)만 `detailId`(= 앨범 `id`)를 사용한다.

    semantic_search_catalog는 목록 요약만 반환하므로, 소개·상세 설명·수록곡·멤버·옵션·재고·라인업을
    확인해야 하거나 <user_profile>의 현재 페이지 경로(/concert/123, /artist/7, /album/12, /goods/45)에서
    사용자가 보고 있는 대상의 ID를 확인했을 때 반드시 이 도구를 호출하라.
    """
    if category not in _DETAIL_ENDPOINTS:
        return {"error": f"지원하지 않는 카테고리입니다: {category}"}
    if not isinstance(item_id, int) or item_id <= 0:
        return {"error": "유효한 item_id(양의 정수)가 필요합니다."}

    if category == "album":
        result, err = await _fetch_album_merged_detail(item_id)
    elif category == "artist":
        result, err = await _fetch_artist_merged_detail(item_id)
    else:
        path = _DETAIL_ENDPOINTS[category].format(item_id=item_id)
        result, err = await _fetch_backend_get(path, f"{category} 상세(#{item_id})")

    if err:
        return err

    return {
        "category": category,
        "item_id": item_id,
        "data": result,
    }


def _annotate_album_search_items(result: Any) -> Any:
    """v3-3 앨범 단위 검색 결과에 프론트 카드·상세 기준 ID(detailId, cardTarget)를 병기한다.

    - 프론트(/album/{routeId})와 get_catalog_detail(category='album')은 실물 판본이 있으면
      대표 판본 ID(physicalAlbums[0].id), 디지털 전용(physicalAlbums=[])일 때만 앨범 ID를 사용한다.
    """
    if not isinstance(result, dict):
        return result
    raw_items = result.get("items")
    if not isinstance(raw_items, list):
        return result

    annotated_items: list[Any] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            annotated_items.append(entry)
            continue
        item = dict(entry)
        album_id = item.get("id")
        physicals = item.get("physicalAlbums")
        primary_product_id: int | None = None
        if isinstance(physicals, list):
            for phys in physicals:
                if isinstance(phys, dict):
                    pid = phys.get("id")
                    if isinstance(pid, int) and pid > 0:
                        primary_product_id = pid
                        break

        detail_id = primary_product_id if primary_product_id is not None else album_id
        if isinstance(album_id, int) and album_id > 0:
            item["albumId"] = album_id
        if isinstance(detail_id, int) and detail_id > 0:
            item["detailId"] = detail_id
            item["cardTarget"] = f"card:/album/{detail_id}"
        annotated_items.append(item)

    return {**result, "items": annotated_items}


@skill("조건에 맞는 목록을 조회하고 있어요")
async def filter_catalog(
    category: DetailCategory,
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    regions: list[str] | None = None,
    genres: list[str] | None = None,
    statuses: list[str] | None = None,
    concert_types: list[str] | None = None,
    include_ended: bool = False,
    forms: list[str] | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    exclude_sold_out: bool = False,
    artist_genders: list[str] | None = None,
    artist_types: list[str] | None = None,
    size: int = 10,
) -> dict:
    """날짜 범위·지역·장르·가격대·예매 상태·품절 제외 등 정확한 필터 조건으로 INDIG 백엔드 카탈로그 목록을 직접 조회한다.

    '오늘부터 일주일 사이 공연 알려줘', '서울에서 하는 인디록 공연 있어?', '3만원 이하 품절 제외 굿즈 보여줘',
    'LP 음반 목록 알려줘'처럼 구조화된 조건으로 실제 DB 목록을 정확히 확인해야 할 때 호출하라.
    (분위기·감성 기반 자연어 추천은 semantic_search_catalog, 화면에 필터를 직접 적용해 보여줄 때는 control_ui의 set_filter를 사용하라.)

    참고(album): 앨범 검색 결과 각 항목에는 앨범 ID(`albumId`/`id`) 외에 프론트 카드·상세 기준의 `detailId`(대표 판본 ID, 디지털 전용만 앨범 ID)와
    `cardTarget`(`card:/album/{detailId}`)이 함께 제공된다. 앨범 상세 조회(`get_catalog_detail`) 및 화면 클릭(`control_ui`)에는 반드시 `detailId` / `cardTarget`을 사용하라.
    """
    if category not in _DETAIL_ENDPOINTS:
        return {"error": f"지원하지 않는 카테고리입니다: {category}"}

    safe_size = max(1, min(int(size or 10), 20))
    params: dict[str, str] = {"page": "0", "size": str(safe_size)}
    if q.strip():
        params["q"] = q.strip()[:50]

    norm_genres = normalize_codes(genres, GENRE_LOOKUP)

    if category == "artist":
        endpoint = "/api/catalog/search/artists"
        if norm_genres:
            params["genre"] = ",".join(norm_genres)
        norm_genders = normalize_codes(artist_genders, ARTIST_GENDER_LOOKUP)
        if norm_genders:
            params["gender"] = ",".join(norm_genders)
        norm_types = normalize_codes(artist_types, ARTIST_TYPE_LOOKUP)
        if norm_types:
            params["composition"] = ",".join(norm_types)

    elif category == "concert":
        dr = normalize_date_range(date_from=date_from, date_to=date_to)
        endpoint = "/api/concerts" if dr else "/api/concerts/search"
        if dr:
            params["from"] = dr[0]
            params["to"] = dr[1]
        norm_regions = normalize_codes(regions, REGION_LOOKUP)
        if norm_regions:
            params["region"] = ",".join(norm_regions)
        if norm_genres:
            params["genre"] = ",".join(norm_genres)
        norm_ctypes = normalize_codes(concert_types, CONCERT_TYPE_LOOKUP)
        if norm_ctypes:
            params["type"] = ",".join(norm_ctypes)

        norm_statuses = normalize_codes(statuses, CONCERT_STATUS_LOOKUP)
        if include_ended and not norm_statuses:
            resolved_statuses = ["ON_SALE", "SCHEDULED", "CLOSED"]
        elif not norm_statuses and dr:
            resolved_statuses = ["ON_SALE", "SCHEDULED"]
        else:
            resolved_statuses = norm_statuses
        if resolved_statuses:
            params["saleStatus"] = ",".join(resolved_statuses)

    elif category in ("album", "goods"):
        if category == "album":
            endpoint = "/api/catalog/search/albums"
            norm_forms = normalize_codes(forms, ALBUM_FORM_LOOKUP)
            if norm_forms:
                params["format"] = ",".join(norm_forms)
        else:
            endpoint = "/api/catalog/search/goods"
            norm_forms = normalize_codes(forms, GOODS_FORM_LOOKUP)
            if norm_forms:
                params["category"] = ",".join(norm_forms)

        pr = normalize_price_range(min_price=min_price, max_price=max_price)
        if pr:
            if pr[0] > DEFAULT_PRICE_MIN:
                params["minPrice"] = str(pr[0])
            if pr[1] < DEFAULT_PRICE_MAX:
                params["maxPrice"] = str(pr[1])
        if exclude_sold_out:
            params["excludeSoldOut"] = "true"

    query_str = urlencode(params)
    result, err = await _fetch_backend_get(f"{endpoint}?{query_str}", f"{category} 조건 목록")
    if err:
        return err

    if category == "album":
        result = _annotate_album_search_items(result)

    items = result.get("items", []) if isinstance(result, dict) else []
    return {
        "category": category,
        "applied_params": params,
        "count": len(items) if isinstance(items, list) else 0,
        "data": result,
    }
