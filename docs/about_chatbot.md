# INDIG AI 챗봇 (딘디) 상세 작동 명세서

INDIG 플랫폼의 AI 챗봇 **딘디**의 전체 작동 파이프라인, 10종 스킬(+ 내부 종료 훅 1종)별 입력 인수·반환값 명세, PC/모바일 화면 제어 구조, 깊은 생각(Thinking)·재시도·오류 복구 시나리오를 코드 기준으로 정리한 기술 문서입니다.

---

## 1. 전체 작동 파이프라인

```mermaid
flowchart TD
    U["사용자 메시지 + 첨부파일 + client_context\n(nickname, device, current_path, chat_presentation, feed_mode, bgm_playing, cart_count)"] --> API["POST /api/chatbot/chat (SSE)"]
    API --> AUTH["JWT 쿠키(AT) 검증\nGET /api/auth/me -> user_uuid, nickname"]
    AUTH --> HIST["단기 기억 로드\nRedis {uuid}:chat (최근 40건, TTL 6h)"]
    HIST --> SYS["시스템 프롬프트 동적 조립\n<core_rules> + <user_profile> + <user_memory>(LTM 최대 50건)"]
    SYS --> TURN["현재 턴 입력 구성\n[M월 D일 HH:MM] [시스템 참고: 현재 화면=current_path] 질문"]
    TURN --> LOOP{"에이전트 라운드 루프\n최대 15회 (AGENT_REQUEST_LIMIT=15)"}
    LOOP -->|"Thinking + Tool Call"| PAR["병렬 도구 실행\nasyncio.gather (도구당 타임아웃 15초)"]
    PAR -->|"일반 조회/검색 도구"| LOOP
    PAR -->|"control_ui / control_bgm"| ACT["SSE action 이벤트 전송\n(프론트엔드 즉시 실행)"]
    ACT --> UI["프론트엔드 aiUiDriver 실행\n(가상 마우스 Ghost Cursor)"]
    UI -->|"action_result 보고\n(completed / failed / aborted)"| RETRY{"실패 & attempt < 3?\n(최대 2회 자동 재시도)"}
    RETRY -->|"예"| LOOP
    RETRY -->|"아니오"| FINAL["최종 자연어 마무리 응답 스트리밍"]
    LOOP -->|"최종 텍스트 응답"| SAVE["Redis 단기 기록 저장\n(오류/한도 초과 시 롤백하여 기록 오염 방지)"]
    FINAL --> SAVE
    SAVE --> DONE["SSE done 이벤트"]
```

### 핵심 동작 설정 (`app/config.py`)

| 항목 | 설정값 | 설명 |
| :--- | :--- | :--- |
| **LLM 모델** | `setting.LLM_MODEL` (`gemini-3.1-flash-lite-preview` 등) | Google GenAI SDK 비동기 스트리밍 (`max_output_tokens=4096`) |
| **깊은 생각 (Thinking)** | `LLM_THINKING_LEVEL = "MEDIUM"`, `include_thoughts=True` | 사고 요약을 SSE `status` 이벤트로 실시간 전송. UI 완료 후 단순 마무리 응답은 `LOW`로 단축 |
| **최대 라운드 (깊은 생각+도구)** | `AGENT_REQUEST_LIMIT = 15` | 1회 사용자 질문당 최대 15라운드까지 생각·도구 호출 반복 가능 |
| **도구 실행 타임아웃** | `TOOL_TIMEOUT_SECONDS = 15.0`초 | 복수 도구 호출 시 `asyncio.gather`로 병렬 실행 |
| **LLM 호출 타임아웃/재시도** | `LLM_TIMEOUT_MS = 25,000ms`, `LLM_RETRY_ATTEMPTS = 2` | SDK 레벨 일시 오류 자동 재시도 |
| **입력/도구결과 길이 제한** | `CHAT_MAX_MESSAGE_LENGTH = 110`, `TOOL_HISTORY_MAX_CHARS = 300` | 사용자 질문 최대 110자 제한, 이전 턴 도구 호출 결과 300자 초과 시 자동 요약·절단 |
| **UI 조작 자동 재시도** | `UI_RETRY_MAX_ATTEMPTS = 3` (최초 1회 + 재시도 2회) | 프론트 `aiUiDriver` 실패 시 오류 원인을 서버에 보고해 최대 2회 수정 재시도 |
| **단기 기억 (STM)** | `CHAT_MAX = 40`건, `CHAT_TTL = 6시간` | Redis List 보관. 40건 초과 시 `<history_notice>` 주입해 이전 기억 단정 방지 |
| **장기 기억 (LTM)** | `LTM_MAX = 50`건, 건당 최대 `50자`, Redis TTL `6시간` | 백엔드 DB 영구 보관 + Redis ZSET FIFO 큐 캐싱 (대화 초기화 후에도 유지) |
| **첨부파일 문맥 관리** | 최근 `HISTORY_ATTACHMENT_TURNS = 2`턴만 원본 FileData 전송 | 이전 턴 첨부파일은 `[이전 첨부파일: 파일명]` 텍스트 플레이스홀더로 압축하고 필요 시 `read_previous_attachment`로 재조회 |

---

## 2. 사용 가능한 스킬(도구) 전체 명세 (10종 + 내부 보조 1종)

모든 스킬은 `app/chatbot/skills/` 아래에 구현되어 있으며 `@skill("상태 메시지")` 데코레이터로 `agent.TOOLS`에 자동 등록됩니다.

---

### ① `get_service_guide` — 현재 기기·위치 기반 서비스 가이드 조회
- **상태 메시지**: `"INDIG 서비스 안내를 확인하고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 기본값 | 허용값 |
  | :--- | :--- | :--- | :--- |
  | `topic` | `GuideTopic` | `"overview"` | `"overview"`, `"navigation"`, `"catalog"`, `"mypage"`, `"cart_booking"`, `"bgm_chat"`, `"all"` |
- **내부 동작**: 현재 요청의 `client_context`에서 `device`(`pc`/`mobile`), `current_path`, `chat_presentation`, `bgm_playing`, `cart_count`를 읽어 **현재 기기에 해당하는 화면 구조 설명과 조작 가능한 `ui_targets`만 필터링**해 반환합니다.
- **반환 데이터 예시**:
  ```json
  {
    "user_state": {
      "device": "mobile",
      "current_screen": "딘디 챗봇 전용 전체 화면 (좌측 패널)",
      "background_main_path": "/album/30",
      "current_path": "/album/30",
      "bgm_playing": false,
      "cart_count": 2
    },
    "guide": {
      "catalog": "카탈로그(아티스트·공연·앨범·굿즈)에서는...",
      "navigation": "[모바일 화면 구조] 상단 헤더 좌측에 챗봇..."
    },
    "ui_targets": [
      {
        "target": "detail-primary-option",
        "label": "음반 형태 드롭다운",
        "actions": ["click", "highlight"],
        "safety": "safe",
        "desc": "앨범 상세에서 CD/LP 등 음반 형태 드롭다운 열기"
      }
    ],
    "dynamic_targets": [
      "card:/<카테고리>/<id> 또는 card:<키워드>",
      "chip:<라벨>",
      "option:<라벨>"
    ]
  }
  ```

---

### ② `control_ui` — 가상 마우스(AI Ghost Cursor) 화면 제어
- **상태 메시지**: `"화면을 직접 조작하고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 설명 |
  | :--- | :--- | :--- |
  | `steps` | `list[UiActionStep]` | 최대 **12단계**까지 연속 실행할 UI 조작 배열 |
- **`UiActionStep` 필드**:
  | 필드 | 타입 | 기본값 | 설명 |
  | :--- | :--- | :--- | :--- |
  | `type` | `"click" \| "type" \| "highlight" \| "set_filter"` | 필수 | 동작 유형 (`highlight`는 클릭 없이 커서 강조만 수행) |
  | `target` | `str` | 필수 | 정적 `data-ai-target` ID, 동적 타겟(`card:/goods/5`, `card:<이름>`, `chip:<라벨>`, `option:<라벨>`), 또는 `set_filter`일 때 카테고리(`artist`/`concert`/`album`/`goods`) |
  | `text` | `str` | `""` | `type` 동작 시 입력할 문자열 (최대 100자) |
  | `filters` | `dict \| None` | `None` | `set_filter` 전용 조건 dict (`feedMode`, `q`, `reset`, `genres`, `artistGenders`, `artistTypes`, `regions`, `statuses`, `concertTypes`, `includeEnded`, `dateRange`, `forms`, `priceRange`, `excludeSoldOut`) |
  | `caption` | `str` | `""` | 가상 커서 옆에 표시할 안내 문구 (최대 30자) |
- **서버 측 안전 검증 및 자동 보정**:
  1. **기기 검증**: 현재 기기(`pc`/`mobile`)에서 존재하지 않는 타겟은 자동 제외 (예: 모바일에서 `profile-menu`/`content-refresh` 차단, PC에서 `feed-option`/`alert-close`/`mypage-back`/`mypage-logout` 차단).
  2. **민감 동작 강제 하향**: `safety == "highlight_only"` 타겟(`checkout-pay-btn`, `cart-clear-all`, `mypage-logout`)은 `click`으로 요청되어도 자동으로 `highlight`로 강제 변환.
  3. **빈 장바구니 결제 차단**: `target == "cart-checkout-btn"`이고 `cart_count == 0`이면 실행을 거부하고 오류 메시지 반환.
  4. **선행 탭 이동 자동 삽입**: `card:/goods/5` 등 특정 카테고리 상세 카드를 클릭하려는데 현재 `current_path`가 다른 탭이고 선행 `nav-goods` / `set_filter`가 누락되어 있으면 맨 앞에 `click nav-goods`를 자동 삽입.
- **반환 데이터 예시**:
  - 정상 시:
    ```json
    {
      "action": "ui_sequence",
      "await_result": true,
      "steps": [
        {"type": "click", "target": "nav-album", "caption": "앨범 탭 이동"},
        {"type": "type", "target": "search-input", "text": "검정치마", "caption": "검색어 입력"},
        {"type": "click", "target": "card:/album/12", "caption": "검정치마 201 선택"},
        {"type": "click", "target": "detail-primary-option", "caption": "음반 형태 열기"},
        {"type": "click", "target": "option:CD", "caption": "CD 선택"},
        {"type": "click", "target": "detail-qty-plus", "caption": "수량 증가"},
        {"type": "click", "target": "detail-add-cart", "caption": "장바구니 담기"}
      ],
      "message_for_ai": "사용자 화면에서 7단계 UI 조작을 실행하도록 전달했다."
    }
    ```
  - 빈 장바구니 등 차단 시:
    ```json
    {
      "error": "현재 장바구니가 비어 있어 결제 페이지로 이동할 수 없습니다..."
    }
    ```

---

### ③ `semantic_search_catalog` — 자연어 감성·분위기 시맨틱 검색
- **상태 메시지**: `"분위기에 맞는 인디 음악·공연을 찾고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 기본값 | 설명 |
  | :--- | :--- | :--- | :--- |
  | `query` | `str` | 필수 | 기분·상황·분위기·장르 자연어 키워드 (예: `"비 오는 날 잔잔한 인디"`) |
  | `categories` | `list["artists" \| "physical-albums" \| "goods" \| "concerts"] \| None` | `None` | 생략 시 전체 카테고리 검색 |
  | `size` | `int` | `5` | 반환 개수 (`1~10`) |
- **내부 동작**: 추천 엔진의 `recommender_service.semantic_search()`를 호출해 **Qdrant HNSW `text`(768d) + `rec`(128d) + 로그인 유저 취향 벡터** 하이브리드 검색을 수행합니다.
- **반환 데이터 예시**:
  ```json
  {
    "query": "비 오는 날 잔잔한 인디",
    "degraded": false,
    "items": [
      {
        "item_id": 7,
        "target_type": "ARTIST",
        "score": 0.8214,
        "reason": "'비 오는 날 잔잔한 인디' 분위기와 잘 어울리는 추천",
        "data": {"id": 7, "name": "한로로", "genres": ["INDIE_ROCK", "EMO"], "followerCount": 142}
      }
    ]
  }
  ```

---

### ④ `filter_catalog` — 백엔드 DB 구조화 조건 직접 조회
- **상태 메시지**: `"조건에 맞는 목록을 조회하고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 기본값 | 설명 |
  | :--- | :--- | :--- | :--- |
  | `category` | `"artist" \| "concert" \| "album" \| "goods"` | 필수 | 조회 대상 카테고리 |
  | `q` | `str` | `""` | 검색 키워드 (최대 50자) |
  | `date_from`, `date_to` | `str` | `""` | 공연 기간 (`YYYY-MM-DD`) |
  | `regions` | `list[str] \| None` | `None` | 공연 지역 (예: `["서울", "부산"]` → 백엔드 Enum 자동 정규화) |
  | `genres` | `list[str] \| None` | `None` | 장르 23종 (한국어/영문 자동 정규화) |
  | `statuses` | `list[str] \| None` | `None` | 공연 예매 상태 (`["판매중", "판매전"]`) |
  | `concert_types` | `list[str] \| None` | `None` | 공연 유형 (`["단독", "페스티벌"]`) |
  | `include_ended` | `bool` | `False` | 종료된 공연 포함 여부 |
  | `forms` | `list[str] \| None` | `None` | 앨범 형태(`LP`/`CD`/`카세트`) 또는 굿즈 종류 9종 |
  | `min_price`, `max_price` | `int \| None` | `None` | 가격 범위 (`0~150000`) |
  | `exclude_sold_out` | `bool` | `False` | 품절 제외 여부 |
  | `artist_genders` | `list[str] \| None` | `None` | 아티스트 성별 (`남자`/`여자`/`혼성`) |
  | `artist_types` | `list[str] \| None` | `None` | 아티스트 형태 (`솔로`/`팀`) |
  | `size` | `int` | `10` | 조회 건수 (`1~20`) |
- **반환 데이터 예시**:
  ```json
  {
    "category": "concert",
    "applied_params": {"from": "2026-12-02", "to": "2026-12-09", "region": "SEOUL"},
    "count": 3,
    "data": {
      "items": [
        {"id": 10, "title": "현대카드 Curated 110, ADOY", "startsAt": "2026-12-20T17:00:00", "saleStatus": "ON_SALE"}
      ]
    }
  }
  ```

---

### ⑤ `get_catalog_detail` — 아티스트·공연·앨범·굿즈 실시간 상세/재고 조회
- **상태 메시지**: `"상세 정보와 재고를 확인하고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 설명 |
  | :--- | :--- | :--- |
  | `category` | `"artist" \| "concert" \| "album" \| "goods"` | 상세 카테고리 |
  | `item_id` | `int` | 양의 정수 ID (`current_path` 또는 목록 조회 결과에서 추출) |
- **내부 동작**:
  - `artist`: `GET /api/catalog/artists/{id}` + `GET /api/concerts?artistId={id}` 병렬 병합
  - `album`: `GET /api/catalog/products/{id}` + 소속 `GET /api/catalog/albums/{albumId}` 병합 (순수 albumId 폴백 지원) → 옵션·재고 + 수록곡·소개·에디션(LP/CD/카세트) 모두 포함
  - `goods`: `GET /api/catalog/products/{id}` → 옵션/사이즈별 가격·재고·품절 여부
  - `concert`: `GET /api/concerts/{id}` → 회차 목록, 공연장, 좌석 등급/가격, 라인업, 유의사항
  - 이미지 URL 등 컨텍스트 낭비 필드는 `_compact_payload`로 자동 제거하고 `bio`/`description`/`tracks`는 충분히 보존.
- **반환 데이터 예시**:
  ```json
  {
    "category": "goods",
    "item_id": 5,
    "data": {
      "id": 5,
      "name": "혁오 로고 캡 차콜",
      "artistName": "혁오",
      "price": 38000,
      "soldOut": false,
      "options": [{"id": 11, "name": "FREE", "stock": 14, "soldOut": false}]
    }
  }
  ```

---

### ⑥ `get_my_activity` — 로그인 사용자의 개인 활동 실시간 조회
- **상태 메시지**: `"내 활동 정보를 확인하고 있어요"`
- **입력 인수**:
  | 인수 | 타입 | 허용값 & 백엔드 매핑 |
  | :--- | :--- | :--- |
  | `target` | `ActivityTarget` | `"follows"` (`/api/members/follows`), `"cart"` (`/api/cart`), `"collections"` (`/api/members/collections`), `"orders"` (`/api/catalog/orders`), `"bookings"` (`/api/concerts/bookings`), `"notifications"` (`/api/members/notifications`), `"following_concerts"` (`/api/concerts/following`) |
- **내부 동작**: 현재 사용자의 인증 쿠키(`AT`)를 그대로 전달해 백엔드에서 실시간 읽기 전용 조회를 수행합니다.
- **반환 데이터 예시**:
  ```json
  {
    "target": "cart",
    "label": "장바구니",
    "data": {
      "items": [
        {"productId": 5, "productName": "혁오 로고 캡 차콜", "quantity": 1, "price": 38000}
      ],
      "totalPrice": 38000
    }
  }
  ```

---

### ⑦ `update_long_term_memory` — 사용자 장기 기억 비동기 저장
- **상태 메시지**: `"새롭게 기억하는 중"`
- **입력 인수**:
  | 인수 | 타입 | 설명 |
  | :--- | :--- | :--- |
  | `information` | `str` | ① 취향·소비 성향(밴드·장르·지역 등), ② 직접 요청한 호칭·답변 스타일(`"서준원 행님"`, 짧게 답하기 등), ③ AI 판단 상 향후 모든 대화에 지속 도움이 되는 일반 정보·상황 (50자 이내) |
- **내부 동작**: `asyncio.create_task(add_user_memory(...))`로 백그라운드 저장 (응답 지연 없음). 백엔드 DB(`POST /api/members/me/chat-history`) 저장이 성공한 경우에만 Redis ZSET(`{uuid}:ltm`, 최대 50건 FIFO)에 반영.
- **반환 데이터**:
  `"장기 기억에 성공적으로 보관했습니다. 사용자가 직접 기억이나 답변 스타일 변경을 요청했다면 자연스럽게 반영하겠다고 답하고, 그렇지 않다면 저장 사실을 굳이 언급하지 말고 대화를 이어가세요."`

---

### ⑧ `control_bgm` — 브라우저 배경음악 재생/정지
- **상태 메시지**: `"BGM 제어 중"`
- **입력 인수**: `bgm_action: Literal["stop", "start"]` (곡 변경·다음 곡은 미지원)
- **반환 데이터**:
  ```json
  {"action": "start_bgm", "message_for_ai": "BGM을 재생하였다. 사용자에게 자연스럽게 안내해라."}
  ```

---

### ⑨ `web_search` — Exa AI 실시간 인터넷 검색
- **상태 메시지**: `"인터넷 검색 중"`
- **입력 인수**: `query: str`
- **내부 동작**: 한국(`KR`) 기준 최근 168시간 캐시로 최대 5개 출처를 검색해 공식 발표 위주로 요약.
- **반환 데이터**:
  ```json
  {"result": "실리카겔은 2026년 12월 단독 공연을 발표했습니다...", "confidence": "high"}
  ```

---

### ⑩ `read_previous_attachment` — 이전 대화 첨부파일 재분석
- **상태 메시지**: `"이전 첨부파일을 다시 확인하는 중"`
- **입력 인수**: `question: str`, `file_name: str = ""` (생략 시 가장 최근 첨부파일)
- **내부 동작**: Redis 대화 기록에서 일치하는 첨부파일 URI를 찾아 별도 `generate_content`(Thinking `LOW`)로 원본을 정밀 재분석.
- **반환 데이터**:
  ```json
  {"file_name": "setlist.pdf", "analysis": "3번 트랙은 'NO PAIN'입니다."}
  ```

---

### ⑪ (내부 보조) `drain_background_tasks`
- 서버 종료(`shutdown`) 시 진행 중인 장기 기억 저장 백그라운드 태스크가 유실되지 않도록 최대 5초 대기 후 안전 종료합니다.

---

## 3. PC · 모바일 화면 제어 및 보안 정책

| 항목 | PC | 모바일 | 보안/제한 정책 |
| :--- | :--- | :--- | :--- |
| **네비게이션** | 상단 헤더(`nav-home`, `nav-artist/concert/album/goods`), 우측 hover `profile-menu` → `nav-mypage/cart/alert` | 상단 로고(`nav-home`)·우측 `nav-alert`, 하단 5탭 알약 바(`nav-artist/concert/album/goods/mypage`) | 서버가 현재 기기에 없는 타겟은 즉시 차단 |
| **피드 & 필터** | `chip:추천/인기/팔로우`, `content-refresh`, `set_filter` | `feed-option` → `option:추천/인기/팔로우`, `set_filter` | `전체` 탭은 검색 시에만 표시 |
| **상세 페이지** | 앨범·굿즈: 형태(`detail-primary-option`), 옵션(`detail-option-select`), 수량(`detail-qty-plus/minus`), 보유 음반(`album-collection`), 장바구니(`detail-add-cart`, `detail-go-cart`) / 아티스트: `artist-follow` | PC와 공용 컴포넌트로 100% 동일 | **공연 상세**: 진입·정보 안내까지만 허용 (회차 선택·예매하기·`/booking/*` 조작 전면 금지) |
| **마이페이지 & 알림** | 사이드바 `mypage-menu-*` 5종, `/alert` 페이지(`alert-read-all`) | 스택 패널 `mypage-menu-*` + `mypage-back`, 알림 패널 `alert-close` + `alert-read-all` | 내부 수정·취소·탈퇴 불가, `mypage-logout`은 `highlight`만 허용 |
| **장바구니 & 결제** | `cart-select-all`, `cart-checkout-btn` (`/checkout` 진입) | PC와 동일 | `cart_count == 0`이면 `cart-checkout-btn` 서버 차단. `cart-clear-all`·`checkout-pay-btn`은 **`highlight` 전용(자동 클릭 금지)** |

---

## 4. 주요 시나리오별 파이프라인 & 실수·오류 자동 복구

### 시나리오 A. 장기 기억(호칭·취향) 저장 및 대화 초기화 후 유지
1. 사용자: `"이제부터 서준원 행님이라고 불러줘"`
2. `SYSTEM_INSTRUCTION` 규칙에 따라 말로만 답하지 않고 `update_long_term_memory("사용자를 '서준원 행님'이라고 불러야 함")` 호출 → 백엔드 DB + Redis ZSET 저장.
3. 사용자가 대화방을 초기화(단기 Redis `{uuid}:chat` 삭제) 후 `"ㅎㅇ"` 입력.
4. `build_system_instruction()`이 `<user_memory>`에 저장된 기억을 주입하고 `<user_profile>` 닉네임보다 우선 적용 → `"안녕하세요, 서준원 행님!"`으로 일관 응답.

### 시나리오 B. 다른 탭(`/album`)에 있을 때 굿즈 장바구니 담기 (탭 이동 누락 자동 복구)
1. 사용자(`/album` 페이지): `"혁오 로고 캡 차콜 장바구니에 담아줘"`
2. 1라운드: `filter_catalog(category="goods", q="혁오")` → `item_id: 5`, 재고 있음 확인.
3. 2라운드: `control_ui` 호출. 만약 모델이 `nav-goods`를 빼먹고 `card:/goods/5`부터 넣더라도, `ui_control.py`가 `current_path == "/album"`과 불일치를 감지해 **맨 앞에 `click nav-goods`를 자동 삽입**.
4. 프론트 `aiUiDriver` 실행:
   - `nav-goods` 클릭 → `search-input` 입력 후 `680ms` 대기(500ms 디바운스 확보) → `data-ai-card="/goods/5"` 정확 매칭(실패 시 토큰 매칭 폴백, 최대 `3600ms` 대기) → 상세 진입 → `detail-add-cart` 클릭.
5. 완료 보고(`status: "completed"`) 수신 후 실행 내역 기반 사실 응답.

### 시나리오 C. 깊은 생각 & 실수 시 자동 재시도 (LP 품절 → CD 전환 복구)
1. 사용자: `"검정치마 CD 2개 장바구니에 담아줘"`
2. **1차 시도 (`attempt=1`)**: 앨범 상세(`/album/12`)에 진입했으나 기본 선택된 형태가 **LP(품절)** 상태. 모델이 형태 변경 없이 `detail-qty-plus` 클릭 시도.
3. **프론트엔드 `disabled` 감지**: `aiUiDriver`가 `detail-qty-plus`의 `disabled` 상태를 확인하고 최대 `900ms` 대기 후에도 비활성화면 성공으로 오보고하지 않고 즉시 `status: "failed"` + 오류 메시지(`"현재 선택된 형태가 품절입니다. 'detail-primary-option' 클릭 → 'option:CD' 선택 후 다시 시도하세요"`)를 서버에 전송.
4. **2차 시도 (`attempt=2`, 자동 재시도)**: `conversation.py`가 `can_retry_ui=True`(`attempt < 3`)로 도구 호출을 허용하고 Thinking 모드로 원인 분석 → `control_ui([click detail-primary-option, click option:CD, click detail-qty-plus, click detail-add-cart])` 실행.
5. `aiUiDriver`가 `option:CD` 선택 후 비동기 재고 로딩이 끝나 버튼이 활성화될 때까지 대기한 뒤 수량 2개 + 장바구니 담기 완료 → `"검정치마 CD 2개를 장바구니에 담았습니다"` 응답.
6. 만약 **2회 재시도(`attempt=3`)까지 모두 실패**하면 재시도를 중단하고, 거짓 완료 보고 없이 실제 실패 사유와 수동 진행 방법을 솔직하게 안내.

### 시나리오 D. 페이지 이동 직후 `"이거 옵션 뭐 있어?"` (문맥 혼선 방지)
1. 직전까지 굿즈(`/goods/5`) 이야기를 하다가 사용자가 `/album/30`으로 이동 후 `"이거 옵션 뭐 있어?"` 질문.
2. 프론트 `chatBot.svelte.ts`가 `window.location.pathname`(`/album/30`)을 실시간 전송하고, `conversation.py`가 질문 바로 앞에 `[시스템 참고: 현재 화면=/album/30]`을 임시 부착.
3. 모델이 직전 굿즈 대화가 아니라 `/album/30`을 즉시 인식해 `get_catalog_detail(category="album", item_id=30)`을 호출하여 정확한 앨범 옵션·재고를 답변.

### 시나리오 E. 도구 타임아웃 · 백엔드 오류 · 호출 한도 초과 시 안전 처리
- **도구 타임아웃 (>15초)**: `execute_tool`이 예외를 전파하지 않고 `{"error": "도구 실행 시간이 초과되었다..."}`를 모델에 반환해 친절한 안내 유도.
- **LLM 오류 또는 15라운드 초과 (`UsageLimitExceeded`)**: 오류 발생 시 해당 턴을 Redis 단기 대화 기록에 저장하지 않아(롤백), 다음 대화 문맥이 깨지지 않음.
- **빈 장바구니에서 `"결제페이지로 넘어가줘"`**: `cart_count == 0`을 서버 `ui_control.py`가 즉시 차단하고, 보안 정책 핑계 없이 *"현재 장바구니가 비어 있어 먼저 상품을 담아야 한다"*고 정확히 안내.
