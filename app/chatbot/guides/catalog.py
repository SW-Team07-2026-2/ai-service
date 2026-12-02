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
        "desc": "적용된 필터가 1개 이상 활성화된 상태에서만 화면에 나타나는 초기화 버튼 (필터가 0개면 원래 표시되지 않음)",
    },
    "feed-option": {
        "label": "피드 옵션 버튼",
        "devices": ("mobile",),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "모바일에서 추천/인기/팔로우 피드 선택 메뉴 열기",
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
    "concert-session-select": {
        "label": "공연 회차 선택 드롭다운",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "다회차 공연 상세 페이지에서 공연 회차(날짜/시간) 선택 드롭다운 열기 (열린 뒤 option:<회차명/날짜> 클릭)",
    },
    "album-collection": {
        "label": "보유 음반 등록 버튼",
        "devices": ("pc", "mobile"),
        "actions": ("click", "highlight"),
        "safety": "safe",
        "topic": "catalog",
        "desc": "앨범 상세 페이지에서 마이페이지 '보유 음반'에 실물 음반 등록/해제 토글",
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
    "카탈로그(아티스트·공연·앨범·굿즈)에서는 검색(search-input), 필터 적용(set_filter 또는 filter-toggle → chip:<라벨>), "
    "피드 전환(PC: chip:추천 / chip:인기 / chip:팔로우, 모바일: feed-option → option:추천/인기/팔로우, 또는 set_filter의 feedMode='recommend'|'popular'|'follow')이 가능합니다. "
    "[피드 탭 3종 — 중요!] 평소 화면에는 오직 '추천' · '인기' · '팔로우' 3개 탭만 존재합니다('전체' 탭은 검색어 입력 시에만 자동 표시되므로 평소에는 절대 '전체' 탭을 클릭하려 하지 마세요!). "
    "• 추천(recommend): 개인화 맞춤 추천 / • 인기(popular): 인기순 목록 / • 팔로우(follow): 내가 팔로우한 아티스트 관련 항목만 표시. "
    "[정렬(Sort) — 팔로우 피드 전용] 정렬 옵션은 '추천'·'인기' 피드에는 없으며, 오직 '팔로우' 피드 탭이 선택된 상태에서 필터 패널을 열었을 때만 나타납니다. 정렬 기준은 딱 3가지(최근 팔로우순, 팔로워순, 업데이트순)뿐이며 공연 일자순·최신 등록순·가격순 같은 별도 정렬은 존재하지 않습니다. "
    "사용자가 '팔로우 말고', '전체로 보여줘', '추천/인기로 바꿔줘'라고 하면 반드시 '추천'(feedMode='recommend') 또는 '인기'(feedMode='popular')로 전환하세요. "
    "[화면 필터 직접 적용(set_filter) — 최우선 권장] 날짜 범위, 가격대, 지역·장르·예매 상태·품절 제외·피드 탭 전환을 화면에 적용할 때는 "
    "control_ui의 `type='set_filter', target='concert'|'album'|'goods'|'artist', filters={...}`를 사용하세요! "
    "(예: `type='set_filter', target='concert', filters={'feedMode': 'recommend', 'dateRange': ['2026-11-30', '2026-12-07'], 'regions': ['서울']}`). "
    "[카테고리별 전체 필터 항목 — 현재 페이지에 없는 다른 탭 필터를 절대 누르지 마세요!] "
    "• 공통 장르 전체(23개, 아티스트·공연에서만 사용): 인디 록, 얼터너티브, 개러지, 펑크, 하드코어, 이모, 메탈, 포스트 록, 슈게이즈, 사이키델릭, 인디 팝, 드림 팝, 신스 팝, 시티 팝, 포크, 일렉트로닉, R&B/소울, 힙합, 재즈, 블루스, 펑크(Funk), 스카/레게, 기타. "
    "• 아티스트(/artist): 성별(남자, 여자, 혼성), 형태(솔로, 팀), 장르(위 23개)만 존재 (지역·날짜·가격대·품절 제외 없음). "
    "• 공연(/concert): 공연 기간(dateRange: YYYY-MM-DD~YYYY-MM-DD), 지역(17개: 경기, 서울, 인천, 강원, 충북, 충남, 대전, 세종, 전북, 전남, 광주, 경북, 경남, 부산, 대구, 울산, 제주), 장르(위 23개), 예매 상태(판매중, 판매전), 유형(단독, 페스티벌), '종료된 공연 포함'(includeEnded) 토글만 존재 (가격대·품절 제외 없음). "
    "• 앨범(/album): 형태(LP, CD, 카세트), 가격대(priceRange: 0~150,000원), '품절 제외'(excludeSoldOut) 토글만 존재 (지역·날짜·장르 없음). "
    "• 굿즈(/goods): 종류(9개: 티셔츠, 아우터, 키링, 피크, 머플러, 스카프, 가방, 모자, 기타), 가격대(priceRange: 0~150,000원), '품절 제외'(excludeSoldOut) 토글만 존재 (지역·날짜·장르 없음). "
    "(참고: 필터 초기화 버튼은 아티스트·공연·앨범·굿즈 4개 탭 모두에 존재하지만, 적용된 필터가 1개 이상 활성화되었을 때만 화면에 표시됩니다. 필터가 없으면 이미 초기화된 상태입니다.) "
    "[상세 페이지 기능] 아티스트 상세(/artist/{id}): 소개·팔로우(artist-follow)·관련 공연/음반/굿즈 / "
    "공연 상세(/concert/{id}): 일정·공연장·출연 라인업·유의사항·약관 확인, 다회차 공연 시 회차 선택(concert-session-select → option:<회차/날짜>), 예매 오픈 전 상태 새로고침, '예매하기' 버튼으로 공연 좌석 예매 진입, 이미 예매한 회차는 '예매 내역 보기' 및 입장 QR 바로 열기 지원 / "
    "앨범 상세(/album/{id})·굿즈 상세(/goods/{id}): 보유 음반 등록(album-collection), 형태/옵션 선택(detail-primary-option, detail-option-select → option:<옵션명>), 수량 조절(드롭다운이 아닌 '+'/`detail-qty-plus`, '-'/`detail-qty-minus` 반복 클릭 — 기본 1개이므로 N개면 `detail-qty-plus`를 N-1회 클릭), 장바구니 담기(detail-add-cart) → 장바구니 이동(detail-go-cart) → 주문하기(cart-checkout-btn)까지 이어서 실행 가능. "
    "판매 중인 상품만 찾거나 품절 카드를 피하려면 필터에서 '품절 제외'를 켜거나, 목록 카드 클릭 시 정확한 ID를 알고 있으면 `card:/artist/{id}`, `card:/concert/{id}`, `card:/album/{id}`, `card:/goods/{id}`를 우선 사용하고, 모르면 구체적인 상품명을 사용하세요. "
    "특정 상품·공연·아티스트 상세 페이지로 이동할 때는 해당 카테고리 탭(nav-goods, nav-concert 등) 클릭 → 검색(search-input) 또는 필터 적용 → 목록 카드(card:<구체적 이름>) 클릭 순서로 가상 마우스를 사용해 이동하세요. "
    "[공연 예매 주의] 공연 예매 기능은 정식 제공 중이지만, 공연 예매 페이지에서는 빠른 속도·편법 방지·보안을 위해 챗봇이 비활성화되므로 AI는 공연 상세 페이지 이동 및 절차 안내까지만 가능하고 실제 예매 화면 조작은 할 수 없습니다."
)
