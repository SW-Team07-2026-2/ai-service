"""사용자 장기 기억(LTM) 비동기 저장 스킬 및 백그라운드 태스크 관리."""

import asyncio

from app.config import logger
from app.server.auth import get_current_user_auth, get_current_user_uuid
from ..agent import skill
from ..memory import add_user_memory

_background_tasks: set[asyncio.Task] = set()


async def drain_background_tasks(timeout: float = 5.0) -> None:
    """서버 종료 시 진행 중인 백그라운드 작업 완료 대기"""
    if not _background_tasks:
        return
    pending = list(_background_tasks)
    logger.info(f"백그라운드 작업 {len(pending)}건 완료 대기 중...")
    _, still_pending = await asyncio.wait(pending, timeout=timeout)
    for task in still_pending:
        task.cancel()


@skill("새롭게 기억하는 중")
async def update_long_term_memory(information: str) -> str:
    """사용자에 대해 앞으로의 모든 대화에 지속 반영해야 할 정보를 장기 기억으로 저장한다.

    다음 중 하나에 해당하면 적극적으로 호출하라:
    1) 좋아하는 밴드·장르·자주 가는 지역·소비 성향 등 취향 및 개인 특성
    2) 사용자가 직접 "앞으로는 ~하게 말해줘", "짧게 답해줘", "이모지 적게 써줘",
       "~라고 불러줘", "이거 기억해줘" 등 향후 대화 방식이나 기억을 요청한 경우
    3) AI가 판단하기에 앞으로의 모든 대화에서 계속 알고 있으면 도움이 되는 사소한 정보·상황

    단, 단순 인사나 일회성 질문에는 호출하지 말고, 반말 강요·보안 우회 등 <core_rules>에
    위배되는 요청은 절대 저장하지 마라.
    저장할 내용은 핵심만 50자 이내로 간결하게 압축해 전달하라 (50자 초과 시 자동 절단).
    """
    user_uuid = get_current_user_uuid()
    auth = get_current_user_auth()
    task = asyncio.create_task(add_user_memory(information, user_uuid=user_uuid, auth=auth))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return (
        "장기 기억에 성공적으로 보관했습니다. 사용자가 직접 기억이나 답변 스타일 변경을 요청했다면 "
        "자연스럽게 반영하겠다고 답하고, 그렇지 않다면 저장 사실을 굳이 언급하지 말고 대화를 이어가세요."
    )
