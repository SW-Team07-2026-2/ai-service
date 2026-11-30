import pytest
from fastapi.testclient import TestClient

from app.chatbot import api as chatbot_api
from app.chatbot import history
from app.config import constant
from app.main import app
from app.recommender import store as rec_store
from app.server import api as server_api
from app.server import redis as server_redis
from tests.conftest import FakeRedis


@pytest.fixture(autouse=True)
def _mock_lifespan_redis(monkeypatch):
    fake_redis = FakeRedis()

    async def noop_ping():
        return True

    async def noop_close():
        return None

    monkeypatch.setattr(server_redis, "ping", noop_ping)
    monkeypatch.setattr(server_redis, "close", noop_close)
    monkeypatch.setattr(rec_store, "get_client", lambda: fake_redis)
    monkeypatch.setattr(constant, "REC_AUTO_SYNC_ON_STARTUP", False)


def test_health_endpoints(monkeypatch):
    async def redis_ok():
        return True

    async def redis_down():
        return False

    monkeypatch.setattr(server_api, "ping", redis_ok)
    with TestClient(app) as client:
        res = client.get("/health/liveness")
        assert res.status_code == 200
        assert res.json() == {"status": "UP"}

        res = client.get("/health/readiness")
        assert res.status_code == 200
        assert res.json()["components"]["redis"] == "UP"

        monkeypatch.setattr(server_api, "ping", redis_down)
        res = client.get("/health/readiness")
        assert res.status_code == 503
        assert res.json()["status"] == "DOWN"


def test_chat_requires_auth_in_prod_and_uses_test_id_in_dev(monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setattr(history, "get_client", lambda: fake_redis)

    # dev 환경: 인증 없이도 test_id로 통과
    monkeypatch.setattr("app.server.auth.setting.ENVIRONMENT", "dev")
    with TestClient(app) as client:
        res_dev = client.get("/api/chatbot/chat")
        assert res_dev.status_code == 200
        assert history.make_chat_key("test_id") in fake_redis.lists

    # prod 환경: 인증 토큰 없으면 401
    monkeypatch.setattr("app.server.auth.setting.ENVIRONMENT", "prod")
    with TestClient(app) as client:
        res_prod = client.get("/api/chatbot/chat")
        assert res_prod.status_code == 401


def test_get_chat_history_with_dev_header(monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setattr(history, "get_client", lambda: fake_redis)

    with TestClient(app) as client:
        res = client.get("/api/chatbot/chat", headers={"X-User-Id": "dev-user-1"})
        assert res.status_code == 200
        body = res.json()
        assert body["count"] == 1
        assert body["messages"][0]["role"] == "bot"
        assert body["messages"][0]["id"].startswith("msg-")


def test_chat_rejects_disallowed_file_uri():
    with TestClient(app) as client:
        res = client.post(
            "/api/chatbot/chat",
            headers={"X-User-Id": "dev-user-1"},
            json={
                "message": "봐줘",
                "attachments": [{"file_uri": "https://evil.example.com/file.png"}],
            },
        )
        assert res.status_code == 422


def test_chat_rejects_message_over_max_length():
    with TestClient(app) as client:
        res = client.post(
            "/api/chatbot/chat",
            headers={"X-User-Id": "dev-user-1"},
            json={"message": "가" * (constant.CHAT_MAX_MESSAGE_LENGTH + 1)},
        )
        assert res.status_code == 422


def test_upload_chat_file_validates_type_and_calls_uploader(monkeypatch):
    async def fake_upload(file_bytes: bytes, filename: str, content_type: str | None = None):
        return {
            "file_uri": "https://generativelanguage.googleapis.com/v1beta/files/123",
            "file_name": filename,
            "media_type": content_type or "image/png",
            "url": "https://generativelanguage.googleapis.com/v1beta/files/123",
            "name": filename,
            "type": content_type or "image/png",
        }

    monkeypatch.setattr(chatbot_api, "upload_file_to_gemini", fake_upload)

    with TestClient(app) as client:
        res = client.post(
            "/api/chatbot/chat/upload",
            headers={"X-User-Id": "dev-user-1"},
            files={"file": ("poster.png", b"fake-png-bytes", "image/png")},
        )
        assert res.status_code == 200
        assert res.json()["file_name"] == "poster.png"


def test_delete_chat_history_resets_and_returns_greeting(monkeypatch):
    fake_redis = FakeRedis()
    monkeypatch.setattr(history, "get_client", lambda: fake_redis)

    with TestClient(app) as client:
        # 기존 대화 기록 생성
        res_get = client.get("/api/chatbot/chat", headers={"X-User-Id": "dev-reset-1"})
        assert res_get.status_code == 200
        first_id = res_get.json()["messages"][0]["id"]

        # DELETE로 초기화
        res_del = client.delete("/api/chatbot/chat", headers={"X-User-Id": "dev-reset-1"})
        assert res_del.status_code == 200
        body = res_del.json()
        assert body["count"] == 1
        assert body["messages"][0]["role"] == "bot"
        assert body["messages"][0]["id"] != first_id
