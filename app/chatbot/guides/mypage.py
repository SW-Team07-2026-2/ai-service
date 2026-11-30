"""마이페이지(계정·보관함·주문·예매 티켓·배송지) 안내 가이드 (민감 영역: AI 직접 조작 비허용)."""

from typing import Any

# 마이페이지 내부는 개인정보·주문·배송지 등 민감 영역이므로 AI 자동 클릭/입력 타겟을 등록하지 않는다.
MYPAGE_TARGETS: dict[str, dict[str, Any]] = {}

MYPAGE_GUIDE: str = (
    "마이페이지(/mypage)에는 5개 하위 메뉴가 있습니다: "
    "계정 관리(/mypage/account: 닉네임 변경·약관·마케팅 수신 동의·회원 탈퇴), "
    "보관함(/mypage/collection: 보유 음반·찜 목록), "
    "주문 내역(/mypage/order: 음반·굿즈 주문 조회 및 취소), "
    "예매 티켓(/mypage/ticket: 공연 예매 내역 및 입장 QR 확인), "
    "배송지 관리(/mypage/address: 배송지 추가·수정·순서 변경·기본 배송지 설정). "
    "[보안 원칙] 사용자가 요청하면 해당 마이페이지 화면으로 직접 이동(nav-mypage 또는 navigate '/mypage/*')까지는 도와줄 수 있지만, "
    "페이지 내부의 정보 수정·삭제·취소·로그아웃 같은 조작은 절대 AI가 직접 하지 말고 사용자가 직접 진행하도록 안내하세요."
)

