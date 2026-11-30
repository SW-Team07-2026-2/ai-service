"""이전 대화의 첨부파일 세부 재분석 스킬."""

import re

from google.genai import types

from app.config import constant, logger
from app.server.auth import get_current_user_uuid
from ..agent import MODEL_NAME, skill
from ..history import create_uploaded_file_part, get_raw_chat_history
from ..uploader import get_genai_client


@skill("이전 첨부파일을 다시 확인하는 중")
async def read_previous_attachment(question: str, file_name: str = "") -> dict:
    """이전 대화에서 사용자가 올렸던 첨부파일의 세부 내용을 다시 읽어 확인한다.

    대화 기록에 `[이전 첨부파일: ...]`로만 남아 있고 원본 파일이 현재 문맥에 없는 경우,
    사용자가 해당 파일의 내용을 다시 묻거나 세부 확인을 요청할 때만 호출하라.
    file_name은 특정 파일명이 언급된 경우 입력하고, 생략하면 가장 최근 첨부파일을 확인한다.
    """
    user_uuid = get_current_user_uuid().strip()
    if not user_uuid:
        return {"error": "사용자 정보를 확인할 수 없어 첨부파일을 조회하지 못했습니다."}

    try:
        raw_history = await get_raw_chat_history(user_uuid)
    except Exception as e:
        logger.warning(f"[이전 첨부파일 조회 실패] ({user_uuid}): {e}")
        return {"error": "대화 기록을 불러오지 못해 이전 첨부파일을 확인할 수 없습니다."}

    def _norm_name(name: str) -> str:
        return re.sub(r"[\s_\-]+", "", name.strip().lower())

    target_att: dict | None = None
    available_names: list[str] = []
    target_name_query = str(file_name or "").strip().lower()
    norm_query = _norm_name(target_name_query)

    for item in reversed(raw_history):
        if item.get("role") != "user":
            continue
        for att in reversed(item.get("attachments") or []):
            if not isinstance(att, dict):
                continue
            att_name = str(att.get("file_name") or att.get("name") or "").strip()
            if att_name and att_name not in available_names:
                available_names.append(att_name)
            if (
                not target_name_query
                or target_name_query in att_name.lower()
                or (norm_query and norm_query in _norm_name(att_name))
            ):
                target_att = att
                break
        if target_att is not None:
            break

    if target_att is None:
        if available_names:
            return {
                "error": f"'{file_name}' 파일을 찾지 못했습니다. 현재 확인 가능한 첨부파일: {', '.join(available_names[:5])}"
            }
        return {
            "error": "현재 대화 기록에서 해당 첨부파일을 찾지 못했습니다. 사용자에게 파일을 다시 올려달라고 안내하라."
        }

    file_part = create_uploaded_file_part(target_att)
    if file_part is None:
        return {
            "error": "유효하지 않은 첨부파일 경로입니다. 사용자에게 파일을 다시 올려달라고 안내하라."
        }

    resolved_name = str(target_att.get("file_name") or target_att.get("name") or "첨부파일")
    prompt = (
        f"첨부된 파일('{resolved_name}')의 내용을 바탕으로 아래 질문에 정확하게 답해라.\n"
        f"사용자가 원본 내용 그대로를 요청하면 생략하지 말고 정확히 추출해 전달하고, "
        f"파일에 없는 내용은 추측하지 말고 확인되지 않는다고 밝혀라.\n\n"
        f"질문: {question}"
    )

    try:
        res = await get_genai_client().aio.models.generate_content(
            model=MODEL_NAME,
            contents=[
                types.Content(
                    role="user",
                    parts=[types.Part(text=prompt), file_part],
                )
            ],
            config=types.GenerateContentConfig(
                max_output_tokens=4096,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.LOW,
                ),
                http_options=types.HttpOptions(
                    timeout=constant.LLM_TIMEOUT_MS,
                    retry_options=types.HttpRetryOptions(attempts=constant.LLM_RETRY_ATTEMPTS),
                ),
            ),
        )
        analysis = (res.text or "").strip()
        if not analysis:
            finish_reason = (
                res.candidates[0].finish_reason
                if getattr(res, "candidates", None)
                else None
            )
            usage = getattr(res, "usage_metadata", None)
            logger.warning(
                f"[이전 첨부파일 빈 응답] ({user_uuid}, {resolved_name}) "
                f"finish_reason={finish_reason}, usage={usage}"
            )
            return {"error": "첨부파일에서 답변할 내용을 추출하지 못했습니다."}
        return {"file_name": resolved_name, "analysis": analysis}
    except Exception as e:
        logger.warning(f"[이전 첨부파일 재분석 실패] ({user_uuid}, {resolved_name}): {e}")
        return {
            "error": "첨부파일 보관 기간이 만료되었거나 읽을 수 없습니다. 사용자에게 파일을 다시 업로드해 달라고 친절히 안내하라."
        }
