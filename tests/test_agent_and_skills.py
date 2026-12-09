import asyncio
from types import SimpleNamespace

from google.genai import types

from app.chatbot import agent, skill
from app.config import constant


def test_build_generate_config_applies_thinking_level():
    cfg = agent.build_generate_config("sys")
    assert cfg.thinking_config is not None
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert cfg.tools

    light_cfg = agent.build_generate_config("sys", thinking_level="LOW", enable_tools=False)
    assert light_cfg.thinking_config is not None
    assert light_cfg.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert light_cfg.tools == []


async def test_build_system_instruction_passes_user_uuid(monkeypatch):
    received = {}

    async def fake_get_memories(user_uuid=None, auth=None):
        received["user_uuid"] = user_uuid
        return ["2026년 11월 27일 10시 00분: 검정치마 좋아함"]

    monkeypatch.setattr(agent, "get_user_memories", fake_get_memories)

    prompt = await agent.build_system_instruction("user-42")
    assert received["user_uuid"] == "user-42"
    assert "<user_memory>" in prompt
    assert "검정치마 좋아함" in prompt


async def test_ensure_skills_loaded_and_execute_tool(monkeypatch):
    agent.ensure_skills_loaded()
    assert "open_test_popup" not in agent.TOOLS
    assert "control_bgm" in agent.TOOLS
    assert "web_search" in agent.TOOLS
    assert "update_long_term_memory" in agent.TOOLS

    res = await agent.execute_tool("control_bgm", {"bgm_action": "stop"})
    assert res["action"] == "stop_bgm"

    unknown = await agent.execute_tool("non_existent_tool", {})
    assert "error" in unknown


async def test_execute_tool_timeout(monkeypatch):
    async def slow_tool():
        await asyncio.sleep(1.0)
        return "done"

    monkeypatch.setitem(agent.TOOLS, "_slow_test_tool", slow_tool)
    monkeypatch.setattr(constant, "TOOL_TIMEOUT_SECONDS", 0.05)

    res = await agent.execute_tool("_slow_test_tool", {})
    assert "error" in res
    assert "시간이 초과" in res["error"]


async def test_web_search_uses_lazy_exa_client(monkeypatch):
    class FakeExa:
        async def search(self, query, **kwargs):
            return SimpleNamespace(
                output=SimpleNamespace(
                    content="잔나비 새 앨범 발매 [1]",
                    grounding=[SimpleNamespace(confidence="high")],
                )
            )

    from app.chatbot.skills import search_web as search_web_mod

    monkeypatch.setattr(search_web_mod, "get_exa_client", lambda: FakeExa())

    result = await skill.web_search("잔나비 신곡")
    assert result["result"] == "잔나비 새 앨범 발매"
    assert result["confidence"] == "high"


async def test_read_previous_attachment_success_and_missing(monkeypatch):
    from app.chatbot.skills import attachment as attachment_mod

    monkeypatch.setattr(attachment_mod, "get_current_user_uuid", lambda: "u-file")

    async def fake_history(user_uuid: str):
        return [
            {
                "role": "user",
                "content": "포스터 올려요",
                "attachments": [
                    {
                        "file_uri": "https://generativelanguage.googleapis.com/v1beta/files/p1",
                        "file_name": "concert_poster.png",
                        "media_type": "image/png",
                    }
                ],
            }
        ]

    async def fake_generate_content(model, contents, config):
        return SimpleNamespace(text="공연 일시는 12월 5일 오후 7시입니다.")

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))
    )

    monkeypatch.setattr(attachment_mod, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(attachment_mod, "get_genai_client", lambda: fake_client)

    res = await skill.read_previous_attachment("공연 시간 알려줘", "concert_poster.png")
    assert res["file_name"] == "concert_poster.png"
    assert "12월 5일" in res["analysis"]

    missing = await skill.read_previous_attachment("내용 알려줘", "없는파일.pdf")
    assert "error" in missing


async def test_service_guide_splits_pc_and_mobile_context():
    from app.server.auth import set_current_client_context, set_current_user_nickname

    set_current_user_nickname("인디러버")
    set_current_client_context({"device": "pc", "current_path": "/concert", "bgm_playing": True})
    pc_res = skill.get_service_guide("catalog")
    assert pc_res["user_state"]["device"] == "pc"
    assert pc_res["user_state"]["current_path"] == "/concert"
    assert "[PC 화면 구조]" in pc_res["guide"]["navigation"]
    pc_targets = {t["target"] for t in pc_res["ui_targets"]}
    assert "search-input" in pc_targets
    assert "detail-add-cart" in pc_targets
    assert "profile-menu" in pc_targets

    set_current_client_context({"device": "mobile", "current_path": "/album"})
    mb_res = skill.get_service_guide("navigation")
    assert mb_res["user_state"]["device"] == "mobile"
    assert "[모바일 화면 구조]" in mb_res["guide"]["navigation"]
    mb_targets = {t["target"] for t in mb_res["ui_targets"]}
    assert "nav-artist" in mb_targets
    assert "profile-menu" not in mb_targets

    # 시스템 프롬프트에 닉네임 주입 확인
    sys_prompt = await agent.build_system_instruction("")
    assert "인디러버" in sys_prompt
    set_current_user_nickname("")
    set_current_client_context(None)


def test_control_ui_validates_steps_and_targets():
    res = skill.control_ui(
        [
            skill.UiActionStep(type="click", target="nav-goods", caption="굿즈 탭 클릭"),
            skill.UiActionStep(type="type", target="search-input", text="한로로", caption="검색"),
            skill.UiActionStep(type="click", target="card:한로로", caption="상품 카드 클릭"),
            skill.UiActionStep(type="click", target="detail-add-cart", caption="장바구니 담기"),
            skill.UiActionStep(type="click", target="checkout-pay-btn", caption="결제 버튼"),
            skill.UiActionStep(type="click", target="mypage-menu-ticket", caption="티켓 탭 클릭"),
            skill.UiActionStep(type="click", target="mypage-nickname-input", caption="차단 대상"),
            skill.UiActionStep(type="click", target="unknown-button"),
        ]
    )
    assert res["action"] == "ui_sequence"
    assert len(res["steps"]) == 6
    assert res["steps"][0]["target"] == "nav-goods"
    assert res["steps"][1]["text"] == "한로로"
    assert res["steps"][2]["target"] == "card:한로로"
    # 민감 동작(checkout-pay-btn)은 click 요청이어도 자동으로 highlight로 강등되어야 함
    assert res["steps"][4]["target"] == "checkout-pay-btn"
    assert res["steps"][4]["type"] == "highlight"
    # 마이페이지 하위 탭 클릭은 허용하되 내부 수정 타겟(mypage-nickname-input)은 차단
    assert res["steps"][5]["target"] == "mypage-menu-ticket"

    invalid = skill.control_ui([skill.UiActionStep(type="click", target="not-a-target")])
    assert "error" in invalid


async def test_get_my_activity_and_catalog_detail(monkeypatch):
    from app.chatbot.skills import user_activity as ua_mod
    from app.server.auth import set_current_user_auth

    calls: list[tuple[str, dict]] = []

    class FakeResponse:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body

        def json(self):
            return self._body

    class FakeClient:
        async def get(self, url: str, headers: dict, timeout: float):
            calls.append((url, headers))
            if url.endswith("/api/cart"):
                return FakeResponse(
                    200,
                    {
                        "isSuccess": True,
                        "result": {"items": [{"productName": "키링", "qty": 1}], "totalPrice": 25000},
                    },
                )
            if url.endswith("/api/catalog/products/53"):
                return FakeResponse(
                    200,
                    {"isSuccess": True, "result": {"id": 53, "name": "한로로 키링", "soldOut": False}},
                )
            return FakeResponse(401, {"isSuccess": False, "message": "인증 필요"})

    set_current_user_auth("AT=fake-jwt", "xsrf-1")
    monkeypatch.setattr(ua_mod, "get_backend_client", lambda: FakeClient())

    cart_res = await skill.get_my_activity("cart")
    assert cart_res["target"] == "cart"
    assert cart_res["data"]["totalPrice"] == 25000
    assert calls[0][1]["Cookie"] == "AT=fake-jwt"

    detail_res = await skill.get_catalog_detail("goods", 53)
    assert detail_res["category"] == "goods"
    assert detail_res["data"]["soldOut"] is False

    unauth_res = await skill.get_my_activity("orders")
    assert "error" in unauth_res
    set_current_user_auth("", "")


async def test_get_catalog_detail_merges_album_and_artist_rich_fields(monkeypatch):
    from app.chatbot.skills import user_activity as ua_mod

    long_bio = "가" * 600

    class FakeResponse:
        def __init__(self, status_code: int, body: dict):
            self.status_code = status_code
            self._body = body

        def json(self):
            return self._body

    class FakeClient:
        async def get(self, url: str, headers: dict, timeout: float):
            if url.endswith("/api/catalog/products/101"):
                return FakeResponse(
                    200,
                    {
                        "isSuccess": True,
                        "result": {
                            "id": 101,
                            "albumId": 501,
                            "name": "한로로 정규 1집 LP",
                            "description": "한정판 컬러 바이닐",
                            "detailImageUrls": ["https://example.com/img1.png"],
                            "options": [{"id": 1, "name": "LP", "price": 45000, "qty": 3, "soldOut": False}],
                        },
                    },
                )
            if url.endswith("/api/catalog/albums/501"):
                return FakeResponse(
                    200,
                    {
                        "isSuccess": True,
                        "result": {
                            "id": 501,
                            "title": "이상비행",
                            "description": long_bio,
                            "genres": ["INDIE_ROCK"],
                            "tracks": [{"trackNo": 1, "title": "입춘"}],
                        },
                    },
                )
            if url.endswith("/api/catalog/artists/7"):
                return FakeResponse(
                    200,
                    {
                        "isSuccess": True,
                        "result": {
                            "id": 7,
                            "name": "한로로",
                            "bio": long_bio,
                            "profileUrl": "https://example.com/profile.png",
                            "members": [{"name": "한로로", "role": "보컬"}],
                        },
                    },
                )
            if "/api/concerts?artistId=7" in url:
                return FakeResponse(
                    200,
                    {
                        "isSuccess": True,
                        "result": {"items": [{"id": 99, "title": "한로로 단독 공연"}]},
                    },
                )
            return FakeResponse(404, {"isSuccess": False})

    monkeypatch.setattr(ua_mod, "get_backend_client", lambda: FakeClient())

    album_res = await skill.get_catalog_detail("album", 101)
    assert album_res["data"]["options"][0]["price"] == 45000
    assert album_res["data"]["albumDescription"] == long_bio
    assert album_res["data"]["tracks"][0]["title"] == "입춘"
    assert "detailImageUrls" not in album_res["data"]

    artist_res = await skill.get_catalog_detail("artist", 7)
    assert artist_res["data"]["bio"] == long_bio
    assert "profileUrl" not in artist_res["data"]
    assert artist_res["data"]["concerts"][0]["title"] == "한로로 단독 공연"


async def test_set_filter_ui_control_and_filter_catalog(monkeypatch):
    from app.chatbot.skills import user_activity as ua_mod

    ui_res = skill.control_ui([
        skill.UiActionStep(
            type="set_filter",
            target="concert",
            filters={
                "dateRange": ["2026-11-30", "2026-12-07"],
                "regions": ["서울", "부산"],
                "genres": ["인디록"],
            },
            caption="일주일 공연 필터 적용",
        )
    ])
    assert ui_res["action"] == "ui_sequence"
    step = ui_res["steps"][0]
    assert step["type"] == "set_filter"
    assert step["target"] == "concert"
    assert step["filters"]["dateRange"] == ["2026-11-30", "2026-12-07"]
    assert step["filters"]["regions"] == ["SEOUL", "BUSAN"]
    assert step["filters"]["genres"] == ["INDIE_ROCK"]

    captured_urls: list[str] = []

    class FakeResponse:
        def __init__(self, body: dict):
            self.status_code = 200
            self._body = body

        def json(self):
            return self._body

    class FakeClient:
        async def get(self, url: str, headers: dict, timeout: float):
            captured_urls.append(url)
            return FakeResponse({"isSuccess": True, "result": {"items": [{"id": 1, "title": "테스트 공연"}]}})

    monkeypatch.setattr(ua_mod, "get_backend_client", lambda: FakeClient())

    concert_res = await skill.filter_catalog(
        category="concert",
        date_from="2026-11-30",
        date_to="2026-12-07",
        regions=["서울"],
        genres=["인디 록"],
    )
    assert concert_res["count"] == 1
    assert "/api/concerts?" in captured_urls[0]
    assert "from=2026-11-30" in captured_urls[0]
    assert "to=2026-12-07" in captured_urls[0]
    assert "region=SEOUL" in captured_urls[0]
    assert "genre=INDIE_ROCK" in captured_urls[0]
    assert "saleStatus=ON_SALE%2CSCHEDULED" in captured_urls[0]

    goods_res = await skill.filter_catalog(
        category="goods",
        forms=["티셔츠"],
        max_price=30000,
        exclude_sold_out=True,
    )
    assert goods_res["count"] == 1
    assert "/api/catalog/search/goods?" in captured_urls[1]
    assert "category=TSHIRT" in captured_urls[1]
    assert "maxPrice=30000" in captured_urls[1]
    assert "excludeSoldOut=true" in captured_urls[1]


async def test_filter_catalog_album_annotates_detail_id_and_card_target(monkeypatch):
    """앨범 검색 결과에 판본 기준 detailId/cardTarget(디지털 전용은 앨범 ID)이 자동 병기되어야 한다."""
    from app.chatbot.skills import user_activity as ua_mod

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "isSuccess": True,
                "result": {
                    "items": [
                        {
                            "id": 38,
                            "title": "집",
                            "artistName": "한로로",
                            "physicalAlbums": [
                                {"id": 52, "format": "LP", "name": "집 2LP"},
                                {"id": 53, "format": "CD", "name": "집 CD"},
                            ],
                        },
                        {
                            "id": 99,
                            "title": "디지털 싱글",
                            "artistName": "테스트 밴드",
                            "physicalAlbums": [],
                        },
                    ]
                },
            }

    class FakeClient:
        async def get(self, url: str, headers: dict, timeout: float):
            return FakeResponse()

    monkeypatch.setattr(ua_mod, "get_backend_client", lambda: FakeClient())

    album_res = await skill.filter_catalog(category="album", q="집")
    assert album_res["count"] == 2
    items = album_res["data"]["items"]

    # 실물 판본이 있는 앨범: 대표 판본 ID(52)를 detailId / cardTarget으로 사용
    assert items[0]["albumId"] == 38
    assert items[0]["detailId"] == 52
    assert items[0]["cardTarget"] == "card:/album/52"

    # 디지털 전용 앨범: 앨범 ID(99)를 detailId / cardTarget으로 사용
    assert items[1]["albumId"] == 99
    assert items[1]["detailId"] == 99
    assert items[1]["cardTarget"] == "card:/album/99"





