import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.chatbot import skill as chatbot_skill
from app.config import constant, setting
from app.main import app
from app.recommender import embedding, index, ingest_client, qdrant_store, service, store, trainer
from app.recommender.schemas import FeedbackRequest, ItemRecord
from app.server import redis as server_redis
from tests.conftest import FakeRedis
from train.indie_rec_net import evaluate_ranking, generate_synthetic_interactions


def _unit(dim: int, hot_idx: int) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[hot_idx] = 1.0
    return v


def _build_demo_index() -> index.ItemIndex:
    """테스트용 소규모 이중 인덱스:
    - 아티스트 1 (한로로, 락/감성, 우울/회복 무드)
    - 아티스트 2 (재즈밴드, 재즈)
    - 아티스트 3 (락/재즈 전환 아티스트 A: 텍스트는 락, 128d 행동벡터는 재즈쪽)
    - 피지컬 10 (아티스트 3의 락 앨범) / 피지컬 11 (아티스트 3의 재즈 앨범)
    - 굿즈 101 (한로로 티셔츠)
    - 공연 201 (한로로 단독공연) / 공연 202 (재즈밴드 공연)
    """
    t_dim = constant.REC_TEXT_EMBED_DIM
    r_dim = constant.REC_EMBED_DIM

    records = [
        ItemRecord(
            item_key="ARTIST:1",
            target_type="ARTIST",
            item_id=1,
            artist_ids=[1],
            artist_names=["한로로"],
            genres=["INDIE_ROCK", "EMO"],
            moods=["DARK", "WARM", "CALM"],
            popularity_prior=100.0,
            text_doc="아티스트: 한로로 우울 회복 안정 비 잔잔한 인디록",
            payload={"id": 1, "name": "한로로", "genres": ["INDIE_ROCK", "EMO"]},
        ),
        ItemRecord(
            item_key="ARTIST:2",
            target_type="ARTIST",
            item_id=2,
            artist_ids=[2],
            artist_names=["재즈밴드"],
            genres=["JAZZ"],
            moods=["CALM", "GROOVY"],
            popularity_prior=80.0,
            text_doc="아티스트: 재즈밴드 재즈 스윙 차분한",
            payload={"id": 2, "name": "재즈밴드", "genres": ["JAZZ"]},
        ),
        ItemRecord(
            item_key="ARTIST:3",
            target_type="ARTIST",
            item_id=3,
            artist_ids=[3],
            artist_names=["전환밴드"],
            genres=["INDIE_ROCK"],
            moods=["ENERGETIC"],
            popularity_prior=60.0,
            text_doc="아티스트: 전환밴드 락 밴드",
            payload={"id": 3, "name": "전환밴드", "genres": ["INDIE_ROCK"]},
        ),
        ItemRecord(
            item_key="PHYSICAL_ALBUM:10",
            target_type="PHYSICAL_ALBUM",
            item_id=10,
            artist_ids=[3],
            artist_names=["전환밴드"],
            genres=["INDIE_ROCK"],
            text_doc="피지컬 음반: 전환밴드 락 앨범",
            payload={"id": 10, "albumId": 1000, "name": "전환밴드 1집(락)", "artistId": 3},
        ),
        ItemRecord(
            item_key="PHYSICAL_ALBUM:11",
            target_type="PHYSICAL_ALBUM",
            item_id=11,
            artist_ids=[3],
            artist_names=["전환밴드"],
            genres=["JAZZ"],
            text_doc="피지컬 음반: 전환밴드 재즈 앨범",
            payload={"id": 11, "albumId": 1001, "name": "전환밴드 2집(재즈)", "artistId": 3},
        ),
        ItemRecord(
            item_key="GOODS:101",
            target_type="GOODS",
            item_id=101,
            artist_ids=[1],
            artist_names=["한로로"],
            genres=["INDIE_ROCK", "EMO"],
            text_doc="굿즈: 한로로 티셔츠",
            payload={"id": 101, "name": "한로로 티셔츠", "artistId": 1},
        ),
        ItemRecord(
            item_key="CONCERT:201",
            target_type="CONCERT",
            item_id=201,
            artist_ids=[1],
            artist_names=["한로로"],
            genres=["INDIE_ROCK"],
            region="SEOUL",
            text_doc="공연: 한로로 서울 단독공연",
            payload={"id": 201, "title": "한로로 단독공연", "startsAt": "2026-12-10T19:00:00+09:00"},
        ),
        ItemRecord(
            item_key="CONCERT:202",
            target_type="CONCERT",
            item_id=202,
            artist_ids=[2],
            artist_names=["재즈밴드"],
            genres=["JAZZ"],
            region="BUSAN",
            text_doc="공연: 재즈밴드 부산 공연",
            payload={"id": 202, "title": "재즈밴드 부산 공연", "startsAt": "2026-12-25T19:00:00+09:00"},
        ),
    ]

    # 축 0: 한로로/감성록, 축 1: 재즈, 축 2: 일반 락
    text_vecs = np.stack(
        [
            _unit(t_dim, 0),  # ARTIST:1 (한로로)
            _unit(t_dim, 1),  # ARTIST:2 (재즈밴드)
            _unit(t_dim, 2),  # ARTIST:3 (텍스트는 락)
            _unit(t_dim, 2),  # PHYSICAL:10 (락 앨범)
            _unit(t_dim, 1),  # PHYSICAL:11 (재즈 앨범)
            _unit(t_dim, 0),  # GOODS:101 (한로로 티셔츠)
            _unit(t_dim, 0),  # CONCERT:201 (한로로 공연)
            _unit(t_dim, 1),  # CONCERT:202 (재즈 공연)
        ]
    )
    rec_vecs = np.stack(
        [
            _unit(r_dim, 0),  # ARTIST:1
            _unit(r_dim, 1),  # ARTIST:2
            embedding.l2_normalize(0.2 * _unit(r_dim, 2) + 0.8 * _unit(r_dim, 1)),  # ARTIST:3 (행동은 재즈쪽!)
            _unit(r_dim, 2),  # PHYSICAL:10 (락 앨범)
            _unit(r_dim, 1),  # PHYSICAL:11 (재즈 앨범)
            _unit(r_dim, 0),  # GOODS:101
            _unit(r_dim, 0),  # CONCERT:201
            _unit(r_dim, 1),  # CONCERT:202
        ]
    )

    idx = index.ItemIndex()
    idx.build(records, text_vecs, rec_vecs)
    return idx


class _FakeQdrantResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class _FakeQdrantHttpClient:
    """단위 테스트용 인메모리 Qdrant REST API 스텁"""

    def __init__(self, initial_idx: index.ItemIndex | None = None):
        self.collection_created = True
        self.points: dict[str, dict] = {}
        if initial_idx is not None:
            for i, rec in enumerate(initial_idx.all_records):
                pid = qdrant_store.point_id_for_key(rec.item_key)
                self.points[pid] = {
                    "id": pid,
                    "vector": {
                        "text": initial_idx.text_matrix[i].tolist(),
                        "rec": initial_idx.rec_matrix[i].tolist(),
                    },
                    "payload": qdrant_store._record_to_qdrant_payload(rec),
                }

    async def get(self, url: str, headers: dict, timeout: float | None = None):
        if url.endswith("/collections"):
            return _FakeQdrantResp(200, {"result": {"collections": []}})
        if not self.collection_created:
            return _FakeQdrantResp(404, {"status": "not_found"})
        return _FakeQdrantResp(200, {"result": {"status": "green"}})

    async def put(self, url: str, headers: dict, json: dict):
        if "/points" in url:
            for pt in json["points"]:
                self.points[pt["id"]] = pt
            return _FakeQdrantResp(200, {"status": "ok"})
        if "/index" in url:
            return _FakeQdrantResp(200, {"status": "ok"})
        self.collection_created = True
        return _FakeQdrantResp(200, {"status": "ok"})

    async def post(self, url: str, headers: dict, json: dict):
        if "/points/scroll" in url:
            return _FakeQdrantResp(
                200,
                {"result": {"points": list(self.points.values()), "next_page_offset": None}},
            )
        if "/points/query" in url:
            vec_name = json["using"]
            q = np.asarray(json["query"], dtype=np.float32)
            flt = json.get("filter") or {}
            must = flt.get("must") or []
            must_not = flt.get("must_not") or []
            target_types = None
            active_only = False
            exclude_keys: set[str] = set()
            for cond in must:
                if cond.get("key") == "target_type":
                    target_types = set((cond.get("match") or {}).get("any") or [])
                if cond.get("key") == "is_active":
                    active_only = bool((cond.get("match") or {}).get("value"))
            for cond in must_not:
                if cond.get("key") == "item_key":
                    exclude_keys.update((cond.get("match") or {}).get("any") or [])
            scored = []
            for pt in self.points.values():
                p = pt["payload"]
                if p.get("item_key") in exclude_keys:
                    continue
                if active_only and not p.get("is_active", True):
                    continue
                if target_types and p.get("target_type") not in target_types:
                    continue
                v = np.asarray(pt["vector"][vec_name], dtype=np.float32)
                scored.append({"id": pt["id"], "score": float(np.dot(q, v)), "payload": p})
            scored.sort(key=lambda x: x["score"], reverse=True)
            return _FakeQdrantResp(200, {"result": {"points": scored[: json["limit"]]}})
        if "/points/delete" in url:
            for pid in json["points"]:
                self.points.pop(pid, None)
            return _FakeQdrantResp(200, {"status": "ok"})
        if "/points/count" in url:
            return _FakeQdrantResp(200, {"result": {"count": len(self.points)}})
        return _FakeQdrantResp(404, {})


@pytest.fixture(autouse=True)
def _setup_recommender_env(monkeypatch, tmp_path):
    fake_redis = FakeRedis()
    demo_idx = _build_demo_index()
    fake_qdrant = _FakeQdrantHttpClient(demo_idx)

    async def noop_ping():
        return True

    async def noop_close():
        return None

    async def noop_fetch_detail(_path: str):
        return None

    monkeypatch.setattr(server_redis, "ping", noop_ping)
    monkeypatch.setattr(server_redis, "close", noop_close)
    monkeypatch.setattr(qdrant_store, "get_qdrant_client", lambda: fake_qdrant)
    monkeypatch.setattr(qdrant_store, "close_client", noop_close)
    monkeypatch.setattr(qdrant_store, "_collection_ensured", False)
    monkeypatch.setattr(store, "get_client", lambda: fake_redis)
    monkeypatch.setattr(embedding, "get_client", lambda: fake_redis)
    monkeypatch.setattr(service, "get_item_index", lambda: demo_idx)
    monkeypatch.setattr(index, "_item_index", demo_idx)
    from app.recommender import catalog_sync as _catalog_sync

    monkeypatch.setattr(_catalog_sync, "_fetch_detail", noop_fetch_detail)
    _catalog_sync._recent_single_availability_refresh.clear()
    monkeypatch.setattr(constant, "REC_AUTO_SYNC_ON_STARTUP", False)
    monkeypatch.setattr(setting, "QDRANT_URL", "https://test.qdrant.local")
    monkeypatch.setattr(setting, "QDRANT_API_KEY", "test-qdrant-key")
    return fake_redis, demo_idx


async def test_cross_category_transfer_from_goods_to_concerts():
    """한로로 굿즈를 집중 조회하면 공연 탭에서도 한로로 공연이 최상단에 추천되어야 함"""
    for _ in range(2):
        await service.apply_feedback(
            "u-hanroro",
            FeedbackRequest(target_type="GOODS", target_id=101, metric_type="DWELL", metric_value=45000),
        )

    page = await service.get_recommendations(category="concerts", user_uuid="u-hanroro", size=5)
    assert len(page.items) >= 2
    assert page.items[0].item_id == 201  # 한로로 공연이 1위


async def test_genre_aligned_album_separation_within_same_artist():
    """전환밴드의 락/재즈 앨범이 재즈 팬에게는 재즈 앨범(11) 우선으로 추천되어야 함"""
    # 재즈밴드 팔로우 + 전환밴드 상세 조회
    await service.apply_feedback(
        "u-jazz",
        FeedbackRequest(target_type="ARTIST", target_id=2, metric_type="FOLLOW"),
    )
    await service.apply_feedback(
        "u-jazz",
        FeedbackRequest(target_type="ARTIST", target_id=3, metric_type="DETAIL_VIEW"),
    )

    page = await service.get_recommendations(category="physical-albums", user_uuid="u-jazz", size=5)
    assert page.items[0].item_id == 11  # 재즈 앨범이 락 앨범(10)보다 위


async def test_sticky_revisit_vs_impression_fatigue():
    """반복 진입(revisit)한 공연은 새로고침해도 유지되고, 예매 완료 공연은 제외됨"""
    await service.apply_feedback(
        "u-sticky",
        FeedbackRequest(target_type="CONCERT", target_id=201, metric_type="DETAIL_VIEW"),
    )
    await service.apply_feedback(
        "u-sticky",
        FeedbackRequest(target_type="CONCERT", target_id=201, metric_type="DWELL", metric_value=60000),
    )

    p1 = await service.get_recommendations(category="concerts", user_uuid="u-sticky", size=5)
    p2 = await service.get_recommendations(category="concerts", user_uuid="u-sticky", size=5)
    assert p1.items[0].item_id == 201
    assert p2.items[0].item_id == 201

    # 예매 완료 시 공연 201은 제외됨
    await service.apply_feedback(
        "u-sticky",
        FeedbackRequest(target_type="CONCERT", target_id=201, metric_type="BOOKING"),
    )
    p3 = await service.get_recommendations(category="concerts", user_uuid="u-sticky", size=5)
    assert all(it.item_id != 201 for it in p3.items)


async def test_hybrid_semantic_search_finds_behavior_shifted_artist(monkeypatch):
    """텍스트에 '재즈'가 없어도 행동 클러스터가 재즈쪽인 전환밴드(3)가 자연어 '재즈' 검색에 포함"""
    async def fake_embed_query(query: str) -> np.ndarray:
        return _unit(constant.REC_TEXT_EMBED_DIM, 1)  # 재즈 축

    monkeypatch.setattr(service, "embed_query", fake_embed_query)

    res = await service.semantic_search(query="재즈 차분한", categories=["artists"], size=5)
    ids = [it.item_id for it in res.items]
    assert ids[0] == 2  # 순수 재즈밴드 1위
    assert 3 in ids  # 행동 보정으로 전환밴드도 노출


async def test_chatbot_semantic_search_skill_integration(monkeypatch):
    async def fake_embed_query(query: str) -> np.ndarray:
        return _unit(constant.REC_TEXT_EMBED_DIM, 0)  # 한로로/우울/회복 축

    monkeypatch.setattr(service, "embed_query", fake_embed_query)

    res = await chatbot_skill.semantic_search_catalog(
        query="우울, 회복, 안정, 비",
        categories=["artists"],
        size=3,
    )
    assert res["items"][0]["item_id"] == 1
    assert res["items"][0]["data"]["name"] == "한로로"


def test_recommender_http_endpoints(monkeypatch):
    with TestClient(app) as client:
        st = client.get("/api/recommender/status")
        assert st.status_code == 200
        assert st.json()["status"] == "READY"
        assert st.json()["item_count"] == 8

        pop = client.get("/api/recommender/popular/artists")
        assert pop.status_code == 200
        assert len(pop.json()["items"]) == 3

        sim = client.get("/api/recommender/similar/ARTIST/2")
        assert sim.status_code == 200
        assert len(sim.json()["items"]) >= 1

        onb = client.get("/api/recommender/onboarding/similar?artistId=2&exclude=1&size=2")
        assert onb.status_code == 200
        assert all(it["id"] not in (1, 2) for it in onb.json()["items"])

        # prod 환경 비로그인 401 / dev 환경 로그인 생략 200
        monkeypatch.setattr("app.server.auth.setting.ENVIRONMENT", "prod")
        assert client.get("/api/recommender/concerts").status_code == 401
        monkeypatch.setattr("app.server.auth.setting.ENVIRONMENT", "dev")
        rec = client.get("/api/recommender/concerts", headers={"X-User-Id": "u-http"})
        assert rec.status_code == 200


def test_offline_ranking_evaluation_and_ingest_hmac(monkeypatch):
    # 오프라인 평가 지표(Hit Rate@K, NDCG@K, Recall@K) 검증
    u_vecs = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    i_vecs = np.array([[0.9, 0.1], [0.1, 0.9], [0.5, 0.5]], dtype=np.float32)
    metrics = evaluate_ranking(u_vecs, i_vecs, {0: {0}, 1: {1}}, k=2)
    assert metrics["hit_rate@2"] == 1.0
    assert metrics["ndcg@2"] == 1.0

    triples = generate_synthetic_interactions(6, [0, 0, 1, 1, 2, 2], num_users=10)
    assert len(triples) > 0

    # HMAC 서명 헤더 생성 검증
    monkeypatch.setattr(ingest_client.setting, "INGEST_MEMBER_KEY_ID", "k1")
    monkeypatch.setattr(ingest_client.setting, "INGEST_MEMBER_SECRET", "secret123")
    headers = ingest_client.build_ingest_headers("GET", "/ingest/members/1/metrics")
    assert headers["X-Ingest-Key-Id"] == "k1"
    assert len(headers["X-Ingest-Signature"]) == 44  # Base64(HMAC-SHA256 32바이트) - Gateway 규격
    assert "Host" not in headers


def test_recommender_admin_endpoints_and_secret_guard(monkeypatch):
    monkeypatch.setattr(constant, "REC_AUTO_SYNC_ON_STARTUP", False)
    monkeypatch.setattr(service.setting, "RECOMMENDER_ADMIN_SECRET", "admin-secret-xyz")

    with TestClient(app) as client:
        # 시크릿 없이 호출 -> 403
        assert client.get("/api/recommender/admin/status").status_code == 403

        headers = {"X-Admin-Secret": "admin-secret-xyz"}
        st = client.get("/api/recommender/admin/status", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert body["counts_by_type"]["ARTIST"] == 3
        assert body["scheduler_running"] is True

        # 단일 아이템 제거
        rm = client.delete("/api/recommender/admin/items/GOODS/101", headers=headers)
        assert rm.status_code == 200
        assert rm.json()["removed"] is True

        # 캐시 초기화 & Write-Back 트리거
        assert client.post("/api/recommender/admin/cache/clear", headers=headers).status_code == 200
        wb = client.post("/api/recommender/admin/flush-writeback", headers=headers)
        assert wb.status_code == 200
        assert wb.json()["ok"] is True


async def test_qdrant_multi_pod_version_sync(_setup_recommender_env, monkeypatch):
    """Pod A가 Qdrant에 업서트하고 버전을 올리면 Pod B가 버전 변화 감지로 즉시 핫 리로드해야 함"""
    _, demo_idx = _setup_recommender_env
    upserted = await qdrant_store.upsert_items(demo_idx.all_records, demo_idx.text_matrix, demo_idx.rec_matrix)
    assert upserted == demo_idx.item_count
    new_ver = await store.bump_index_version()
    assert new_ver == 1

    # 새로운 빈 Pod B의 ItemIndex 시뮬레이션
    pod_b_idx = index.ItemIndex()
    assert pod_b_idx.is_ready is False
    monkeypatch.setattr(service, "get_item_index", lambda: pod_b_idx)

    await service.ensure_latest_index(force=True)
    assert pod_b_idx.is_ready is True
    assert pod_b_idx.item_count == demo_idx.item_count
    assert pod_b_idx.version == 1


def test_v2_chip_filters_on_popular_and_personalized():
    with TestClient(app) as client:
        # 장르 칩 필터 (JAZZ만)
        res = client.get("/api/recommender/popular/artists?genre=JAZZ")
        assert res.status_code == 200
        ids = [it["item_id"] for it in res.json()["items"]]
        assert ids == [2]

        # 공연 지역 칩 필터 (SEOUL만)
        res_c = client.get(
            "/api/recommender/concerts?region=SEOUL",
            headers={"X-User-Id": "u-filter"},
        )
        assert res_c.status_code == 200
        assert [it["item_id"] for it in res_c.json()["items"]] == [201]

        # 잘못된 가격 범위 -> 400
        bad = client.get("/api/recommender/popular/goods?minPrice=50000&maxPrice=10000")
        assert bad.status_code == 400


async def test_rebuild_user_taste_from_backend_metrics(monkeypatch):
    """Redis·임베딩 백업이 모두 비었을 때 백엔드 행동 기록(metrics)으로 취향 좌표를 자동 재구성"""
    async def no_embedding(user_id: str):
        return None

    async def fake_metrics(user_id: str, *, limit: int = 100):
        return [
            {"targetType": "GOODS", "targetId": 101, "metricType": "DWELL", "metricValue": 45000},
            {"targetType": "ARTIST", "targetId": 1, "metricType": "FOLLOW", "metricValue": 1},
        ]

    monkeypatch.setattr(ingest_client, "fetch_member_embedding", no_embedding)
    monkeypatch.setattr(ingest_client, "fetch_member_metrics", fake_metrics)

    page = await service.get_recommendations(category="concerts", user_uuid="u-from-metrics", size=5)
    assert page.items[0].item_id == 201  # 한로로 행동 기록 기반으로 한로로 공연 1위 추천


async def test_dwell_ms_auto_bounce_and_periodic_metrics_refresh(monkeypatch):
    """DWELL < 3000ms는 자동 BOUNCE(-2.0)로 처리되며, 갱신 주기 만료 시 백엔드 메트릭을 다시 동기화"""
    call_count = 0
    current_metrics = [
        {"targetType": "ARTIST", "targetId": 1, "metricType": "DWELL", "metricValue": 1500},
    ]

    async def no_embedding(user_id: str):
        return None

    async def fake_metrics(user_id: str, *, limit: int = 100):
        nonlocal call_count
        call_count += 1
        return list(current_metrics)

    monkeypatch.setattr(ingest_client, "is_ingest_configured", lambda: True)
    monkeypatch.setattr(ingest_client, "fetch_member_embedding", no_embedding)
    monkeypatch.setattr(ingest_client, "fetch_member_metrics", fake_metrics)
    monkeypatch.setattr(service, "METRICS_REFRESH_INTERVAL_SECONDS", 60.0)

    # 1차 조회: 한로로 1.5초 빠른 이탈(DWELL 1500ms -> BOUNCE -2.0)
    await service.get_recommendations(category="concerts", user_uuid="u-periodic", size=5)
    state1 = await store.get_user_taste("u-periodic")
    assert state1 is not None
    assert state1.artist_affinity.get("1", 0.0) < 0  # 음수 페널티 반영
    assert call_count == 1

    # 갱신 주기 만료 시뮬레이션 + 백엔드에 재즈밴드 팔로우 추가
    state1.metrics_synced_at = 0.0
    await store.save_user_taste("u-periodic", state1, mark_dirty=False)
    current_metrics.append(
        {"targetType": "ARTIST", "targetId": 2, "metricType": "FOLLOW", "metricValue": 1}
    )

    page2 = await service.get_recommendations(category="concerts", user_uuid="u-periodic", size=5)
    assert call_count == 2
    assert page2.items[0].item_id == 202  # 재즈밴드 공연이 1위로 갱신


def test_concert_date_range_filter_and_physical_album_id_fallback():
    with TestClient(app) as client:
        # 날짜 범위 필터: 2026-12-01 ~ 2026-12-15 -> 한로로 공연(201)만 포함
        res = client.get("/api/recommender/popular/concerts?from=2026-12-01&to=2026-12-15")
        assert res.status_code == 200
        assert [it["item_id"] for it in res.json()["items"]] == [201]

        # PHYSICAL_ALBUM 유사 조회 시 albumId(1000)로 요청해도 폴백 매칭
        sim = client.get("/api/recommender/similar/PHYSICAL_ALBUM/1000?size=5")
        assert sim.status_code == 200
        assert [it["item_id"] for it in sim.json()["items"]] == [11]


async def test_backend_metrics_pull_updates_global_and_negative_fandom_trends_without_duplicates(monkeypatch):
    """백엔드 메트릭 pull만으로 글로벌 트렌드 + 음수 팬덤 Lift가 반영되며, 동일 metricId는 중복 집계되지 않음"""
    metrics_payload = [
        {"metricId": "m-1", "targetType": "ARTIST", "targetId": 2, "metricType": "FOLLOW", "metricValue": 1},
        {"metricId": "m-2", "targetType": "ARTIST", "targetId": 1, "metricType": "DWELL", "metricValue": 1200},
    ]

    async def no_embedding(user_id: str):
        return None

    async def fake_metrics(user_id: str, *, limit: int = 100):
        return list(metrics_payload)

    monkeypatch.setattr(ingest_client, "is_ingest_configured", lambda: True)
    monkeypatch.setattr(ingest_client, "fetch_member_embedding", no_embedding)
    monkeypatch.setattr(ingest_client, "fetch_member_metrics", fake_metrics)
    monkeypatch.setattr(service, "METRICS_REFRESH_INTERVAL_SECONDS", 60.0)

    # 1차 pull: ARTIST:2 팔로우(+4.5), ARTIST:1 빠른 이탈(DWELL 1200ms -> BOUNCE -2.0)
    await service.get_recommendations(category="artists", user_uuid="u-trend", size=5)

    glob_after_1 = await store.get_global_trends("artists")
    fan2_after_1 = await store.get_fandom_trends(2)
    assert glob_after_1.get("ARTIST:2", 0.0) > 0
    assert fan2_after_1.get("ARTIST:1", 0.0) < 0  # 재즈밴드(2) 팬덤의 한로로(1) 음수 회피 기록

    # 갱신 주기 만료 후 동일 metricId 재수신 -> 중복 누적되지 않아야 함
    state = await store.get_user_taste("u-trend")
    assert state is not None
    state.metrics_synced_at = 0.0
    await store.save_user_taste("u-trend", state, mark_dirty=False)

    await service.get_recommendations(category="artists", user_uuid="u-trend", size=5)
    glob_after_2 = await store.get_global_trends("artists")
    fan2_after_2 = await store.get_fandom_trends(2)
    assert glob_after_2.get("ARTIST:2") == glob_after_1.get("ARTIST:2")
    assert fan2_after_2.get("ARTIST:1") == fan2_after_1.get("ARTIST:1")


async def test_recommendations_and_popular_pagination_full_traversal_no_duplicates(monkeypatch):
    """추천·인기 피드 모두 50/100개 이상 아이템을 끝까지 중복 없이 페이지네이션(hasNext 정상 동작)"""
    total_items = 65
    t_dim = constant.REC_TEXT_EMBED_DIM
    r_dim = constant.REC_EMBED_DIM

    records = [
        ItemRecord(
            item_key=f"ARTIST:{i}",
            target_type="ARTIST",
            item_id=i,
            artist_ids=[i],
            artist_names=[f"밴드{i}"],
            genres=["INDIE_ROCK"],
            popularity_prior=float(total_items - i),
            text_doc=f"아티스트 밴드{i}",
            payload={"id": i, "name": f"밴드{i}", "genres": ["INDIE_ROCK"]},
        )
        for i in range(1, total_items + 1)
    ]
    text_vecs = np.stack([_unit(t_dim, i % t_dim) for i in range(total_items)])
    rec_vecs = np.stack([_unit(r_dim, i % r_dim) for i in range(total_items)])

    big_idx = index.ItemIndex()
    big_idx.build(records, text_vecs, rec_vecs)
    monkeypatch.setattr(service, "get_item_index", lambda: big_idx)
    monkeypatch.setattr(index, "_item_index", big_idx)

    # 1. 추천 피드 4페이지 순회 (20 + 20 + 20 + 5 = 65)
    rec_ids: list[int] = []
    expected_flags = [True, True, True, False]
    expected_lens = [20, 20, 20, 5]
    for p in range(4):
        res = await service.get_recommendations(category="artists", user_uuid="u-page", page=p, size=20)
        assert len(res.items) == expected_lens[p]
        assert res.hasNext is expected_flags[p]
        rec_ids.extend(it.item_id for it in res.items)
    assert len(rec_ids) == total_items
    assert len(set(rec_ids)) == total_items  # 페이지 간 중복 0건

    # 2. 인기 피드 4페이지 순회 (20 + 20 + 20 + 5 = 65)
    pop_ids: list[int] = []
    for p in range(4):
        res = await service.get_popular(category="artists", page=p, size=20)
        assert len(res.items) == expected_lens[p]
        assert res.hasNext is expected_flags[p]
        pop_ids.extend(it.item_id for it in res.items)
    assert len(pop_ids) == total_items
    assert len(set(pop_ids)) == total_items  # 페이지 간 중복 0건


def test_physical_album_doc_includes_full_track_metadata_and_admin_numpy_train(monkeypatch):
    """피지컬 음반 문서에 트랙 tempo/emotions/styles/수록곡명이 포함되고, /admin/train이 Redis 스냅샷을 갱신"""
    doc, genres, moods = embedding.build_physical_album_doc(
        {"name": "실리카겔 CD", "artistName": "실리카겔", "format": "CD"},
        {
            "genres": ["PSYCHEDELIC", "INDIE_POP"],
            "description": "정규 1집",
            "tracks": [
                {
                    "title": "비경",
                    "tempo": "MID",
                    "moods": ["DREAMY", "INTENSE"],
                    "emotions": ["LONGING", "EMPTINESS"],
                    "styles": ["GUITAR_DRIVEN", "EXPERIMENTAL"],
                }
            ],
        },
    )
    assert "MID" in doc
    assert "그리움" in doc and "공허함" in doc
    assert "기타" in doc and "실험적인" in doc
    assert "비경" in doc
    assert "PSYCHEDELIC" in genres and "DREAMY" in moods

    monkeypatch.setattr(service.setting, "RECOMMENDER_ADMIN_SECRET", "train-secret")
    with TestClient(app) as client:
        res = client.post(
            "/api/recommender/admin/train?epochs=5",
            headers={"X-Admin-Secret": "train-secret"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["index_version"] >= 1
        assert body["num_items"] >= 2
        assert "hit_rate_at_10" in body

        # Redis 전용 reload-artifact도 200 정상 동작
        reloaded = client.post(
            "/api/recommender/admin/reload-artifact",
            headers={"X-Admin-Secret": "train-secret"},
        )
        assert reloaded.status_code == 200
        assert reloaded.json()["ok"] is True


def test_recommender_blocks_with_503_when_index_not_ready_and_recovers(monkeypatch):
    """필수 추천 데이터(Qdrant 포함)가 비어 있으면 503으로 차단하고, 인덱스가 채워지면 즉시 200으로 자동 회복"""
    empty_idx = index.ItemIndex()
    empty_qdrant = _FakeQdrantHttpClient(initial_idx=None)
    monkeypatch.setattr(qdrant_store, "get_qdrant_client", lambda: empty_qdrant)
    monkeypatch.setattr(service, "get_item_index", lambda: empty_idx)
    monkeypatch.setattr(index, "_item_index", empty_idx)

    with TestClient(app) as client:
        res = client.get("/api/recommender/popular/artists")
        assert res.status_code == 503

        res_rec = client.get("/api/recommender/artists", headers={"X-User-Id": "u-503"})
        assert res_rec.status_code == 503

        # 데이터 복구 시뮬레이션 -> 즉시 200 정상 복귀
        recovered_idx = _build_demo_index()
        monkeypatch.setattr(service, "get_item_index", lambda: recovered_idx)
        monkeypatch.setattr(index, "_item_index", recovered_idx)

        ok_res = client.get("/api/recommender/popular/artists")
        assert ok_res.status_code == 200
        assert len(ok_res.json()["items"]) > 0


async def test_redis_down_blocks_serving_and_skips_catalog_sync(monkeypatch):
    """Redis 연결 불가 시 메모리에 인덱스가 있어도 503 차단하고, 동기화/임베딩 작업도 즉시 중단"""
    async def redis_down():
        return False

    async def redis_up():
        return True

    called_sync = False

    async def fake_sync(*, save_artifact: bool = True):
        nonlocal called_sync
        called_sync = True
        return 10

    monkeypatch.setattr(server_redis, "ping", redis_down)
    monkeypatch.setattr(service, "sync_catalog_to_index", fake_sync)

    # 1. 동기화 시도 시 백엔드 수집·임베딩을 호출하지 않고 즉시 중단
    with pytest.raises(RuntimeError):
        await service.sync_catalog_items()
    assert called_sync is False

    # 2. 메모리에 인덱스가 있더라도 Redis가 죽었으면 503 차단
    with TestClient(app) as client:
        res = client.get("/api/recommender/similar/ARTIST/1")
        assert res.status_code == 503

        # 3. Redis 복구 시 즉시 200 자동 회복
        monkeypatch.setattr(server_redis, "ping", redis_up)
        ok = client.get("/api/recommender/similar/ARTIST/1")
        assert ok.status_code == 200


def test_train_numpy_bpr_uses_real_metrics_and_handles_hard_negatives():
    """실제 /ingest/metrics 데이터가 충분하면 실데이터로 BPR 학습하고, 부족하면 합성 데이터로 폴백"""
    idx = _build_demo_index()
    records = idx.all_records
    text_mat = idx.text_matrix.copy()

    # 1. 실데이터 충분 (유저 3명, SEARCH null targetId + BOUNCE/DISLIKE 하드 네거티브 포함)
    real_metrics = [
        {"userId": 1, "targetType": "ARTIST", "targetId": 1, "metricType": "FOLLOW", "metricValue": 1},
        {"userId": 1, "targetType": "PHYSICAL_ALBUM", "targetId": 10, "metricType": "PURCHASE", "metricValue": 1},
        {"userId": 1, "targetType": "CONCERT", "targetId": 201, "metricType": "DETAIL_VIEW", "metricValue": 1},
        {"userId": 1, "targetType": "ARTIST", "targetId": 2, "metricType": "DWELL", "metricValue": 1500},  # BOUNCE
        {"userId": 1, "targetType": "ARTIST", "targetId": None, "metricType": "SEARCH", "metricValue": 1},  # skip
        {"userId": 2, "targetType": "ARTIST", "targetId": 2, "metricType": "FOLLOW", "metricValue": 1},
        {"userId": 2, "targetType": "GOODS", "targetId": 101, "metricType": "CART_ADD", "metricValue": 1},
        {"userId": 2, "targetType": "ARTIST", "targetId": 1, "metricType": "DISLIKE", "metricValue": 1},
        {"userId": 3, "targetType": "ARTIST", "targetId": 3, "metricType": "FOLLOW", "metricValue": 1},
        {"userId": 3, "targetType": "CONCERT", "targetId": 202, "metricType": "BOOKING", "metricValue": 1},
    ]
    rec_mat, summary = trainer.train_numpy_bpr(
        records,
        text_mat,
        metrics=real_metrics,
        projector=idx.projector,
        epochs=5,
    )
    assert rec_mat.shape == (len(records), 128)
    assert summary["data_source"] == "real_metrics"
    assert summary["metrics_count"] == len(real_metrics)
    assert summary["real_users"] == 3
    assert summary["training_triples"] >= 10

    # 2. 실데이터 부족 시 합성 데이터 폴백
    _, fallback_summary = trainer.train_numpy_bpr(
        records,
        text_mat,
        metrics=[{"userId": 1, "targetType": "ARTIST", "targetId": 1, "metricType": "DETAIL_VIEW", "metricValue": 1}],
        projector=idx.projector,
        epochs=3,
    )
    assert fallback_summary["data_source"] == "synthetic_fallback"


async def test_fetch_all_metrics_cursor_pagination(monkeypatch):
    """GET /ingest/metrics 커서 페이징 전량 수집 및 서명 경로 검증"""
    monkeypatch.setattr(setting, "INGEST_MEMBER_KEY_ID", "test-key")
    monkeypatch.setattr(setting, "INGEST_MEMBER_SECRET", "test-secret")
    monkeypatch.setattr(setting, "BACKEND_URL", "http://gateway.indie.svc.cluster.local:8080")

    requested_urls: list[str] = []

    class FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload

        def json(self):
            return self._payload

    class FakeClient:
        async def get(self, url: str, headers: dict, timeout: float):
            requested_urls.append(url)
            assert "X-Ingest-Signature" in headers
            if "cursor=" not in url:
                return FakeResp({
                    "isSuccess": True,
                    "result": {
                        "items": [{"userId": 1, "targetType": "ARTIST", "targetId": 1, "metricType": "FOLLOW"}],
                        "nextCursor": "cur-2",
                        "hasNext": True,
                    },
                })
            return FakeResp({
                "isSuccess": True,
                "result": {
                    "items": [{"userId": 2, "targetType": "CONCERT", "targetId": 201, "metricType": "BOOKING"}],
                    "nextCursor": None,
                    "hasNext": False,
                },
            })

    monkeypatch.setattr(ingest_client, "get_backend_client", lambda: FakeClient())
    items = await ingest_client.fetch_all_metrics(days=90, limit=500)
    assert len(items) == 2
    assert len(requested_urls) == 2
    assert "limit=500" in requested_urls[0]
    assert "cursor=cur-2" in requested_urls[1]


async def test_qdrant_store_upsert_scroll_search_and_delete(monkeypatch):
    """Qdrant Cloud REST 클라이언트(Named Vectors text/rec, Upsert, Scroll, ANN Search, Delete) 검증"""
    monkeypatch.setattr(setting, "QDRANT_URL", "https://example.qdrant.io")
    monkeypatch.setattr(setting, "QDRANT_API_KEY", "test-qdrant-key")
    monkeypatch.setattr(setting, "QDRANT_COLLECTION", "indig_items_test")
    monkeypatch.setattr(qdrant_store, "_collection_ensured", False)

    stored_points: dict[str, dict] = {}
    collection_created = False

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    class FakeQdrantClient:
        async def get(self, url: str, headers: dict, timeout: float | None = None):
            assert headers.get("api-key") == "test-qdrant-key"
            if url.endswith("/collections"):
                return FakeResp(200, {"result": {"collections": []}})
            if not collection_created:
                return FakeResp(404, {"status": "not_found"})
            return FakeResp(200, {"result": {"status": "green"}})

        async def put(self, url: str, headers: dict, json: dict):
            nonlocal collection_created
            if "/points" in url:
                for pt in json["points"]:
                    stored_points[pt["id"]] = pt
                return FakeResp(200, {"status": "ok"})
            if "/index" in url:
                return FakeResp(200, {"status": "ok"})
            collection_created = True
            assert "text" in json["vectors"] and "rec" in json["vectors"]
            return FakeResp(200, {"status": "ok"})

        async def post(self, url: str, headers: dict, json: dict):
            if "/points/scroll" in url:
                return FakeResp(
                    200,
                    {"result": {"points": list(stored_points.values()), "next_page_offset": None}},
                )
            if "/points/query" in url:
                vec_name = json["using"]
                q = np.asarray(json["query"], dtype=np.float32)
                scored = []
                for pt in stored_points.values():
                    v = np.asarray(pt["vector"][vec_name], dtype=np.float32)
                    scored.append({"id": pt["id"], "score": float(np.dot(q, v)), "payload": pt["payload"]})
                scored.sort(key=lambda x: x["score"], reverse=True)
                return FakeResp(200, {"result": {"points": scored[: json["limit"]]}})
            if "/points/delete" in url:
                for pid in json["points"]:
                    stored_points.pop(pid, None)
                return FakeResp(200, {"status": "ok"})
            if "/points/count" in url:
                return FakeResp(200, {"result": {"count": len(stored_points)}})
            return FakeResp(404, {})

    monkeypatch.setattr(qdrant_store, "get_qdrant_client", lambda: FakeQdrantClient())

    idx = _build_demo_index()
    assert await qdrant_store.ping() is True
    upserted = await qdrant_store.upsert_items(idx.all_records, idx.text_matrix, idx.rec_matrix)
    assert upserted == idx.item_count
    assert await qdrant_store.count_points() == idx.item_count

    # Scroll round-trip
    recs, t_mat, r_mat = await qdrant_store.scroll_all_points()
    assert len(recs) == idx.item_count
    assert t_mat.shape == idx.text_matrix.shape
    assert r_mat.shape == idx.rec_matrix.shape

    # Named Vector HNSW search
    hits = await qdrant_store.search_vectors("text", idx.text_matrix[0], limit=3)
    assert hits and hits[0][0] == idx.all_records[0].item_key

    # Admin status reports qdrant storage
    status_info = service.get_admin_status()
    assert status_info["storage"] == "qdrant"
    assert status_info["qdrant_collection"] == "indig_items_test"

    # Single-point delete
    assert await qdrant_store.delete_item("ARTIST:1") is True
    assert await qdrant_store.count_points() == idx.item_count - 1


@pytest.mark.asyncio
async def test_artist_similarity_weights_gender_and_composition():
    from app.recommender.embedding import build_artist_doc
    from app.recommender.scoring import artist_attribute_similarity

    doc, _ = build_artist_doc(
        {"name": "테스트밴드", "genres": ["INDIE_ROCK"], "gender": "FEMALE", "composition": "GROUP"}
    )
    assert "성별: FEMALE(" in doc
    assert "팀 형태: GROUP(" in doc

    # 동일한 벡터·장르·무드를 가진 아티스트 4명 (성별/팀 형태만 다름)
    same_vec = np.ones(constant.REC_TEXT_EMBED_DIM, dtype=np.float32)
    records = [
        ItemRecord(
            item_key="ARTIST:101",
            target_type="ARTIST",
            item_id=101,
            artist_ids=[101],
            artist_names=["기준아티스트"],
            genres=["INDIE_ROCK"],
            moods=["DREAMY"],
            payload={"id": 101, "name": "기준아티스트", "gender": "FEMALE", "composition": "SOLO"},
        ),
        ItemRecord(
            item_key="ARTIST:102",
            target_type="ARTIST",
            item_id=102,
            artist_ids=[102],
            artist_names=["완전일치"],
            genres=["INDIE_ROCK"],
            moods=["DREAMY"],
            payload={"id": 102, "name": "완전일치", "gender": "FEMALE", "composition": "SOLO"},
        ),
        ItemRecord(
            item_key="ARTIST:103",
            target_type="ARTIST",
            item_id=103,
            artist_ids=[103],
            artist_names=["혼성솔로"],
            genres=["INDIE_ROCK"],
            moods=["DREAMY"],
            payload={"id": 103, "name": "혼성솔로", "gender": "MIXED", "composition": "SOLO"},
        ),
        ItemRecord(
            item_key="ARTIST:104",
            target_type="ARTIST",
            item_id=104,
            artist_ids=[104],
            artist_names=["완전불일치"],
            genres=["INDIE_ROCK"],
            moods=["DREAMY"],
            payload={"id": 104, "name": "완전불일치", "gender": "MALE", "composition": "GROUP"},
        ),
    ]

    assert artist_attribute_similarity(records[0], records[1]) == pytest.approx(1.0)
    assert artist_attribute_similarity(records[0], records[2]) == pytest.approx(0.75)
    assert artist_attribute_similarity(records[0], records[3]) == pytest.approx(0.0)

    idx = service.get_item_index()
    idx.build(records, np.stack([same_vec] * len(records), axis=0))

    sim_page = await service.get_similar_items(target_type="ARTIST", item_id=101, size=3)
    assert [it.item_id for it in sim_page.items] == [102, 103, 104]
    assert sim_page.items[0].score > sim_page.items[1].score > sim_page.items[2].score

    onb_items = await service.get_onboarding_similar(artist_id=101, size=3)
    assert [it["id"] for it in onb_items] == [102, 103, 104]


@pytest.mark.asyncio
async def test_goods_similar_excludes_genre_overlap_and_user_taste():
    from app.recommender.schemas import UserTasteState

    # 동일한 벡터를 가진 굿즈 4개:
    # - 201: 기준 굿즈 (아티스트 10, INDIE_ROCK)
    # - 202: 다른 아티스트 20, 같은 장르 INDIE_ROCK
    # - 203: 다른 아티스트 30, 다른 장르 JAZZ
    # - 204: 같은 아티스트 10, 다른 장르 JAZZ (same_artist_bonus +0.15 적용)
    same_vec = np.ones(constant.REC_TEXT_EMBED_DIM, dtype=np.float32)
    records = [
        ItemRecord(
            item_key="GOODS:201",
            target_type="GOODS",
            item_id=201,
            artist_ids=[10],
            artist_names=["밴드A"],
            genres=["INDIE_ROCK"],
            payload={"id": 201, "name": "기준 티셔츠", "category": "TSHIRT"},
        ),
        ItemRecord(
            item_key="GOODS:202",
            target_type="GOODS",
            item_id=202,
            artist_ids=[20],
            artist_names=["밴드B"],
            genres=["INDIE_ROCK"],
            payload={"id": 202, "name": "같은장르 티셔츠", "category": "TSHIRT"},
        ),
        ItemRecord(
            item_key="GOODS:203",
            target_type="GOODS",
            item_id=203,
            artist_ids=[30],
            artist_names=["밴드C"],
            genres=["JAZZ"],
            payload={"id": 203, "name": "다른장르 티셔츠", "category": "TSHIRT"},
        ),
        ItemRecord(
            item_key="GOODS:204",
            target_type="GOODS",
            item_id=204,
            artist_ids=[10],
            artist_names=["밴드A"],
            genres=["JAZZ"],
            payload={"id": 204, "name": "같은아티스트 키링", "category": "KEYRING"},
        ),
    ]

    idx = service.get_item_index()
    idx.build(records, np.stack([same_vec] * len(records), axis=0))

    # 유저 취향 벡터를 저장해도 GOODS 유사 추천 점수에 영향이 없어야 함
    user_vec = idx.get_rec_vector("GOODS:201").tolist()
    await store.save_user_taste("u-goods-sim", UserTasteState(vector=user_vec))

    guest_page = await service.get_similar_items(target_type="GOODS", item_id=201, size=3)
    user_page = await service.get_similar_items(
        target_type="GOODS", item_id=201, size=3, user_uuid="u-goods-sim"
    )

    guest_scores = {it.item_id: it.score for it in guest_page.items}
    user_scores = {it.item_id: it.score for it in user_page.items}

    # 같은 아티스트 보너스(+0.15)를 받는 204가 1등
    assert guest_page.items[0].item_id == 204
    # 장르가 같아도(202) 달라도(203) 점수가 동일해야 함 (s_overlap 제외)
    assert guest_scores[202] == pytest.approx(guest_scores[203])
    # 로그인 유저 취향 벡터가 점수에 영향을 주지 않아야 함 (s_user 제외)
    assert guest_scores == user_scores


def test_artist_soft_boost_across_categories_and_admin_api(monkeypatch):
    monkeypatch.setattr(constant, "REC_AUTO_SYNC_ON_STARTUP", False)
    monkeypatch.setattr(service.setting, "RECOMMENDER_ADMIN_SECRET", "boost-secret")
    headers = {"X-Admin-Secret": "boost-secret"}

    with TestClient(app) as client:
        # 기본 인기순: 아티스트 1(한로로, prior=100) > 아티스트 2(재즈밴드, prior=80)
        pop_before = client.get("/api/recommender/popular/artists").json()
        assert pop_before["items"][0]["item_id"] == 1

        # 아티스트 2에 강도 +0.50, 1시간(3600초) 소프트 부스트 등록
        res = client.post(
            "/api/recommender/admin/boost",
            headers=headers,
            json={"artist_id": 2, "weight": 0.50, "duration_seconds": 3600, "memo": "프로모션"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["artist_id"] == 2
        assert body["weight"] == pytest.approx(0.50)
        assert body["active"] is True
        assert body["remaining_seconds"] > 3500

        # 목록 조회 확인
        listed = client.get("/api/recommender/admin/boost", headers=headers)
        assert listed.status_code == 200
        assert len(listed.json()["items"]) == 1
        assert listed.json()["items"][0]["memo"] == "프로모션"

        # 1) 아티스트 인기 탭에서 아티스트 2가 1위로 상승
        pop_after = client.get("/api/recommender/popular/artists").json()
        assert pop_after["items"][0]["item_id"] == 2

        # 2) 하위 공연 탭에서도 아티스트 2의 공연(202)이 아티스트 1의 공연(201)보다 상위로 상승
        concerts_after = client.get("/api/recommender/popular/concerts").json()
        assert concerts_after["items"][0]["item_id"] == 202

        # 3) 개인화 추천 탭에서도 아티스트 2의 공연(202) 점수가 부스트됨
        rec_concerts = client.get(
            "/api/recommender/concerts",
            headers={"X-User-Id": "u-boost-test"},
        ).json()
        scores_by_id = {it["item_id"]: it["score"] for it in rec_concerts["items"]}
        assert scores_by_id[202] > scores_by_id[201]

        # 부스트 해제 후 원복 확인
        deleted = client.delete("/api/recommender/admin/boost/2", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json()["removed"] is True

        pop_restored = client.get("/api/recommender/popular/artists").json()
        assert pop_restored["items"][0]["item_id"] == 1


async def test_upsert_single_goods_sets_sold_out_and_min_price_in_payload(monkeypatch):
    """단건 GOODS upsert 시 상세 API options 기반 soldOut · minPrice가 payload에 정상 반영되어야 한다."""
    from app.recommender import catalog_sync, qdrant_store

    idx = _build_demo_index()
    monkeypatch.setattr(catalog_sync, "get_item_index", lambda: idx)

    async def fake_fetch_detail(path: str):
        assert path == "/api/catalog/products/101"
        return {
            "id": 101,
            "artistId": 1,
            "artistName": "한로로",
            "name": "한로로 키링",
            "category": "KEYRING",
            "options": [
                {"id": 1, "name": "기본", "price": 12000, "qty": 0, "soldOut": True},
            ],
        }

    upserted_batches: list[list[str]] = []

    async def fake_qdrant_upsert(records, text_mat, rec_mat):
        upserted_batches.append([r.item_key for r in records])
        return len(records)

    async def fake_embed(texts, **kwargs):
        return np.ones((len(texts), 768), dtype=np.float32)

    monkeypatch.setattr(catalog_sync, "_fetch_detail", fake_fetch_detail)
    monkeypatch.setattr(catalog_sync, "embed_texts", fake_embed)
    monkeypatch.setattr(qdrant_store, "upsert_items", fake_qdrant_upsert)

    rec = await catalog_sync.upsert_single_item_from_backend("GOODS", 101, save_artifact=True)
    assert rec is not None
    assert rec.is_active is False
    assert rec.payload["soldOut"] is True
    assert rec.payload["minPrice"] == 12000
    assert upserted_batches == [["GOODS:101"]]

    # 인덱스에도 즉시 반영되어 인기/추천 응답의 data.soldOut이 True로 내려가야 함
    updated = idx.get_item_meta("GOODS:101")
    assert updated is not None
    assert updated.is_active is False
    assert updated.payload["soldOut"] is True


async def test_sync_availability_updates_only_changed_items_without_embedding(monkeypatch):
    """경량 재고·상태 동기화는 임베딩 없이 품절/마감 변경분만 인메모리 + Qdrant에 반영해야 한다."""
    from app.recommender import catalog_sync, qdrant_store

    idx = _build_demo_index()
    monkeypatch.setattr(catalog_sync, "get_item_index", lambda: idx)

    async def forbid_embed(*args, **kwargs):
        raise AssertionError("경량 상태 동기화에서 embed_texts가 호출되면 안 됩니다.")

    async def fake_fetch_paginated(path: str, **kwargs):
        if path == "/api/catalog/goods":
            return [{"id": 101, "soldOut": True, "minPrice": 15000}]
        if path == "/api/catalog/physical-albums":
            return [{"id": 10, "soldOut": True, "minPrice": 35000}]
        if path == "/api/concerts":
            return [{"id": 201, "saleStatus": "CLOSED"}]
        return []

    upserted_keys: list[list[str]] = []

    async def fake_qdrant_upsert(records, text_mat, rec_mat):
        upserted_keys.append(sorted(r.item_key for r in records))
        return len(records)

    monkeypatch.setattr(catalog_sync, "embed_texts", forbid_embed)
    monkeypatch.setattr(catalog_sync, "_fetch_paginated", fake_fetch_paginated)
    monkeypatch.setattr(qdrant_store, "upsert_items", fake_qdrant_upsert)

    changed_count = await catalog_sync.sync_availability_to_index(save_artifact=True)
    assert changed_count == 3
    assert upserted_keys == [["CONCERT:201", "GOODS:101", "PHYSICAL_ALBUM:10"]]

    g = idx.get_item_meta("GOODS:101")
    assert g is not None and g.is_active is False and g.payload["soldOut"] is True and g.payload["minPrice"] == 15000

    c = idx.get_item_meta("CONCERT:201")
    assert c is not None and c.is_active is False and c.payload["saleStatus"] == "CLOSED"

    a = idx.get_item_meta("PHYSICAL_ALBUM:10")
    assert a is not None and a.is_active is False and a.payload["soldOut"] is True

    # 동일 상태로 한 번 더 실행하면 변경 0건 -> Qdrant 호출 없음
    second_count = await catalog_sync.sync_availability_to_index(save_artifact=True)
    assert second_count == 0
    assert len(upserted_keys) == 1


async def test_purchase_feedback_immediately_refreshes_sold_out_and_clears_popular_cache(monkeypatch):
    """PURCHASE 피드백 수신 시 해당 상품 1건만 임베딩 없이 백엔드 재조회해 품절 상태와 인기 캐시를 즉시 갱신해야 한다."""
    from app.recommender import catalog_sync, qdrant_store, service

    idx = _build_demo_index()
    monkeypatch.setattr(catalog_sync, "get_item_index", lambda: idx)
    monkeypatch.setattr(service, "get_item_index", lambda: idx)
    catalog_sync._recent_single_availability_refresh.clear()

    async def forbid_embed(*args, **kwargs):
        raise AssertionError("실시간 단건 재고 갱신에서 embed_texts가 호출되면 안 됩니다.")

    async def fake_fetch_detail(path: str):
        assert path == "/api/catalog/products/101"
        return {
            "id": 101,
            "name": "한로로 키링",
            "options": [
                {"id": 1, "name": "기본", "price": 12000, "qty": 0, "soldOut": True},
            ],
        }

    upserted_keys: list[list[str]] = []
    popular_cleared = 0

    async def fake_qdrant_upsert(records, text_mat, rec_mat):
        upserted_keys.append([r.item_key for r in records])
        return len(records)

    async def fake_clear_popular():
        nonlocal popular_cleared
        popular_cleared += 1

    monkeypatch.setattr(catalog_sync, "embed_texts", forbid_embed)
    monkeypatch.setattr(catalog_sync, "_fetch_detail", fake_fetch_detail)
    monkeypatch.setattr(qdrant_store, "upsert_items", fake_qdrant_upsert)
    monkeypatch.setattr(service, "clear_popular_cache", fake_clear_popular)

    await service.apply_feedback(
        user_uuid="user-realtime-1",
        feedback=FeedbackRequest(
            target_type="GOODS",
            target_id=101,
            metric_type="PURCHASE",
            metric_value=1.0,
        ),
    )

    updated = idx.get_item_meta("GOODS:101")
    assert updated is not None
    assert updated.is_active is False
    assert updated.payload["soldOut"] is True
    assert updated.payload["minPrice"] == 12000
    assert upserted_keys == [["GOODS:101"]]
    assert popular_cleared == 1


async def test_refresh_single_item_availability_resolves_physical_album_and_updates_siblings(monkeypatch):
    """GOODS로 전달된 productId라도 인덱스에 PHYSICAL_ALBUM으로 있으면 자동 매칭하고 형제 albumMeta도 갱신해야 한다."""
    from app.recommender import catalog_sync, qdrant_store

    idx = _build_demo_index()
    # PHYSICAL_ALBUM:10 에 albumMeta.physicalAlbums 시딩
    rec10 = idx.get_item_meta("PHYSICAL_ALBUM:10")
    assert rec10 is not None
    patched10 = rec10.model_copy(
        update={
            "payload": {
                **rec10.payload,
                "soldOut": False,
                "albumMeta": {
                    "title": "Demo Album",
                    "physicalAlbums": [
                        {"id": 10, "format": "LP", "soldOut": False, "minPrice": 32000},
                    ],
                },
            }
        }
    )
    t_vec = idx.get_text_vector("PHYSICAL_ALBUM:10")
    r_vec = idx.get_rec_vector("PHYSICAL_ALBUM:10")
    assert t_vec is not None and r_vec is not None
    idx.upsert_item(patched10, t_vec, r_vec)

    monkeypatch.setattr(catalog_sync, "get_item_index", lambda: idx)
    catalog_sync._recent_single_availability_refresh.clear()

    async def fake_fetch_detail(path: str):
        assert path == "/api/catalog/products/10"
        return {
            "id": 10,
            "options": [
                {"id": 99, "name": "LP", "price": 32000, "qty": 0, "soldOut": True},
            ],
        }

    upserted_keys: list[list[str]] = []

    async def fake_qdrant_upsert(records, text_mat, rec_mat):
        upserted_keys.append([r.item_key for r in records])
        return len(records)

    monkeypatch.setattr(catalog_sync, "_fetch_detail", fake_fetch_detail)
    monkeypatch.setattr(qdrant_store, "upsert_items", fake_qdrant_upsert)

    # GOODS로 호출해도 PHYSICAL_ALBUM:10 자동 매칭
    changed = await catalog_sync.refresh_single_item_availability("GOODS", 10, save_artifact=True)
    assert changed == 1
    assert upserted_keys == [["PHYSICAL_ALBUM:10"]]

    after = idx.get_item_meta("PHYSICAL_ALBUM:10")
    assert after is not None
    assert after.is_active is False
    assert after.payload["soldOut"] is True
    assert after.payload["albumMeta"]["physicalAlbums"][0]["soldOut"] is True








