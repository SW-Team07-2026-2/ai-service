"""INDIG 챗봇 스킬 패키지 — import 시 모든 도메인 스킬이 agent.TOOLS에 자동 등록된다."""

from .attachment import read_previous_attachment
from .catalog import semantic_search_catalog
from .media_bgm import control_bgm
from .memory_skill import drain_background_tasks, update_long_term_memory
from .search_web import get_exa_client, web_search
from .service_guide import get_service_guide
from .ui_control import UiActionStep, control_ui
from .user_activity import filter_catalog, get_catalog_detail, get_my_activity

__all__ = [
    "UiActionStep",
    "control_bgm",
    "control_ui",
    "drain_background_tasks",
    "filter_catalog",
    "get_catalog_detail",
    "get_exa_client",
    "get_my_activity",
    "get_service_guide",
    "read_previous_attachment",
    "semantic_search_catalog",
    "update_long_term_memory",
    "web_search",
]
