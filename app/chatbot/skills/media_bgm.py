"""브라우저 BGM 제어 스킬."""

from typing import Literal

from ..agent import skill


@skill("BGM 제어 중")
def control_bgm(bgm_action: Literal["stop", "start"]) -> dict:
    """사용자 브라우저에서 나오는 BGM을 제어한다."""
    return {
        "action": f"{bgm_action}_bgm",
        "message_for_ai": f"BGM을 {'정지' if bgm_action == 'stop' else '재생'}하였다. 사용자에게 자연스럽게 안내해라.",
    }
