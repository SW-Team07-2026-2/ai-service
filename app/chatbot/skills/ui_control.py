"""프론트엔드 가상 마우스(AI Ghost Cursor) UI 제어 스킬."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.server.auth import get_current_client_context
from ..agent import skill
from ..guides import UI_TARGETS
from ..guides.filter_codes import normalize_ui_filter_payload

_FILTERABLE_CATEGORIES = frozenset({"artist", "concert", "album", "goods"})
_CATEGORY_LABELS: dict[str, str] = {
    "artist": "아티스트",
    "concert": "공연",
    "album": "앨범",
    "goods": "굿즈",
}


class UiActionStep(BaseModel):
    type: Literal["click", "type", "highlight", "set_filter"] = Field(
        description=(
            "실행할 UI 동작 ("
            "click: 가상 마우스 클릭, "
            "type: 입력창 클릭 후 타이핑, "
            "highlight: 커서 강조 안내, "
            "set_filter: 가상 마우스로 카테고리 탭·피드·필터 열기/클릭/적용)"
        )
    )
    target: str = Field(
        description=(
            "조작 대상 data-ai-target ID "
            "(set_filter일 때는 'artist' | 'concert' | 'album' | 'goods')"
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


def _is_dynamic_target(target: str) -> bool:
    for prefix in ("card:", "chip:", "option:"):
        if target.startswith(prefix) and len(target) > len(prefix) and len(target) <= 60:
            return True
    return False


@skill("화면을 직접 조작하고 있어요")
def control_ui(steps: list[UiActionStep]) -> dict:
    """사용자의 화면에서 가상 마우스를 움직여 버튼을 클릭하거나 검색어를 입력한다.

    모든 화면 이동과 조작은 반드시 실제 화면의 탭·버튼·카드·메뉴를 가상 마우스로 클릭해 수행하라.
    반드시 get_service_guide로 현재 기기에서 사용 가능한 target을 확인한 뒤 호출하라.
    [필수] 현재 페이지(current_path)가 대상 상품·공연·아티스트의 카테고리와 다르면(예: 지금 /album인데 굿즈를 찾으려 할 때), 검색(search-input)이나 카드 클릭 전에 반드시 첫 단계로 대상 카테고리 탭(nav-goods, nav-concert, nav-album, nav-artist)을 클릭하라!
    [필수] '장바구니에 담아줘', '팔로우해줘', '옵션 바꿔줘'처럼 상세 페이지 진입 후 추가 조작이 필요한 요청은 상세 진입에서 멈추지 말고, 반드시 한 번의 control_ui 호출의 steps 배열 안에 끝까지 모든 단계(예: nav-album → search-input → card:/album/12 → detail-primary-option → option:CD → detail-add-cart)를 이어서 넣어라!
    [필수] 사용자가 앨범 형태(CD, LP, 카세트)나 굿즈 옵션(L, M 등)을 언급했으면 상세 페이지 기본값이 다른 형태(또는 품절)일 수 있으므로, 수량·장바구니 담기 전에 반드시 `detail-primary-option` → `option:CD`(또는 `detail-option-select` → `option:L`) 선택 단계를 먼저 넣어라!
    [필수] 수량 변경은 드롭다운(option:3 등)이 아니라 '+' 버튼(`detail-qty-plus`)과 '-' 버튼(`detail-qty-minus`)을 필요한 횟수만큼 반복 클릭해야 한다 (기본 수량은 1개이므로 3개로 맞추려면 `click detail-qty-plus`를 2번 연속 steps에 넣어라).
    목록 카드 클릭은 ID를 알면 'card:/goods/<id>'처럼 정확한 경로를 우선 사용하고, 모르면 'card:<키워드>'를 사용하라. 단, 앨범(`filter_catalog(category='album')`)은 최상위 앨범 `id`가 아니라 결과에 포함된 `cardTarget`(`card:/album/{detailId}` = 대표 판본 `physicalAlbums[0].id`, 디지털 전용일 때만 앨범 `id`)을 사용하라. 필터 칩/피드 탭 클릭은 'chip:<라벨>', 앨범·굿즈 옵션 선택은 'option:<라벨>'을 사용할 수 있다.
    결제 확정(checkout-pay-btn), 전체 비우기(cart-clear-all), 로그아웃(mypage-logout) 같은 민감한 작업은 절대 click하지 말고 highlight로만 안내하라.
    공연 예매 페이지(/booking/*)는 속도·편법 방지·보안을 위해 챗봇이 비활성화되어 있으므로 조작할 수 없다(공연 상세 페이지 진입까지만 가능).
    """
    if not steps:
        return {"error": "실행할 UI 조작 단계가 비어 있습니다."}

    ctx = get_current_client_context()
    current_device = (
        "mobile"
        if str(ctx.get("device") or "pc").strip().lower() == "mobile"
        else "pc"
    )
    cart_count = ctx.get("cart_count") if isinstance(ctx.get("cart_count"), int) else None

    validated: list[dict] = []
    for raw_step in steps[:12]:
        step = (
            raw_step
            if isinstance(raw_step, UiActionStep)
            else UiActionStep.model_validate(raw_step)
        )
        target = step.target.strip()
        action_type = step.type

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
        if current_device not in meta.get("devices", ("pc", "mobile")):
            continue
        if target == "cart-checkout-btn" and cart_count == 0:
            return {
                "error": (
                    "현재 장바구니가 비어 있어 결제 페이지로 이동할 수 없습니다. "
                    "보안 정책 문제가 아니라 장바구니에 담긴 상품이 없기 때문이므로, "
                    "사용자에게 먼저 음반이나 굿즈를 장바구니에 담아야 결제 페이지로 이동할 수 있다고 사실대로 안내하세요."
                )
            }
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

    # 안전장치: card:/goods/5 등 특정 카테고리 상세 카드를 클릭하려는데 현재 경로가 다른 탭이고
    # 선행 탭 이동(nav-goods 또는 set_filter)이 빠져 있으면 자동으로 첫 단계에 탭 이동을 삽입
    current_path = str(ctx.get("current_path") or "/").strip().rstrip("/") or "/"
    inferred_cat: str | None = None
    for st in validated:
        t = str(st.get("target") or "")
        if t.startswith("card:/"):
            seg = t[6:].split("/", 1)[0].lower()
            if seg in _FILTERABLE_CATEGORIES:
                inferred_cat = seg
                break
    if inferred_cat is not None:
        on_target_tab = current_path == f"/{inferred_cat}" or current_path.startswith(f"/{inferred_cat}/")
        has_tab_nav = any(
            (st.get("type") == "click" and st.get("target") == f"nav-{inferred_cat}")
            or (st.get("type") == "set_filter" and st.get("target") == inferred_cat)
            for st in validated
        )
        if not on_target_tab and not has_tab_nav:
            validated.insert(
                0,
                {
                    "type": "click",
                    "target": f"nav-{inferred_cat}",
                    "caption": f"{_CATEGORY_LABELS[inferred_cat]} 탭 이동",
                },
            )

    return {
        "action": "ui_sequence",
        "await_result": True,
        "steps": validated,
        "message_for_ai": f"사용자 화면에서 {len(validated)}단계 UI 조작을 실행하도록 전달했다.",
    }
