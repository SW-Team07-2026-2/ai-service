"""장바구니 · 주문/결제 · 알림함 가이드 및 타겟 명세."""

from typing import Any

COMMERCE_TARGETS: dict[str, dict[str, Any]] = {
    "cart-select-all": {
        "label": "장바구니 전체 선택",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "cart_booking",
        "desc": "장바구니 내 모든 상품 선택/해제 토글",
    },
    "cart-clear-all": {
        "label": "장바구니 전체 비우기",
        "devices": ("pc", "mobile"),
        "actions": ("highlight",),
        "safety": "highlight_only",
        "topic": "cart_booking",
        "desc": "장바구니 전체 삭제 (민감 동작: 커서 강조 안내만 허용)",
    },
    "cart-checkout-btn": {
        "label": "주문하기(결제 페이지 이동)",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "cart_booking",
        "desc": "장바구니에서 선택된 상품으로 결제 페이지(/checkout)로 이동",
    },
    "checkout-pay-btn": {
        "label": "최종 결제하기 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("highlight",),
        "safety": "highlight_only",
        "topic": "cart_booking",
        "desc": "실제 결제를 확정하는 버튼 (금전 민감 동작: 절대 자동 클릭 금지, highlight 안내만 허용)",
    },
    "alert-read-all": {
        "label": "알림 모두 읽음 처리",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "cart_booking",
        "desc": "알림함에서 읽지 않은 알림을 모두 읽음 처리",
    },
    "alert-close": {
        "label": "알림함 닫기",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "cart_booking",
        "desc": "알림함 화면/패널을 닫고 이전 화면으로 복귀",
    },
}

CART_BOOKING_GUIDE: str = (
    "음반·굿즈는 상세 페이지에서 장바구니 담기(detail-add-cart) → 장바구니 이동(detail-go-cart 또는 nav-cart) → "
    "주문하기(cart-checkout-btn) 클릭으로 결제 페이지(/checkout)까지 자동으로 안내·이동할 수 있습니다. "
    "단, 결제 페이지의 최종 결제 확정 버튼(checkout-pay-btn)과 장바구니 전체 비우기(cart-clear-all)는 민감 동작이므로 절대 자동 클릭하지 말고 highlight로만 안내하세요. "
    "공연 좌석 예매 기능은 현재 준비 중입니다."
)
