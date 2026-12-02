"""유저 취향 상태(UserTasteState) 관리 · 행동 가중치 · 백엔드 메트릭 주기 동기화 모듈."""

import time
from typing import Any

import numpy as np

from app.config import constant, logger, setting
from . import ingest_client, store
from .embedding import l2_normalize
from .index import ItemIndex
from .schemas import (
    FeedbackRequest,
    TARGET_TYPE_TO_CATEGORY,
    UserTasteState,
)
from .scoring import time_decay_factor, top_positive_artists

METRIC_WEIGHTS: dict[str, float] = {
    "DETAIL_VIEW": 1.0,
    "PREVIEW_PLAY": 1.5,
    "RECOMMEND_CLICK": 2.0,
    "DWELL": 2.5,
    "SEARCH_CLICK": 2.5,
    "SEARCH": 2.0,
    "SHARE": 3.0,
    "EXTERNAL_LINK_CLICK": 2.0,
    "CART_ADD": 3.5,
    "FOLLOW": 4.5,
    "PURCHASE": 5.0,
    "BOOKING": 5.0,
    "CART_REMOVE": -1.0,
    "SKIP": -1.5,
    "BOUNCE": -2.0,
    "UNFOLLOW": -4.0,
    "DISLIKE": -5.0,
}

REVISIT_METRICS: set[str] = {
    "DETAIL_VIEW",
    "DWELL",
    "PREVIEW_PLAY",
    "RECOMMEND_CLICK",
    "SEARCH_CLICK",
    "CART_ADD",
    "SHARE",
}

CACHE_INVALIDATING_METRICS: set[str] = {
    "DETAIL_VIEW",
    "DWELL",
    "CART_ADD",
    "FOLLOW",
    "UNFOLLOW",
    "PURCHASE",
    "BOOKING",
    "DISLIKE",
    "BOUNCE",
}

# 프론트 analytics.ts 기준 DWELL metricValue 단위: 밀리초(ms)
DWELL_BOUNCE_THRESHOLD_MS: float = 3000.0
DWELL_DEEP_THRESHOLD_MS: float = 30000.0


def resolve_metric_weight(metric_type: str, metric_value: float = 0.0) -> tuple[str, float]:
    """행동 태그(metricType) + 측정값(metricValue) -> (실효 태그, AI 내부 가중치)."""
    m_type = metric_type.upper()
    if m_type == "DWELL":
        if 0 < metric_value < DWELL_BOUNCE_THRESHOLD_MS:
            return "BOUNCE", METRIC_WEIGHTS["BOUNCE"]
        if metric_value >= DWELL_DEEP_THRESHOLD_MS:
            return "DWELL", max(METRIC_WEIGHTS["DWELL"], 3.0)
        return "DWELL", METRIC_WEIGHTS["DWELL"]
    return m_type, METRIC_WEIGHTS.get(m_type, 1.0)


def rebuild_taste_from_metrics(
    idx: ItemIndex,
    metrics: list[dict[str, Any]],
) -> UserTasteState:
    """백엔드 행동 기록(/ingest/members/{userId}/metrics)으로 UserTasteState 재구성"""
    state = UserTasteState(updated_at=time.time())
    if not metrics:
        return state

    vec_sum = np.zeros(constant.REC_EMBED_DIM, dtype=np.float32)
    vec_weight_total = 0.0

    for ev in metrics:
        if not isinstance(ev, dict):
            continue
        t_type = str(ev.get("targetType") or "").upper()
        t_id = ev.get("targetId")
        m_type = str(ev.get("metricType") or "").upper()
        if not t_type or t_id is None or not m_type:
            continue

        item_key = f"{t_type}:{t_id}"
        try:
            m_val = float(ev.get("metricValue") or 0.0)
        except (TypeError, ValueError):
            m_val = 0.0
        eff_type, weight = resolve_metric_weight(m_type, m_val)

        rec = idx.get_item_meta(item_key)
        item_vec = idx.get_rec_vector(item_key)
        if item_vec is not None:
            vec_sum += (weight / 5.0) * item_vec
            vec_weight_total += abs(weight)

        if rec is not None:
            for aid in rec.artist_ids:
                k = str(aid)
                state.artist_affinity[k] = round(state.artist_affinity.get(k, 0.0) + weight, 4)
            for g in rec.genres:
                state.genre_affinity[g] = round(state.genre_affinity.get(g, 0.0) + weight * 0.5, 4)
            if rec.region and weight > 0:
                state.preferred_regions[rec.region] = round(
                    state.preferred_regions.get(rec.region, 0.0) + 1.0, 4
                )

        if eff_type in REVISIT_METRICS:
            state.revisit_counts[item_key] = state.revisit_counts.get(item_key, 0) + 1
        if eff_type in ("BOOKING", "PURCHASE") and item_key not in state.purchased_items:
            state.purchased_items.append(item_key)
        if eff_type == "DISLIKE" and item_key not in state.disliked_items:
            state.disliked_items.append(item_key)

    if vec_weight_total > 0 and float(np.linalg.norm(vec_sum)) > 1e-12:
        state.vector = l2_normalize(vec_sum).tolist()

    return state


async def _record_new_metrics_to_trends(
    metrics: list[dict[str, Any]],
    state: UserTasteState,
    prev_synced_ids: list[str],
) -> list[str]:
    """백엔드에서 새로 유입된 메트릭만 중복 없이 글로벌/팬덤 트렌드 ZSET에 반영"""
    seen = set(prev_synced_ids)
    updated_ids = list(prev_synced_ids)
    top_fan_artists = top_positive_artists(state, limit=3)

    for ev in metrics:
        if not isinstance(ev, dict):
            continue
        t_type = str(ev.get("targetType") or "").upper()
        t_id = ev.get("targetId")
        m_type = str(ev.get("metricType") or "").upper()
        if not t_type or t_id is None or not m_type:
            continue

        raw_mid = str(ev.get("metricId") or "").strip()
        dedup_id = raw_mid or f"{t_type}:{t_id}:{m_type}:{ev.get('occurredAt') or ''}"
        if dedup_id in seen:
            continue
        seen.add(dedup_id)
        updated_ids.append(dedup_id)

        category = TARGET_TYPE_TO_CATEGORY.get(t_type)
        if category is None:
            continue

        try:
            m_val = float(ev.get("metricValue") or 0.0)
        except (TypeError, ValueError):
            m_val = 0.0
        _, weight = resolve_metric_weight(m_type, m_val)

        await store.record_trend_event(
            category=category,
            item_key=f"{t_type}:{t_id}",
            delta=weight,
            fan_artist_ids=top_fan_artists,
        )

    return updated_ids[-200:]


async def _refresh_taste_from_backend_metrics(
    user_uuid: str,
    existing: UserTasteState,
    idx: ItemIndex,
    now_ts: float,
) -> UserTasteState:
    """백엔드 행동 기록(/ingest/members/{userId}/metrics)을 주기적으로 당겨와 취향·트렌드 갱신"""
    metrics = await ingest_client.fetch_member_metrics(user_uuid, limit=100)
    if not metrics:
        existing.metrics_synced_at = now_ts
        await store.save_user_taste(user_uuid, existing, mark_dirty=False)
        return existing

    rebuilt = rebuild_taste_from_metrics(idx, metrics)
    rebuilt.impression_counts = dict(existing.impression_counts)
    rebuilt.seen_fresh_items = list(existing.seen_fresh_items)
    for key in existing.disliked_items:
        if key not in rebuilt.disliked_items:
            rebuilt.disliked_items.append(key)

    rebuilt.synced_metric_ids = await _record_new_metrics_to_trends(
        metrics, rebuilt, existing.synced_metric_ids
    )
    rebuilt.metrics_synced_at = now_ts
    rebuilt.updated_at = now_ts

    await store.save_user_taste(user_uuid, rebuilt, mark_dirty=True)
    await store.invalidate_user_candidates(user_uuid, index_version=idx.version)
    if setting.is_recommend_log_enabled:
        logger.info(
            f"[추천 행동 동기화] user={user_uuid}, fetched_metrics={len(metrics)}, "
            f"top_artists={top_positive_artists(rebuilt, limit=3)}, "
            f"has_vec={bool(rebuilt.vector)}, synced_ids={len(rebuilt.synced_metric_ids)}"
        )
    return rebuilt


async def load_or_init_user_taste(
    user_uuid: str,
    idx: ItemIndex,
    *,
    refresh_interval: float,
) -> UserTasteState:
    """Redis 우선 조회 -> 백엔드 임베딩 복구 -> 백엔드 행동 기록(metrics) 주기적 동기화 -> 빈 상태"""
    now_ts = time.time()
    state = await store.get_user_taste(user_uuid)
    if state is not None:
        if (
            ingest_client.is_ingest_configured()
            and (now_ts - state.metrics_synced_at) >= refresh_interval
        ):
            return await _refresh_taste_from_backend_metrics(user_uuid, state, idx, now_ts)
        if setting.is_recommend_log_enabled:
            logger.info(
                f"[추천 취향 로드] user={user_uuid}, source=redis_cache, "
                f"top_artists={top_positive_artists(state, limit=3)}, has_vec={bool(state.vector)}"
            )
        return state

    backed_up = await ingest_client.fetch_member_embedding(user_uuid)
    if backed_up:
        try:
            restored = UserTasteState.model_validate(backed_up)
            if (
                ingest_client.is_ingest_configured()
                and (now_ts - restored.metrics_synced_at) >= refresh_interval
            ):
                return await _refresh_taste_from_backend_metrics(user_uuid, restored, idx, now_ts)
            await store.save_user_taste(user_uuid, restored, mark_dirty=False)
            if setting.is_recommend_log_enabled:
                logger.info(
                    f"[추천 취향 로드] user={user_uuid}, source=backend_embedding, "
                    f"top_artists={top_positive_artists(restored, limit=3)}"
                )
            return restored
        except Exception as e:
            logger.debug(f"[회원 벡터 복원 스킵] ({user_uuid}): {e}")

    metrics = await ingest_client.fetch_member_metrics(user_uuid, limit=100)
    if metrics:
        rebuilt = rebuild_taste_from_metrics(idx, metrics)
        rebuilt.synced_metric_ids = await _record_new_metrics_to_trends(metrics, rebuilt, [])
        rebuilt.metrics_synced_at = now_ts
        await store.save_user_taste(user_uuid, rebuilt, mark_dirty=True)
        if setting.is_recommend_log_enabled:
            logger.info(
                f"[추천 취향 로드] user={user_uuid}, source=backend_metrics_init, "
                f"fetched_metrics={len(metrics)}, top_artists={top_positive_artists(rebuilt, limit=3)}"
            )
        return rebuilt

    if setting.is_recommend_log_enabled:
        logger.info(
            f"[추천 취향 로드] user={user_uuid}, source=cold_start "
            f"(ingest_configured={ingest_client.is_ingest_configured()})"
        )
    return UserTasteState(updated_at=now_ts, metrics_synced_at=now_ts)


async def load_user_vector(user_uuid: str | None) -> np.ndarray | None:
    """선택적 로그인 유저의 정규화된 취향 벡터 조회 (미세 개인화용)"""
    if not user_uuid:
        return None
    state = await store.get_user_taste(user_uuid)
    if state and state.vector and len(state.vector) == constant.REC_EMBED_DIM:
        return l2_normalize(np.asarray(state.vector, dtype=np.float32))
    return None


async def apply_feedback_to_user(
    user_uuid: str,
    feedback: FeedbackRequest,
    idx: ItemIndex,
    *,
    refresh_interval: float,
) -> None:
    """실시간 행동 피드백을 유저 취향 좌표 · 친화도 · 피로도/Sticky · 트렌드에 즉시 반영"""
    item_key = f"{feedback.target_type}:{feedback.target_id}"
    rec = idx.get_item_meta(item_key)
    item_vec = idx.get_rec_vector(item_key)

    now_ts = time.time()
    state = await load_or_init_user_taste(user_uuid, idx, refresh_interval=refresh_interval)
    decay = time_decay_factor(state.updated_at, now_ts)

    eff_type, weight = resolve_metric_weight(feedback.metric_type, feedback.metric_value)

    # 1. 기존 친화도 시간 감쇠
    state.artist_affinity = {
        k: round(v * decay, 4)
        for k, v in state.artist_affinity.items()
        if abs(v * decay) > 0.05
    }
    state.genre_affinity = {
        k: round(v * decay, 4)
        for k, v in state.genre_affinity.items()
        if abs(v * decay) > 0.05
    }

    # 2. 유저 벡터 실시간 이동 (Time Decay + 행동 가중치)
    if item_vec is not None:
        lr = 0.25 if weight > 0 else 0.15
        if state.vector and len(state.vector) == constant.REC_EMBED_DIM:
            prev = np.asarray(state.vector, dtype=np.float32) * decay
            updated = l2_normalize(prev + lr * (weight / 5.0) * item_vec)
        else:
            updated = l2_normalize(item_vec if weight > 0 else -0.3 * item_vec)
        state.vector = updated.tolist()

    # 3. 크로스 카테고리 전이용 아티스트/장르/지역 친화도 갱신
    artist_ids = list(rec.artist_ids) if rec else []
    if feedback.artist_id is not None and feedback.artist_id not in artist_ids:
        artist_ids.append(feedback.artist_id)

    for aid in artist_ids:
        key = str(aid)
        state.artist_affinity[key] = round(state.artist_affinity.get(key, 0.0) + weight, 4)

    if rec:
        for g in rec.genres:
            state.genre_affinity[g] = round(state.genre_affinity.get(g, 0.0) + weight * 0.5, 4)
        if rec.region and weight > 0:
            state.preferred_regions[rec.region] = round(
                state.preferred_regions.get(rec.region, 0.0) + 1.0, 4
            )

    # 4. Sticky Retention / 소비완료 / 관심없음 기록
    if eff_type in REVISIT_METRICS:
        state.revisit_counts[item_key] = state.revisit_counts.get(item_key, 0) + 1
    if eff_type in ("BOOKING", "PURCHASE"):
        if item_key not in state.purchased_items:
            state.purchased_items = (state.purchased_items + [item_key])[-100:]
    if eff_type == "DISLIKE":
        if item_key not in state.disliked_items:
            state.disliked_items = (state.disliked_items + [item_key])[-100:]

    state.updated_at = now_ts
    await store.save_user_taste(user_uuid, state, mark_dirty=True)

    # 5. 실시간 팬덤/전체 트렌드 ZSET 반영
    category = TARGET_TYPE_TO_CATEGORY.get(feedback.target_type)
    if category is not None:
        await store.record_trend_event(
            category=category,
            item_key=item_key,
            delta=weight,
            fan_artist_ids=top_positive_artists(state, limit=3),
        )

    # 6. 강한 행동 시 후보군 캐시 즉시 무효화
    if eff_type in CACHE_INVALIDATING_METRICS:
        await store.invalidate_user_candidates(user_uuid, index_version=idx.version)
