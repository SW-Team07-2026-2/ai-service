"""개인화 추천 · 인기 · 특수추천 · 시맨틱 검색 · 실시간 피드백 오케스트레이션 서비스."""

import asyncio
import math
import time
from typing import Any

import numpy as np

from app.config import constant, logger, setting, to_kst
from . import ingest_client, store
from .catalog_sync import sync_catalog_to_index, upsert_single_item_from_backend
from .embedding import embed_query, l2_normalize
from .index import get_item_index
from .schemas import (
    CATEGORY_TO_TARGET_TYPE,
    FeedbackRequest,
    ReasonType,
    RecommendCategory,
    RecommendationPage,
    RecommendedItem,
    SemanticSearchResponse,
    TargetType,
)
from .scoring import (
    apply_diversity_cap,
    has_active_filters,
    is_fresh,
    keyword_fallback_search,
    matches_filters,
    sample_refresh_page,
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
    "clear_popular_cache",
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
_last_version_check_at: float = 0.0
_VERSION_CHECK_INTERVAL_SECONDS: float = 5.0

# 백엔드 /ingest/members/{userId}/metrics 주기적 재동기화 간격 (초)
METRICS_REFRESH_INTERVAL_SECONDS: float = 300.0


async def ensure_latest_index(*, force: bool = False) -> None:
    """K8s 멀티 Pod 환경에서 Redis 중앙 스냅샷 버전이 올라갔으면 즉시 로컬 메모리를 핫 리로드"""
    global _last_version_check_at
    now = time.time()
    if not force and (now - _last_version_check_at) < _VERSION_CHECK_INTERVAL_SECONDS:
        return
    _last_version_check_at = now

    idx = get_item_index()
    remote_ver = await store.get_index_version()
    if remote_ver <= 0 or remote_ver <= idx.version:
        return

    snap = await store.load_index_snapshot()
    if snap is not None:
        ver, b64 = snap
        await asyncio.to_thread(idx.load_from_snapshot_b64, b64, version=ver)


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


async def _catalog_sync_loop(*, run_immediately: bool = False) -> None:
    """기동 직후(아티팩트 부재 시) 및 주기적으로 카탈로그 자동 동기화"""
    if run_immediately:
        try:
            await sync_catalog_items()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[Recommender 초기 카탈로그 동기화 실패]: {e}")

    while True:
        await asyncio.sleep(constant.REC_CATALOG_SYNC_INTERVAL_SECONDS)
        try:
            await sync_catalog_items()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[Recommender 주기 카탈로그 동기화 오류]: {e}")


async def startup() -> None:
    """서버 시작 시 Redis 중앙 스냅샷(1순위) -> 디스크 아티팩트(2순위) 로드 후 루프 시작"""
    idx = get_item_index()
    loaded = False

    snap = await store.load_index_snapshot()
    if snap is not None:
        ver, b64 = snap
        loaded = await asyncio.to_thread(idx.load_from_snapshot_b64, b64, version=ver)

    if not loaded:
        loaded = idx.load(setting.REC_ARTIFACT_DIR)

    if loaded:
        logger.info(f"Recommender 준비 완료 ({idx.item_count}건, v{idx.version})")
    else:
        logger.info(
            f"Recommender 스냅샷/아티팩트 없음 ({setting.REC_ARTIFACT_DIR}) — 백그라운드 초기 동기화 대기"
        )

    if not _scheduler_tasks:
        _scheduler_tasks.append(asyncio.create_task(_writeback_loop()))
        _scheduler_tasks.append(
            asyncio.create_task(
                _catalog_sync_loop(
                    run_immediately=(not loaded and constant.REC_AUTO_SYNC_ON_STARTUP)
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


def get_status() -> dict[str, Any]:
    idx = get_item_index()
    return {
        "status": "READY" if idx.is_ready else "NOT_READY",
        "index_ready": idx.is_ready,
        "item_count": idx.item_count,
        "index_version": idx.version,
        "ingest_configured": ingest_client.is_ingest_configured(),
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
        "artifact_dir": setting.REC_ARTIFACT_DIR,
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
    await ensure_latest_index()
    idx = get_item_index()
    if not idx.is_ready:
        return RecommendationPage(items=[], page=page, size=size, hasNext=False, degraded=True)

    state = await load_or_init_user_taste(
        user_uuid, idx, refresh_interval=METRICS_REFRESH_INTERVAL_SECONDS
    )
    sticky_keys = {k for k, cnt in state.revisit_counts.items() if cnt >= 1}
    has_filters = has_active_filters(filters)

    pool = None if has_filters else await store.get_cached_candidates(user_uuid, category)
    if pool is None:
        lock_acquired = (
            False if has_filters else await store.acquire_candidate_lock(user_uuid, category)
        )
        if not has_filters and not lock_acquired:
            for _ in range(3):
                await asyncio.sleep(0.08)
                pool = await store.get_cached_candidates(user_uuid, category)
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
                pool = await asyncio.to_thread(
                    score_personalized_candidates,
                    idx,
                    category,
                    state,
                    merged_fandom,
                    global_trends,
                    filters,
                )
                if not has_filters:
                    await store.cache_candidates(user_uuid, category, pool)
            finally:
                if lock_acquired:
                    await store.release_candidate_lock(user_uuid, category)

    if page == 0:
        selected = sample_refresh_page(pool, sticky_keys=sticky_keys, size=size)
        has_next = len(pool) > size
    else:
        start = page * size
        end = start + size
        capped = apply_diversity_cap(pool, sticky_keys=sticky_keys, limit=end)
        selected = capped[start:end]
        has_next = len(capped) > end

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
    await ensure_latest_index()
    idx = get_item_index()
    if not idx.is_ready:
        return RecommendationPage(items=[], page=page, size=size, hasNext=False, degraded=True)

    has_filters = has_active_filters(filters)
    cached = None if has_filters else await store.get_cached_popular(category)
    if cached is None:
        target_type: TargetType = CATEGORY_TO_TARGET_TYPE[category]  # type: ignore[assignment]
        global_trends = await store.get_global_trends(category, top_k=100)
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
            total = 0.60 * t_score + 0.30 * p_score + 0.10 * f_score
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
        cached = apply_diversity_cap(scored, sticky_keys=set(), limit=100)
        if not has_filters:
            await store.cache_popular(category, cached)

    start = page * size
    end = start + size
    return RecommendationPage(
        items=[to_recommended_item(e) for e in cached[start:end]],
        page=page,
        size=size,
        hasNext=len(cached) > end,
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

    user_vec = await load_user_vector(user_uuid)

    raw_neighbors = await asyncio.to_thread(
        idx.search,
        anchor_vec,
        target_type=target_type,
        top_k=max(size * 3, 30),
        exclude_keys={anchor_key},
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
    return RecommendationPage(
        items=[to_recommended_item(e) for e in scored[:size]],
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
    anchor_vec = idx.get_rec_vector(f"ARTIST:{artist_id}")
    if anchor_vec is None:
        return []

    neighbors = await asyncio.to_thread(
        idx.search,
        anchor_vec,
        target_type="ARTIST",
        top_k=size,
        exclude_keys=excluded_keys,
        active_only=True,
    )
    items: list[dict[str, Any]] = []
    for key, _ in neighbors:
        rec = idx.get_item_meta(key)
        if rec:
            items.append(rec.payload)
    return items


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

    text_hits = await asyncio.to_thread(
        idx.search_text,
        q_vec,
        target_types=target_types,
        top_k=max(size * 3, 30),
        active_only=True,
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
        behav_hits = await asyncio.to_thread(
            idx.search,
            cluster_center,
            target_types=target_types,
            top_k=max(size * 3, 30),
            active_only=True,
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
    """실시간 행동 피드백을 유저 취향 좌표 · 친화도 · 피로도/Sticky · 트렌드에 즉시 반영"""
    await apply_feedback_to_user(
        user_uuid,
        feedback,
        get_item_index(),
        refresh_interval=METRICS_REFRESH_INTERVAL_SECONDS,
    )


async def sync_catalog_items() -> int:
    """백엔드 공개 카탈로그/공연 API에서 아이템 전체 동기화"""
    global _last_synced_at
    count = await sync_catalog_to_index(save_artifact=True)
    if count > 0:
        _last_synced_at = time.time()
        await clear_popular_cache()
    return count


async def upsert_item_from_backend(target_type: TargetType, item_id: int) -> bool:
    """관리자 등록/수정 직후 단일 아이템 1건만 즉시 임베딩 및 인덱스 반영"""
    rec = await upsert_single_item_from_backend(target_type, item_id, save_artifact=True)
    if rec is None:
        return False
    await clear_popular_cache()
    return True


async def remove_item_from_index(target_type: TargetType, item_id: int) -> bool:
    """단일 아이템을 인덱스에서 즉시 제거하고 Redis 스냅샷 전파"""
    idx = get_item_index()
    key = f"{target_type}:{item_id}"
    if idx.get_item_meta(key) is None:
        return False
    idx.remove_item(key)
    new_ver = await store.save_index_snapshot(idx.to_snapshot_b64())
    if new_ver > 0:
        idx.set_version(new_ver)
    await clear_popular_cache()
    return True


async def reload_artifact() -> bool:
    """디스크에 배포된 최신 학습 아티팩트(.npz + metadata.json) 무중단 핫 리로드 및 Redis 전파"""
    idx = get_item_index()
    loaded = await asyncio.to_thread(idx.load, setting.REC_ARTIFACT_DIR)
    if loaded:
        new_ver = await store.save_index_snapshot(idx.to_snapshot_b64())
        if new_ver > 0:
            idx.set_version(new_ver)
        await clear_popular_cache()
    return loaded


async def clear_popular_cache() -> None:
    """전 카테고리 인기 목록 Redis 캐시 초기화"""
    await store.clear_popular_cache()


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
