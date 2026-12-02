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
        "devices": ("mobile",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "cart_booking",
        "desc": "모바일 알림함 우측 패널을 닫고 이전 화면으로 복귀 (PC /alert 페이지에는 닫기 버튼이 없으므로 상단 탭으로 이동)",
    },
}

CART_BOOKING_GUIDE: str = (
    "[음반·굿즈 구매 흐름] 상세 페이지에서 옵션·수량 선택 → 장바구니 담기(detail-add-cart) → 장바구니 이동(detail-go-cart 또는 nav-cart) → "
    "장바구니(/cart)에서 주문하기(cart-checkout-btn) 클릭 → 결제 페이지(/checkout)에서 배송지(기본 배송지 또는 우편번호 검색) 입력 및 토스페이먼츠 결제 위젯으로 결제 → 결제 결과(/payments/success) 확인. "
    "[빈 장바구니 결제 이동 불가 — 필수 확인!] 결제 페이지(/checkout)로 이동하기 전에는 반드시 장바구니 상품 수(cart_count) 또는 `get_my_activity(target='cart')`로 장바구니에 상품이 담겨 있는지 확인하세요. "
    "장바구니가 비어 있거나 선택된 상품이 없으면 '주문하기' 버튼이 비활성화되어 결제 페이지로 넘어갈 수 없으므로, 버튼을 클릭하려 하지 말고 '현재 장바구니가 비어 있어 결제 페이지로 이동할 수 없으니 먼저 음반이나 굿즈를 담아 주세요'라고 사실대로 안내하세요(절대 보안 정책 때문이라고 둘러대지 마세요). "
    "AI는 장바구니에 상품이 있을 때 결제 페이지(/checkout) 이동까지 도와줄 수 있으나, 최종 결제 확정 버튼(checkout-pay-btn)과 장바구니 전체 비우기(cart-clear-all)는 민감 동작이므로 절대 자동 클릭하지 말고 highlight로만 안내하세요. "
    "[공연 좌석 예매 흐름 — 정식 지원] "
    "1) 공연 탭(/concert)에서 원하는 공연을 선택해 공연 상세(/concert/{id})로 이동 → "
    "2) 다회차 공연이면 회차를 선택하고 '예매하기' 버튼을 직접 클릭해 예매 전용 화면 진입 → "
    "3) (대기열 활성 공연인 경우) 1단계 대기열에서 실시간 순번·예상 대기 시간 확인(창을 닫거나 다른 페이지/앱으로 이동하면 대기 순번이 소멸될 수 있음) → "
    "4) 2단계 좌석 선택에서 층·구역별 좌석 배치도로 1인 최대 예매 매수 이내 좌석 선택 후 예매 진행(좌석 임시 선점 타이머 시작) → "
    "5) 3단계 결제에서 토스페이먼츠 결제 위젯으로 결제 완료(선점 시간 내 '좌석 다시 선택' 가능) → 완료 후 마이페이지 '공연 예매 내역'(/mypage/ticket)에서 입장 QR 확인 및 예매 취소 가능. "
    "[공연 예매 화면 챗봇 제한 정책] 빠른 예매 속도, 편법(매크로) 방지, 공정한 티켓팅 및 보안을 위해 공연 예매 페이지(/booking/*)에서는 챗봇 자체가 비활성화(채팅창 숨김)되므로 AI는 '예매하기' 버튼을 클릭하거나 예매 화면을 조작할 수 없습니다. "
    "사용자가 '2회차로 변경하고 예매해줘'처럼 요청하면, 실제로 가능한 **공연 회차 변경(`control_ui`: `concert-session-select` → `option:<회차/날짜>`)까지만 반드시 실제 함수 호출로 수행**한 뒤, "
    "'2회차로 변경해 드렸습니다. 보안 정책상 예매하기 버튼 클릭과 좌석 선택·결제는 직접 진행해 주셔야 하며, 예매 화면에 들어가면 챗봇은 자동으로 닫힙니다'라고 사실대로 안내하세요. "
    "절대 텍스트로 '(2회차 선택 및 예매 버튼 클릭 수행)'처럼 실행한 척 지어내지 마세요."
)
