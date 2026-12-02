"""마이페이지(계정 관리·보유 음반·주문 · 배송 내역·공연 예매 내역·배송지 관리) 안내 가이드."""

from typing import Any

# 마이페이지 내부의 수정·삭제·취소·로그아웃 버튼은 등록하지 않고,
# 읽기 전용 하위 메뉴 이동 탭 5개만 가상 마우스 클릭 타겟으로 등록한다.
MYPAGE_TARGETS: dict[str, dict[str, Any]] = {
    "mypage-menu-account": {
        "label": "계정 관리 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "마이페이지 내 '계정 관리' 화면으로 이동 (내부 수정·탈퇴 조작 불가)",
    },
    "mypage-menu-collection": {
        "label": "보유 음반 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "마이페이지 내 '보유 음반'(소장 중인 실물 LP·CD·카세트 목록) 화면으로 이동",
    },
    "mypage-menu-order": {
        "label": "주문 · 배송 내역 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "마이페이지 내 '주문 · 배송 내역' 화면으로 이동 (주문 취소 클릭 불가)",
    },
    "mypage-menu-ticket": {
        "label": "공연 예매 내역 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "마이페이지 내 '공연 예매 내역' 화면으로 이동",
    },
    "mypage-menu-address": {
        "label": "배송지 관리 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "마이페이지 내 '배송지 관리' 화면으로 이동 (추가·수정·삭제 불가)",
    },
    "mypage-back": {
        "label": "마이페이지 뒤로가기",
        "devices": ("mobile",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "mypage",
        "desc": "모바일 마이페이지 하위 메뉴 화면에서 마이페이지 메인 메뉴 목록으로 복귀",
    },
    "mypage-logout": {
        "label": "로그아웃 버튼",
        "devices": ("mobile",),
        "actions": ("highlight",),
        "safety": "highlight_only",
        "topic": "mypage",
        "desc": "모바일 마이페이지 하단 로그아웃 버튼 (민감 동작: 절대 클릭 금지, highlight 안내만 허용)",
    },
}

MYPAGE_GUIDE: str = (
    "마이페이지(/mypage)에는 5개 하위 메뉴가 있습니다: "
    "계정 관리(mypage-menu-account: 닉네임 변경·이용약관 열람·마케팅 수신 동의·회원 탈퇴), "
    "보유 음반(mypage-menu-collection: 보유 중인 실물 앨범 LP·CD·카세트 모아보기), "
    "주문 · 배송 내역(mypage-menu-order: 앨범·굿즈 주문 및 배송 현황 조회·주문 취소), "
    "공연 예매 내역(mypage-menu-ticket: 공연 예매 내역 상태별 조회·좌석/결제 상세·입장 QR 코드 확인·예매 취소), "
    "배송지 관리(mypage-menu-address: 우편번호 검색을 통한 배송지 추가·수정·삭제·순서 변경·기본 배송지 설정). "
    "(모바일에서는 하위 메뉴가 스택 패널로 열리므로, 다른 마이페이지 메뉴나 장바구니로 이동하려면 먼저 'mypage-back'으로 메뉴 목록에 돌아가야 합니다.) "
    "[보안 원칙] 사용자가 요청하면 마이페이지(nav-mypage) 클릭 후 해당 하위 메뉴 탭(mypage-menu-*)을 클릭해 화면 이동까지는 도와줄 수 있지만, "
    "페이지 내부의 정보 수정·삭제·취소·로그아웃(mypage-logout) 같은 조작은 절대 AI가 직접 하지 말고 사용자가 직접 진행하도록 안내하세요."
)

