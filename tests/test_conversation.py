from types import SimpleNamespace

from google.genai import types

from app.chatbot import conversation
from app.config import constant


def _make_chunk(text: str | None = None, function_call: types.FunctionCall | None = None):
    parts = []
    if text is not None:
        parts.append(SimpleNamespace(text=text, thought=False, function_call=None))
    if function_call is not None:
        parts.append(SimpleNamespace(text=None, thought=False, function_call=function_call))
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=parts))]
    )


async def test_stream_conversation_success_with_tool_action(monkeypatch):
    saved_calls = []

    async def fake_history(user_uuid: str):
        return []

    async def fake_save(
        user_uuid, message_text, valid_attachments, recorded_tools, bot_text, actions=None
    ):
        saved_calls.append((user_uuid, message_text, recorded_tools, bot_text, actions))

    async def fake_sys(user_uuid: str):
        return "system"

    async def fake_exec(name: str, args: dict):
        return {"action": "stop_bgm", "message_for_ai": "BGM 정지됨"}

    call_idx = {"n": 0}

    async def fake_stream(model, contents, config):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            async def gen1():
                yield _make_chunk(
                    function_call=types.FunctionCall(
                        name="control_bgm", args={"bgm_action": "stop"}
                    )
                )
            return gen1()

        async def gen2():
            yield _make_chunk(text="BGM을 ")
            yield _make_chunk(text="꺼드렸어요.")
        return gen2()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "execute_tool", fake_exec)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u1", message="노래 꺼줘"
        )
    ]

    event_names = [e[0] for e in events]
    assert "text_delta" in event_names
    assert ("action", {"action": "stop_bgm"}) in events
    assert events[-1] == ("done", {"status": "completed"})
    assert len(saved_calls) == 1
    assert saved_calls[0][3] == "BGM을 꺼드렸어요."
    assert saved_calls[0][4] == [{"action": "stop_bgm"}]


async def test_stream_conversation_parallel_tool_execution(monkeypatch):
    import asyncio

    active = {"count": 0, "max_concurrent": 0}
    saved_calls = []

    async def fake_history(user_uuid: str):
        return []

    async def fake_save(
        user_uuid, message_text, valid_attachments, recorded_tools, bot_text, actions=None
    ):
        saved_calls.append((recorded_tools, bot_text, actions))

    async def fake_sys(user_uuid: str):
        return "system"

    async def fake_exec(name: str, args: dict):
        active["count"] += 1
        active["max_concurrent"] = max(active["max_concurrent"], active["count"])
        await asyncio.sleep(0.03)
        active["count"] -= 1
        if name == "control_bgm":
            return {"action": "stop_bgm", "message_for_ai": "ok"}
        return {"result": f"done:{name}"}

    call_idx = {"n": 0}

    async def fake_stream(model, contents, config):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            async def gen1():
                yield _make_chunk(
                    function_call=types.FunctionCall(name="web_search", args={"query": "인디"})
                )
                yield _make_chunk(
                    function_call=types.FunctionCall(name="control_bgm", args={"bgm_action": "stop"})
                )
            return gen1()

        async def gen2():
            yield _make_chunk(text="병렬 도구 실행 완료!")
        return gen2()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "execute_tool", fake_exec)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u-par", message="검색하고 브금 꺼줘"
        )
    ]

    assert active["max_concurrent"] == 2
    assert ("action", {"action": "stop_bgm"}) in events
    assert events[-1] == ("done", {"status": "completed"})
    assert len(saved_calls) == 1
    assert saved_calls[0][2] == [{"action": "stop_bgm"}]


async def test_stream_conversation_ui_control_handoff_and_action_result_followup(monkeypatch):
    pending_saved = []
    followup_saved = []

    async def fake_history(user_uuid: str):
        return []

    async def fake_save_pending(user_uuid, message_text, valid_attachments, recorded_tools):
        pending_saved.append((user_uuid, message_text, recorded_tools))

    async def fake_save_followup(user_uuid, action_result, recorded_tools, bot_text, actions=None):
        followup_saved.append((user_uuid, action_result, bot_text))

    async def fake_sys(user_uuid: str):
        return "system"

    async def fake_exec(name: str, args: dict):
        return {
            "action": "ui_sequence",
            "await_result": True,
            "steps": [{"type": "click", "target": "nav-concert", "caption": "공연 탭 클릭"}],
            "message_for_ai": "ok",
        }

    phase = {"n": 0}

    async def fake_stream(model, contents, config):
        phase["n"] += 1
        if phase["n"] == 1:
            async def gen1():
                yield _make_chunk(
                    function_call=types.FunctionCall(
                        name="control_ui",
                        args={"steps": [{"type": "click", "target": "nav-concert"}]},
                    )
                )
            return gen1()

        async def gen2():
            yield _make_chunk(text="공연 탭으로 이동을 완료했어요!")
        return gen2()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_pending_action_turn", fake_save_pending)
    monkeypatch.setattr(conversation, "save_action_followup", fake_save_followup)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "execute_tool", fake_exec)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    # 1단계: control_ui 호출 -> awaiting_client_action으로 즉시 프론트 핸드오프
    ev1 = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u-ui", message="공연 탭으로 가줘"
        )
    ]
    assert ev1[-1] == ("done", {"status": "awaiting_client_action"})
    assert any(name == "action" and data.get("await_result") is True for name, data in ev1)
    assert len(pending_saved) == 1

    # 2단계: 프론트 실행 결과 자동 보고 -> 마무리 멘트 생성 & 유저 말풍선 미생성
    ev2 = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u-ui",
            message="",
            client_context={"device": "pc", "current_path": "/concert"},
            action_result={
                "status": "completed",
                "completed_steps": 1,
                "total_steps": 1,
                "details": ["공연 탭 클릭"],
            },
        )
    ]
    assert ev2[-1] == ("done", {"status": "completed"})
    assert len(followup_saved) == 1
    assert followup_saved[0][2] == "공연 탭으로 이동을 완료했어요!"


async def test_stream_conversation_errors_do_not_pollute_history(monkeypatch):
    saved_calls = []

    async def fake_history(user_uuid: str):
        return []

    async def fake_save(*args, **kwargs):
        saved_calls.append(args)

    async def fake_sys(user_uuid: str):
        return "system"

    async def failing_stream(model, contents, config):
        raise TimeoutError("request timeout")

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=failing_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u1", message="안녕"
        )
    ]
    assert events[-1][0] == "done"
    assert events[-1][1]["status"] == "timeout"
    assert events[-1][1]["code"] == "GEMINI_TIMEOUT"
    assert saved_calls == []


async def test_stream_conversation_usage_limit_does_not_pollute_history(monkeypatch):
    saved_calls = []

    async def fake_history(user_uuid: str):
        return []

    async def fake_save(*args, **kwargs):
        saved_calls.append(args)

    async def fake_sys(user_uuid: str):
        return "system"

    async def fake_exec(name: str, args: dict):
        return {"result": "ok"}

    async def looping_stream(model, contents, config):
        async def gen():
            yield _make_chunk(
                function_call=types.FunctionCall(name="web_search", args={"query": "loop"})
            )
        return gen()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=looping_stream))
    )

    monkeypatch.setattr(constant, "AGENT_REQUEST_LIMIT", 2)
    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "execute_tool", fake_exec)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u1", message="계속 검색해"
        )
    ]
    assert events[-1] == ("done", {"status": "limit_exceeded"})
    assert saved_calls == []


async def test_stream_conversation_emits_rich_status_details_for_thoughts_and_tools(monkeypatch):
    async def fake_history(user_uuid: str):
        return []

    async def fake_save(*args, **kwargs):
        return None

    async def fake_sys(user_uuid: str):
        return "system"

    async def fake_exec(name: str, args: dict):
        return {"result": "최신 공연 정보"}

    call_idx = {"n": 0}

    async def fake_stream(model, contents, config):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            async def gen1():
                yield SimpleNamespace(
                    candidates=[
                        SimpleNamespace(
                            content=SimpleNamespace(
                                parts=[
                                    SimpleNamespace(
                                        text="**검색 키워드 선정**\n사용자가 공연을 물었음",
                                        thought=True,
                                        function_call=None,
                                    ),
                                    SimpleNamespace(
                                        text=None,
                                        thought=False,
                                        function_call=types.FunctionCall(
                                            name="web_search",
                                            args={"query": "한로로 12월 공연"},
                                        ),
                                    ),
                                ]
                            )
                        )
                    ]
                )
            return gen1()

        async def gen2():
            yield _make_chunk(text="12월 공연이 예정되어 있어요.")
        return gen2()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "execute_tool", fake_exec)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u1", message="한로로 12월 공연 있어?"
        )
    ]
    status_payloads = [data for name, data in events if name == "status"]
    assert any(p.get("detail") == "검색 키워드 선정" for p in status_payloads)
    assert any(
        p.get("status") == "tool_calling"
        and p.get("tool") == "web_search"
        and "한로로 12월 공연" in str(p.get("detail"))
        for p in status_payloads
    )
    assert any(
        p.get("status") == "tool_calling"
        and p.get("tool") == "web_search"
        and "결과 확인" in str(p.get("detail"))
        and "최신 공연 정보" in str(p.get("detail"))
        for p in status_payloads
    )
    assert any(
        p.get("status") == "thinking"
        and p.get("message") == "수집한 정보를 비교·분석하고 있어요"
        for p in status_payloads
    )


async def test_stream_conversation_injects_truncated_history_notice(monkeypatch):
    captured = {}

    async def fake_history(user_uuid: str):
        return [
            {"role": "user" if i % 2 == 0 else "bot", "content": f"msg-{i}", "ts": 1700000000.0 + i}
            for i in range(constant.CHAT_MAX)
        ]

    async def fake_save(*args, **kwargs):
        pass

    async def fake_sys(user_uuid: str):
        return "base-system"

    async def fake_stream(model, contents, config):
        captured["system_instruction"] = config.system_instruction

        async def gen():
            yield _make_chunk(text="최근 대화만 보관되어 있어 처음 말씀하신 내용은 확인하기 어려워요.")

        return gen()

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_stream))
    )

    monkeypatch.setattr(conversation, "get_raw_chat_history", fake_history)
    monkeypatch.setattr(conversation, "save_turn_history", fake_save)
    monkeypatch.setattr(conversation, "build_system_instruction", fake_sys)
    monkeypatch.setattr(conversation, "get_genai_client", lambda: fake_client)

    events = [
        ev
        async for ev in conversation.stream_conversation_events(
            user_uuid="u-trunc", message="내가 처음 한 말 뭐야?"
        )
    ]

    assert "<history_notice>" in captured["system_instruction"]
    assert "보관 한도" in captured["system_instruction"]
    assert events[-1] == ("done", {"status": "completed"})


