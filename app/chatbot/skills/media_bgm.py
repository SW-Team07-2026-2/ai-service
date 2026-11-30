"""브라우저 BGM 제어 스킬."""

from typing import Literal

from ..agent import skill


@skill("BGM 제어 중")
def control_bgm(bgm_action: Literal["stop", "start"]) -> dict:
    """사용자 브라우저에서 나오는 BGM을 재생(start)하거나 정지(stop)한다.

    주의: 현재 BGM의 재생/일시정지만 지원하며, 다른 곡으로 변경·다음 곡 넘기기·장르 선택은 불가능하다.
    사용자가 음악/BGM을 바꿔달라고 요청하면 이 도구를 호출하지 말고 곡 변경 기능은 아직 지원하지 않는다고 솔직히 안내하라.
    """
    return {
        "action": f"{bgm_action}_bgm",
        "message_for_ai": f"BGM을 {'정지' if bgm_action == 'stop' else '재생'}하였다. 사용자에게 자연스럽게 안내해라.",
    }
