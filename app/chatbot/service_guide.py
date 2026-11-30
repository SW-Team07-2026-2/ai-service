"""하위 호환용 re-export 모듈 (실제 구현은 app.chatbot.guides 패키지에 분리됨)."""

from .guides import (
    ALLOWED_NAVIGATE_PATHS,
    GuideTopic,
    UI_TARGETS,
    get_service_guide_payload,
    get_targets_for_device,
)

__all__ = [
    "ALLOWED_NAVIGATE_PATHS",
    "GuideTopic",
    "UI_TARGETS",
    "get_service_guide_payload",
    "get_targets_for_device",
]
