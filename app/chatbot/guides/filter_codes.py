"""카탈로그 필터 공식 Enum 코드 · 한국어 별칭 정규화 유틸리티.

프론트엔드 filterOptions.ts / catalogFeed.ts와 1:1 일치하는 코드를 유지한다.
AI가 한국어 라벨('서울', '인디록', '티셔츠')이나 영문 Enum('SEOUL', 'INDIE_ROCK', 'TSHIRT')
어느 쪽으로 전달해도 안전하게 공식 백엔드·프론트엔드 Enum 코드로 변환한다.
"""

from __future__ import annotations

import re
from typing import Any

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DEFAULT_PRICE_MIN = 0
DEFAULT_PRICE_MAX = 150_000


def _build_lookup(pairs: list[tuple[str, tuple[str, ...]]]) -> dict[str, str]:
    table: dict[str, str] = {}
    for code, aliases in pairs:
        table[code.upper()] = code
        table[code.lower().replace("_", "")] = code
        for alias in aliases:
            key = alias.strip().lower().replace(" ", "")
            if key:
                table[key] = code
    return table


GENRE_LOOKUP = _build_lookup([
    ("INDIE_ROCK", ("인디 록", "인디록", "록", "락", "인디락")),
    ("ALTERNATIVE", ("얼터너티브", "얼터너티브록")),
    ("GARAGE", ("개러지", "개러지록")),
    ("PUNK", ("펑크", "펑크록")),
    ("HARDCORE", ("하드코어",)),
    ("EMO", ("이모", "이모록")),
    ("METAL", ("메탈", "헤비메탈")),
    ("POST_ROCK", ("포스트 록", "포스트록")),
    ("SHOEGAZE", ("슈게이즈", "슈게이징")),
    ("PSYCHEDELIC", ("사이키델릭",)),
    ("INDIE_POP", ("인디 팝", "인디팝", "팝")),
    ("DREAM_POP", ("드림 팝", "드림팝")),
    ("SYNTH_POP", ("신스 팝", "신스팝")),
    ("CITY_POP", ("시티 팝", "시티팝")),
    ("FOLK", ("포크", "어쿠스틱")),
    ("ELECTRONIC", ("일렉트로닉", "일렉트로니카", "전자음악")),
    ("RNB_SOUL", ("r&b/소울", "알앤비", "소울", "r&b", "rnb")),
    ("HIPHOP", ("힙합", "랩")),
    ("JAZZ", ("재즈",)),
    ("BLUES", ("블루스",)),
    ("FUNK", ("펑크(funk)", "훵크")),
    ("SKA_REGGAE", ("스카/레게", "스카", "레게")),
    ("ETC", ("기타",)),
])

REGION_LOOKUP = _build_lookup([
    ("SEOUL", ("서울", "서울시", "서울특별시")),
    ("GYEONGGI", ("경기", "경기도")),
    ("INCHEON", ("인천", "인천시", "인천광역시")),
    ("GANGWON", ("강원", "강원도")),
    ("CHUNGBUK", ("충북", "충청북도")),
    ("CHUNGNAM", ("충남", "충청남도")),
    ("DAEJEON", ("대전", "대전시", "대전광역시")),
    ("SEJONG", ("세종", "세종시")),
    ("JEONBUK", ("전북", "전라북도")),
    ("JEONNAM", ("전남", "전라남도")),
    ("GWANGJU", ("광주", "광주시", "광주광역시")),
    ("GYEONGBUK", ("경북", "경상북도")),
    ("GYEONGNAM", ("경남", "경상남도")),
    ("BUSAN", ("부산", "부산시", "부산광역시")),
    ("DAEGU", ("대구", "대구시", "대구광역시")),
    ("ULSAN", ("울산", "울산시", "울산광역시")),
    ("JEJU", ("제주", "제주도", "제주특별자치도")),
])

CONCERT_STATUS_LOOKUP = _build_lookup([
    ("ON_SALE", ("판매중", "예매중", "예매가능")),
    ("SCHEDULED", ("판매전", "예매예정", "오픈예정")),
    ("CLOSED", ("판매종료", "종료", "마감", "종료된공연포함")),
])

CONCERT_TYPE_LOOKUP = _build_lookup([
    ("SOLO", ("단독", "단독공연")),
    ("FESTIVAL", ("페스티벌", "페스타")),
])

ALBUM_FORM_LOOKUP = _build_lookup([
    ("LP", ("lp", "바이닐", "엘피", "레코드")),
    ("CD", ("cd", "씨디")),
    ("CASSETTE", ("카세트", "카세트테이프", "테이프")),
])

GOODS_FORM_LOOKUP = _build_lookup([
    ("TSHIRT", ("티셔츠", "반팔", "티")),
    ("OUTER", ("아우터", "자켓", "재킷", "후드", "후디", "맨투맨")),
    ("KEYRING", ("키링", "열쇠고리")),
    ("PICK", ("피크", "기타피크")),
    ("MUFFLER", ("머플러", "목도리")),
    ("SCARF", ("스카프",)),
    ("BAG", ("가방", "에코백", "토트백")),
    ("HAT", ("모자", "볼캡", "비니")),
    ("ETC", ("기타",)),
])

ARTIST_GENDER_LOOKUP = _build_lookup([
    ("MALE", ("남자", "남성")),
    ("FEMALE", ("여자", "여성")),
    ("MIXED", ("혼성",)),
])

ARTIST_TYPE_LOOKUP = _build_lookup([
    ("SOLO", ("솔로", "개인", "1인")),
    ("GROUP", ("팀", "밴드", "그룹")),
])


FEED_MODE_LOOKUP = _build_lookup([
    ("recommend", ("추천", "추천순", "맞춤추천", "전체", "기본")),
    ("popular", ("인기", "인기순")),
    ("follow", ("팔로우", "팔로잉", "내팔로우")),
])


def normalize_codes(raw: Any, lookup: dict[str, str]) -> list[str]:
    """문자열 또는 문자열 리스트를 공식 Enum 코드 리스트(중복 제거)로 정규화"""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, (list, tuple, set)) else []
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        code = lookup.get(text.upper()) or lookup.get(text.lower().replace(" ", ""))
        if code and code not in result:
            result.append(code)
    return result


def normalize_date_str(raw: Any) -> str | None:
    text = str(raw or "").strip()
    return text if _DATE_RE.match(text) else None


def normalize_date_range(
    date_from: Any = None,
    date_to: Any = None,
    date_range: Any = None,
) -> list[str] | None:
    if isinstance(date_range, (list, tuple)) and len(date_range) == 2:
        date_from = date_range[0]
        date_to = date_range[1]
    d1 = normalize_date_str(date_from)
    d2 = normalize_date_str(date_to)
    if d1 and not d2:
        d2 = d1
    elif d2 and not d1:
        d1 = d2
    if not d1 or not d2:
        return None
    return [d1, d2] if d1 <= d2 else [d2, d1]


def normalize_price_range(
    min_price: Any = None,
    max_price: Any = None,
    price_range: Any = None,
) -> list[int] | None:
    if isinstance(price_range, (list, tuple)) and len(price_range) == 2:
        min_price = price_range[0]
        max_price = price_range[1]
    if min_price is None and max_price is None:
        return None
    try:
        lo = DEFAULT_PRICE_MIN if min_price is None else int(min_price)
        hi = DEFAULT_PRICE_MAX if max_price is None else int(max_price)
    except (TypeError, ValueError):
        return None
    lo = max(DEFAULT_PRICE_MIN, min(DEFAULT_PRICE_MAX, lo))
    hi = max(DEFAULT_PRICE_MIN, min(DEFAULT_PRICE_MAX, hi))
    if lo > hi:
        lo, hi = hi, lo
    if lo <= DEFAULT_PRICE_MIN and hi >= DEFAULT_PRICE_MAX:
        return None
    return [lo, hi]


def normalize_ui_filter_payload(category: str, raw: dict[str, Any]) -> dict[str, Any]:
    """control_ui의 set_filter 페이로드를 프론트 ContentFilterState 호환 구조로 정규화"""
    out: dict[str, Any] = {}

    if "reset" in raw:
        out["reset"] = bool(raw["reset"])

    q = str(raw.get("q") or raw.get("query") or "").strip()[:50]
    if q:
        out["q"] = q

    raw_feed = raw.get("feedMode") or raw.get("feed_mode")
    if raw_feed:
        fm_list = normalize_codes(raw_feed, FEED_MODE_LOOKUP)
        if fm_list:
            out["feedMode"] = fm_list[0]

    genres = normalize_codes(raw.get("genres") or raw.get("genre"), GENRE_LOOKUP)
    if genres:
        out["genres"] = genres

    if category == "artist":
        genders = normalize_codes(raw.get("artistGenders") or raw.get("genders"), ARTIST_GENDER_LOOKUP)
        if genders:
            out["artistGenders"] = genders
        types = normalize_codes(raw.get("artistTypes") or raw.get("compositions"), ARTIST_TYPE_LOOKUP)
        if types:
            out["artistTypes"] = types

    elif category == "concert":
        regions = normalize_codes(raw.get("regions") or raw.get("region"), REGION_LOOKUP)
        if regions:
            out["regions"] = regions
        statuses = normalize_codes(raw.get("statuses") or raw.get("saleStatuses"), CONCERT_STATUS_LOOKUP)
        if raw.get("includeEnded") or raw.get("include_ended"):
            if "CLOSED" not in statuses:
                statuses.append("CLOSED")
        if statuses:
            out["statuses"] = statuses
        ctypes = normalize_codes(raw.get("concertTypes") or raw.get("types"), CONCERT_TYPE_LOOKUP)
        if ctypes:
            out["concertTypes"] = ctypes
        dr = normalize_date_range(
            date_from=raw.get("dateFrom") or raw.get("date_from") or raw.get("from"),
            date_to=raw.get("dateTo") or raw.get("date_to") or raw.get("to"),
            date_range=raw.get("dateRange") or raw.get("date_range"),
        )
        if dr:
            out["dateRange"] = dr

    elif category in ("album", "goods"):
        lookup = ALBUM_FORM_LOOKUP if category == "album" else GOODS_FORM_LOOKUP
        forms = normalize_codes(raw.get("forms") or raw.get("categories") or raw.get("formats"), lookup)
        if forms:
            out["forms"] = forms
        pr = normalize_price_range(
            min_price=raw.get("minPrice") if "minPrice" in raw else raw.get("min_price"),
            max_price=raw.get("maxPrice") if "maxPrice" in raw else raw.get("max_price"),
            price_range=raw.get("priceRange") or raw.get("price_range"),
        )
        if pr:
            out["priceRange"] = pr
        if raw.get("excludeSoldOut") or raw.get("exclude_sold_out"):
            out["excludeSoldOut"] = True

    return out
