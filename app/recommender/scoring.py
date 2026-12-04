"""순수 CPU 스코어링 · v2 칩 필터 · 다양성 제어 · 리랭킹 모듈 (I/O 없음)."""

from datetime import datetime, timezone
import math
import random
import time
from typing import Any

import numpy as np

from app.config import constant, to_kst
from .embedding import l2_normalize
from .index import ItemIndex
from .schemas import (
    CATEGORY_TO_TARGET_TYPE,
    ItemRecord,
    ReasonType,
    RecommendCategory,
    RecommendedItem,
    SemanticSearchResponse,
    TargetType,
    UserTasteState,
)


def top_positive_artists(state: UserTasteState, limit: int = 3) -> list[int]:
    """유저 artist_affinity에서 양수 상위 아티스트 ID 목록 추출"""
    return [
        int(aid)
        for aid, val in sorted(
            state.artist_affinity.items(),
            key=lambda kv: kv[1],
            reverse=True,
        )[:limit]
        if val > 0
    ]


def time_decay_factor(updated_at: float, now_ts: float, half_life_hours: float = 72.0) -> float:
    if updated_at <= 0:
        return 1.0
    elapsed_hours = max(0.0, (now_ts - updated_at) / 3600.0)
    return 0.5 ** (elapsed_hours / half_life_hours)


def is_fresh(released_at: str | None, now_ts: float, days: int = 7) -> bool:
    if not released_at:
        return False
    try:
        text = released_at.strip()
        if len(text) == 10:
            dt = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        age_days = (now_ts - dt.timestamp()) / 86400.0
        return -30.0 <= age_days <= float(days)
    except ValueError:
        return False


def context_boost(rec: ItemRecord, state: UserTasteState | None) -> float:
    """시간대(심야/주말) 및 유저 선호 지역 맥락 가산점"""
    now_kst = to_kst()
    hour = now_kst.hour
    weekday = now_kst.weekday()  # 4=금, 5=토, 6=일
    boost = 0.0

    moods_set = set(rec.moods)
    if hour >= 23 or hour < 4:
        if moods_set & {"CALM", "DREAMY", "DARK", "WARM"} or rec.target_type == "PHYSICAL_ALBUM":
            boost += 0.08
    if weekday in (4, 5, 6):
        if rec.target_type == "CONCERT" or (moods_set & {"ENERGETIC", "BRIGHT", "GROOVY"}):
            boost += 0.08

    if state and rec.region and state.preferred_regions:
        reg_score = state.preferred_regions.get(rec.region, 0.0)
        if reg_score > 0:
            boost += min(0.10, 0.04 * math.log1p(reg_score))

    return boost


def genre_match_ratio(rec: ItemRecord, state: UserTasteState) -> float:
    """아이템 장르와 유저 genre_affinity의 정합성 (0.0 ~ 1.0)"""
    if not rec.genres or not state.genre_affinity:
        return 0.5
    max_aff = max((v for v in state.genre_affinity.values() if v > 0), default=0.0)
    if max_aff <= 0:
        return 0.5
    matched = max((state.genre_affinity.get(g, 0.0) for g in rec.genres), default=0.0)
    return max(0.0, min(1.0, matched / max_aff))


def artist_attribute_similarity(anchor: ItemRecord, candidate: ItemRecord) -> float:
    """두 아티스트의 성별(gender)과 팀 형태(composition) 일치도 (0.0 ~ 1.0).

    - 성별(0.5): 완전 일치 1.0, 한쪽이 MIXED이고 다른 쪽이 MALE/FEMALE이면 부분 일치 0.5
    - 팀 형태(0.5): SOLO/GROUP 일치 시 1.0
    """
    a_payload = anchor.payload or {}
    c_payload = candidate.payload or {}

    a_gender = str(a_payload.get("gender") or "").strip().upper()
    c_gender = str(c_payload.get("gender") or "").strip().upper()
    if a_gender and c_gender:
        if a_gender == c_gender:
            s_gender = 1.0
        elif "MIXED" in (a_gender, c_gender):
            s_gender = 0.5
        else:
            s_gender = 0.0
    else:
        s_gender = 0.0

    a_comp = str(a_payload.get("composition") or "").strip().upper()
    c_comp = str(c_payload.get("composition") or "").strip().upper()
    s_comp = 1.0 if (a_comp and c_comp and a_comp == c_comp) else 0.0

    return 0.5 * s_gender + 0.5 * s_comp


def artist_boost_score(rec: ItemRecord, artist_boosts: dict[int, float] | None) -> float:
    """아티스트 단위 소프트 부스트 가산점 (페스티벌 등 다중 아티스트 항목은 최댓값 적용)"""
    if not artist_boosts or not rec.is_active or not rec.artist_ids:
        return 0.0
    return max((artist_boosts.get(aid, 0.0) for aid in rec.artist_ids), default=0.0)


def apply_diversity_cap(
    scored: list[dict[str, Any]],
    *,
    sticky_keys: set[str],
    limit: int,
) -> list[dict[str, Any]]:
    """페이지 내 동일 아티스트 도배 방지 (Diversity Cap)"""
    selected: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    artist_counts: dict[int, int] = {}

    for entry in scored:
        aids: list[int] = entry.get("artist_ids") or []
        is_sticky = entry["item_key"] in sticky_keys
        cap = (
            constant.REC_MAX_STICKY_ARTIST_PER_PAGE
            if is_sticky
            else constant.REC_MAX_ARTIST_PER_PAGE
        )
        if aids and any(artist_counts.get(aid, 0) >= cap for aid in aids):
            overflow.append(entry)
            continue
        selected.append(entry)
        for aid in aids:
            artist_counts[aid] = artist_counts.get(aid, 0) + 1
        if len(selected) >= limit:
            break

    if len(selected) < limit and overflow:
        selected.extend(overflow[: limit - len(selected)])
    return selected


def deduplicate_album_entries(scored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """정렬된 PHYSICAL_ALBUM 후보에서 같은 albumId는 최고 점수 1건만 유지 (앨범 단위 1카드 보장)"""
    deduped: list[dict[str, Any]] = []
    seen_albums: set[Any] = set()
    for entry in scored:
        alb_id = (entry.get("data") or {}).get("albumId")
        dedup_key = alb_id if alb_id is not None else entry["item_key"]
        if dedup_key in seen_albums:
            continue
        seen_albums.add(dedup_key)
        deduped.append(entry)
    return deduped


def to_recommended_item(entry: dict[str, Any]) -> RecommendedItem:
    return RecommendedItem(
        item_id=int(entry["item_id"]),
        target_type=entry["target_type"],
        score=round(float(entry["score"]), 4),
        reason_type=entry["reason_type"],
        reason_text=entry.get("reason_text"),
        data=entry.get("data") or {},
    )


def pick_reason(
    rec: ItemRecord,
    *,
    s_taste: float,
    s_artist_aligned: float,
    s_fandom: float,
    s_global: float,
    s_fresh: float,
) -> tuple[ReasonType, str]:
    primary_artist = rec.artist_names[0] if rec.artist_names else ""
    components = [
        (
            "FAVORITE_ARTIST",
            s_artist_aligned * 0.20,
            f"자주 본 {primary_artist} 관련 추천" if primary_artist else "관심 아티스트 기반 추천",
        ),
        ("FANDOM_TREND", max(0.0, s_fandom) * 0.15, "비슷한 취향의 팬들이 요즘 많이 찾는 항목"),
        ("FRESH_RELEASE", s_fresh * 0.10, "새로 등록·발매된 따끈한 소식"),
        ("GLOBAL_HOT", s_global * 0.10, "지금 INDIG에서 급상승 중인 인기 항목"),
        ("TASTE_MATCH", max(0.0, s_taste) * 0.45, "취향에 잘 맞는 추천"),
    ]
    best = max(components, key=lambda x: x[1])
    return best[0], best[2]  # type: ignore[return-value]


def has_active_filters(filters: dict[str, Any] | None) -> bool:
    if not filters:
        return False
    return any(v is not None and v != [] and v != "" for v in filters.values())


def matches_filters(rec: ItemRecord, filters: dict[str, Any] | None) -> bool:
    """v2 API 명세서 0-7과 동일한 칩 필터 규칙 적용 (같은 칩 OR, 다른 칩 AND)"""
    if not filters:
        return True

    payload = rec.payload or {}

    # 품절 / 마감 필터 (명시적 필터가 있을 때만 제외, 미지정 시 하단 페널티로 노출)
    exclude_sold_out = filters.get("excludeSoldOut")
    sale_statuses: list[str] = filters.get("saleStatus") or []
    if rec.target_type in ("PHYSICAL_ALBUM", "GOODS"):
        if exclude_sold_out is True and payload.get("isDigitalOnly"):
            return False
        is_sold_out = bool(payload.get("soldOut", not rec.is_active))
        if exclude_sold_out is True and is_sold_out:
            return False
    elif rec.target_type == "CONCERT":
        status_val = str(payload.get("saleStatus") or ("ON_SALE" if rec.is_active else "CLOSED")).upper()
        if sale_statuses and status_val not in sale_statuses:
            return False

    # 장르 (공연/아티스트 공통: 같은 칩 OR)
    genres_filter: list[str] = filters.get("genre") or []
    if genres_filter:
        rec_genres = {str(g).upper() for g in (rec.genres or payload.get("genres") or [])}
        if not (rec_genres & set(genres_filter)):
            return False

    # 아티스트 성별 / 구성
    genders_filter: list[str] = filters.get("gender") or []
    if genders_filter:
        if str(payload.get("gender") or "").upper() not in genders_filter:
            return False

    comp_filter: list[str] = filters.get("composition") or []
    if comp_filter:
        if str(payload.get("composition") or "").upper() not in comp_filter:
            return False

    # 피지컬 앨범 형태 (LP | CD | CASSETTE)
    format_filter: list[str] = filters.get("format") or []
    if format_filter:
        if str(payload.get("format") or "").upper() not in format_filter:
            return False

    # 굿즈 카테고리 (TSHIRT | HAT | ...)
    goods_cat_filter: list[str] = filters.get("category") or []
    if goods_cat_filter:
        if str(payload.get("category") or "").upper() not in goods_cat_filter:
            return False

    # 가격대 (minPrice / maxPrice; maxPrice >= 150000 이면 상한 없음)
    min_price = filters.get("minPrice")
    max_price = filters.get("maxPrice")
    if min_price is not None or (max_price is not None and max_price < 150_000):
        item_price = payload.get("minPrice")
        if item_price is None:
            item_price = payload.get("price")
        if item_price is None:
            return False
        price_num = int(item_price)
        if min_price is not None and price_num < int(min_price):
            return False
        if max_price is not None and int(max_price) < 150_000 and price_num > int(max_price):
            return False

    # 공연 유형 (SOLO | FESTIVAL)
    type_filter: list[str] = filters.get("type") or []
    if type_filter:
        if str(payload.get("type") or "").upper() not in type_filter:
            return False

    # 공연 지역 (17개 Region)
    region_filter: list[str] = filters.get("region") or []
    if region_filter:
        venue = payload.get("venue") or {}
        if str(rec.region or venue.get("region") or "").upper() not in region_filter:
            return False

    # 공연 날짜 범위 (from / to: YYYY-MM-DD)
    from_date = filters.get("from")
    to_date = filters.get("to")
    if rec.target_type == "CONCERT" and (from_date or to_date):
        raw_start = payload.get("startsAt") or payload.get("startDate") or rec.released_at
        if not raw_start:
            return False
        concert_date = str(raw_start)[:10]
        if from_date and concert_date < str(from_date)[:10]:
            return False
        if to_date and concert_date > str(to_date)[:10]:
            return False

    return True


def score_personalized_candidates(
    idx: ItemIndex,
    category: RecommendCategory,
    state: UserTasteState,
    fandom_trends: dict[str, float],
    global_trends: dict[str, float],
    filters: dict[str, Any] | None = None,
    artist_boosts: dict[int, float] | None = None,
) -> list[dict[str, Any]]:
    """CPU-bound 후보군 추출 + v2 칩 필터 + 리랭킹 (asyncio.to_thread로 호출)"""
    target_type: TargetType = CATEGORY_TO_TARGET_TYPE[category]  # type: ignore[assignment]
    now_ts = time.time()
    disliked = set(state.disliked_items)
    purchased = set(state.purchased_items)
    seen_fresh = set(state.seen_fresh_items)
    has_filters = has_active_filters(filters)

    candidate_keys: set[str] = set()
    taste_scores: dict[str, float] = {}

    if has_filters:
        for rec in idx.all_records:
            if (
                rec.target_type == target_type
                and rec.item_key not in disliked
                and matches_filters(rec, filters)
            ):
                candidate_keys.add(rec.item_key)
    else:
        # 1. 유저 벡터 기반 Top-50
        if state.vector and len(state.vector) == constant.REC_EMBED_DIM:
            for key, sim in idx.search(
                state.vector,
                target_type=target_type,
                top_k=constant.REC_CANDIDATE_POOL_SIZE,
                exclude_keys=disliked,
                active_only=True,
            ):
                candidate_keys.add(key)
                taste_scores[key] = sim

        # 2. 크로스 카테고리 전이: 상위 artist_affinity Top-5 아티스트의 해당 카테고리 아이템
        for aid in top_positive_artists(state, limit=5):
            for rec in idx.get_items_by_artist(aid, target_types={target_type}, active_only=True):
                if rec.item_key not in disliked:
                    candidate_keys.add(rec.item_key)

        # 3. 팬덤 실시간 트렌드 + 글로벌 급상승 + 전체 활성 아이템 보강 (무한 스크롤 페이지네이션 지원)
        for key in list(fandom_trends.keys())[:15] + list(global_trends.keys())[:15]:
            rec = idx.get_item_meta(key)
            if rec and rec.is_active and rec.target_type == target_type and key not in disliked:
                candidate_keys.add(key)

        for rec in idx.all_records:
            if rec.target_type == target_type and rec.item_key not in disliked:
                candidate_keys.add(rec.item_key)

    if not candidate_keys:
        return []

    max_artist_aff = max((v for v in state.artist_affinity.values() if v > 0), default=1.0)
    max_global = max((v for v in global_trends.values() if v > 0), default=1.0)

    u_vec = (
        l2_normalize(np.asarray(state.vector, dtype=np.float32))
        if state.vector and len(state.vector) == constant.REC_EMBED_DIM
        else None
    )

    scored: list[dict[str, Any]] = []
    for key in candidate_keys:
        rec = idx.get_item_meta(key)
        if rec is None or key in disliked:
            continue
        if rec.target_type == "CONCERT" and key in purchased:
            continue

        if key in taste_scores:
            s_taste = taste_scores[key]
        elif u_vec is not None:
            r_vec = idx.get_rec_vector(key)
            s_taste = float(np.dot(r_vec, u_vec)) if r_vec is not None else 0.0
        else:
            s_taste = 0.0

        raw_aff = max((state.artist_affinity.get(str(aid), 0.0) for aid in rec.artist_ids), default=0.0)
        s_artist_aff = max(0.0, raw_aff / max_artist_aff) if max_artist_aff > 0 else 0.0
        s_artist_aligned = s_artist_aff * (0.4 + 0.6 * genre_match_ratio(rec, state))

        raw_fan = fandom_trends.get(key, 0.0)
        raw_glob = global_trends.get(key, 0.0)
        if raw_fan < 0:
            s_fandom_lift = max(-1.0, raw_fan / (abs(raw_fan) + 3.0))
        elif raw_fan > 0:
            s_fandom_lift = min(1.0, raw_fan / (max(0.0, raw_glob) + 1.0))
        else:
            s_fandom_lift = 0.0

        s_global_hot = min(1.0, max(0.0, raw_glob) / max_global) if raw_glob > 0 else 0.0
        s_fresh = 1.0 if (is_fresh(rec.released_at, now_ts) and key not in seen_fresh) else 0.0
        s_context = context_boost(rec, state)

        revisits = state.revisit_counts.get(key, 0)
        impressions = state.impression_counts.get(key, 0)
        if revisits >= 1:
            s_fatigue_or_sticky = min(0.35, 0.10 * math.log1p(revisits))
        elif impressions >= 2:
            s_fatigue_or_sticky = -min(0.60, 0.18 * (impressions - 1))
        else:
            s_fatigue_or_sticky = 0.0

        # 품절/마감 항목은 숨기지 않고 하단으로 자연스럽게 배치
        inactive_penalty = -0.80 if not rec.is_active else 0.0
        s_boost = artist_boost_score(rec, artist_boosts)

        total_score = (
            0.45 * s_taste
            + 0.20 * s_artist_aligned
            + 0.15 * s_fandom_lift
            + 0.10 * s_global_hot
            + 0.10 * s_fresh
            + s_context
            + s_fatigue_or_sticky
            + s_boost
            + inactive_penalty
        )

        reason_type, reason_text = pick_reason(
            rec,
            s_taste=s_taste,
            s_artist_aligned=s_artist_aligned,
            s_fandom=s_fandom_lift,
            s_global=s_global_hot,
            s_fresh=s_fresh,
        )

        scored.append(
            {
                "item_key": key,
                "item_id": rec.item_id,
                "target_type": rec.target_type,
                "artist_ids": rec.artist_ids,
                "score": total_score,
                "fandom_lift": s_fandom_lift,
                "global_hot": s_global_hot,
                "reason_type": reason_type,
                "reason_text": reason_text,
                "data": rec.payload,
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    if target_type == "PHYSICAL_ALBUM":
        scored = deduplicate_album_entries(scored)
    return scored


def inject_global_hot_slots(
    ordered_pool: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    *,
    page_size: int = 20,
    slots: tuple[int, ...] = (4, 11),
) -> list[dict[str, Any]]:
    """첫 페이지(page_size) 내 글로벌 급상승 전용 슬롯 1~2칸 보장 (중복·누락 없이 위치 이동)"""
    hot_candidates = [
        x
        for x in pool
        if x.get("global_hot", 0.0) >= 0.4 and x.get("fandom_lift", 0.0) >= -0.1
    ]
    hot_candidates.sort(key=lambda x: x.get("global_hot", 0.0), reverse=True)
    if not hot_candidates:
        return ordered_pool

    result = list(ordered_pool)
    first_page_keys = {x["item_key"] for x in result[:page_size]}
    for slot_idx in slots:
        if slot_idx >= len(result) or slot_idx >= page_size:
            break
        pick = next((h for h in hot_candidates if h["item_key"] not in first_page_keys), None)
        if pick is None:
            break
        pick_key = pick["item_key"]
        existing_idx = next(
            (i for i, item in enumerate(result) if item["item_key"] == pick_key),
            None,
        )
        if existing_idx is not None:
            result.pop(existing_idx)
        entry = dict(pick)
        entry["reason_type"] = "GLOBAL_HOT"
        entry["reason_text"] = "지금 INDIG에서 급상승 중인 인기 항목"
        result.insert(slot_idx, entry)
        first_page_keys = {x["item_key"] for x in result[:page_size]}
    return result


def build_ordered_refresh_pool(
    pool: list[dict[str, Any]],
    *,
    sticky_keys: set[str],
    page_size: int = 20,
) -> list[dict[str, Any]]:
    """F5 새로고침 시 Sticky 아이템은 유지하고 전체 풀을 일관된 순서로 정렬 (페이지 간 중복 방지)"""
    sticky = [x for x in pool if x["item_key"] in sticky_keys]
    others = [x for x in pool if x["item_key"] not in sticky_keys]

    jittered = [(x["score"] + random.uniform(-0.12, 0.12), x) for x in others]
    jittered.sort(key=lambda pair: pair[0], reverse=True)
    merged = sticky + [x for _, x in jittered]
    capped = apply_diversity_cap(merged, sticky_keys=sticky_keys, limit=len(merged))
    return inject_global_hot_slots(capped, pool, page_size=page_size)


def sample_refresh_page(
    pool: list[dict[str, Any]],
    *,
    sticky_keys: set[str],
    size: int,
) -> list[dict[str, Any]]:
    """F5 새로고침 시 첫 페이지(size)만 반환하는 호환 래퍼"""
    return build_ordered_refresh_pool(pool, sticky_keys=sticky_keys, page_size=size)[:size]


def keyword_fallback_search(
    idx: ItemIndex,
    query: str,
    target_types: set[TargetType] | None,
    size: int,
) -> SemanticSearchResponse:
    tokens = [t for t in query.replace(",", " ").lower().split() if t]
    scored: list[RecommendedItem] = []
    for rec in idx.all_records:
        if not rec.is_active:
            continue
        if target_types and rec.target_type not in target_types:
            continue
        haystack = rec.text_doc.lower()
        hits = sum(1 for tok in tokens if tok in haystack)
        if hits > 0:
            scored.append(
                RecommendedItem(
                    item_id=rec.item_id,
                    target_type=rec.target_type,
                    score=round(hits / max(len(tokens), 1), 4),
                    reason_type="SEMANTIC_MATCH",
                    reason_text=f"'{query}' 키워드 일치",
                    data=rec.payload,
                )
            )
    scored.sort(key=lambda x: x.score, reverse=True)
    return SemanticSearchResponse(query=query, items=scored[:size], degraded=True)
