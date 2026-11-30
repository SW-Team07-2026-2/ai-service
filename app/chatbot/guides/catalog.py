"""아티스트 · 공연 · 음반(LP) · 굿즈 카탈로그 탐색/검색/필터 및 상세 페이지 가이드 · 타겟 명세."""

from typing import Any

CATALOG_TARGETS: dict[str, dict[str, Any]] = {
    "search-input": {
        "label": "카탈로그 검색창",
        "devices": ("pc", "mobile"),
        "actions": ("click", "type", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "현재 카테고리(아티스트·공연·앨범·굿즈) 내 키워드 검색",
    },
    "search-clear": {
        "label": "검색어 지우기",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "검색창의 입력어를 한 번에 삭제",
    },
    "filter-toggle": {
        "label": "필터 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "장르·지역·형태·가격·정렬 필터 열기/닫기",
    },
    "filter-reset": {
        "label": "필터 초기화 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "적용된 모든 필터 조건을 한 번에 초기화",
    },
    "feed-option": {
        "label": "피드 옵션 버튼",
        "devices": ("mobile",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "모바일에서 추천/인기/팔로잉 피드 선택 메뉴 열기",
    },
    "content-refresh": {
        "label": "목록 새로고침 버튼",
        "devices": ("pc",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "현재 카테고리 목록을 최신 데이터로 새로고침",
    },
    "detail-back": {
        "label": "상세 뒤로가기",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "상세 페이지에서 이전 목록/화면으로 복귀",
    },
    "detail-share": {
        "label": "링크 공유 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "현재 상세 페이지 공유 링크 복사",
    },
    "artist-follow": {
        "label": "아티스트 팔로우 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "아티스트 상세 페이지에서 팔로우/팔로잉 토글",
    },
    "album-collection": {
        "label": "보유 음반 등록 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범 상세 페이지에서 내 보관함에 보유 음반 등록/해제 토글",
    },
    "detail-primary-option": {
        "label": "음반 형태 드롭다운",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범 상세에서 CD/LP 등 음반 형태 드롭다운 열기",
    },
    "detail-option-select": {
        "label": "상품 옵션 드롭다운",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범/굿즈 상세에서 컬러·사이즈 등 옵션 드롭다운 열기",
    },
    "detail-qty-minus": {
        "label": "수량 감소(-) 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범/굿즈 상세 페이지에서 구매 수량 1 감소",
    },
    "detail-qty-plus": {
        "label": "수량 증가(+) 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범/굿즈 상세 페이지에서 구매 수량 1 증가",
    },
    "detail-add-cart": {
        "label": "장바구니 담기 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범/굿즈 상세 페이지에서 선택한 옵션으로 장바구니 담기",
    },
    "detail-go-cart": {
        "label": "장바구니 이동 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "장바구니에 담은 뒤 바로 장바구니(/cart) 페이지로 이동",
    },
}

CATALOG_GUIDE: str = (
    "카탈로그(아티스트·공연·앨범·굿즈)에서는 검색(search-input), 필터(filter-toggle → chip:<라벨>), "
    "피드 전환(PC: chip:추천/인기/팔로잉, 모바일: feed-option → option:<라벨>)이 가능합니다. "
    "[카테고리별 주요 필터] 아티스트: 장르·성별·형태 / 공연: 날짜·장르·지역·예매 상태·'종료된 공연 포함' 토글 / "
    "앨범: 형태(CD/LP 등)·가격대·'품절 제외' 토글(chip:품절 제외) / 굿즈: 종류·가격대·'품절 제외' 토글(chip:품절 제외). "
    "판매 중인 상품만 찾거나 품절 카드를 피하려면 필터에서 '품절 제외'를 켜거나, "
    "목록 카드 클릭 시 가수 이름만 쓰지 말고 'card:폼폼푸린'처럼 구체적인 상품명을 사용하세요. "
    "또한 semantic_search_catalog로 정확한 item_id를 이미 찾았다면 navigate('/goods/{item_id}' 등)로 상세 페이지에 바로 이동한 뒤 "
    "보유 음반 등록(album-collection), 옵션 선택(detail-option-select → option:<옵션명>), 수량 조절(detail-qty-plus / detail-qty-minus), "
    "장바구니 담기(detail-add-cart) → 장바구니 이동(detail-go-cart) → 주문하기(cart-checkout-btn)까지 이어서 실행할 수 있습니다. "
    "(참고: 공연 좌석 예매 기능은 현재 준비 중이므로 공연 예매 조작은 지원하지 않습니다.)"
)
