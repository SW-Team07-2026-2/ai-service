"""운영 컨테이너 경량화(PyTorch 미포함)를 위한 순수 NumPy BPR + Hard Negative 자체 학습 모듈."""

import math
import random
from typing import Any

import numpy as np

from app.config import constant
from .embedding import l2_normalize, project_text_to_rec
from .schemas import ItemRecord
from .taste import resolve_metric_weight

__all__ = [
    "train_numpy_bpr",
    "evaluate_ranking_numpy",
]

_MIN_REAL_USERS = 2
_MIN_REAL_TRIPLES = 10


def _build_real_training_triples(
    records: list[ItemRecord],
    metrics: list[dict[str, Any]],
    *,
    negatives_per_positive: int = 3,
    seed: int = 42,
) -> tuple[int, list[tuple[int, int, int, float]], list[tuple[int, int]]]:
    """실제 백엔드 행동 메트릭(/ingest/metrics)으로 BPR 삼중항(user, pos, neg, weight)과
    시간순 Leave-One-Out 평가 쌍(eval_pairs)을 생성.

    - SEARCH 등 targetId가 없는 이벤트나 현재 카탈로그에 없는 아이템은 자동 스킵.
    - 순 가중치 > 0 아이템은 긍정 샘플, 순 가중치 < 0(BOUNCE/DISLIKE/UNFOLLOW/SKIP 등)은
      실제 Hard Negative(가중치 2.0배)로 활용한다.
    """
    n_items = len(records)
    if n_items < 2 or not metrics:
        return 0, [], []

    key_to_idx = {rec.item_key: i for i, rec in enumerate(records)}
    user_scores: dict[str, dict[int, float]] = {}
    user_pos_order: dict[str, list[int]] = {}

    for ev in metrics:
        if not isinstance(ev, dict):
            continue
        uid_raw = ev.get("userId")
        t_type = str(ev.get("targetType") or "").upper()
        t_id = ev.get("targetId")
        m_type = str(ev.get("metricType") or "").upper()
        if uid_raw is None or t_id is None or not t_type or not m_type:
            continue

        item_idx = key_to_idx.get(f"{t_type}:{t_id}")
        if item_idx is None:
            continue

        try:
            m_val = float(ev.get("metricValue") or 0.0)
        except (TypeError, ValueError):
            m_val = 0.0
        _, weight = resolve_metric_weight(m_type, m_val)

        uid = str(uid_raw)
        scores = user_scores.setdefault(uid, {})
        scores[item_idx] = scores.get(item_idx, 0.0) + weight
        if weight > 0:
            order = user_pos_order.setdefault(uid, [])
            if item_idx in order:
                order.remove(item_idx)
            order.append(item_idx)

    rng = random.Random(seed)
    all_indices = list(range(n_items))
    triples: list[tuple[int, int, int, float]] = []
    eval_pairs: list[tuple[int, int]] = []
    real_user_idx = 0

    for uid, scores in user_scores.items():
        pos_items = [idx for idx in user_pos_order.get(uid, []) if scores.get(idx, 0.0) > 0.0]
        if not pos_items:
            continue

        hard_negs = [idx for idx, s in scores.items() if s < 0.0]
        hard_neg_set = set(hard_negs)
        pos_set = set(pos_items)

        # 시간순 마지막 긍정 아이템을 Leave-One-Out 평가용으로 분리 (최소 2개 이상일 때)
        if len(pos_items) >= 2:
            holdout = pos_items[-1]
            train_pos = pos_items[:-1]
            eval_pairs.append((real_user_idx, holdout))
        else:
            train_pos = pos_items

        unobserved = [i for i in all_indices if i not in pos_set and i not in hard_neg_set]
        if not unobserved and not hard_negs:
            continue

        for pos in train_pos:
            pos_strength = min(2.5, 1.0 + math.log1p(max(0.0, scores[pos])) * 0.45)

            # 1) 명시적 부정 행동(BOUNCE/DISLIKE/UNFOLLOW 등) 기반 실제 Hard Negative
            if hard_negs:
                sampled_hard = (
                    hard_negs
                    if len(hard_negs) <= 2
                    else rng.sample(hard_negs, 2)
                )
                for neg in sampled_hard:
                    triples.append((real_user_idx, pos, neg, pos_strength * 2.0))

            # 2) 미관측 아이템 네거티브 샘플링
            if unobserved:
                k_neg = min(negatives_per_positive, len(unobserved))
                for neg in rng.sample(unobserved, k_neg):
                    triples.append((real_user_idx, pos, neg, pos_strength))

        real_user_idx += 1

    return real_user_idx, triples, eval_pairs


def _build_training_triples(
    records: list[ItemRecord],
    *,
    num_users: int = 200,
    interactions_per_user: int = 10,
    seed: int = 42,
) -> tuple[list[tuple[int, int, int, float]], list[tuple[int, int]]]:
    """장르 · 아티스트 · 무드 클러스터 기반 BPR 학습 삼중항(user, pos, neg, neg_weight) 생성.

    - 같은 아티스트의 타 카테고리(아티스트·음반·굿즈·공연)와 같은 장르/무드 아이템을 긍정 쌍으로 묶어
      크로스 카테고리 전이와 장르 분리를 동시에 학습한다.
    - Hard Negative(타 클러스터 아이템)는 2.0배 가중치를 부여한다.
    """
    n_items = len(records)
    if n_items < 2:
        return [], []

    rng = random.Random(seed)
    by_genre: dict[str, list[int]] = {}
    by_artist: dict[int, list[int]] = {}
    for idx, rec in enumerate(records):
        primary_g = rec.genres[0] if rec.genres else "ETC"
        by_genre.setdefault(primary_g, []).append(idx)
        for aid in rec.artist_ids:
            by_artist.setdefault(aid, []).append(idx)

    genre_keys = list(by_genre.keys())
    all_indices = list(range(n_items))
    triples: list[tuple[int, int, int, float]] = []
    eval_pairs: list[tuple[int, int]] = []

    for u in range(num_users):
        fav_genre = genre_keys[u % len(genre_keys)]
        pos_pool = list(by_genre[fav_genre])

        # 아티스트 단위 크로스 카테고리 연결 보강
        if pos_pool:
            anchor_rec = records[rng.choice(pos_pool)]
            for aid in anchor_rec.artist_ids:
                for rel_idx in by_artist.get(aid, []):
                    if rel_idx not in pos_pool:
                        pos_pool.append(rel_idx)

        neg_pool = [i for i in all_indices if i not in pos_pool]
        if not neg_pool:
            neg_pool = all_indices

        for step in range(interactions_per_user):
            pos = rng.choice(pos_pool)
            neg = rng.choice(neg_pool)
            if pos == neg:
                continue
            neg_weight = 2.0 if (step % 4 == 0) else 1.0
            triples.append((u, pos, neg, neg_weight))

        eval_pairs.append((u, rng.choice(pos_pool)))

    return triples, eval_pairs


def evaluate_ranking_numpy(
    user_vecs: np.ndarray,
    item_vecs: np.ndarray,
    eval_pairs: list[tuple[int, int]],
    *,
    k: int = 10,
) -> dict[str, float]:
    """Hit Rate@K · NDCG@K 오프라인 랭킹 평가"""
    if not eval_pairs or len(item_vecs) == 0:
        return {"hit_rate_at_10": 0.0, "ndcg_at_10": 0.0}

    scores_mat = user_vecs @ item_vecs.T
    hits = 0.0
    ndcg_sum = 0.0
    top_k = min(k, item_vecs.shape[0])

    for u, target in eval_pairs:
        row = scores_mat[u]
        top_indices = np.argpartition(-row, top_k - 1)[:top_k]
        top_sorted = top_indices[np.argsort(-row[top_indices])]
        pos_matches = np.where(top_sorted == target)[0]
        if len(pos_matches) > 0:
            rank = int(pos_matches[0]) + 1
            hits += 1.0
            ndcg_sum += 1.0 / math.log2(rank + 1)

    total = len(eval_pairs)
    return {
        "hit_rate_at_10": round(hits / total, 4),
        "ndcg_at_10": round(ndcg_sum / total, 4),
    }


def train_numpy_bpr(
    records: list[ItemRecord],
    text_matrix: np.ndarray,
    *,
    metrics: list[dict[str, Any]] | None = None,
    projector: dict[str, np.ndarray] | None = None,
    embed_dim: int = constant.REC_EMBED_DIM,
    epochs: int = 20,
    lr: float = 0.05,
    reg: float = 1e-4,
    alpha: float = 0.55,
    seed: int = 42,
) -> tuple[np.ndarray, dict[str, Any]]:
    """순수 NumPy BPR + Hard Negative 학습 후 텍스트 투영 벡터와 블렌딩된 128d rec_matrix 반환.

    - 백엔드 대량 행동 메트릭(`metrics`)이 충분하면 실데이터로 학습한다.
    - 로컬 개발 환경이나 초기 데이터 부족 시 장르·아티스트 클러스터 기반 합성 데이터로 안전하게 폴백한다.
    """
    n_items = len(records)
    metrics_count = len(metrics) if metrics else 0
    if n_items < 2 or len(text_matrix) != n_items:
        base_rec = project_text_to_rec(text_matrix, projector) if len(text_matrix) > 0 else np.zeros((0, embed_dim), dtype=np.float32)
        return base_rec, {
            "num_items": n_items,
            "epochs": 0,
            "final_loss": 0.0,
            "hit_rate_at_10": 0.0,
            "ndcg_at_10": 0.0,
            "alpha": alpha,
            "data_source": "none",
            "metrics_count": metrics_count,
            "real_users": 0,
            "training_triples": 0,
        }

    text_proj = l2_normalize(project_text_to_rec(text_matrix, projector))
    real_users, real_triples, real_eval = (
        _build_real_training_triples(records, metrics, seed=seed)
        if metrics
        else (0, [], [])
    )

    if real_users >= _MIN_REAL_USERS and len(real_triples) >= _MIN_REAL_TRIPLES:
        data_source = "real_metrics"
        num_users = real_users
        triples = real_triples
        eval_pairs = real_eval
    else:
        data_source = "synthetic_fallback"
        num_users = min(300, max(50, n_items * 2))
        triples, eval_pairs = _build_training_triples(records, num_users=num_users, seed=seed)

    rng = np.random.default_rng(seed)
    user_vecs = l2_normalize(rng.normal(0.0, 0.1, size=(num_users, embed_dim)).astype(np.float32))
    behav_vecs = text_proj.copy()

    py_rng = random.Random(seed)
    last_loss = 0.0

    for _ in range(max(1, epochs)):
        py_rng.shuffle(triples)
        epoch_loss = 0.0
        for u, pos, neg, neg_w in triples:
            u_v = user_vecs[u]
            p_v = behav_vecs[pos]
            n_v = behav_vecs[neg]

            diff = float(np.dot(u_v, p_v - n_v))
            # 수치 안정적 sigmoid(-diff) 및 -log(sigmoid(diff))
            if diff >= 0:
                exp_neg = math.exp(-diff)
                sig_neg = exp_neg / (1.0 + exp_neg)
                loss = math.log1p(exp_neg)
            else:
                exp_pos = math.exp(diff)
                sig_neg = 1.0 / (1.0 + exp_pos)
                loss = -diff + math.log1p(exp_pos)

            epoch_loss += neg_w * loss
            step = lr * neg_w * sig_neg

            grad_u = step * (p_v - n_v) - lr * reg * u_v
            grad_p = step * u_v - lr * reg * p_v
            grad_n = -step * u_v - lr * reg * n_v

            user_vecs[u] = u_v + grad_u
            behav_vecs[pos] = p_v + grad_p
            behav_vecs[neg] = n_v + grad_n

        last_loss = epoch_loss / max(len(triples), 1)

    behav_norm = l2_normalize(behav_vecs)
    final_rec = l2_normalize(alpha * text_proj + (1.0 - alpha) * behav_norm).astype(np.float32)
    eval_metrics = evaluate_ranking_numpy(l2_normalize(user_vecs), final_rec, eval_pairs, k=10)

    return final_rec, {
        "num_items": n_items,
        "epochs": epochs,
        "final_loss": round(last_loss, 4),
        "alpha": alpha,
        "data_source": data_source,
        "metrics_count": metrics_count,
        "real_users": real_users,
        "training_triples": len(triples),
        **eval_metrics,
    }
