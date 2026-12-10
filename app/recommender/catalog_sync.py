"""백엔드 공개 v2 API에서 아티스트·앨범/트랙·피지컬·굿즈·공연을 수집해 이중 인덱스를 동기화."""

import asyncio
import hashlib
import time
from typing import Any

import numpy as np

from app.config import constant, logger, setting
from app.server.http import get_backend_client
from . import qdrant_store, store
from .embedding import (
    build_artist_doc,
    build_concert_doc,
    build_goods_doc,
    build_physical_album_doc,
    embed_texts,
    project_text_to_rec,
)
from .index import get_item_index
from .schemas import ItemRecord, TargetType


def compute_embed_hash(text_doc: str) -> str:
    return hashlib.sha256(text_doc.strip().encode("utf-8")).hexdigest()[:16]

__all__ = [
    "fetch_all_catalog_records",
    "sync_catalog_to_index",
    "sync_availability_to_index",
    "refresh_single_item_availability",
    "upsert_single_item_from_backend",
]

_SINGLE_AVAILABILITY_COOLDOWN_SECONDS = 2.0
_recent_single_availability_refresh: dict[str, float] = {}


def _backend_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    if setting.BACKEND_HOST.strip():
        headers["Host"] = setting.BACKEND_HOST.strip()
    return headers


async def _fetch_paginated(
    path: str,
    *,
    page_size: int = 50,
    extra_params: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """v2 PageResult({items, page, size, hasNext}) 엔드포인트 전체 순회"""
    base = setting.BACKEND_URL.rstrip("/")
    client = get_backend_client()
    headers = _backend_headers()
    collected: list[dict[str, Any]] = []
    page = 0

    while True:
        params: dict[str, Any] = {"page": page, "size": page_size}
        if extra_params:
            params.update(extra_params)
        res = await client.get(
            f"{base}{path}",
            params=params,
            headers=headers,
            timeout=constant.BACKEND_HTTP_TIMEOUT_SECONDS,
        )
        if res.status_code != 200:
            logger.warning(f"[카탈로그 동기화] {path} page={page} status={res.status_code}")
            break
        body = res.json()
        if not isinstance(body, dict) or body.get("isSuccess") is False:
            break
        result = body.get("result") or {}
        items = result.get("items") or []
        if not items:
            break
        collected.extend(items)
        if not result.get("hasNext"):
            break
        page += 1
    return collected


async def _fetch_detail(path: str) -> dict[str, Any] | None:
    base = setting.BACKEND_URL.rstrip("/")
    try:
        res = await get_backend_client().get(
            f"{base}{path}",
            headers=_backend_headers(),
            timeout=constant.BACKEND_HTTP_TIMEOUT_SECONDS,
        )
        if res.status_code != 200:
            return None
        body = res.json()
        if isinstance(body, dict) and body.get("isSuccess") is not False:
            result = body.get("result")
            return result if isinstance(result, dict) else None
    except Exception as e:
        logger.debug(f"[상세 조회 스킵] {path}: {e}")
    return None


async def fetch_all_catalog_records() -> list[ItemRecord]:
    """백엔드 공개 API에서 4개 카테고리(아티스트·피지컬·굿즈·공연) 메타데이터 수집"""
    artists, albums, physicals, goods, concerts = await asyncio.gather(
        _fetch_paginated("/api/catalog/artists"),
        _fetch_paginated("/api/catalog/albums"),
        _fetch_paginated("/api/catalog/physical-albums"),
        _fetch_paginated("/api/catalog/goods"),
        _fetch_paginated("/api/concerts"),
    )

    # 앨범 상세(트랙별 tempo/moods/emotions/styles 포함) 병렬 조회
    sem = asyncio.Semaphore(8)

    async def _bounded_detail(path: str) -> dict[str, Any] | None:
        async with sem:
            return await _fetch_detail(path)

    album_details_list = await asyncio.gather(
        *(_bounded_detail(f"/api/catalog/albums/{a['id']}") for a in albums if a.get("id"))
    )
    album_by_id: dict[int, dict[str, Any]] = {}
    albums_by_artist: dict[int, list[dict[str, Any]]] = {}
    for alb, detail in zip(albums, album_details_list):
        merged = {**alb, **(detail or {})}
        aid = merged.get("id")
        if aid is not None:
            album_by_id[int(aid)] = merged
        artist_id = merged.get("artistId")
        if artist_id is not None:
            albums_by_artist.setdefault(int(artist_id), []).append(merged)

    artist_details_list = await asyncio.gather(
        *(_bounded_detail(f"/api/catalog/artists/{a['id']}") for a in artists if a.get("id"))
    )

    records: list[ItemRecord] = []
    artist_genres_map: dict[int, list[str]] = {}

    # 1. 아티스트
    gender_count = 0
    comp_count = 0
    for art, detail in zip(artists, artist_details_list):
        merged = {**art, **(detail or {})}
        aid = int(merged["id"])
        genres = [str(g) for g in (merged.get("genres") or [])]
        artist_genres_map[aid] = genres
        art_payload = dict(art)
        gender = art.get("gender") or (detail or {}).get("gender")
        composition = art.get("composition") or (detail or {}).get("composition")
        if gender:
            art_payload["gender"] = str(gender).upper()
            merged["gender"] = art_payload["gender"]
            gender_count += 1
        if composition:
            art_payload["composition"] = str(composition).upper()
            merged["composition"] = art_payload["composition"]
            comp_count += 1
        doc, moods = build_artist_doc(merged, albums_by_artist.get(aid))
        records.append(
            ItemRecord(
                item_key=f"ARTIST:{aid}",
                target_type="ARTIST",
                item_id=aid,
                artist_ids=[aid],
                artist_names=[str(merged.get("name") or "")],
                genres=genres,
                moods=moods,
                is_active=True,
                popularity_prior=float(merged.get("followerCount") or 0.0),
                text_doc=doc,
                payload=art_payload,
            )
        )

    # 2. 피지컬 앨범 (LP/CD/CASSETTE) + 피지컬 없는 디지털 전용 앨범 포함
    covered_album_ids: set[int] = set()
    for item in physicals:
        pid = int(item["id"])
        aid = int(item["artistId"]) if item.get("artistId") is not None else None
        alb_id = int(item["albumId"]) if item.get("albumId") is not None else None
        if alb_id is not None:
            covered_album_ids.add(alb_id)
        parent_alb = album_by_id.get(alb_id or -1)
        doc, genres, moods = build_physical_album_doc(item, parent_alb)
        if not genres and aid is not None:
            genres = list(artist_genres_map.get(aid, []))
        enriched_payload = dict(item)
        if parent_alb:
            sibling_physicals = parent_alb.get("physicalAlbums") or []
            enriched_payload["albumMeta"] = {
                "title": parent_alb.get("title"),
                "type": parent_alb.get("type"),
                "thumbnailUrl": parent_alb.get("thumbnailUrl"),
                "physicalAlbums": [
                    {
                        "id": p.get("id"),
                        "albumId": p.get("albumId") or alb_id,
                        "name": p.get("name"),
                        "format": p.get("format"),
                        "thumbnailUrl": p.get("thumbnailUrl"),
                        "mediaImageUrl": p.get("mediaImageUrl"),
                        "minPrice": p.get("minPrice"),
                        "soldOut": p.get("soldOut"),
                    }
                    for p in sibling_physicals[:4]
                    if isinstance(p, dict) and p.get("id") is not None
                ],
            }
        records.append(
            ItemRecord(
                item_key=f"PHYSICAL_ALBUM:{pid}",
                target_type="PHYSICAL_ALBUM",
                item_id=pid,
                artist_ids=[aid] if aid is not None else [],
                artist_names=[str(item.get("artistName") or "")] if item.get("artistName") else [],
                genres=genres,
                moods=moods,
                is_active=not bool(item.get("soldOut", False)),
                released_at=item.get("releasedAt"),
                text_doc=doc,
                payload=enriched_payload,
            )
        )

    # 피지컬 판본이 없는 디지털 전용 앨범도 앨범 탭에 노출되도록 함께 색인
    for alb_id, alb in album_by_id.items():
        if alb_id in covered_album_ids:
            continue
        aid = int(alb["artistId"]) if alb.get("artistId") is not None else None
        artist_name = str(alb.get("artistName") or "")
        alb_title = str(alb.get("title") or "")
        digital_stub: dict[str, Any] = {
            "id": alb_id,
            "albumId": alb_id,
            "albumTitle": alb_title,
            "name": alb_title,
            "artistId": aid,
            "artistName": artist_name,
            "releasedAt": alb.get("releasedAt"),
            "thumbnailUrl": alb.get("thumbnailUrl"),
            "soldOut": False,
            "isDigitalOnly": True,
            "albumMeta": {
                "title": alb_title,
                "type": alb.get("type"),
                "thumbnailUrl": alb.get("thumbnailUrl"),
                "physicalAlbums": [],
            },
        }
        doc, genres, moods = build_physical_album_doc(digital_stub, alb)
        if not genres and aid is not None:
            genres = list(artist_genres_map.get(aid, []))
        records.append(
            ItemRecord(
                item_key=f"PHYSICAL_ALBUM:album-{alb_id}",
                target_type="PHYSICAL_ALBUM",
                item_id=alb_id,
                artist_ids=[aid] if aid is not None else [],
                artist_names=[artist_name] if artist_name else [],
                genres=genres,
                moods=moods,
                is_active=True,
                released_at=alb.get("releasedAt"),
                text_doc=doc,
                payload=digital_stub,
            )
        )

    # 3. 굿즈
    for item in goods:
        gid = int(item["id"])
        aid = int(item["artistId"]) if item.get("artistId") is not None else None
        genres = list(artist_genres_map.get(aid, [])) if aid is not None else []
        doc = build_goods_doc(item, genres)
        records.append(
            ItemRecord(
                item_key=f"GOODS:{gid}",
                target_type="GOODS",
                item_id=gid,
                artist_ids=[aid] if aid is not None else [],
                artist_names=[str(item.get("artistName") or "")] if item.get("artistName") else [],
                genres=genres,
                is_active=not bool(item.get("soldOut", False)),
                text_doc=doc,
                payload=item,
            )
        )

    # 4. 공연
    for concert in concerts:
        cid = int(concert["id"])
        lineup = concert.get("artists") or []
        aids = [int(a["id"]) for a in lineup if a.get("id") is not None]
        anames = [str(a["name"]) for a in lineup if a.get("name")]
        doc, genres = build_concert_doc(concert)
        venue = concert.get("venue") or {}
        sale_status = str(concert.get("saleStatus") or "ON_SALE").upper()
        records.append(
            ItemRecord(
                item_key=f"CONCERT:{cid}",
                target_type="CONCERT",
                item_id=cid,
                artist_ids=aids,
                artist_names=anames,
                genres=genres,
                region=venue.get("region"),
                is_active=sale_status != "CLOSED",
                released_at=concert.get("startsAt"),
                text_doc=doc,
                payload=concert,
            )
        )

    if setting.is_recommend_log_enabled:
        logger.info(
            f"[추천 동기화 수집] artists={len(artists)}(gender={gender_count}, comp={comp_count}), "
            f"albums={len(albums)}, physical={len(physicals)}, goods={len(goods)}, concerts={len(concerts)}"
        )

    return records


async def sync_catalog_to_index(*, save_artifact: bool = True) -> int:
    """백엔드 카탈로그를 수집해 embed_hash 증분 임베딩 후 ItemIndex 및 Redis 스냅샷 갱신"""
    records = await fetch_all_catalog_records()
    if not records:
        logger.warning("[카탈로그 동기화] 수집된 아이템이 0건입니다.")
        return 0

    for r in records:
        if not r.embed_hash:
            r.embed_hash = compute_embed_hash(r.text_doc)

    idx = get_item_index()
    reused_text: dict[int, np.ndarray] = {}
    reused_rec: dict[int, np.ndarray] = {}
    to_embed_indices: list[int] = []
    to_embed_docs: list[str] = []

    for i, r in enumerate(records):
        old_meta = idx.get_item_meta(r.item_key)
        old_t = idx.get_text_vector(r.item_key)
        old_r = idx.get_rec_vector(r.item_key)
        if old_meta is not None and old_meta.embed_hash == r.embed_hash and old_t is not None:
            reused_text[i] = old_t
            if old_r is not None:
                reused_rec[i] = old_r
        else:
            to_embed_indices.append(i)
            to_embed_docs.append(r.text_doc)

    new_text_vecs = (
        await embed_texts(to_embed_docs, task_type="RETRIEVAL_DOCUMENT")
        if to_embed_docs
        else np.zeros((0, constant.REC_TEXT_EMBED_DIM), dtype=np.float32)
    )

    text_dim = (
        new_text_vecs.shape[1]
        if len(new_text_vecs) > 0
        else (next(iter(reused_text.values())).shape[0] if reused_text else constant.REC_TEXT_EMBED_DIM)
    )
    final_text = np.zeros((len(records), text_dim), dtype=np.float32)
    final_rec = np.zeros((len(records), constant.REC_EMBED_DIM), dtype=np.float32)

    for i, vec in reused_text.items():
        final_text[i] = vec
        final_rec[i] = (
            reused_rec[i]
            if i in reused_rec
            else project_text_to_rec(vec, idx.projector)
        )
    for pos, orig_i in enumerate(to_embed_indices):
        t_vec = new_text_vecs[pos]
        final_text[orig_i] = t_vec
        final_rec[orig_i] = project_text_to_rec(t_vec, idx.projector)

    current_keys = {r.item_key for r in records}
    stale_keys = [old.item_key for old in idx.all_records if old.item_key not in current_keys]

    idx.build(records, final_text, final_rec, projector=idx.projector)
    deleted_stale = 0
    if save_artifact:
        upserted = await qdrant_store.upsert_items(records, final_text, final_rec)
        if upserted <= 0:
            raise RuntimeError("Qdrant 벡터 저장에 실패했습니다.")
        if stale_keys:
            deleted_stale = await qdrant_store.delete_items(stale_keys)
        new_ver = await store.bump_index_version()
        if new_ver > 0:
            idx.set_version(new_ver)

    logger.info(
        f"[카탈로그 증분 동기화 완료] 총 {len(records)}건 "
        f"(신규/변경 임베딩 {len(to_embed_indices)}건, 재사용 {len(reused_text)}건, "
        f"잔여 삭제 {deleted_stale}건, v{idx.version}, storage=qdrant)"
    )
    return len(records)


def _is_option_sold_out(opt: dict[str, Any]) -> bool:
    if bool(opt.get("soldOut", False)):
        return True
    for stock_key in ("qty", "stock", "stockQuantity"):
        val = opt.get(stock_key)
        if isinstance(val, int) and val <= 0:
            return True
    return False


def _extract_product_availability(detail: dict[str, Any]) -> tuple[bool, int | None]:
    """상품 상세 응답(GET /api/catalog/products/{id})에서 목록 DTO 호환 soldOut · minPrice 추출"""
    raw_options = detail.get("options")
    options = [o for o in raw_options if isinstance(o, dict)] if isinstance(raw_options, list) else []

    if options:
        sold_out = all(_is_option_sold_out(o) for o in options)
    else:
        sold_out = bool(detail.get("soldOut", False))

    min_price: int | None = None
    raw_min = detail.get("minPrice")
    if isinstance(raw_min, (int, float)):
        min_price = int(raw_min)
    else:
        avail_prices = [
            int(o["price"])
            for o in options
            if not _is_option_sold_out(o) and isinstance(o.get("price"), (int, float))
        ]
        all_prices = [
            int(o["price"])
            for o in options
            if isinstance(o.get("price"), (int, float))
        ]
        candidates = avail_prices or all_prices
        if candidates:
            min_price = min(candidates)
        elif isinstance(detail.get("price"), (int, float)):
            min_price = int(detail["price"])

    return sold_out, min_price


async def sync_availability_to_index(*, save_artifact: bool = True) -> int:
    """임베딩 API 호출 없이 굿즈·피지컬 앨범·공연의 품절/판매상태/최저가 변경분만 경량 동기화.

    - 변경된 항목만 인메모리 인덱스와 Qdrant에 부분 Upsert하고 인덱스 버전을 올려 전 Pod에 전파한다.
    - 변경이 0건이면 Qdrant 쓰기 및 버전 증가를 생략한다.
    """
    idx = get_item_index()
    if not idx.is_ready:
        return 0

    goods_list, physicals_list, concerts_list = await asyncio.gather(
        _fetch_paginated("/api/catalog/goods"),
        _fetch_paginated("/api/catalog/physical-albums"),
        _fetch_paginated("/api/concerts"),
    )

    changed_map: dict[str, ItemRecord] = {}

    # 1. 굿즈 품절 · 최저가 반영
    for item in goods_list:
        gid = item.get("id")
        if gid is None:
            continue
        key = f"GOODS:{int(gid)}"
        old = idx.get_item_meta(key)
        if old is None:
            continue
        new_sold_out = bool(item.get("soldOut", False))
        new_is_active = not new_sold_out
        old_sold_out = bool(old.payload.get("soldOut", not old.is_active))
        new_min_price = item.get("minPrice")
        old_min_price = old.payload.get("minPrice")

        if (
            old.is_active != new_is_active
            or old_sold_out != new_sold_out
            or (new_min_price is not None and old_min_price != new_min_price)
        ):
            next_payload = dict(old.payload)
            next_payload["soldOut"] = new_sold_out
            if new_min_price is not None:
                next_payload["minPrice"] = new_min_price
            changed_map[key] = old.model_copy(
                update={"is_active": new_is_active, "payload": next_payload}
            )

    # 2. 피지컬 앨범 품절 · 최저가 (+ 형제 판본 albumMeta.physicalAlbums 동기화)
    physical_state_by_id: dict[int, tuple[bool, Any]] = {}
    for item in physicals_list:
        pid = item.get("id")
        if pid is None:
            continue
        pid_int = int(pid)
        new_sold_out = bool(item.get("soldOut", False))
        new_min_price = item.get("minPrice")
        physical_state_by_id[pid_int] = (new_sold_out, new_min_price)

        key = f"PHYSICAL_ALBUM:{pid_int}"
        old = idx.get_item_meta(key)
        if old is None:
            continue
        new_is_active = not new_sold_out
        old_sold_out = bool(old.payload.get("soldOut", not old.is_active))
        old_min_price = old.payload.get("minPrice")

        if (
            old.is_active != new_is_active
            or old_sold_out != new_sold_out
            or (new_min_price is not None and old_min_price != new_min_price)
        ):
            next_payload = dict(old.payload)
            next_payload["soldOut"] = new_sold_out
            if new_min_price is not None:
                next_payload["minPrice"] = new_min_price
            changed_map[key] = old.model_copy(
                update={"is_active": new_is_active, "payload": next_payload}
            )

    if physical_state_by_id:
        for old in idx.all_records:
            if old.target_type != "PHYSICAL_ALBUM":
                continue
            base_rec = changed_map.get(old.item_key, old)
            album_meta = base_rec.payload.get("albumMeta")
            if not isinstance(album_meta, dict):
                continue
            siblings = album_meta.get("physicalAlbums")
            if not isinstance(siblings, list) or not siblings:
                continue
            meta_changed = False
            updated_siblings: list[Any] = []
            for sib in siblings:
                if not isinstance(sib, dict) or sib.get("id") is None:
                    updated_siblings.append(sib)
                    continue
                sib_id = int(sib["id"])
                latest = physical_state_by_id.get(sib_id)
                if latest is None:
                    updated_siblings.append(sib)
                    continue
                sib_sold_out, sib_min_price = latest
                if bool(sib.get("soldOut", False)) != sib_sold_out or (
                    sib_min_price is not None and sib.get("minPrice") != sib_min_price
                ):
                    meta_changed = True
                    next_sib = dict(sib)
                    next_sib["soldOut"] = sib_sold_out
                    if sib_min_price is not None:
                        next_sib["minPrice"] = sib_min_price
                    updated_siblings.append(next_sib)
                else:
                    updated_siblings.append(sib)
            if meta_changed:
                next_payload = dict(base_rec.payload)
                next_payload["albumMeta"] = {**album_meta, "physicalAlbums": updated_siblings}
                changed_map[old.item_key] = base_rec.model_copy(update={"payload": next_payload})

    # 3. 공연 예매 상태(ON_SALE / SCHEDULED / CLOSED) 반영
    for concert in concerts_list:
        cid = concert.get("id")
        if cid is None:
            continue
        key = f"CONCERT:{int(cid)}"
        old = idx.get_item_meta(key)
        if old is None:
            continue
        new_sale_status = str(concert.get("saleStatus") or "ON_SALE").upper()
        new_is_active = new_sale_status != "CLOSED"
        old_sale_status = str(
            old.payload.get("saleStatus") or ("ON_SALE" if old.is_active else "CLOSED")
        ).upper()
        if old.is_active != new_is_active or old_sale_status != new_sale_status:
            next_payload = dict(old.payload)
            next_payload["saleStatus"] = new_sale_status
            changed_map[key] = old.model_copy(
                update={"is_active": new_is_active, "payload": next_payload}
            )

    if not changed_map:
        return 0

    changed_records: list[ItemRecord] = []
    changed_text_vecs: list[np.ndarray] = []
    changed_rec_vecs: list[np.ndarray] = []

    for key, rec in changed_map.items():
        t_vec = idx.get_text_vector(key)
        r_vec = idx.get_rec_vector(key)
        if t_vec is None or r_vec is None:
            continue
        idx.upsert_item(rec, t_vec, r_vec)
        changed_records.append(rec)
        changed_text_vecs.append(t_vec)
        changed_rec_vecs.append(r_vec)

    if not changed_records:
        return 0

    if save_artifact:
        upserted = await qdrant_store.upsert_items(
            changed_records,
            np.stack(changed_text_vecs, axis=0),
            np.stack(changed_rec_vecs, axis=0),
        )
        if upserted <= 0:
            raise RuntimeError("Qdrant 경량 재고·상태 동기화 저장에 실패했습니다.")
        new_ver = await store.bump_index_version()
        if new_ver > 0:
            idx.set_version(new_ver)

    logger.info(
        f"[경량 재고·상태 동기화 완료] 변경 {len(changed_records)}건 "
        f"(keys={[r.item_key for r in changed_records[:5]]}, v{idx.version})"
    )
    return len(changed_records)


async def refresh_single_item_availability(
    target_type: TargetType,
    item_id: int,
    *,
    save_artifact: bool = True,
) -> int:
    """결제·예매 직후 단일 아이템 1건의 재고(soldOut·minPrice)·예매상태(saleStatus)만 백엔드 재조회로 즉시 갱신.

    - Gemini 임베딩을 호출하지 않고 기존 text/rec 벡터를 그대로 재사용합니다.
    - 프론트 전달값이 아닌 백엔드 공개 API 응답을 직접 검증해 반영합니다.
    - PHYSICAL_ALBUM 품절 시 동일 앨범의 형제 판본 albumMeta.physicalAlbums도 함께 갱신합니다.
    """
    if target_type not in ("GOODS", "PHYSICAL_ALBUM", "CONCERT"):
        return 0

    idx = get_item_index()
    if not idx.is_ready:
        return 0

    resolved_type: TargetType = target_type
    old = idx.get_item_meta(f"{resolved_type}:{item_id}")
    if old is None and target_type in ("GOODS", "PHYSICAL_ALBUM"):
        alt_type: TargetType = "PHYSICAL_ALBUM" if target_type == "GOODS" else "GOODS"
        alt = idx.get_item_meta(f"{alt_type}:{item_id}")
        if alt is not None:
            resolved_type = alt_type
            old = alt
    if old is None:
        return 0

    now = time.monotonic()
    last_ts = _recent_single_availability_refresh.get(old.item_key, 0.0)
    if (now - last_ts) < _SINGLE_AVAILABILITY_COOLDOWN_SECONDS:
        return 0
    _recent_single_availability_refresh[old.item_key] = now
    if len(_recent_single_availability_refresh) > 1000:
        cutoff = now - _SINGLE_AVAILABILITY_COOLDOWN_SECONDS * 2
        for k, ts in list(_recent_single_availability_refresh.items()):
            if ts < cutoff:
                _recent_single_availability_refresh.pop(k, None)

    changed_map: dict[str, ItemRecord] = {}

    if resolved_type in ("GOODS", "PHYSICAL_ALBUM"):
        detail = await _fetch_detail(f"/api/catalog/products/{item_id}")
        if not detail:
            return 0
        new_sold_out, new_min_price = _extract_product_availability(detail)
        new_is_active = not new_sold_out
        old_sold_out = bool(old.payload.get("soldOut", not old.is_active))
        old_min_price = old.payload.get("minPrice")

        if (
            old.is_active != new_is_active
            or old_sold_out != new_sold_out
            or (new_min_price is not None and old_min_price != new_min_price)
        ):
            next_payload = dict(old.payload)
            next_payload["soldOut"] = new_sold_out
            if new_min_price is not None:
                next_payload["minPrice"] = new_min_price
            changed_map[old.item_key] = old.model_copy(
                update={"is_active": new_is_active, "payload": next_payload}
            )

        if resolved_type == "PHYSICAL_ALBUM":
            for sib_rec in idx.all_records:
                if sib_rec.target_type != "PHYSICAL_ALBUM":
                    continue
                base_rec = changed_map.get(sib_rec.item_key, sib_rec)
                album_meta = base_rec.payload.get("albumMeta")
                if not isinstance(album_meta, dict):
                    continue
                siblings = album_meta.get("physicalAlbums")
                if not isinstance(siblings, list) or not siblings:
                    continue
                meta_changed = False
                updated_siblings: list[Any] = []
                for sib in siblings:
                    if isinstance(sib, dict) and sib.get("id") is not None and int(sib["id"]) == item_id:
                        if bool(sib.get("soldOut", False)) != new_sold_out or (
                            new_min_price is not None and sib.get("minPrice") != new_min_price
                        ):
                            meta_changed = True
                            next_sib = dict(sib)
                            next_sib["soldOut"] = new_sold_out
                            if new_min_price is not None:
                                next_sib["minPrice"] = new_min_price
                            updated_siblings.append(next_sib)
                        else:
                            updated_siblings.append(sib)
                    else:
                        updated_siblings.append(sib)
                if meta_changed:
                    next_payload = dict(base_rec.payload)
                    next_payload["albumMeta"] = {**album_meta, "physicalAlbums": updated_siblings}
                    changed_map[sib_rec.item_key] = base_rec.model_copy(
                        update={"payload": next_payload}
                    )

    elif resolved_type == "CONCERT":
        detail = await _fetch_detail(f"/api/concerts/{item_id}")
        if not detail:
            return 0
        new_sale_status = str(detail.get("saleStatus") or "ON_SALE").upper()
        new_is_active = new_sale_status != "CLOSED"
        old_sale_status = str(
            old.payload.get("saleStatus") or ("ON_SALE" if old.is_active else "CLOSED")
        ).upper()
        if old.is_active != new_is_active or old_sale_status != new_sale_status:
            next_payload = dict(old.payload)
            next_payload["saleStatus"] = new_sale_status
            changed_map[old.item_key] = old.model_copy(
                update={"is_active": new_is_active, "payload": next_payload}
            )

    if not changed_map:
        return 0

    changed_records: list[ItemRecord] = []
    changed_text_vecs: list[np.ndarray] = []
    changed_rec_vecs: list[np.ndarray] = []

    for key, rec in changed_map.items():
        t_vec = idx.get_text_vector(key)
        r_vec = idx.get_rec_vector(key)
        if t_vec is None or r_vec is None:
            continue
        idx.upsert_item(rec, t_vec, r_vec)
        changed_records.append(rec)
        changed_text_vecs.append(t_vec)
        changed_rec_vecs.append(r_vec)

    if not changed_records:
        return 0

    if save_artifact:
        upserted = await qdrant_store.upsert_items(
            changed_records,
            np.stack(changed_text_vecs, axis=0),
            np.stack(changed_rec_vecs, axis=0),
        )
        if upserted <= 0:
            raise RuntimeError(f"Qdrant 단건 재고·상태 갱신 저장 실패: {old.item_key}")
        new_ver = await store.bump_index_version()
        if new_ver > 0:
            idx.set_version(new_ver)

    logger.info(
        f"[단건 실시간 재고·상태 갱신 완료] {old.item_key} "
        f"(반영 {len(changed_records)}건, v{idx.version})"
    )
    return len(changed_records)


async def _fetch_single_artist_attributes(artist_id: int) -> tuple[str | None, str | None]:
    """단건 아티스트 upsert 시 목록 API(ids 필터 1회)로 gender · composition 속성 조회
    (상세 API GET /api/catalog/artists/{id} 에는 gender/composition이 미포함)"""
    items = await _fetch_paginated(
        "/api/catalog/artists",
        page_size=5,
        max_pages=1,
        extra_params={"ids": str(artist_id)},
    )
    for it in items:
        if it.get("id") == artist_id:
            g = it.get("gender")
            c = it.get("composition")
            return (str(g).upper() if g else None, str(c).upper() if c else None)
    return None, None


async def upsert_single_item_from_backend(
    target_type: TargetType,
    item_id: int,
    *,
    save_artifact: bool = True,
) -> ItemRecord | None:
    """신규 등록·수정된 단일 아이템 1건만 백엔드에서 조회해 즉시 임베딩 및 인덱스 반영"""
    record: ItemRecord | None = None

    if target_type == "ARTIST":
        detail = await _fetch_detail(f"/api/catalog/artists/{item_id}")
        if not detail:
            return None
        genres = [str(g) for g in (detail.get("genres") or [])]
        existing = get_item_index().get_item_meta(f"ARTIST:{item_id}")
        existing_payload = existing.payload if existing else {}
        gender = detail.get("gender")
        composition = detail.get("composition")
        if not gender or not composition:
            fetched_g, fetched_c = await _fetch_single_artist_attributes(item_id)
            gender = gender or fetched_g or existing_payload.get("gender")
            composition = composition or fetched_c or existing_payload.get("composition")

        doc_source = dict(detail)
        art_payload: dict[str, Any] = {
            "id": item_id,
            "name": detail.get("name"),
            "genres": genres,
            "debutYear": detail.get("debutYear"),
            "profileUrl": detail.get("profileUrl"),
        }
        if gender:
            art_payload["gender"] = str(gender).upper()
            doc_source["gender"] = art_payload["gender"]
        if composition:
            art_payload["composition"] = str(composition).upper()
            doc_source["composition"] = art_payload["composition"]

        doc, moods = build_artist_doc(doc_source, detail.get("albums"))

        record = ItemRecord(
            item_key=f"ARTIST:{item_id}",
            target_type="ARTIST",
            item_id=item_id,
            artist_ids=[item_id],
            artist_names=[str(detail.get("name") or "")],
            genres=genres,
            moods=moods,
            is_active=True,
            popularity_prior=float(detail.get("followerCount") or 0.0),
            text_doc=doc,
            payload=art_payload,
        )

    elif target_type in ("PHYSICAL_ALBUM", "GOODS"):
        detail = await _fetch_detail(f"/api/catalog/products/{item_id}")
        if not detail:
            return None
        aid = int(detail["artistId"]) if detail.get("artistId") is not None else None
        sold_out, min_price = _extract_product_availability(detail)
        payload: dict[str, Any] = dict(detail)
        payload["soldOut"] = sold_out
        if min_price is not None:
            payload["minPrice"] = min_price

        if target_type == "PHYSICAL_ALBUM":
            alb_id = detail.get("albumId")
            alb_detail = await _fetch_detail(f"/api/catalog/albums/{alb_id}") if alb_id else None
            doc, genres, moods = build_physical_album_doc(detail, alb_detail)
            if alb_detail:
                sibling_physicals = alb_detail.get("physicalAlbums") or []
                payload["albumMeta"] = {
                    "title": alb_detail.get("title"),
                    "type": alb_detail.get("type"),
                    "thumbnailUrl": alb_detail.get("thumbnailUrl"),
                    "physicalAlbums": [
                        {
                            "id": p.get("id"),
                            "albumId": p.get("albumId") or alb_id,
                            "name": p.get("name"),
                            "format": p.get("format"),
                            "thumbnailUrl": p.get("thumbnailUrl"),
                            "mediaImageUrl": p.get("mediaImageUrl"),
                            "minPrice": p.get("minPrice"),
                            "soldOut": p.get("soldOut"),
                        }
                        for p in sibling_physicals[:4]
                        if isinstance(p, dict) and p.get("id") is not None
                    ],
                }
        else:
            doc = build_goods_doc(detail)
            genres, moods = [], []
        record = ItemRecord(
            item_key=f"{target_type}:{item_id}",
            target_type=target_type,
            item_id=item_id,
            artist_ids=[aid] if aid is not None else [],
            artist_names=[str(detail.get("artistName") or "")] if detail.get("artistName") else [],
            genres=genres,
            moods=moods,
            is_active=not sold_out,
            released_at=detail.get("releasedAt"),
            text_doc=doc,
            payload=payload,
        )

    elif target_type == "CONCERT":
        detail = await _fetch_detail(f"/api/concerts/{item_id}")
        if not detail:
            return None
        lineup = detail.get("artists") or []
        aids = [int(a["id"]) for a in lineup if a.get("id") is not None]
        anames = [str(a["name"]) for a in lineup if a.get("name")]
        doc, genres = build_concert_doc(detail)
        venue = detail.get("venue") or {}
        sale_status = str(detail.get("saleStatus") or "ON_SALE").upper()
        record = ItemRecord(
            item_key=f"CONCERT:{item_id}",
            target_type="CONCERT",
            item_id=item_id,
            artist_ids=aids,
            artist_names=anames,
            genres=genres,
            region=venue.get("region"),
            is_active=sale_status != "CLOSED",
            released_at=detail.get("startsAt"),
            text_doc=doc,
            payload=detail,
        )

    if record is None:
        return None

    record.embed_hash = compute_embed_hash(record.text_doc)
    idx = get_item_index()
    old_meta = idx.get_item_meta(record.item_key)
    old_t = idx.get_text_vector(record.item_key)
    old_r = idx.get_rec_vector(record.item_key)

    if old_meta is not None and old_meta.embed_hash == record.embed_hash and old_t is not None:
        t_vec = old_t
        r_vec = old_r if old_r is not None else project_text_to_rec(t_vec, idx.projector)
    else:
        text_vecs = await embed_texts([record.text_doc], task_type="RETRIEVAL_DOCUMENT", batch_size=1)
        t_vec = text_vecs[0]
        r_vec = old_r if old_r is not None else project_text_to_rec(t_vec, idx.projector)

    idx.upsert_item(record, t_vec, r_vec)
    if save_artifact:
        upserted = await qdrant_store.upsert_items(
            [record],
            t_vec.reshape(1, -1),
            r_vec.reshape(1, -1),
        )
        if upserted <= 0:
            raise RuntimeError(f"Qdrant 단건 Upsert 실패: {record.item_key}")
        new_ver = await store.bump_index_version()
        if new_ver > 0:
            idx.set_version(new_ver)
    logger.info(f"[단일 아이템 즉시 반영 완료] {record.item_key} (v{idx.version}, storage=qdrant)")
    return record

