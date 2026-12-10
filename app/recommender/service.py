"""개인화 추천 · 인기 · 특수추천 · 시맨틱 검색 · 실시간 피드백 오케스트레이션 서비스."""

import asyncio
from datetime import datetime
import math
import time
from typing import Any

import numpy as np

from app.config import KST, constant, logger, setting, to_kst
from app.server import redis as server_redis
from . import ingest_client, qdrant_store, store
from .catalog_sync import (
    refresh_single_item_availability,
    sync_availability_to_index,
    sync_catalog_to_index,
    upsert_single_item_from_backend,
)
from .embedding import embed_query, l2_normalize
from .index import get_item_index
from .schemas import (
    ArtistBoostInfo,
    ArtistBoostRequest,
    CATEGORY_TO_TARGET_TYPE,
    FeedbackRequest,
    ReasonType,
    RecommendCategory,
    RecommendationPage,
    RecommendedItem,
    SemanticSearchResponse,
    TARGET_TYPE_TO_CATEGORY,
    TargetType,
)
from .scoring import (
    apply_diversity_cap,
    artist_attribute_similarity,
    artist_boost_score,
    build_ordered_refresh_pool,
    deduplicate_album_entries,
    has_active_filters,
    is_fresh,
    keyword_fallback_search,
    matches_filters,
    score_personalized_candidates,
    to_recommended_item,
    top_positive_artists,
)
from .taste import (
    CACHE_INVALIDATING_METRICS,
    DWELL_BOUNCE_THRESHOLD_MS,
    DWELL_DEEP_THRESHOLD_MS,
    METRIC_WEIGHTS,
    REVISIT_METRICS,
    apply_feedback_to_user,
    load_or_init_user_taste,
    load_user_vector,
    resolve_metric_weight,
)
from .trainer import train_numpy_bpr

__all__ = [
    "startup",
    "shutdown",
    "get_status",
    "get_admin_status",
    "get_recommendations",
    "get_popular",
    "get_similar_items",
    "get_onboarding_similar",
    "semantic_search",
    "apply_feedback",
    "sync_catalog_items",
    "upsert_item_from_backend",
    "remove_item_from_index",
    "reload_artifact",
    "train_recommender_index",
    "clear_popular_cache",
    "set_artist_boost",
    "list_artist_boosts",
    "remove_artist_boost",
    "flush_dirty_user_embeddings",
    "matches_filters",
    "METRIC_WEIGHTS",
    "REVISIT_METRICS",
    "CACHE_INVALIDATING_METRICS",
    "DWELL_BOUNCE_THRESHOLD_MS",
    "DWELL_DEEP_THRESHOLD_MS",
    "METRICS_REFRESH_INTERVAL_SECONDS",
    "resolve_metric_weight",
]

_scheduler_tasks: list[asyncio.Task] = []
_last_synced_at: float | None = None
_last_writeback_at: float | None = None
_last_sync_error: str | None = None
_last_version_check_at: float = 0.0
_VERSION_CHECK_INTERVAL_SECONDS: float = 5.0

# 백엔드 /ingest/members/{userId}/metrics 주기적 재동기화 간격 (초)
METRICS_REFRESH_INTERVAL_SECONDS: float = 15.0


def is_ready() -> bool:
    """추천 인덱스가 필수 데이터를 정상 보유하고 서빙 가능한 상태인지 여부"""
    return get_item_index().is_ready


async def is_redis_available() -> bool:
    """Redis 저장소 연결 가능 여부 (로컬 메모리 단독 서빙 방지)"""
    return await server_redis.ping()


def get_last_sync_error() -> str | None:
    return _last_sync_error


async def _load_index_from_storage() -> bool:
    """Qdrant Cloud 벡터 DB에서 전체 아이템 인덱스 로드"""
    idx = get_item_index()
    records, text_mat, rec_mat = await qdrant_store.scroll_all_points()
    if not records:
        return False
    idx.build(records, text_mat, rec_mat, projector=idx.projector)
    ver = await store.get_index_version()
    idx.set_version(max(ver, 1))
    return True


async def ensure_latest_index(*, force: bool = False) -> None:
    """K8s 멀티 Pod 환경에서 중앙 저장소(Qdrant/Redis) 버전이 올라갔으면 즉시 로컬 메모리를 핫 리로드"""
    global _last_version_check_at
    now = time.time()
    if not force and (now - _last_version_check_at) < _VERSION_CHECK_INTERVAL_SECONDS:
        return
    _last_version_check_at = now

    idx = get_item_index()
    remote_ver = await store.get_index_version()
    if remote_ver <= 0 or remote_ver <= idx.version:
        return

    await _load_index_from_storage()


async def _writeback_loop() -> None:
    """주기적으로 Redis dirty 유저 벡터를 백엔드 DB로 Write-Back"""
    while True:
        await asyncio.sleep(constant.REC_WRITEBACK_INTERVAL_SECONDS)
        try:
            flushed = await flush_dirty_user_embeddings()
            if flushed:
                logger.info(f"[Recommender Write-Back] {flushed}건 백업 완료")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[Recommender Write-Back 루프 오류]: {e}")


async def _global_trend_sync_loop() -> None:
    """1분 주기로 최근 14일 전 회원 행동 메트릭을 재집계해 글로벌 트렌드 · 인기 피드 최신화"""
    while True:
        await asyncio.sleep(constant.REC_GLOBAL_TREND_SYNC_INTERVAL_SECONDS)
        if not get_item_index().is_ready or not ingest_client.is_ingest_configured():
            continue
        if not await server_redis.ping():
            continue
        if not await store.acquire_global_trend_sync_lock():
            continue
        try:
            applied = await bootstrap_global_trends(days=14)
            if applied > 0:
                await clear_popular_cache()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[Recommender 글로벌 트렌드 주기 재집계 오류]: {e}")


async def _availability_sync_loop() -> None:
    """1분 주기로 굿즈·피지컬 앨범·공연의 품절/판매상태/최저가 변경분만 경량 동기화"""
    while True:
        await asyncio.sleep(constant.REC_AVAILABILITY_SYNC_INTERVAL_SECONDS)
        if not get_item_index().is_ready:
            continue
        if not await server_redis.ping():
            continue
        if not await qdrant_store.ping():
            continue
        if not await store.acquire_availability_sync_lock():
            continue
        try:
            updated = await sync_availability_to_index(save_artifact=True)
            if updated > 0:
                await clear_popular_cache()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[Recommender 경량 재고·상태 동기화 오류]: {e}")


async def _catalog_sync_loop(*, run_immediately: bool = False) -> None:
    """기동 직후 및 주기적 카탈로그 동기화 — Redis 불가 시 수집/임베딩을 생략하고 복구 시 자동 재개"""
    global _last_sync_error
    first_run = run_immediately

    while True:
        if not first_run:
            interval = (
                constant.REC_CATALOG_SYNC_INTERVAL_SECONDS
                if get_item_index().is_ready
                else constant.REC_RECOVERY_RETRY_INTERVAL_SECONDS
            )
            await asyncio.sleep(interval)
        first_run = False

        if not await server_redis.ping():
            _last_sync_error = "Redis 연결 불가"
            logger.error(
                f"[Recommender 서비스 중단] Redis 연결 불가 — 백엔드 수집·임베딩을 생략하고 "
                f"{constant.REC_RECOVERY_RETRY_INTERVAL_SECONDS}초 후 자동 복구 재확인"
            )
            continue

        if not await qdrant_store.ping():
            _last_sync_error = "Qdrant 연결 불가"
            logger.error(
                f"[Recommender 서비스 중단] Qdrant 연결 불가 — 백엔드 수집·임베딩을 생략하고 "
                f"{constant.REC_RECOVERY_RETRY_INTERVAL_SECONDS}초 후 자동 복구 재확인"
            )
            continue

        was_ready = get_item_index().is_ready
        # Redis·Qdrant가 복구되었고 메모리가 비어 있으면 먼저 Qdrant 로드 시도 (불필요한 재임베딩 방지)
        if not was_ready:
            if await _load_index_from_storage():
                idx = get_item_index()
                _last_sync_error = None
                logger.info(
                    f"[Recommender 자동 복구 완료] Qdrant 로드 ({idx.item_count}건, v{idx.version}) — 추천 API 정상 재개"
                )
                continue

        try:
            count = await sync_catalog_items()
            if count > 0:
                _last_sync_error = None
                if not was_ready:
                    logger.info(
                        f"[Recommender 자동 복구 완료] 총 {count}건 동기화 완료 — 추천 API 정상 재개"
                    )
            else:
                _last_sync_error = "백엔드에서 수집된 카탈로그 데이터가 0건입니다."
                if not get_item_index().is_ready:
                    logger.error(
                        f"[Recommender 서비스 중단] {_last_sync_error} "
                        f"({constant.REC_RECOVERY_RETRY_INTERVAL_SECONDS}초 후 자동 복구 재시도)"
                    )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _last_sync_error = str(e)
            if not get_item_index().is_ready:
                logger.error(
                    f"[Recommender 서비스 중단] 필수 데이터(카탈로그/임베딩) 수집 실패 — "
                    f"{constant.REC_RECOVERY_RETRY_INTERVAL_SECONDS}초 후 자동 복구 재시도: {e}"
                )
            else:
                logger.warning(f"[Recommender 주기 카탈로그 동기화 오류 (기존 인덱스 유지)]: {e}")


async def startup() -> None:
    """서버 시작 시 Redis 연결 확인 -> Redis 중앙 스냅샷 로드 후 백그라운드 루프 시작"""
    global _last_sync_error
    idx = get_item_index()
    loaded = False
    redis_up = await server_redis.ping()
    qdrant_up = await qdrant_store.ping() if redis_up else False

    if not redis_up:
        _last_sync_error = "Redis 연결 불가"
        logger.error(
            "[Recommender 서비스 중단] 기동 시 Redis 연결 불가 — 카탈로그 수집·임베딩을 생략하고 자동 복구 대기"
        )
    elif not qdrant_up:
        _last_sync_error = "Qdrant 연결 불가"
        logger.error(
            "[Recommender 서비스 중단] 기동 시 Qdrant 연결 불가 — 카탈로그 수집·임베딩을 생략하고 자동 복구 대기"
        )
    else:
        loaded = await _load_index_from_storage()

        if loaded:
            _last_sync_error = None
            logger.info(f"Recommender 준비 완료 ({idx.item_count}건, v{idx.version}, storage=qdrant)")
        else:
            logger.info("Recommender Qdrant 컬렉션 비어 있음 — 백그라운드 초기 동기화 대기")

    if not _scheduler_tasks:
        _scheduler_tasks.append(asyncio.create_task(_writeback_loop()))
        _scheduler_tasks.append(asyncio.create_task(_global_trend_sync_loop()))
        _scheduler_tasks.append(asyncio.create_task(_availability_sync_loop()))
        _scheduler_tasks.append(
            asyncio.create_task(
                _catalog_sync_loop(
                    run_immediately=(redis_up and qdrant_up and not loaded and constant.REC_AUTO_SYNC_ON_STARTUP)
                )
            )
        )


async def shutdown() -> None:
    """서버 종료 시 스케줄러 중단 및 남은 dirty 유저 벡터 Write-Back"""
    while _scheduler_tasks:
        task = _scheduler_tasks.pop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        flushed = await flush_dirty_user_embeddings(limit=50)
        if flushed:
            logger.info(f"Recommender 종료 전 Write-Back 완료: {flushed}건")
    except Exception as e:
        logger.warning(f"Recommender 종료 정리 중 경고: {e}")
    await qdrant_store.close_client()


def get_status() -> dict[str, Any]:
    idx = get_item_index()
    return {
        "status": "READY" if idx.is_ready else "NOT_READY",
        "index_ready": idx.is_ready,
        "item_count": idx.item_count,
        "index_version": idx.version,
        "ingest_configured": ingest_client.is_ingest_configured(),
        "last_sync_error": _last_sync_error,
    }


def get_admin_status() -> dict[str, Any]:
    """관리자 대시보드용 상세 상태"""
    idx = get_item_index()
    by_type: dict[str, int] = {}
    for rec in idx.all_records:
        by_type[rec.target_type] = by_type.get(rec.target_type, 0) + 1
    return {
        **get_status(),
        "counts_by_type": by_type,
        "storage": "qdrant",
        "qdrant_collection": setting.QDRANT_COLLECTION,
        "scheduler_running": any(not t.done() for t in _scheduler_tasks),
        "last_synced_at": to_kst(_last_synced_at).isoformat(timespec="seconds") if _last_synced_at else None,
        "last_writeback_at": to_kst(_last_writeback_at).isoformat(timespec="seconds") if _last_writeback_at else None,
    }


async def get_recommendations(
    *,
    category: RecommendCategory,
    user_uuid: str,
    page: int = 0,
    size: int = 20,
    filters: dict[str, Any] | None = None,
) -> RecommendationPage:
    """개인화 전체 추천 (멀티 Pod 버전 동기화 + v2 칩 필터 + F5 캐싱 + 리랭킹)"""
    started_at = time.perf_counter()
    await ensure_latest_index()
    idx = get_item_index()
    if not idx.is_ready:
        if setting.is_recommend_log_enabled:
            logger.info(f"[추천 요청] user={user_uuid}, tab={category}, index_ready=False (degraded)")
        return RecommendationPage(items=[], page=page, size=size, hasNext=False, degraded=True)

    state = await load_or_init_user_taste(
        user_uuid, idx, refresh_interval=METRICS_REFRESH_INTERVAL_SECONDS
    )
    sticky_keys = {k for k, cnt in state.revisit_counts.items() if cnt >= 1}
    has_filters = has_active_filters(filters)

    pool = (
        None
        if has_filters
        else await store.get_cached_candidates(user_uuid, category, index_version=idx.version)
    )
    freshly_scored = False
    if pool is None:
        lock_acquired = (
            False if has_filters else await store.acquire_candidate_lock(user_uuid, category)
        )
        if not has_filters and not lock_acquired:
            for _ in range(3):
                await asyncio.sleep(0.08)
                pool = await store.get_cached_candidates(user_uuid, category, index_version=idx.version)
                if pool is not None:
                    break

        if pool is None:
            try:
                fandom_maps = await asyncio.gather(
                    *(store.get_fandom_trends(aid) for aid in top_positive_artists(state, limit=3))
                )
                merged_fandom: dict[str, float] = {}
                for fmap in fandom_maps:
                    for k, v in fmap.items():
                        merged_fandom[k] = merged_fandom.get(k, 0.0) + v

                global_trends = await store.get_global_trends(category)
                artist_boosts = await store.get_active_artist_boost_weights(category)
                pool = await asyncio.to_thread(
                    score_personalized_candidates,
                    idx,
                    category,
                    state,
                    merged_fandom,
                    global_trends,
                    filters,
                    artist_boosts,
                )
                freshly_scored = True
            finally:
                if lock_acquired:
                    await store.release_candidate_lock(user_uuid, category)

    if page == 0:
        ordered_pool = build_ordered_refresh_pool(pool, sticky_keys=sticky_keys, page_size=size)
        if not has_filters:
            await store.cache_candidates(user_uuid, category, ordered_pool, index_version=idx.version)
        selected = ordered_pool[:size]
        has_next = len(ordered_pool) > size
    else:
        ordered_pool = (
            apply_diversity_cap(pool, sticky_keys=sticky_keys, limit=len(pool))
            if (freshly_scored or has_filters)
            else pool
        )
        if freshly_scored and not has_filters:
            await store.cache_candidates(user_uuid, category, ordered_pool, index_version=idx.version)
        start = page * size
        end = start + size
        selected = ordered_pool[start:end]
        has_next = len(ordered_pool) > end

    # 노출 피로도 및 Freshness 확인 기록 업데이트 (Redis)
    if selected:
        now_ts = time.time()
        seen_fresh_set = set(state.seen_fresh_items)
        for entry in selected:
            k = entry["item_key"]
            state.impression_counts[k] = state.impression_counts.get(k, 0) + 1
            rec = idx.get_item_meta(k)
            if rec and is_fresh(rec.released_at, now_ts):
                seen_fresh_set.add(k)
        state.seen_fresh_items = list(seen_fresh_set)[-200:]
        await store.save_user_taste(user_uuid, state, mark_dirty=False)

    if setting.is_recommend_log_enabled:
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        active_filters = {k: v for k, v in (filters or {}).items() if v is not None and v != [] and v != ""}
        top_preview = [
            f"{e['item_key']}({e['score']:.3f},{e['reason_type']})" for e in selected[:3]
        ]
        logger.info(
            f"[추천 응답] user={user_uuid}, tab={category}, page={page}, size={size}, "
            f"cache={'miss' if freshly_scored else 'hit'}, mode={'refresh' if page == 0 else 'paginate'}, "
            f"pool={len(ordered_pool)}, returned={len(selected)}, hasNext={has_next}, "
            f"filters={active_filters or '{}'}, top3={top_preview}, elapsed={elapsed_ms:.1f}ms"
        )

    return RecommendationPage(
        items=[to_recommended_item(e) for e in selected],
        page=page,
        size=size,
        hasNext=has_next,
        degraded=False,
    )


async def get_popular(
    *,
    category: RecommendCategory,
    page: int = 0,
    size: int = 20,
    filters: dict[str, Any] | None = None,
) -> RecommendationPage:
    """비로그인 공개 전체 인기 목록 (멀티 Pod 버전 동기화 + v2 칩 필터 + 실시간 트렌드)"""
    started_at = time.perf_counter()
    await ensure_latest_index()
    idx = get_item_index()
    if not idx.is_ready:
        return RecommendationPage(items=[], page=page, size=size, hasNext=False, degraded=True)

    has_filters = has_active_filters(filters)
    cached = None if has_filters else await store.get_cached_popular(category)
    cache_hit = cached is not None
    if cached is None:
        target_type: TargetType = CATEGORY_TO_TARGET_TYPE[category]  # type: ignore[assignment]
        global_trends = await store.get_global_trends(category, top_k=100)
        artist_boosts = await store.get_active_artist_boost_weights(category)
        now_ts = time.time()

        recs = [
            r for r in idx.all_records
            if r.target_type == target_type and matches_filters(r, filters)
        ]
        max_trend = max((v for v in global_trends.values() if v > 0), default=1.0)
        max_prior = max((r.popularity_prior for r in recs if r.popularity_prior > 0), default=1.0)

        scored: list[dict[str, Any]] = []
        for r in recs:
            t_score = max(0.0, global_trends.get(r.item_key, 0.0)) / max_trend if max_trend > 0 else 0.0
            p_score = math.log1p(max(0.0, r.popularity_prior)) / math.log1p(max_prior) if max_prior > 0 else 0.0
            f_score = 1.0 if is_fresh(r.released_at, now_ts) else 0.0
            inactive_penalty = -0.50 if not r.is_active else 0.0
            s_boost = artist_boost_score(r, artist_boosts)
            total = 0.60 * t_score + 0.30 * p_score + 0.10 * f_score + s_boost + inactive_penalty
            scored.append(
                {
                    "item_key": r.item_key,
                    "item_id": r.item_id,
                    "target_type": r.target_type,
                    "artist_ids": r.artist_ids,
                    "score": total,
                    "reason_type": "GLOBAL_HOT",
                    "reason_text": "지금 인기 있는 항목",
                    "data": r.payload,
                }
            )
        scored.sort(key=lambda x: x["score"], reverse=True)
        if target_type == "PHYSICAL_ALBUM":
            scored = deduplicate_album_entries(scored)
        cached = apply_diversity_cap(scored, sticky_keys=set(), limit=len(scored))
        if not has_filters:
            await store.cache_popular(category, cached)

    start = page * size
    end = start + size
    page_slice = cached[start:end]
    has_next = len(cached) > end
    if setting.is_recommend_log_enabled:
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        active_filters = {k: v for k, v in (filters or {}).items() if v is not None and v != [] and v != ""}
        top_preview = [f"{e['item_key']}({e['score']:.3f})" for e in page_slice[:3]]
        logger.info(
            f"[인기 응답] tab={category}, page={page}, size={size}, "
            f"cache={'hit' if cache_hit else 'miss'}, pool={len(cached)}, "
            f"returned={len(page_slice)}, hasNext={has_next}, "
            f"filters={active_filters or '{}'}, top3={top_preview}, elapsed={elapsed_ms:.1f}ms"
        )
    return RecommendationPage(
        items=[to_recommended_item(e) for e in page_slice],
        page=page,
        size=size,
        hasNext=has_next,
        degraded=False,
    )


async def get_similar_items(
    *,
    target_type: TargetType,
    item_id: int,
    size: int = 10,
    user_uuid: str | None = None,
) -> RecommendationPage:
    """상세 페이지 하단 특수 추천 (Item-to-Item 유사도 + Co-occurrence + 미세 개인화)"""
    idx = get_item_index()
    if not idx.is_ready:
        return RecommendationPage(items=[], page=0, size=size, hasNext=False, degraded=True)

    anchor_key = f"{target_type}:{item_id}"
    anchor_meta = idx.get_item_meta(anchor_key)
    anchor_vec = idx.get_rec_vector(anchor_key)
    if (anchor_meta is None or anchor_vec is None) and target_type == "PHYSICAL_ALBUM":
        for rec in idx.all_records:
            if rec.target_type == "PHYSICAL_ALBUM" and rec.payload.get("albumId") == item_id:
                anchor_key = rec.item_key
                anchor_meta = rec
                anchor_vec = idx.get_rec_vector(anchor_key)
                break
    if anchor_meta is None or anchor_vec is None:
        return RecommendationPage(items=[], page=0, size=size, hasNext=False, degraded=False)

    co_scores: dict[str, float] = {}
    for aid in anchor_meta.artist_ids[:3]:
        for k, v in (await store.get_fandom_trends(aid)).items():
            co_scores[k] = co_scores.get(k, 0.0) + v

    user_vec = None if target_type == "GOODS" else await load_user_vector(user_uuid)

    exclude_keys: set[str] = {anchor_key}
    anchor_album_id = anchor_meta.payload.get("albumId") if target_type == "PHYSICAL_ALBUM" else None
    if target_type == "PHYSICAL_ALBUM" and anchor_album_id is not None:
        for rec in idx.all_records:
            if rec.target_type == "PHYSICAL_ALBUM" and rec.payload.get("albumId") == anchor_album_id:
                exclude_keys.add(rec.item_key)

    raw_neighbors = await asyncio.to_thread(
        idx.search,
        anchor_vec,
        target_type=target_type,
        top_k=max(size * 3, 30),
        exclude_keys=exclude_keys,
        active_only=True,
    )

    anchor_genres = set(anchor_meta.genres)
    anchor_moods = set(anchor_meta.moods)
    max_co = max((v for v in co_scores.values() if v > 0), default=1.0)

    scored: list[dict[str, Any]] = []
    for key, sim in raw_neighbors:
        rec = idx.get_item_meta(key)
        if rec is None:
            continue
        co_val = co_scores.get(key, 0.0)
        s_co = (co_val / max_co) if co_val > 0 else (max(-0.5, co_val / 5.0) if co_val < 0 else 0.0)

        overlap_g = len(anchor_genres & set(rec.genres)) / max(len(anchor_genres), 1) if anchor_genres else 0.0
        overlap_m = len(anchor_moods & set(rec.moods)) / max(len(anchor_moods), 1) if anchor_moods else 0.0
        s_overlap = 0.6 * overlap_g + 0.4 * overlap_m

        same_artist_bonus = (
            0.15
            if (target_type != "ARTIST" and (set(anchor_meta.artist_ids) & set(rec.artist_ids)))
            else 0.0
        )

        s_user = 0.0
        if user_vec is not None:
            r_vec = idx.get_rec_vector(key)
            if r_vec is not None:
                s_user = 0.15 * float(np.dot(r_vec, user_vec))

        if target_type == "ARTIST":
            s_artist_attr = artist_attribute_similarity(anchor_meta, rec)
            total = 0.45 * sim + 0.25 * s_co + 0.15 * s_overlap + 0.15 * s_artist_attr + s_user
        elif target_type == "GOODS":
            total = 0.65 * sim + 0.35 * s_co + same_artist_bonus
        else:
            total = 0.55 * sim + 0.30 * s_co + 0.15 * s_overlap + same_artist_bonus + s_user
        reason_type: ReasonType = "FANDOM_TREND" if s_co > 0.4 else "TASTE_MATCH"
        reason_text = (
            "이 항목을 본 팬들이 함께 많이 찾았어요"
            if reason_type == "FANDOM_TREND"
            else "분위기와 스타일이 비슷한 추천"
        )
        scored.append(
            {
                "item_key": key,
                "item_id": rec.item_id,
                "target_type": rec.target_type,
                "artist_ids": rec.artist_ids,
                "score": total,
                "reason_type": reason_type,
                "reason_text": reason_text,
                "data": rec.payload,
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    if target_type == "PHYSICAL_ALBUM":
        scored = deduplicate_album_entries(scored)
    result_slice = scored[:size]
    if setting.is_recommend_log_enabled:
        top_preview = [f"{e['item_key']}({e['score']:.3f})" for e in result_slice[:3]]
        logger.info(
            f"[유사 추천 응답] anchor={anchor_key}, user={user_uuid or 'guest'}, "
            f"personalized={user_vec is not None}, returned={len(result_slice)}, top3={top_preview}"
        )
    return RecommendationPage(
        items=[to_recommended_item(e) for e in result_slice],
        page=0,
        size=size,
        hasNext=False,
        degraded=False,
    )


async def get_onboarding_similar(
    *,
    artist_id: int | None = None,
    exclude_ids: set[int] | None = None,
    size: int = 24,
) -> list[dict[str, Any]]:
    """가입 온보딩 밴드 체인 추천 (공개)"""
    idx = get_item_index()
    if not idx.is_ready:
        return []

    excluded_keys = {f"ARTIST:{eid}" for eid in (exclude_ids or set())}
    if artist_id is None:
        artists = [
            r for r in idx.all_records
            if r.target_type == "ARTIST" and r.is_active and r.item_key not in excluded_keys
        ]
        artists.sort(key=lambda r: r.popularity_prior, reverse=True)
        return [r.payload for r in artists[:size]]

    excluded_keys.add(f"ARTIST:{artist_id}")
    anchor_key = f"ARTIST:{artist_id}"
    anchor_meta = idx.get_item_meta(anchor_key)
    anchor_vec = idx.get_rec_vector(anchor_key)
    if anchor_vec is None:
        return []

    neighbors = await asyncio.to_thread(
        idx.search,
        anchor_vec,
        target_type="ARTIST",
        top_k=max(size * 3, 30),
        exclude_keys=excluded_keys,
        active_only=True,
    )
    ranked: list[tuple[float, dict[str, Any]]] = []
    for key, sim in neighbors:
        rec = idx.get_item_meta(key)
        if not rec:
            continue
        s_attr = artist_attribute_similarity(anchor_meta, rec) if anchor_meta else 0.0
        ranked.append((0.80 * sim + 0.20 * s_attr, rec.payload))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [payload for _, payload in ranked[:size]]


async def semantic_search(
    *,
    query: str,
    categories: list[RecommendCategory] | None = None,
    size: int = 10,
    user_uuid: str | None = None,
) -> SemanticSearchResponse:
    """자연어 기반 하이브리드 시맨틱 검색 (0.75 순수 텍스트 + 0.25 행동 클러스터 보정)"""
    idx = get_item_index()
    clean_query = query.strip()
    if not clean_query or not idx.is_ready:
        return SemanticSearchResponse(query=clean_query, items=[], degraded=not idx.is_ready)

    target_types: set[TargetType] | None = None
    if categories:
        target_types = {
            CATEGORY_TO_TARGET_TYPE[c]  # type: ignore[misc]
            for c in categories
            if c in CATEGORY_TO_TARGET_TYPE
        }

    user_vec = await load_user_vector(user_uuid)

    try:
        q_vec = await embed_query(clean_query)
    except Exception as e:
        logger.warning(f"[시맨틱 검색 임베딩 실패 -> 키워드 폴백] query={clean_query}: {e}")
        return keyword_fallback_search(idx, clean_query, target_types, size)

    top_k = max(size * 3, 30)
    t_list = list(target_types) if target_types else None

    text_hits = await qdrant_store.search_vectors(
        "text", q_vec, target_types=t_list, active_only=True, limit=top_k
    )
    if not text_hits:
        text_hits = await asyncio.to_thread(
            idx.search_text, q_vec, target_types=target_types, top_k=top_k, active_only=True
        )
    if not text_hits:
        return SemanticSearchResponse(query=clean_query, items=[], degraded=False)

    anchor_vecs = [
        v
        for key, _ in text_hits[:5]
        if (v := idx.get_rec_vector(key)) is not None
    ]
    text_score_map = dict(text_hits)
    behavior_score_map: dict[str, float] = {}

    if anchor_vecs:
        cluster_center = l2_normalize(np.mean(np.stack(anchor_vecs, axis=0), axis=0))
        behav_hits = await qdrant_store.search_vectors(
            "rec", cluster_center, target_types=t_list, active_only=True, limit=top_k
        )
        if not behav_hits:
            behav_hits = await asyncio.to_thread(
                idx.search, cluster_center, target_types=target_types, top_k=top_k, active_only=True
            )
        behavior_score_map = dict(behav_hits)

    all_keys = set(text_score_map.keys()) | set(behavior_score_map.keys())
    scored: list[RecommendedItem] = []

    for key in all_keys:
        rec = idx.get_item_meta(key)
        if rec is None or not rec.is_active:
            continue
        s_text = text_score_map.get(key)
        if s_text is None:
            t_vec = idx.get_text_vector(key)
            s_text = float(np.dot(t_vec, q_vec)) if t_vec is not None else 0.0

        s_behav = behavior_score_map.get(key, 0.0)
        s_user = 0.0
        if user_vec is not None:
            r_vec = idx.get_rec_vector(key)
            if r_vec is not None:
                s_user = 0.10 * float(np.dot(r_vec, user_vec))

        final_score = 0.75 * s_text + 0.25 * s_behav + s_user
        scored.append(
            RecommendedItem(
                item_id=rec.item_id,
                target_type=rec.target_type,
                score=round(final_score, 4),
                reason_type="SEMANTIC_MATCH",
                reason_text=f"'{clean_query}' 분위기와 잘 어울리는 추천",
                data=rec.payload,
            )
        )

    scored.sort(key=lambda x: x.score, reverse=True)
    return SemanticSearchResponse(query=clean_query, items=scored[:size], degraded=False)


async def apply_feedback(user_uuid: str, feedback: FeedbackRequest) -> None:
    """실시간 행동 피드백을 유저 취향 좌표 · 친화도 · 피로도/Sticky · 트렌드에 즉시 반영.

    PURCHASE / BOOKING 피드백 수신 시 해당 상품·공연 1건의 백엔드 재고·예매 상태(soldOut·saleStatus)를
    임베딩 없이 즉시 재조회해 추천/인기 피드에 실시간 반영합니다.
    """
    await apply_feedback_to_user(
        user_uuid,
        feedback,
        get_item_index(),
        refresh_interval=METRICS_REFRESH_INTERVAL_SECONDS,
    )
    if feedback.metric_type in ("PURCHASE", "BOOKING") and feedback.target_type in (
        "GOODS",
        "PHYSICAL_ALBUM",
        "CONCERT",
    ):
        try:
            updated = await refresh_single_item_availability(
                feedback.target_type,
                feedback.target_id,
                save_artifact=True,
            )
            if updated > 0:
                await clear_popular_cache()
        except Exception as e:
            logger.warning(
                f"[결제/예매 실시간 재고 갱신 실패 — 주기 동기화로 복구 예정] "
                f"{feedback.target_type}:{feedback.target_id}: {e}"
            )


async def bootstrap_global_trends(
    *,
    days: int = 14,
    metrics: list[dict[str, Any]] | None = None,
) -> int:
    """최근 행동 메트릭(/ingest/metrics)으로 카테고리별 Redis 글로벌 트렌드 ZSET 초기 적재.

    - 단순 팔로우 순이 아닌 실제 조회·클릭·구매·예매 기반 인기 점수가 즉시 동작하도록 보장.
    """
    if metrics is None:
        if not ingest_client.is_ingest_configured():
            return 0
        metrics = await ingest_client.fetch_all_metrics(days=days, limit=1000, max_pages=20)
    if not metrics:
        return 0

    by_category: dict[RecommendCategory, dict[str, float]] = {}
    applied = 0
    for ev in metrics:
        if not isinstance(ev, dict):
            continue
        t_type = str(ev.get("targetType") or "").upper()
        t_id = ev.get("targetId")
        m_type = str(ev.get("metricType") or "").upper()
        if not t_type or t_id is None or not m_type:
            continue
        cat = TARGET_TYPE_TO_CATEGORY.get(t_type)
        if cat is None:
            continue
        try:
            m_val = float(ev.get("metricValue") or 0.0)
        except (TypeError, ValueError):
            m_val = 0.0
        _, weight = resolve_metric_weight(m_type, m_val)
        if weight <= 0:
            continue
        item_key = f"{t_type}:{t_id}"
        bucket = by_category.setdefault(cat, {})
        bucket[item_key] = bucket.get(item_key, 0.0) + weight
        applied += 1

    for cat, scores in by_category.items():
        await store.replace_global_trends(cat, scores)

    if applied > 0 and setting.is_recommend_log_enabled:
        logger.info(
            f"[글로벌 트렌드 부트스트랩 완료] events={applied}, "
            f"categories={ {k: len(v) for k, v in by_category.items()} }"
        )
    return applied


async def sync_catalog_items() -> int:
    """백엔드 공개 카탈로그/공연 API에서 아이템 전체 동기화 (Redis · Qdrant 연결 필수)"""
    global _last_synced_at, _last_sync_error
    if not await server_redis.ping():
        _last_sync_error = "Redis 연결 불가"
        raise RuntimeError("Redis 연결 불가로 카탈로그 동기화를 중단합니다.")
    if not await qdrant_store.ping():
        _last_sync_error = "Qdrant 연결 불가"
        raise RuntimeError("Qdrant 연결 불가로 카탈로그 동기화를 중단합니다.")
    count = await sync_catalog_to_index(save_artifact=True)
    if count > 0:
        _last_synced_at = time.time()
        _last_sync_error = None
        await bootstrap_global_trends(days=14)
        await clear_popular_cache()
    return count


async def upsert_item_from_backend(target_type: TargetType, item_id: int) -> bool:
    """관리자 등록/수정 직후 단일 아이템 1건만 즉시 임베딩 및 Qdrant 반영 (Redis · Qdrant 필수)"""
    if not await server_redis.ping():
        raise RuntimeError("Redis 연결 불가로 단일 아이템 반영을 중단합니다.")
    if not await qdrant_store.ping():
        raise RuntimeError("Qdrant 연결 불가로 단일 아이템 반영을 중단합니다.")
    rec = await upsert_single_item_from_backend(target_type, item_id, save_artifact=True)
    if rec is None:
        return False
    await clear_popular_cache()
    return True


async def remove_item_from_index(target_type: TargetType, item_id: int) -> bool:
    """단일 아이템을 인덱스 및 Qdrant에서 즉시 제거"""
    idx = get_item_index()
    key = f"{target_type}:{item_id}"
    if idx.get_item_meta(key) is None:
        return False
    idx.remove_item(key)
    await qdrant_store.delete_item(key)
    new_ver = await store.bump_index_version()
    if new_ver > 0:
        idx.set_version(new_ver)
    await clear_popular_cache()
    return True


async def reload_artifact() -> bool:
    """Qdrant Cloud 벡터 DB를 강제로 즉시 핫 리로드"""
    loaded = await _load_index_from_storage()
    if loaded:
        await clear_popular_cache()
    return loaded


async def train_recommender_index(
    *,
    epochs: int = 20,
    lr: float = 0.05,
    alpha: float = 0.55,
) -> dict[str, Any]:
    """서버 내부 NumPy BPR 자체 학습 실행 -> 인덱스 교체 -> Qdrant 반영 (Redis · Qdrant 필수)"""
    started_at = time.perf_counter()
    if not await server_redis.ping():
        return {"ok": False, "reason": "REDIS_UNAVAILABLE", "num_items": 0}
    if not await qdrant_store.ping():
        return {"ok": False, "reason": "QDRANT_UNAVAILABLE", "num_items": 0}
    await ensure_latest_index()
    idx = get_item_index()
    if not idx.is_ready or idx.item_count < 2:
        return {"ok": False, "reason": "INDEX_NOT_READY", "num_items": idx.item_count}

    records = idx.all_records
    text_mat = idx.text_matrix.copy()
    real_metrics = await ingest_client.fetch_all_metrics()
    new_rec_mat, summary = await asyncio.to_thread(
        train_numpy_bpr,
        records,
        text_mat,
        metrics=real_metrics,
        projector=idx.projector,
        epochs=epochs,
        lr=lr,
        alpha=alpha,
    )

    idx.build(records, text_mat, new_rec_mat, projector=idx.projector)
    await qdrant_store.upsert_items(records, text_mat, new_rec_mat)
    new_ver = await store.bump_index_version()
    if new_ver > 0:
        idx.set_version(new_ver)
    if real_metrics:
        await bootstrap_global_trends(metrics=real_metrics)
    await clear_popular_cache()

    elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 1)
    result = {
        "ok": True,
        "index_version": idx.version,
        "elapsed_ms": elapsed_ms,
        **summary,
    }
    if setting.is_recommend_log_enabled:
        logger.info(f"[추천 자체 학습 완료] {result}")
    else:
        logger.info(
            f"[추천 자체 학습 완료] source={summary.get('data_source')}, items={idx.item_count}, "
            f"metrics={summary.get('metrics_count')}, v{idx.version}, "
            f"loss={summary['final_loss']}, HR@10={summary['hit_rate_at_10']}, elapsed={elapsed_ms}ms"
        )
    return result


async def clear_popular_cache() -> None:
    """전 카테고리 인기 목록 Redis 캐시 초기화"""
    await store.clear_popular_cache()


def _parse_iso_timestamp(raw: str) -> float:
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"유효하지 않은 ISO 8601 시각 형식입니다: {raw}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.timestamp()


def _to_artist_boost_info(entry: dict[str, Any], now_ts: float) -> ArtistBoostInfo:
    starts_at = float(entry["starts_at"])
    ends_at = float(entry["ends_at"])
    remaining = max(0, int(ends_at - now_ts))
    return ArtistBoostInfo(
        artist_id=int(entry["artist_id"]),
        weight=float(entry["weight"]),
        categories=entry.get("categories"),
        starts_at=starts_at,
        ends_at=ends_at,
        starts_at_kst=to_kst(starts_at).isoformat(timespec="seconds"),
        ends_at_kst=to_kst(ends_at).isoformat(timespec="seconds"),
        remaining_seconds=remaining,
        active=(starts_at <= now_ts < ends_at),
        memo=entry.get("memo"),
    )


async def set_artist_boost(req: ArtistBoostRequest) -> ArtistBoostInfo:
    """아티스트 단위 일시적 소프트 부스트 등록/수정 및 인기 캐시 즉시 초기화"""
    now_ts = time.time()
    starts_ts = _parse_iso_timestamp(req.starts_at) if req.starts_at else now_ts

    if req.ends_at:
        ends_ts = _parse_iso_timestamp(req.ends_at)
    elif req.duration_seconds is not None:
        ends_ts = starts_ts + float(req.duration_seconds)
    else:
        ends_ts = starts_ts + 86400.0  # 미지정 시 기본 24시간

    if ends_ts <= starts_ts:
        raise ValueError("ends_at은 starts_at보다 이후 시각이어야 합니다.")
    if ends_ts <= now_ts:
        raise ValueError("종료 시각(ends_at)은 현재 시각보다 이후여야 합니다.")

    entry = await store.upsert_artist_boost(
        req.artist_id,
        weight=req.weight,
        starts_at=starts_ts,
        ends_at=ends_ts,
        categories=req.categories,
        memo=req.memo,
    )
    await clear_popular_cache()
    info = _to_artist_boost_info(entry, now_ts)
    logger.info(
        f"[아티스트 부스트 등록] artist_id={info.artist_id}, weight=+{info.weight}, "
        f"categories={info.categories or 'ALL'}, period={info.starts_at_kst}~{info.ends_at_kst}"
    )
    return info


async def list_artist_boosts() -> list[ArtistBoostInfo]:
    """만료되지 않은 아티스트 부스트 목록 조회"""
    now_ts = time.time()
    raw_map = await store.get_all_artist_boosts(now_ts=now_ts)
    items = [_to_artist_boost_info(entry, now_ts) for entry in raw_map.values()]
    items.sort(key=lambda x: (not x.active, x.ends_at))
    return items


async def remove_artist_boost(artist_id: int) -> bool:
    """아티스트 소프트 부스트 즉시 해제 및 인기 캐시 초기화"""
    removed = await store.delete_artist_boost(artist_id)
    if removed:
        await clear_popular_cache()
        logger.info(f"[아티스트 부스트 해제] artist_id={artist_id}")
    return removed


async def flush_dirty_user_embeddings(limit: int = 100) -> int:
    """Redis dirty 유저 취향 상태를 백엔드 DB로 일괄 Write-Back 백업"""
    global _last_writeback_at
    if not ingest_client.is_ingest_configured():
        return 0

    dirty_users = await store.pop_dirty_users(limit=limit)
    if not dirty_users:
        return 0

    flushed = 0
    for uid in dirty_users:
        state = await store.get_user_taste(uid)
        if state is None:
            continue
        ok = await ingest_client.put_member_embedding(uid, state.model_dump())
        if ok:
            flushed += 1
    if flushed > 0:
        _last_writeback_at = time.time()
    return flushed
