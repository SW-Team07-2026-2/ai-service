"""프론트엔드 가상 마우스(AI Ghost Cursor) UI 제어 스킬."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from ..agent import skill
from ..guides import ALLOWED_NAVIGATE_PATHS, UI_TARGETS
from ..guides.filter_codes import normalize_ui_filter_payload

_FILTERABLE_CATEGORIES = frozenset({"artist", "concert", "album", "goods"})


class UiActionStep(BaseModel):
    type: Literal["click", "type", "highlight", "navigate", "set_filter"] = Field(
        description=(
            "실행할 UI 동작 ("
            "click: 가상 마우스 클릭, "
            "type: 입력창 타이핑, "
            "highlight: 커서 강조 안내, "
            "navigate: 경로 직접 이동, "
            "set_filter: 카테고리 목록 필터 직접 적용 — 날짜 범위·가격대·지역·장르·예매 상태·품절 제외 등)"
        )
    )
    target: str = Field(
        description=(
            "조작 대상 data-ai-target ID "
            "(navigate일 때는 '/concert', '/cart' 등 내부 경로; "
            "set_filter일 때는 'artist' | 'concert' | 'album' | 'goods')"
        )
    )
    text: str = Field(default="", description="type 동작 시 입력할 텍스트")
    filters: dict[str, Any] | None = Field(
        default=None,
        description=(
            "set_filter 동작 시 적용할 필터 조건 dict. "
            "공연: {dateRange: ['YYYY-MM-DD', 'YYYY-MM-DD'], regions: ['서울'], genres: ['인디 록'], statuses: ['판매중'], concertTypes: ['단독'], includeEnded: false} / "
            "앨범·굿즈: {forms: ['LP' 또는 '티셔츠'], priceRange: [10000, 50000], excludeSoldOut: true} / "
            "아티스트: {genres: ['인디 록'], artistGenders: ['남자'], artistTypes: ['팀']} / "
            "공통: {q: '검색어', reset: true}"
        ),
    )
    caption: str = Field(default="", description="가상 커서 옆에 짧게 표시할 안내 문구 (15자 내외)")


def _is_allowed_navigate_path(path: str) -> bool:
    norm = path.strip()
    if norm in ALLOWED_NAVIGATE_PATHS:
        return True
    return any(
        norm.startswith(prefix)
        for prefix in ("/artist/", "/concert/", "/album/", "/goods/")
    )


def _is_dynamic_target(target: str) -> bool:
    for prefix in ("card:", "chip:", "option:"):
        if target.startswith(prefix) and len(target) > len(prefix) and len(target) <= 60:
            return True
    return False


@skill("화면을 직접 조작하고 있어요")
def control_ui(steps: list[UiActionStep]) -> dict:
    """사용자의 화면에서 가상 마우스를 움직여 버튼을 클릭하거나 검색어를 입력·이동한다.

    반드시 get_service_guide로 현재 기기에서 사용 가능한 target을 확인한 뒤 호출하라.
    목록 카드 클릭은 'card:<키워드>', 필터 칩/피드 탭 클릭은 'chip:<라벨>', 옵션 선택은 'option:<라벨>'을 사용할 수 있다.
    결제 확정(checkout-pay-btn), 전체 비우기(cart-clear-all), 로그아웃(mypage-logout) 같은 민감한 작업은 절대 click하지 말고 highlight로만 안내하라.
    공연 예매 페이지(/booking/*)는 속도·편법 방지·보안을 위해 챗봇이 비활성화되어 있으므로 이동하거나 조작할 수 없다(공연 상세 페이지 /concert/{id} 이동까지만 가능).
    """
    if not steps:
        return {"error": "실행할 UI 조작 단계가 비어 있습니다."}

    validated: list[dict] = []
    for raw_step in steps[:8]:
        step = (
            raw_step
            if isinstance(raw_step, UiActionStep)
            else UiActionStep.model_validate(raw_step)
        )
        target = step.target.strip()
        action_type = step.type

        if action_type == "navigate":
            if not _is_allowed_navigate_path(target):
                continue
            validated.append(
                {
                    "type": "navigate",
                    "target": target,
                    "caption": step.caption.strip()[:30],
                }
            )
            continue

        if action_type == "set_filter":
            category = target.lstrip("/").lower()
            if category not in _FILTERABLE_CATEGORIES:
                continue
            normalized_filters = normalize_ui_filter_payload(category, step.filters or {})
            if not normalized_filters:
                continue
            validated.append(
                {
                    "type": "set_filter",
                    "target": category,
                    "filters": normalized_filters,
                    "caption": (step.caption.strip() or "필터 조건 적용")[:30],
                }
            )
            continue

        if _is_dynamic_target(target):
            if action_type not in ("click", "highlight"):
                continue
            validated.append(
                {
                    "type": action_type,
                    "target": target,
                    "caption": (step.caption.strip() or target.split(":", 1)[1])[:30],
                }
            )
            continue

        meta = UI_TARGETS.get(target)
        if not meta:
            continue
        if meta.get("safety") == "highlight_only" and action_type == "click":
            action_type = "highlight"
        if action_type not in meta.get("actions", ()):
            continue

        entry: dict = {
            "type": action_type,
            "target": target,
            "caption": (step.caption.strip() or f"{meta['label']} 조작")[:30],
        }
        if action_type == "type":
            entry["text"] = step.text.strip()[:100]
        validated.append(entry)

    if not validated:
        return {
            "error": "현재 기기에서 실행할 수 있는 유효한 UI 타겟이 없습니다. get_service_guide로 타겟을 다시 확인하세요."
        }

    return {
        "action": "ui_sequence",
        "await_result": True,
        "steps": validated,
        "message_for_ai": f"사용자 화면에서 {len(validated)}단계 UI 조작을 실행하도록 전달했다.",
    }
