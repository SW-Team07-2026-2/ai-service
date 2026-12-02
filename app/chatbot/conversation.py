import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine
import re
import time
from typing import Any

from google.genai import types

from app.config import constant, logger, setting
from app.server.auth import set_current_client_context, set_current_user_uuid
from .agent import (
    MODEL_NAME,
    TOOL_STATUS_MESSAGES,
    TRUNCATED_HISTORY_NOTICE,
    UsageLimitExceeded,
    build_generate_config,
    build_system_instruction,
    execute_tool,
)
from .history import (
    RedisServiceUnavailable,
    compact_tool_result_for_history,
    create_uploaded_file_part,
    format_model_time,
    get_raw_chat_history,
    is_history_truncated,
    raw_history_to_contents,
    save_action_followup,
    save_pending_action_followup,
    save_pending_action_turn,
    save_turn_history,
    to_function_response,
)
from .uploader import get_genai_client


_API_KEY_RE = re.compile(r"AIza[0-9A-Za-z\-_]{10,}")
_THOUGHT_HEADING_RE = re.compile(r"\*\*([^\n*]{2,80})\*\*")
_INTERNAL_LEAK_KEYWORDS = (
    "system_instruction",
    "core_rules",
    "user_memory",
    "user_uuid",
    "file_uri",
    "api_key",
)
_CATEGORY_LABELS = {
    "artists": "아티스트",
    "physical-albums": "음반",
    "goods": "굿즈",
    "concerts": "공연",
}


def _truncate_detail(text: str, max_len: int = 76) -> str:
    cleaned = " ".join(text.replace("*", "").replace("#", "").replace("`", "").split()).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _extract_thought_headings(thought_buffer: str, emitted: set[str]) -> list[str]:
    """Gemini thinking 텍스트에서 사용자에게 노출 가능한 핵심 헤딩 요약 추출"""
    found: list[str] = []
    for match in _THOUGHT_HEADING_RE.finditer(thought_buffer):
        heading = _truncate_detail(match.group(1), max_len=72)
        lowered = heading.lower()
        if not heading or heading in emitted:
            continue
        if any(bad in lowered for bad in _INTERNAL_LEAK_KEYWORDS):
            continue
        emitted.add(heading)
        found.append(heading)
    return found


def _extract_fallback_thought_summary(thought_text: str, emitted: set[str]) -> str | None:
    """볼드 헤딩이 없는 thinking 본문에서 첫 핵심 문장 1줄 추출"""
    for raw_line in thought_text.splitlines():
        line = _truncate_detail(raw_line, max_len=76)
        lowered = line.lower()
        if len(line) < 6 or line in emitted:
            continue
        if any(bad in lowered for bad in _INTERNAL_LEAK_KEYWORDS):
            continue
        emitted.add(line)
        return line
    return None


def _format_tool_call_detail(tool_name: str, tool_args: dict[str, Any]) -> str | None:
    """도구 호출 인자를 프론트 AILoadingState 1줄 로그로 변환"""
    if tool_name == "web_search":
        q = str(tool_args.get("query") or "").strip()
        return _truncate_detail(f"검색어: {q}", max_len=72) if q else None
    if tool_name == "semantic_search_catalog":
        q = str(tool_args.get("query") or "").strip()
        cats = tool_args.get("categories") or []
        cat_text = ", ".join(_CATEGORY_LABELS.get(str(c), str(c)) for c in cats) if cats else ""
        if q and cat_text:
            return _truncate_detail(f"{cat_text} 탐색: {q}", max_len=72)
        return _truncate_detail(f"카탈로그 탐색: {q}", max_len=72) if q else None
    if tool_name == "read_previous_attachment":
        fname = str(tool_args.get("file_name") or "").strip()
        return _truncate_detail(f"파일 확인: {fname or '최근 첨부파일'}", max_len=72)
    if tool_name == "control_bgm":
        act = str(tool_args.get("bgm_action") or "").strip().lower()
        return "BGM 정지 요청" if act == "stop" else "BGM 재생 요청"
    if tool_name == "update_long_term_memory":
        return "장기 기억 정보 반영 중"
    if tool_name == "get_service_guide":
        topic = str(tool_args.get("topic") or "overview").strip()
        return f"서비스 가이드 조회 ({topic})"
    if tool_name == "control_ui":
        steps = tool_args.get("steps") or []
        return f"화면 조작 준비 ({len(steps)}단계)"
    if tool_name == "get_my_activity":
        target = str(tool_args.get("target") or "").strip()
        return f"내 활동 조회 ({target})" if target else "내 활동 조회"
    if tool_name == "get_catalog_detail":
        cat = str(tool_args.get("category") or "").strip()
        item_id = tool_args.get("item_id")
        return f"상세/재고 확인 ({cat} #{item_id})" if cat and item_id else "상세 정보 확인"
    if tool_name == "filter_catalog":
        cat = str(tool_args.get("category") or "").strip()
        return f"필터 조건 목록 조회 ({cat})" if cat else "필터 조건 목록 조회"
    return None


def _format_tool_result_detail(
    tool_name: str,
    tool_result: Any,
    elapsed_seconds: float,
) -> str | None:
    """도구 실행 완료 결과를 소요시간 + 핵심 1줄 요약(60~80자)으로 변환"""
    sec = f"{elapsed_seconds:.1f}s"
    if isinstance(tool_result, dict) and tool_result.get("error"):
        return f"확인 제한 ({sec}): 대체 정보로 답변을 보완합니다"

    if tool_name == "web_search" and isinstance(tool_result, dict):
        body = str(tool_result.get("result") or "").strip()
        if body:
            return _truncate_detail(f"결과 확인 ({sec}): {body}", max_len=80)
        return f"결과 확인 ({sec}): 검색 정보 확인 완료"

    if tool_name == "semantic_search_catalog" and isinstance(tool_result, dict):
        items = tool_result.get("items") or []
        if items:
            names = [
                str((it.get("data") or {}).get("name") or (it.get("data") or {}).get("title") or "").strip()
                for it in items[:3]
                if isinstance(it, dict)
            ]
            names = [n for n in names if n]
            if names:
                return _truncate_detail(
                    f"결과 확인 ({sec}): {', '.join(names)} 등 {len(items)}건 확인",
                    max_len=80,
                )
            return f"결과 확인 ({sec}): 관련 카탈로그 {len(items)}건 확인"
        return f"결과 확인 ({sec}): 일치 항목 없음"

    if tool_name == "read_previous_attachment" and isinstance(tool_result, dict):
        analysis = str(tool_result.get("analysis") or "").strip()
        if analysis:
            return _truncate_detail(f"분석 완료 ({sec}): {analysis}", max_len=80)
        fname = str(tool_result.get("file_name") or "첨부파일").strip()
        return _truncate_detail(f"분석 완료 ({sec}): '{fname}' 확인 완료", max_len=80)

    if tool_name == "control_bgm":
        return f"완료 ({sec}): BGM 제어 신호 전달"
    if tool_name == "update_long_term_memory":
        return f"완료 ({sec}): 장기 기억 저장"
    if tool_name == "get_service_guide" and isinstance(tool_result, dict):
        dev = (tool_result.get("user_state") or {}).get("device", "pc")
        return f"확인 완료 ({sec}): {str(dev).upper()} 화면 가이드 확인"
    if tool_name == "control_ui" and isinstance(tool_result, dict):
        steps = tool_result.get("steps") or []
        return f"완료 ({sec}): 화면 조작 신호 {len(steps)}단계 전달"
    if tool_name == "get_my_activity" and isinstance(tool_result, dict):
        label = str(tool_result.get("label") or "활동 정보")
        return f"확인 완료 ({sec}): {label} 조회 완료"
    if tool_name == "get_catalog_detail" and isinstance(tool_result, dict):
        cat = str(tool_result.get("category") or "상품")
        return f"확인 완료 ({sec}): {cat} 실시간 상세/재고 확인"
    if tool_name == "filter_catalog" and isinstance(tool_result, dict):
        cat = str(tool_result.get("category") or "카탈로그")
        cnt = int(tool_result.get("count") or 0)
        return f"확인 완료 ({sec}): {cat} 조건 일치 {cnt}건 확인"
    return None


def _sanitize_error_detail(exc: Exception) -> str:
    raw = f"{type(exc).__name__}: {exc}"
    masked = _API_KEY_RE.sub("***", raw)
    return masked[:400]


def _extract_gemini_error_info(exc: Exception) -> dict[str, Any]:
    """Gemini API 예외에서 브라우저 콘솔 디버깅용 안전한 코드/상태/상세 추출"""
    http_status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    status_int = int(http_status) if isinstance(http_status, int) else None
    code = f"GEMINI_{status_int}" if status_int else "GEMINI_API_ERROR"

    info: dict[str, Any] = {
        "code": code,
        "detail": _sanitize_error_detail(exc),
    }
    if status_int is not None:
        info["status"] = status_int
    if setting.is_production and status_int is not None:
        # 운영 환경에서는 내부 스택 대신 타입 + 상태코드만 간결하게 노출
        info["detail"] = f"{type(exc).__name__} (HTTP {status_int})"
    return info


def _format_action_result_prompt(
    action_result: dict[str, Any],
    client_context: dict[str, Any] | None,
    *,
    allow_retry: bool = False,
) -> str:
    """프론트엔드 UI 자동 조작 결과를 AI 마무리 응답(또는 실패 시 1회 재시도)용 시스템 보고 문구로 변환"""
    status_map = {
        "completed": "성공적으로 완료",
        "aborted": "사용자가 정지 버튼을 눌러 중단",
        "failed": "일부 단계 실행 실패",
    }
    status_label = status_map.get(str(action_result.get("status") or ""), "종료")
    completed = int(action_result.get("completed_steps") or 0)
    total = int(action_result.get("total_steps") or 0)
    details = [str(d).strip() for d in (action_result.get("details") or []) if str(d).strip()]
    details_text = ", ".join(details) if details else "세부 내역 없음"
    error_val = str(action_result.get("error") or "").strip()
    error_line = f"\n- 오류: {error_val}" if error_val else ""
    current_path = str((client_context or {}).get("current_path") or "/")

    if allow_retry:
        closing = (
            "일부 단계가 실패했다. 오류 원인을 확인해 누락된 선행 단계(예: 탭 이동, 버튼 열기, 검색어 조정)를 "
            "보완할 수 있다면 `control_ui`로 수정 재시도하라 (최대 2회 재시도 가능). "
            "재시도가 불가능하거나 불필요하면 사용자에게 원인을 친절하고 간결하게 안내하라."
        )
    else:
        closing = (
            "위 실제 실행 결과를 바탕으로 사용자에게 간결하고 친절하게 마무리 안내를 해라. "
            "반드시 위 '실행 내역'에 실제로 수행된 단계만 사실대로 안내하고, 실행 내역에 없는 동작(예: 장바구니 담기·옵션 변경·팔로우를 실제로 클릭하지 않았는데 완료했다고 말하는 것)을 절대 지어내지 마라. "
            "이미 완료되었거나 사용자가 중단한 작업을 다시 control_ui로 반복 실행하지 마라."
        )

    return (
        f"[시스템 보고: 프론트엔드 화면 조작 실행 결과]\n"
        f"- 상태: {status_label} ({completed}/{total}단계)\n"
        f"- 실행 내역: {details_text}{error_line}\n"
        f"- 현재 페이지: {current_path}\n\n"
        f"{closing}"
    )


async def stream_conversation_events(
    user_uuid: str,
    message: str,
    attachments: list[dict] | None = None,
    client_context: dict[str, Any] | None = None,
    action_result: dict[str, Any] | None = None,
    is_disconnected_check: Callable[[], Coroutine[Any, Any, bool]] | None = None,
) -> AsyncGenerator[tuple[str, dict], None]:
    """실시간 대화 이벤트 스트리밍 제너레이터 (텍스트, 멀티모달, UI 조작 결과 후속 응답 지원)"""
    is_action_followup = isinstance(action_result, dict) and bool(action_result.get("status"))
    can_retry_ui = (
        is_action_followup
        and action_result is not None
        and action_result.get("status") == "failed"
        and int(action_result.get("attempt") or 1) < constant.UI_RETRY_MAX_ATTEMPTS
    )
    message_text = str(message or "").strip()
    valid_attachments = [
        att
        for att in (attachments or [])
        if isinstance(att, dict)
        and str(att.get("file_uri") or att.get("url") or "")
        .strip()
        .startswith(constant.ALLOWED_GEMINI_FILE_URI_PREFIX)
    ]

    if not message_text and not valid_attachments and not is_action_followup:
        return

    raw_history = await get_raw_chat_history(user_uuid)
    history_contents = raw_history_to_contents(
        raw_history, allow_trailing_user=is_action_followup
    )
    set_current_user_uuid(user_uuid)
    set_current_client_context(client_context)

    yield (
        "status",
        {
            "status": "thinking",
            "message": "조작 결과를 정리하고 있어요..." if is_action_followup else "답변을 생각하고 있어요...",
        },
    )

    accumulated_bot_text: list[str] = []
    pending_actions: list[dict] = []
    recorded_tools: list[dict] = []

    file_parts: list[types.Part] = []
    for att in valid_attachments:
        fp = create_uploaded_file_part(att)
        if fp:
            file_parts.append(fp)

    if is_action_followup and action_result is not None:
        timed_text = _format_action_result_prompt(
            action_result, client_context, allow_retry=can_retry_ui
        )
    else:
        cur_path = str((client_context or {}).get("current_path") or "").strip()
        path_prefix = f"[시스템 참고: 현재 화면={cur_path}] " if cur_path else ""
        timed_text = (
            f"[{format_model_time()}] {path_prefix}{message_text}"
            if message_text
            else f"[{format_model_time()}] {path_prefix}첨부된 파일을 확인하고 분석해 줘."
        )
    if is_action_followup and history_contents and history_contents[-1].role == "user":
        history_contents[-1].parts.append(types.Part(text=timed_text))
        contents: list[types.Content] = list(history_contents)
    else:
        contents = [
            *history_contents,
            types.Content(role="user", parts=[types.Part(text=timed_text), *file_parts]),
        ]

    try:
        client = get_genai_client()
        system_instruction = await build_system_instruction(user_uuid)
        if is_history_truncated(raw_history):
            system_instruction = f"{system_instruction}\n{TRUNCATED_HISTORY_NOTICE}"
        config = build_generate_config(
            system_instruction,
            thinking_level="LOW" if (is_action_followup and not can_retry_ui) else None,
            enable_tools=(not is_action_followup) or can_retry_ui,
        )
        disconnected = False
        finished = False

        malformed_retried = False
        had_tool_round = False
        emitted_thought_headings: set[str] = set()

        for round_idx in range(1, constant.AGENT_REQUEST_LIMIT + 1):
            function_calls: list[types.FunctionCall] = []
            model_parts: list[types.Part] = []
            round_thoughts: list[str] = []
            thought_buffer = ""
            last_usage = None
            last_finish_reason = None
            thinking_stage_msg = (
                "수집한 정보를 비교·분석하고 있어요"
                if had_tool_round
                else "질문을 깊이 분석하고 있어요"
            )

            if setting.is_chatbot_log_enabled:
                logger.info(
                    f"[AI 라운드 {round_idx}/{constant.AGENT_REQUEST_LIMIT}] "
                    f"user={user_uuid}, model={MODEL_NAME}, thinking={constant.LLM_THINKING_LEVEL}"
                )

            round_emitted_thoughts = 0

            stream = await client.aio.models.generate_content_stream(
                model=MODEL_NAME,
                contents=contents,
                config=config,
            )
            async for chunk in stream:
                if is_disconnected_check and await is_disconnected_check():
                    logger.warning(f"클라이언트 연결 끊김 ({user_uuid})")
                    disconnected = True
                    break

                if getattr(chunk, "usage_metadata", None):
                    last_usage = chunk.usage_metadata

                if not chunk.candidates:
                    continue
                cand = chunk.candidates[0]
                if getattr(cand, "finish_reason", None) is not None:
                    last_finish_reason = cand.finish_reason
                candidate_content = cand.content
                if not candidate_content or not candidate_content.parts:
                    continue

                for part in candidate_content.parts:
                    model_parts.append(part)
                    if part.function_call:
                        function_calls.append(part.function_call)
                    elif part.thought and part.text:
                        round_thoughts.append(part.text)
                        thought_buffer += part.text
                        for heading in _extract_thought_headings(
                            thought_buffer, emitted_thought_headings
                        ):
                            round_emitted_thoughts += 1
                            yield (
                                "status",
                                {
                                    "status": "thinking",
                                    "message": thinking_stage_msg,
                                    "detail": heading,
                                },
                            )
                    elif part.text and not part.thought:
                        accumulated_bot_text.append(part.text)
                        yield ("text_delta", {"content": part.text})

            # 볼드 헤딩이 없는 평문 thinking이면 첫 핵심 문장 1줄을 요약 전송
            if round_thoughts and round_emitted_thoughts == 0 and not disconnected:
                fallback_thought = _extract_fallback_thought_summary(
                    "".join(round_thoughts), emitted_thought_headings
                )
                if fallback_thought:
                    yield (
                        "status",
                        {
                            "status": "thinking",
                            "message": thinking_stage_msg,
                            "detail": fallback_thought,
                        },
                    )

            if setting.is_chatbot_log_enabled:
                if round_thoughts:
                    thought_text = "".join(round_thoughts).strip()
                    logger.info(f"[AI 깊은 생각 (라운드 {round_idx})]\n{thought_text}")
                if last_finish_reason is not None:
                    logger.info(f"[AI 종료 사유 (라운드 {round_idx})] finish_reason={last_finish_reason}")
                if last_usage is not None:
                    logger.info(
                        f"[AI 토큰 사용 (라운드 {round_idx})] "
                        f"prompt={getattr(last_usage, 'prompt_token_count', None)}, "
                        f"thoughts={getattr(last_usage, 'thoughts_token_count', None)}, "
                        f"output={getattr(last_usage, 'candidates_token_count', None)}, "
                        f"total={getattr(last_usage, 'total_token_count', None)}"
                    )

            if disconnected:
                break

            # MALFORMED_RESPONSE 또는 빈 응답 감지 시 1회 재시도
            finish_str = str(last_finish_reason or "").upper()
            is_empty_malformed = (
                not function_calls
                and not "".join(accumulated_bot_text).strip()
                and ("MALFORMED" in finish_str or not model_parts)
            )
            if is_empty_malformed and not malformed_retried:
                malformed_retried = True
                logger.warning(
                    f"[AI 비정상 빈 응답 재시도] user={user_uuid}, finish_reason={last_finish_reason}"
                )
                continue

            if not function_calls:
                finished = True
                break

            contents.append(types.Content(role="model", parts=model_parts))
            response_parts: list[types.Part] = []
            round_result_details: list[str] = []

            tool_specs: list[tuple[str, dict[str, Any], str]] = []
            for fc in function_calls:
                tool_name = fc.name or ""
                tool_args = dict(fc.args or {})
                status_msg = TOOL_STATUS_MESSAGES.get(tool_name, f"'{tool_name}' 작업 진행 중...")
                call_detail = _format_tool_call_detail(tool_name, tool_args)
                tool_status_payload: dict[str, Any] = {
                    "status": "tool_calling",
                    "tool": tool_name,
                    "message": status_msg,
                }
                if call_detail:
                    tool_status_payload["detail"] = call_detail
                yield ("status", tool_status_payload)

                if setting.is_chatbot_log_enabled:
                    logger.info(f"[AI 도구 호출] tool={tool_name}, args={tool_args}")
                tool_specs.append((tool_name, tool_args, status_msg))

            async def _run_single_tool(t_name: str, t_args: dict[str, Any]) -> tuple[Any, float]:
                t_start = time.perf_counter()
                t_result = await execute_tool(t_name, t_args)
                return t_result, time.perf_counter() - t_start

            if len(tool_specs) == 1:
                tool_outcomes = [await _run_single_tool(tool_specs[0][0], tool_specs[0][1])]
            else:
                tool_outcomes = list(
                    await asyncio.gather(
                        *(_run_single_tool(t_name, t_args) for t_name, t_args, _ in tool_specs)
                    )
                )

            for (tool_name, tool_args, status_msg), (tool_result, tool_elapsed) in zip(
                tool_specs, tool_outcomes
            ):
                if setting.is_chatbot_log_enabled:
                    result_preview = str(tool_result)
                    if len(result_preview) > 500:
                        result_preview = result_preview[:500] + "..."
                    logger.info(
                        f"[AI 도구 결과] tool={tool_name}, elapsed={tool_elapsed:.2f}s, result={result_preview}"
                    )

                res_detail = _format_tool_result_detail(tool_name, tool_result, tool_elapsed)
                if res_detail:
                    round_result_details.append(res_detail)
                    # 도구 실행 완료 직후 동일 message로 결과 요약 + 소요시간 status 추가 전송
                    yield (
                        "status",
                        {
                            "status": "tool_calling",
                            "tool": tool_name,
                            "message": status_msg,
                            "detail": res_detail,
                        },
                    )

                if isinstance(tool_result, dict) and "action" in tool_result:
                    pending_actions.append(
                        {k: v for k, v in tool_result.items() if k != "message_for_ai"}
                    )

                recorded_tools.append({
                    "role": "tool",
                    "tool": tool_name,
                    "args": tool_args,
                    "content": compact_tool_result_for_history(tool_result),
                    "ts": time.time(),
                })

                response_parts.append(
                    types.Part.from_function_response(
                        name=tool_name, response=to_function_response(tool_result)
                    )
                )

            # 프론트엔드 UI 자동 조작(await_result)이 예약되었으면 즉시 클라이언트로 넘겨 실행 결과를 대기
            if (not is_action_followup or can_retry_ui) and any(
                bool(act.get("await_result")) for act in pending_actions
            ):
                for action_payload in pending_actions:
                    yield ("action", action_payload)
                if is_action_followup and action_result is not None:
                    await save_pending_action_followup(user_uuid, action_result, recorded_tools)
                else:
                    await save_pending_action_turn(
                        user_uuid, message_text, valid_attachments, recorded_tools
                    )
                yield ("done", {"status": "awaiting_client_action"})
                return

            had_tool_round = True
            next_thinking_payload: dict[str, Any] = {
                "status": "thinking",
                "message": "수집한 정보를 비교·분석하고 있어요",
            }
            if round_result_details:
                next_thinking_payload["detail"] = (
                    round_result_details[0]
                    if len(round_result_details) == 1
                    else round_result_details
                )
            yield ("status", next_thinking_payload)

            contents.append(types.Content(role="user", parts=response_parts))

        if not finished and not disconnected:
            raise UsageLimitExceeded(f"모델 호출 {constant.AGENT_REQUEST_LIMIT}회 초과")

        for action_payload in pending_actions:
            yield ("action", action_payload)

        full_bot_response = "".join(accumulated_bot_text).strip()
        if full_bot_response:
            if is_action_followup and action_result is not None:
                await save_action_followup(
                    user_uuid,
                    action_result,
                    recorded_tools,
                    full_bot_response,
                    actions=pending_actions or None,
                )
            else:
                await save_turn_history(
                    user_uuid,
                    message_text,
                    valid_attachments,
                    recorded_tools,
                    full_bot_response,
                    actions=pending_actions or None,
                )
        elif not disconnected:
            fallback_empty = "답변을 정상적으로 생성하지 못했어요. 다시 한 번 말씀해 주시겠어요?"
            yield ("text_delta", {"content": fallback_empty})

        yield ("done", {"status": "completed"})

    except UsageLimitExceeded:
        fallback_msg = "요청을 처리하지 못했어요. 조금 더 간단하게 다시 말씀해 주시겠어요?"
        partial = "".join(accumulated_bot_text).strip()
        yield ("text_delta", {"content": f"\n\n{fallback_msg}" if partial else fallback_msg})
        yield ("done", {"status": "limit_exceeded"})

    except RedisServiceUnavailable as e:
        logger.error(f"[Redis 장애] 스트리밍 저장 실패: {e}")
        yield (
            "error",
            {"error": "대화 기록 저장에 실패했습니다.", "code": "REDIS_UNAVAILABLE"},
        )

    except Exception as e:
        err_msg = str(e).lower()
        err_type = type(e).__name__.lower()
        partial = "".join(accumulated_bot_text).strip()
        if "timeout" in err_msg or "timeout" in err_type:
            logger.error(f"[AI 시간 초과] LLM 응답 대기 시간 초과 ({user_uuid}): {e}")
            timeout_msg = "답변 생성에 시간이 너무 오래 걸려 중단되었어요. 잠시 후 다시 말씀해 주시겠어요?"
            yield ("text_delta", {"content": f"\n\n{timeout_msg}" if partial else timeout_msg})
            yield (
                "done",
                {
                    "status": "timeout",
                    "code": "GEMINI_TIMEOUT",
                    "detail": _sanitize_error_detail(e),
                },
            )
        else:
            logger.error(f"스트리밍 처리 에러 ({user_uuid}): {e}")
            err_info = _extract_gemini_error_info(e)
            yield (
                "error",
                {
                    "error": "답변 생성 중 문제가 발생했습니다.",
                    **err_info,
                },
            )
