"""Qdrant Cloud REST API 기반 듀얼 벡터(Named Vectors: text 768d + rec 128d) 영속 저장소.

- 추가 무거운 SDK 없이 기존 httpx AsyncClient로 Qdrant Cloud HTTPS REST API 직접 호출
- 단일 컬렉션에 Named Vectors("text": 768d Cosine, "rec": 128d Cosine) + Payload Index 구성
- 단건 Upsert / Delete 시 해당 포인트 1건만 부분 갱신 (전체 스냅샷 재업로드 불필요)
"""

from typing import Any
import uuid

import httpx
import numpy as np

from app.config import constant, logger, setting
from .schemas import ItemRecord

__all__ = [
    "is_qdrant_configured",
    "point_id_for_key",
    "close_client",
    "ping",
    "ensure_collection",
    "upsert_items",
    "delete_item",
    "delete_items",
    "scroll_all_points",
    "search_vectors",
    "count_points",
]

_qdrant_client: httpx.AsyncClient | None = None
_collection_ensured: bool = False

_PAYLOAD_INDEX_FIELDS: tuple[tuple[str, str], ...] = (
    ("item_key", "keyword"),
    ("target_type", "keyword"),
    ("genres", "keyword"),
    ("artist_ids", "integer"),
    ("is_active", "bool"),
    ("gender", "keyword"),
    ("composition", "keyword"),
    ("format", "keyword"),
    ("category", "keyword"),
    ("region", "keyword"),
    ("concert_type", "keyword"),
    ("sale_status", "keyword"),
    ("price", "integer"),
    ("concert_date", "keyword"),
)


def is_qdrant_configured() -> bool:
    """Qdrant Cloud URL 및 API 키 설정 여부"""
    return bool(setting.QDRANT_URL.strip() and setting.QDRANT_API_KEY.strip())


def point_id_for_key(item_key: str) -> str:
    """item_key(예: ARTIST:1) -> 결정적 UUIDv5 포인트 ID"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"indig:item:{item_key}"))


def _base_url() -> str:
    return setting.QDRANT_URL.strip().rstrip("/")


def _collection_name() -> str:
    return setting.QDRANT_COLLECTION.strip() or "indig_items"


def _headers() -> dict[str, str]:
    return {
        "api-key": setting.QDRANT_API_KEY.strip(),
        "Content-Type": "application/json",
    }


def get_qdrant_client() -> httpx.AsyncClient:
    global _qdrant_client
    if _qdrant_client is None or _qdrant_client.is_closed:
        _qdrant_client = httpx.AsyncClient(
            timeout=constant.REC_QDRANT_TIMEOUT_SECONDS,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _qdrant_client


async def close_client() -> None:
    global _qdrant_client, _collection_ensured
    _collection_ensured = False
    if _qdrant_client is not None and not _qdrant_client.is_closed:
        await _qdrant_client.aclose()
    _qdrant_client = None


async def ping() -> bool:
    """Qdrant Cloud 연결 및 인증 상태 확인"""
    if not is_qdrant_configured():
        return False
    try:
        res = await get_qdrant_client().get(
            f"{_base_url()}/collections",
            headers=_headers(),
            timeout=5.0,
        )
        return res.status_code == 200
    except Exception as e:
        logger.warning(f"[Qdrant 연결 확인 실패]: {e}")
        return False


async def ensure_collection() -> bool:
    """컬렉션(Named Vectors: text 768d + rec 128d)과 Payload 인덱스를 멱등하게 보장"""
    global _collection_ensured
    if not is_qdrant_configured():
        return False
    if _collection_ensured:
        return True

    col = _collection_name()
    client = get_qdrant_client()
    try:
        check = await client.get(f"{_base_url()}/collections/{col}", headers=_headers())
        if check.status_code == 404:
            create_body = {
                "vectors": {
                    "text": {
                        "size": constant.REC_TEXT_EMBED_DIM,
                        "distance": "Cosine",
                    },
                    "rec": {
                        "size": constant.REC_EMBED_DIM,
                        "distance": "Cosine",
                    },
                },
            }
            created = await client.put(
                f"{_base_url()}/collections/{col}",
                headers=_headers(),
                json=create_body,
            )
            if created.status_code not in (200, 201):
                logger.error(f"[Qdrant 컬렉션 생성 실패] status={created.status_code} body={created.text[:200]}")
                return False
            logger.info(f"[Qdrant 컬렉션 생성 완료] collection={col} (text=768d, rec=128d)")
        elif check.status_code != 200:
            logger.error(f"[Qdrant 컬렉션 조회 실패] status={check.status_code} body={check.text[:200]}")
            return False

        # 필터링 성능용 Payload Index 보장 (이미 있으면 Qdrant가 200으로 무시)
        for field_name, field_schema in _PAYLOAD_INDEX_FIELDS:
            await client.put(
                f"{_base_url()}/collections/{col}/index",
                headers=_headers(),
                json={"field_name": field_name, "field_schema": field_schema},
            )

        _collection_ensured = True
        return True
    except Exception as e:
        logger.error(f"[Qdrant 컬렉션 초기화 오류]: {e}")
        return False


def _record_to_qdrant_payload(rec: ItemRecord) -> dict[str, Any]:
    """ItemRecord + 필터링용 플랫 속성을 Qdrant 포인트 Payload로 직렬화"""
    raw = rec.payload or {}
    venue = raw.get("venue") if isinstance(raw.get("venue"), dict) else {}
    raw_price = raw.get("minPrice")
    if raw_price is None:
        raw_price = raw.get("price")
    price_int: int | None = None
    if raw_price is not None:
        try:
            price_int = int(raw_price)
        except (TypeError, ValueError):
            price_int = None

    raw_start = raw.get("startsAt") or raw.get("startDate") or rec.released_at
    concert_date = str(raw_start)[:10] if raw_start else None

    return {
        "item_key": rec.item_key,
        "target_type": rec.target_type,
        "item_id": rec.item_id,
        "artist_ids": rec.artist_ids,
        "artist_names": rec.artist_names,
        "genres": [str(g).upper() for g in rec.genres],
        "moods": rec.moods,
        "region": (str(rec.region or venue.get("region")).upper() if (rec.region or venue.get("region")) else None),
        "is_active": rec.is_active,
        "popularity_prior": rec.popularity_prior,
        "released_at": rec.released_at,
        "embed_hash": rec.embed_hash,
        "text_doc": rec.text_doc,
        "payload": raw,
        # Qdrant Pre-filtering용 플랫 필드
        "gender": str(raw.get("gender")).upper() if raw.get("gender") else None,
        "composition": str(raw.get("composition")).upper() if raw.get("composition") else None,
        "format": str(raw.get("format")).upper() if raw.get("format") else None,
        "category": str(raw.get("category")).upper() if raw.get("category") else None,
        "concert_type": str(raw.get("type")).upper() if raw.get("type") else None,
        "sale_status": (
            str(raw.get("saleStatus")).upper()
            if raw.get("saleStatus")
            else ("ON_SALE" if rec.is_active else "CLOSED")
        ),
        "sold_out": bool(raw.get("soldOut", not rec.is_active)),
        "price": price_int,
        "concert_date": concert_date,
    }


def _qdrant_payload_to_record(p: dict[str, Any]) -> ItemRecord | None:
    """Qdrant 포인트 Payload -> ItemRecord 복원"""
    item_key = p.get("item_key")
    target_type = p.get("target_type")
    item_id = p.get("item_id")
    if not item_key or not target_type or item_id is None:
        return None
    return ItemRecord(
        item_key=str(item_key),
        target_type=target_type,
        item_id=int(item_id),
        artist_ids=[int(a) for a in (p.get("artist_ids") or [])],
        artist_names=[str(n) for n in (p.get("artist_names") or [])],
        genres=[str(g) for g in (p.get("genres") or [])],
        moods=[str(m) for m in (p.get("moods") or [])],
        region=p.get("region"),
        is_active=bool(p.get("is_active", True)),
        popularity_prior=float(p.get("popularity_prior") or 0.0),
        released_at=p.get("released_at"),
        embed_hash=str(p.get("embed_hash") or ""),
        text_doc=str(p.get("text_doc") or ""),
        payload=p.get("payload") if isinstance(p.get("payload"), dict) else {},
    )


async def upsert_items(
    records: list[ItemRecord],
    text_matrix: np.ndarray,
    rec_matrix: np.ndarray,
    *,
    batch_size: int = 100,
) -> int:
    """아이템 목록(또는 단건 1개)을 Qdrant Named Vectors로 배치 Upsert"""
    if not records or not await ensure_collection():
        return 0

    col = _collection_name()
    client = get_qdrant_client()
    upserted = 0

    for start in range(0, len(records), batch_size):
        chunk_recs = records[start : start + batch_size]
        points = []
        for offset, rec in enumerate(chunk_recs):
            idx = start + offset
            points.append(
                {
                    "id": point_id_for_key(rec.item_key),
                    "vector": {
                        "text": np.asarray(text_matrix[idx], dtype=np.float32).tolist(),
                        "rec": np.asarray(rec_matrix[idx], dtype=np.float32).tolist(),
                    },
                    "payload": _record_to_qdrant_payload(rec),
                }
            )

        res = await client.put(
            f"{_base_url()}/collections/{col}/points?wait=true",
            headers=_headers(),
            json={"points": points},
        )
        if res.status_code not in (200, 201):
            logger.error(f"[Qdrant Upsert 실패] status={res.status_code} body={res.text[:200]}")
            return upserted
        upserted += len(points)

    return upserted


async def delete_item(item_key: str) -> bool:
    """단일 아이템 1건을 Qdrant에서 즉시 삭제"""
    return (await delete_items([item_key])) > 0


async def delete_items(item_keys: list[str], *, batch_size: int = 200) -> int:
    """여러 아이템을 Qdrant에서 배치 삭제 (전체 동기화 시 백엔드에서 사라진 잔여 포인트 정리용)"""
    if not item_keys or not await ensure_collection():
        return 0
    col = _collection_name()
    client = get_qdrant_client()
    deleted = 0
    for start in range(0, len(item_keys), batch_size):
        chunk = item_keys[start : start + batch_size]
        point_ids = [point_id_for_key(k) for k in chunk]
        try:
            res = await client.post(
                f"{_base_url()}/collections/{col}/points/delete?wait=true",
                headers=_headers(),
                json={"points": point_ids},
            )
            if res.status_code in (200, 201):
                deleted += len(point_ids)
            else:
                logger.warning(f"[Qdrant 배치 삭제 실패] status={res.status_code} count={len(point_ids)}")
        except Exception as e:
            logger.warning(f"[Qdrant 배치 삭제 오류] count={len(point_ids)}: {e}")
    return deleted


async def count_points() -> int:
    """Qdrant 컬렉션에 저장된 총 포인트 수 조회"""
    if not await ensure_collection():
        return 0
    col = _collection_name()
    try:
        res = await get_qdrant_client().post(
            f"{_base_url()}/collections/{col}/points/count",
            headers=_headers(),
            json={"exact": True},
        )
        if res.status_code == 200:
            body = res.json()
            return int((body.get("result") or {}).get("count") or 0)
    except Exception as e:
        logger.warning(f"[Qdrant 포인트 수 조회 실패]: {e}")
    return 0


async def scroll_all_points(
    *,
    page_size: int = 200,
    max_pages: int = 500,
) -> tuple[list[ItemRecord], np.ndarray, np.ndarray]:
    """Qdrant 컬렉션 전체 포인트를 커서 스크롤로 읽어 (records, text_matrix, rec_matrix) 반환"""
    empty_t = np.zeros((0, constant.REC_TEXT_EMBED_DIM), dtype=np.float32)
    empty_r = np.zeros((0, constant.REC_EMBED_DIM), dtype=np.float32)
    if not await ensure_collection():
        return [], empty_t, empty_r

    col = _collection_name()
    client = get_qdrant_client()
    records: list[ItemRecord] = []
    text_vecs: list[list[float]] = []
    rec_vecs: list[list[float]] = []
    offset: Any = None

    for _ in range(max_pages):
        body: dict[str, Any] = {
            "limit": page_size,
            "with_payload": True,
            "with_vector": True,
        }
        if offset is not None:
            body["offset"] = offset

        try:
            res = await client.post(
                f"{_base_url()}/collections/{col}/points/scroll",
                headers=_headers(),
                json=body,
            )
            if res.status_code != 200:
                logger.warning(f"[Qdrant 스크롤 실패] status={res.status_code}")
                break
            result = res.json().get("result") or {}
            points = result.get("points") or []
            for pt in points:
                rec = _qdrant_payload_to_record(pt.get("payload") or {})
                vecs = pt.get("vector") or {}
                t_v = vecs.get("text") if isinstance(vecs, dict) else None
                r_v = vecs.get("rec") if isinstance(vecs, dict) else None
                if rec is None or not t_v or not r_v:
                    continue
                records.append(rec)
                text_vecs.append(t_v)
                rec_vecs.append(r_v)

            next_offset = result.get("next_page_offset")
            if next_offset is None or not points:
                break
            offset = next_offset
        except Exception as e:
            logger.warning(f"[Qdrant 스크롤 오류]: {e}")
            break

    if not records:
        return [], empty_t, empty_r

    return (
        records,
        np.asarray(text_vecs, dtype=np.float32),
        np.asarray(rec_vecs, dtype=np.float32),
    )


def _build_qdrant_filter(
    *,
    target_types: list[str] | None = None,
    active_only: bool = False,
    exclude_keys: set[str] | None = None,
) -> dict[str, Any] | None:
    must: list[dict[str, Any]] = []
    must_not: list[dict[str, Any]] = []

    if target_types:
        must.append({"key": "target_type", "match": {"any": list(target_types)}})
    if active_only:
        must.append({"key": "is_active", "match": {"value": True}})
    if exclude_keys:
        must_not.append({"key": "item_key", "match": {"any": list(exclude_keys)}})

    if not must and not must_not:
        return None
    flt: dict[str, Any] = {}
    if must:
        flt["must"] = must
    if must_not:
        flt["must_not"] = must_not
    return flt


async def search_vectors(
    vector_name: str,
    query_vector: np.ndarray | list[float],
    *,
    target_types: list[str] | None = None,
    active_only: bool = False,
    exclude_keys: set[str] | None = None,
    limit: int = 50,
) -> list[tuple[str, float]]:
    """Qdrant HNSW ANN 벡터 검색 (Named Vector: 'text' 또는 'rec')"""
    if not await ensure_collection():
        return []

    col = _collection_name()
    q_list = (
        query_vector.tolist()
        if isinstance(query_vector, np.ndarray)
        else [float(x) for x in query_vector]
    )
    body: dict[str, Any] = {
        "query": q_list,
        "using": vector_name,
        "limit": max(1, int(limit)),
        "with_payload": ["item_key"],
    }
    flt = _build_qdrant_filter(
        target_types=target_types,
        active_only=active_only,
        exclude_keys=exclude_keys,
    )
    if flt is not None:
        body["filter"] = flt

    try:
        res = await get_qdrant_client().post(
            f"{_base_url()}/collections/{col}/points/query",
            headers=_headers(),
            json=body,
        )
        if res.status_code != 200:
            logger.warning(f"[Qdrant 검색 실패] vector={vector_name} status={res.status_code}")
            return []
        points = (res.json().get("result") or {}).get("points") or []
        out: list[tuple[str, float]] = []
        for pt in points:
            key = (pt.get("payload") or {}).get("item_key")
            if key:
                out.append((str(key), float(pt.get("score") or 0.0)))
        return out
    except Exception as e:
        logger.warning(f"[Qdrant 검색 오류] vector={vector_name}: {e}")
        return []
