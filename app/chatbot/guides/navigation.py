"""PC / 모바일 쉘 · 헤더 · 하단 네비게이션 · 프로필 메뉴 가이드 및 타겟 명세."""

from typing import Any

NAVIGATION_TARGETS: dict[str, dict[str, Any]] = {
    "nav-home": {
        "label": "INDIG 홈(로고)",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "홈 화면으로 이동하거나(PC) 맨 위로 스크롤(모바일)",
    },
    "nav-artist": {
        "label": "아티스트 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "인디 아티스트 목록·검색·팔로우 페이지(/artist)",
    },
    "nav-concert": {
        "label": "공연 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "인디 공연 목록·일정·예매 페이지(/concert)",
    },
    "nav-album": {
        "label": "앨범(음반·LP) 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "음반·LP 카탈로그 페이지(/album)",
    },
    "nav-goods": {
        "label": "굿즈 탭",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "밴드 공식 굿즈 스토어 페이지(/goods)",
    },
    "nav-mypage": {
        "label": "마이페이지",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "마이페이지로 이동(/mypage, 내부 설정 조작은 사용자가 직접 수행)",
    },
    "nav-cart": {
        "label": "장바구니",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "담아둔 음반·굿즈 장바구니 페이지(/cart)",
    },
    "nav-alert": {
        "label": "알림함",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "공연·주문·팔로우 알림 확인(/alert 또는 모바일 우측 패널)",
    },
    "profile-menu": {
        "label": "프로필 메뉴",
        "devices": ("pc",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "navigation",
        "desc": "PC 우측 상단 프로필 버튼 (마우스를 올리기만 해도 마이페이지·장바구니·알림함·로그아웃 메뉴가 펼쳐짐)",
    },
    "bgm-toggle": {
        "label": "BGM 플레이어(배경 음악)",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "bgm_chat",
        "desc": "배경음악 재생/일시정지 토글 (PC: 상단 헤더, 모바일: 마이페이지 장바구니 위 '배경 음악' 스위치)",
    },
}

DEVICE_NAVIGATION_GUIDE: dict[str, str] = {
    "pc": (
        "[PC 화면 구조] "
        "상단 고정 헤더 좌측에 로고(nav-home)와 4개 카테고리 탭(아티스트 nav-artist, 공연 nav-concert, 앨범 nav-album, 굿즈 nav-goods)이 있습니다. "
        "헤더 우측에는 BGM 플레이어(bgm-toggle)와 프로필 버튼(profile-menu)이 있으며, 프로필 버튼에 마우스를 올리기만 해도(클릭 불필요) 마이페이지(nav-mypage)·장바구니(nav-cart)·알림함(nav-alert)·로그아웃 메뉴가 펼쳐집니다. "
        "각 카테고리 상단 옵션 바에서 검색창(search-input, 단축키 Ctrl/Cmd+K), 필터 토글(filter-toggle), 필터 초기화(filter-reset), 새로고침(content-refresh), 피드 탭을 사용할 수 있습니다. "
        "AI 챗봇은 화면 우측 하단 플로팅 패널에 위치합니다."
    ),
    "mobile": (
        "[모바일 화면 구조] "
        "상단 헤더 좌측에 챗봇(좌측 패널 슬라이드), 중앙에 로고(맨 위로 스크롤), 우측에 알림함 종 아이콘(nav-alert, 우측 패널 슬라이드)이 있습니다. "
        "화면 하단 플로팅 알약형 네비게이션 바에 5개 탭(아티스트 nav-artist, 공연 nav-concert, 음반·LP nav-album, 굿즈 nav-goods, 마이페이지 nav-mypage)이 있으며, 화면을 좌우로 스와이프하거나 하단 바를 드래그해 카테고리를 전환할 수 있습니다. "
        "카테고리 내 검색·필터는 우측 하단 플로팅 옵션 바와 전체 화면 필터 오버레이로 조작합니다. "
        "장바구니나 마이페이지 하위 메뉴로 이동할 때는 하단 마이페이지 탭(nav-mypage)을 클릭한 뒤 장바구니(nav-cart) 또는 각 하위 메뉴(mypage-menu-*)를 클릭하세요. "
        "마이페이지 하위 메뉴에서 나오려면 뒤로가기(mypage-back), 알림함 패널을 닫으려면 닫기(alert-close)를 사용합니다."
    ),
}

OVERVIEW_GUIDE: str = (
    "INDIG는 인디 밴드 통합 플랫폼으로 5개 핵심 영역을 제공합니다: "
    "아티스트(/artist), 공연(/concert), 음반·LP(/album), 굿즈(/goods), 마이페이지(/mypage). "
    "추가로 장바구니(/cart), 음반·굿즈 주문/결제(/checkout, 토스페이먼츠), 공연 좌석 예매(/booking/seat/*, /booking/pay/* — 대기열·좌석 선택·토스페이먼츠 결제 완료), "
    "결제 결과(/payments/success, /payments/fail), 알림함(/alert), 이용약관(/terms), BGM 플레이어, AI 챗봇 딘디를 모두 정식 지원합니다. "
    "단, 공연 좌석 예매 페이지에서는 빠른 속도·편법(매크로) 방지·보안을 위해 챗봇이 비활성화되어 사용할 수 없으며 AI 화면 조작도 불가능합니다."
)

BGM_CHAT_GUIDE: str = (
    "BGM은 채팅으로 'BGM 켜줘/꺼줘'라고 말하면 control_ui가 아닌 control_bgm 스킬로 재생/일시정지할 수 있습니다(곡 변경·다음 곡은 미지원). "
    "채팅창에서는 이미지·음원·영상·문서(최대 1MB) 첨부 분석, 답변 중단, 답변 복사, 새 대화 초기화가 가능합니다. "
    "참고로 공연 예매 페이지(/booking/*)에서는 공정한 티켓팅·속도·보안을 위해 챗봇이 제공되지 않습니다."
)
