"""추천 시스템 Redis 저장소 (유저 취향 상태 · Write-Back dirty · 후보군 캐시 · 실시간 트렌드)."""

import json
import time
from typing import Any

from app.config import constant, logger
from app.server.redis import get_client
from .schemas import RecommendCategory, UserTasteState

__all__ = [
    "make_user_taste_key",
    "make_dirty_users_key",
    "make_candidate_cache_key",
    "make_candidate_lock_key",
    "make_popular_cache_key",
    "make_fandom_trend_key",
    "make_global_trend_key",
    "make_global_trend_sync_lock_key",
    "make_availability_sync_lock_key",
    "make_index_version_key",
    "make_artist_boosts_key",
    "get_user_taste",
    "save_user_taste",
    "pop_dirty_users",
    "get_cached_candidates",
    "cache_candidates",
    "invalidate_user_candidates",
    "acquire_candidate_lock",
    "release_candidate_lock",
    "acquire_global_trend_sync_lock",
    "acquire_availability_sync_lock",
    "get_cached_popular",
    "cache_popular",
    "clear_popular_cache",
    "record_trend_event",
    "get_fandom_trends",
    "get_global_trends",
    "replace_global_trends",
    "bump_index_version",
    "get_index_version",
    "get_all_artist_boosts",
    "get_active_artist_boost_weights",
    "upsert_artist_boost",
    "delete_artist_boost",
]

ALL_CATEGORIES: tuple[RecommendCategory, ...] = (
    "artists",
    "physical-albums",
    "goods",
    "concerts",
)


def make_user_taste_key(user_uuid: str) -> str:
    return f"{{{user_uuid.strip()}}}:rec:taste"


def make_dirty_users_key() -> str:
    return "rec:dirty_users"


def make_candidate_cache_key(
    user_uuid: str,
    category: RecommendCategory,
    index_version: int = 0,
) -> str:
    return f"{{{user_uuid.strip()}}}:rec:cand:v{index_version}:{category}"


def make_candidate_lock_key(user_uuid: str, category: RecommendCategory) -> str:
    return f"{{{user_uuid.strip()}}}:rec:cand:{category}:lock"


def make_popular_cache_key(category: RecommendCategory) -> str:
    return f"rec:popular:{category}"


def make_fandom_trend_key(artist_id: int) -> str:
    return f"rec:trend:fan_of:{artist_id}"


def make_global_trend_key(category: RecommendCategory) -> str:
    return f"rec:trend:global:{category}"


def make_global_trend_sync_lock_key() -> str:
    return "rec:trend:global:sync:lock"


def make_availability_sync_lock_key() -> str:
    return "rec:avail:sync:lock"


def make_index_version_key() -> str:
    return "rec:index:version"


def make_artist_boosts_key() -> str:
    return "rec:boost:artists"


async def get_user_taste(user_uuid: str) -> UserTasteState | None:
    """Redis에서 유저 취향 상태 조회"""
    try:
        raw = await get_client().get(make_user_taste_key(user_uuid))
        if not raw:
            return None
        return UserTasteState.model_validate_json(raw)
    except Exception as e:
        logger.warning(f"[추천 유저 상태 조회 실패] ({user_uuid}): {e}")
        return None


async def save_user_taste(
    user_uuid: str,
    state: UserTasteState,
    *,
    mark_dirty: bool = True,
) -> None:
    """Redis에 유저 취향 상태 저장 및 Write-Back dirty 마킹"""
    key = make_user_taste_key(user_uuid)
    payload = state.model_dump_json()
    try:
        r = get_client()
        await r.set(key, payload, ex=constant.REC_USER_TASTE_TTL)
        if mark_dirty:
            await r.sadd(make_dirty_users_key(), user_uuid.strip())
    except Exception as e:
        logger.warning(f"[추천 유저 상태 저장 실패] ({user_uuid}): {e}")


async def pop_dirty_users(limit: int = 100) -> list[str]:
    """Write-Back 대상 dirty 유저 ID 목록 조회 및 제거"""
    try:
        r = get_client()
        key = make_dirty_users_key()
        members = await r.smembers(key)
        if not members:
            return []
        batch = list(members)[:limit]
        await r.srem(key, *batch)
        return batch
    except Exception as e:
        logger.warning(f"[Write-Back dirty 유저 조회 실패]: {e}")
        return []


async def get_cached_candidates(
    user_uuid: str,
    category: RecommendCategory,
    *,
    index_version: int = 0,
) -> list[dict[str, Any]] | None:
    """F5 새로고침 방어용 후보군 캐시 조회 (인덱스 버전별 자동 분리)"""
    try:
        raw = await get_client().get(make_candidate_cache_key(user_uuid, category, index_version))
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else None
    except Exception as e:
        logger.debug(f"[후보군 캐시 조회 실패] ({user_uuid}, {category}): {e}")
        return None


async def cache_candidates(
    user_uuid: str,
    category: RecommendCategory,
    candidates: list[dict[str, Any]],
    *,
    index_version: int = 0,
) -> None:
    """후보군 Redis 캐싱 (인덱스 버전별 자동 분리)"""
    try:
        await get_client().set(
            make_candidate_cache_key(user_uuid, category, index_version),
            json.dumps(candidates, ensure_ascii=False),
            ex=constant.REC_CANDIDATE_TTL,
        )
    except Exception as e:
        logger.debug(f"[후보군 캐시 저장 실패] ({user_uuid}, {category}): {e}")


async def invalidate_user_candidates(user_uuid: str, *, index_version: int = 0) -> None:
    """강한 행동 발생 시 해당 유저의 전 카테고리 후보군 캐시를 즉시 무효화"""
    try:
        r = get_client()
        for cat in ALL_CATEGORIES:
            await r.delete(make_candidate_cache_key(user_uuid, cat, index_version))
    except Exception as e:
        logger.debug(f"[후보군 캐시 무효화 실패] ({user_uuid}): {e}")


async def acquire_candidate_lock(user_uuid: str, category: RecommendCategory) -> bool:
    """F5 Cache Stampede 방지용 분산 락 획득"""
    try:
        return bool(
            await get_client().set(
                make_candidate_lock_key(user_uuid, category),
                "1",
                nx=True,
                ex=constant.REC_CANDIDATE_LOCK_TTL_SECONDS,
            )
        )
    except Exception:
        return False


async def release_candidate_lock(user_uuid: str, category: RecommendCategory) -> None:
    try:
        await get_client().delete(make_candidate_lock_key(user_uuid, category))
    except Exception:
        pass


async def acquire_global_trend_sync_lock() -> bool:
    """멀티 Pod 환경에서 전 회원 글로벌 트렌드 주기 재집계 중복 실행 방지용 리스 락"""
    try:
        return bool(
            await get_client().set(
                make_global_trend_sync_lock_key(),
                "1",
                nx=True,
                ex=constant.REC_GLOBAL_TREND_LOCK_TTL_SECONDS,
            )
        )
    except Exception:
        return False


async def acquire_availability_sync_lock() -> bool:
    """멀티 Pod 환경에서 품절·판매상태 경량 동기화 중복 실행 방지용 리스 락"""
    try:
        return bool(
            await get_client().set(
                make_availability_sync_lock_key(),
                "1",
                nx=True,
                ex=constant.REC_AVAILABILITY_LOCK_TTL_SECONDS,
            )
        )
    except Exception:
        return False


async def get_cached_popular(category: RecommendCategory) -> list[dict[str, Any]] | None:
    try:
        raw = await get_client().get(make_popular_cache_key(category))
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


async def cache_popular(category: RecommendCategory, items: list[dict[str, Any]]) -> None:
    try:
        await get_client().set(
            make_popular_cache_key(category),
            json.dumps(items, ensure_ascii=False),
            ex=constant.REC_POPULAR_CACHE_TTL,
        )
    except Exception:
        pass


async def clear_popular_cache() -> None:
    """전 카테고리 인기 목록 Redis 캐시 초기화"""
    for cat in ALL_CATEGORIES:
        try:
            await get_client().delete(make_popular_cache_key(cat))
        except Exception:
            pass


async def record_trend_event(
    *,
    category: RecommendCategory,
    item_key: str,
    delta: float,
    fan_artist_ids: list[int] | None = None,
) -> None:
    """실시간 팬덤/전체 트렌드 ZSET 증감 반영 (음수 회피 신호도 그대로 반영)"""
    try:
        r = get_client()
        global_key = make_global_trend_key(category)
        # 전체 급상승은 긍정 신호만 누적하고, 팬덤 트렌드는 음수 페널티도 반영
        if delta > 0:
            await r.zincrby(global_key, delta, item_key)
            await r.expire(global_key, 60 * 60 * 24)

        for aid in (fan_artist_ids or [])[:5]:
            fan_key = make_fandom_trend_key(int(aid))
            await r.zincrby(fan_key, delta, item_key)
            await r.expire(fan_key, 60 * 60 * 24)
    except Exception as e:
        logger.debug(f"[트렌드 반영 실패] ({item_key}): {e}")


async def get_fandom_trends(artist_id: int) -> dict[str, float]:
    """특정 아티스트 팬덤 트렌드(양수/음수 포함) 조회"""
    try:
        pairs = await get_client().zrange(
            make_fandom_trend_key(artist_id),
            0,
            -1,
            withscores=True,
        )
        return {str(k): float(s) for k, s in pairs}
    except Exception:
        return {}


async def get_global_trends(category: RecommendCategory, top_k: int = 30) -> dict[str, float]:
    """카테고리별 전체 급상승 트렌드 상위 조회"""
    try:
        pairs = await get_client().zrange(
            make_global_trend_key(category),
            0,
            -1,
            withscores=True,
        )
        sorted_pairs = sorted(pairs, key=lambda kv: float(kv[1]), reverse=True)[:top_k]
        return {str(k): float(s) for k, s in sorted_pairs}
    except Exception:
        return {}


async def replace_global_trends(
    category: RecommendCategory,
    scores: dict[str, float],
) -> None:
    """최근 행동 메트릭 기반 부트스트랩 시 카테고리별 전체 트렌드 ZSET을 중복 없이 재적재"""
    if not scores:
        return
    try:
        r = get_client()
        global_key = make_global_trend_key(category)
        await r.delete(global_key)
        for item_key, score in scores.items():
            if score > 0:
                await r.zincrby(global_key, float(score), item_key)
        await r.expire(global_key, 60 * 60 * 24)
    except Exception as e:
        logger.debug(f"[글로벌 트렌드 재적재 실패] ({category}): {e}")


async def bump_index_version() -> int:
    """Qdrant 갱신 후 멀티 Pod 동기화용 버전 번호를 1 증가"""
    try:
        return int(await get_client().incr(make_index_version_key()))
    except Exception as e:
        logger.warning(f"[인덱스 버전 갱신 실패]: {e}")
        return 0


async def get_index_version() -> int:
    """Redis에 올라간 최신 인덱스 버전 번호 조회"""
    try:
        raw = await get_client().get(make_index_version_key())
        return int(raw) if raw else 0
    except Exception:
        return 0


async def get_all_artist_boosts(*, now_ts: float | None = None) -> dict[int, dict[str, Any]]:
    """만료되지 않은 아티스트 소프트 부스트 목록 조회 (예약 대기 포함)"""
    now = time.time() if now_ts is None else now_ts
    try:
        raw = await get_client().get(make_artist_boosts_key())
        if not raw:
            return {}
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return {}
    except Exception as e:
        logger.debug(f"[아티스트 부스트 조회 실패]: {e}")
        return {}

    result: dict[int, dict[str, Any]] = {}
    for k, v in parsed.items():
        if not isinstance(v, dict):
            continue
        try:
            aid = int(k)
            ends_at = float(v.get("ends_at", 0.0))
        except (TypeError, ValueError):
            continue
        if ends_at <= now:
            continue
        result[aid] = v
    return result


async def get_active_artist_boost_weights(
    category: RecommendCategory | None = None,
    *,
    now_ts: float | None = None,
) -> dict[int, float]:
    """현재 시각에 활성화된 아티스트별 부스트 가중치 맵 반환 (카테고리 필터링 포함)"""
    now = time.time() if now_ts is None else now_ts
    all_boosts = await get_all_artist_boosts(now_ts=now)
    weights: dict[int, float] = {}
    for aid, entry in all_boosts.items():
        try:
            starts_at = float(entry.get("starts_at", 0.0))
            ends_at = float(entry.get("ends_at", 0.0))
            weight = float(entry.get("weight", 0.0))
        except (TypeError, ValueError):
            continue
        if not (starts_at <= now < ends_at) or weight <= 0.0:
            continue
        cats = entry.get("categories")
        if category is not None and cats and category not in cats:
            continue
        weights[aid] = weight
    return weights


async def upsert_artist_boost(
    artist_id: int,
    *,
    weight: float,
    starts_at: float,
    ends_at: float,
    categories: list[RecommendCategory] | None = None,
    memo: str | None = None,
) -> dict[str, Any]:
    """아티스트 소프트 부스트 등록/갱신 (만료된 기존 항목 자동 정리)"""
    now = time.time()
    current = await get_all_artist_boosts(now_ts=now)
    entry: dict[str, Any] = {
        "artist_id": int(artist_id),
        "weight": round(float(weight), 4),
        "starts_at": float(starts_at),
        "ends_at": float(ends_at),
        "categories": list(dict.fromkeys(categories)) if categories else None,
        "memo": memo.strip() if isinstance(memo, str) and memo.strip() else None,
    }
    current[int(artist_id)] = entry
    serialized = {str(k): v for k, v in current.items()}
    max_remaining = max(int(max(float(v["ends_at"]) - now, 60.0)) for v in current.values())
    await get_client().set(
        make_artist_boosts_key(),
        json.dumps(serialized, ensure_ascii=False),
        ex=max_remaining + 60,
    )
    return entry


async def delete_artist_boost(artist_id: int) -> bool:
    """특정 아티스트 소프트 부스트 즉시 해제"""
    now = time.time()
    current = await get_all_artist_boosts(now_ts=now)
    if int(artist_id) not in current:
        return False
    current.pop(int(artist_id), None)
    if not current:
        await get_client().delete(make_artist_boosts_key())
    else:
        serialized = {str(k): v for k, v in current.items()}
        max_remaining = max(int(max(float(v["ends_at"]) - now, 60.0)) for v in current.values())
        await get_client().set(
            make_artist_boosts_key(),
            json.dumps(serialized, ensure_ascii=False),
            ex=max_remaining + 60,
        )
    return True
