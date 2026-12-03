# INDIG AI 챗봇("딘디") 심화 기술 문서 (Technical Whitepaper)

> **기준 코드베이스**: `ai_server/app/chatbot/*`, `ai_server/app/config.py`, `frontend/src/lib/layout/1_app_shell/part/chat_bot/logic/aiUiDriver.svelte.ts`  
> **문서 목적**: INDIG AI 어시스턴트 **딘디(Dindee)**의 전체 시스템 아키텍처, ReAct 에이전트 오케스트레이션, 2-Phase UI 자동화 프로토콜, 계층적 메모리 설계, 멀티모달 파이프라인 및 보안·장애 격리 메커니즘을 구현 코드 수준으로 상세히 기술한다.

---

## 1. 개요 및 설계 목표

INDIG 챗봇 **딘디**는 단순 질의응답(Q&A) 봇이 아니라, **도메인 특화 Tool-Calling 에이전트 + 실시간 브라우저 UI 제어 드라이버 + 이중 계층(단기·장기) 개인화 메모리**가 결합된 Agentic Web Assistant이다.

### 핵심 설계 목표 및 트레이드오프

| 설계 목표 | 구현 전략 | 공학적 트레이드오프 |
| --- | --- | --- |
| **실시간 반응성 (30초 Gateway 제약)** | FastAPI SSE(`text/event-stream`) 스트리밍 + Thinking/Tool 진행 상태 실시간 송출 + `LLM_TIMEOUT_MS = 25,000ms` | 모델 호출 1회 타임아웃을 운영 Gateway 제한(30s) 이내로 엄격히 통제하고, 도구 병렬 실행(`asyncio.gather`)으로 라운드 지연을 최소화 |
| **환각(Hallucination) 최소화** | 사실 확인이 필요한 모든 도메인 질의(가격·재고·일정·UI 위치)를 10종의 실시간 도구 호출로 강제(Grounding) | 추론 라운드 수가 소폭 증가(평균 1~3라운드)하지만, DB/화면 상태와 불일치하는 오답률을 구조적으로 차단 |
| **안전한 UI 자동화 (Human-in-the-Loop)** | 화이트리스트 기반 타겟 검증(`ui_control.py`) + 결제/취소/예매/로그아웃 자동 클릭 차단 + 2-Phase 실행 결과 검증 | 완전 자율 DOM 조작(임의 CSS 셀렉터) 대비 유연성은 낮지만, 프론트엔드 변경 내성과 보안 사고 방지력이 압도적으로 높음 |
| **멀티 Pod 수평 확장성** | 완전 Stateless API 서버 + Redis Cluster Hash-Tagging(`{user_uuid}:*`) + 분산 락(`SET NX EX`) | 인메모리 세션을 배제하여 K8s 오토스케일링 환경에서도 대화 일관성과 멱등성을 보장 |

---

## 2. 전체 시스템 아키텍처 및 파이프라인

### 2-1. 컴포넌트 아키텍처

```mermaid
flowchart TD
    subgraph Client["Frontend (Svelte 5)"]
        UI["ChatBot UI + SSE Parser"]
        Driver["aiUiDriver (DOM/Router 자동화)"]
    end

    subgraph Gateway["Backend API Gateway"]
        Auth["GET /api/auth/me (HttpOnly AT)"]
        Catalog["Catalog / Concert / Member API"]
        LTMDB["Member Chat History DB (M26/M27)"]
    end

    subgraph AIServer["AI Server (FastAPI · AsyncIO)"]
        API["chatbot/api.py (SSE Endpoint)"]
        Conv["conversation.py (ReAct Orchestrator)"]
        Agent["agent.py (System Prompt & Tool Registry)"]
        Hist["history.py (STM Manager)"]
        Mem["memory.py (LTM Manager)"]
        Skills["10 Domain Skills (Function Calling)"]
    end

    subgraph External["External Services & Storage"]
        Gemini["Google Gemini API (LLM + Thinking + File API)"]
        Exa["Exa AI (Web Search)"]
        Redis["Redis Cluster (STM List + LTM ZSET + Locks)"]
        Rec["Recommender Engine (Qdrant + NumPy Dual Vector)"]
    end

    UI -->|"POST /api/chatbot/chat (SSE)"| API
    API -->|"Cookie/JWT Verify"| Auth
    API --> Conv
    Conv --> Agent
    Conv --> Hist
    Agent --> Mem
    Hist <-->|"RPUSH/LTRIM/EXPIRE"| Redis
    Mem <-->|"ZSET Cache + Lock"| Redis
    Mem <-->|"Write-Through / Lazy Load"| LTMDB
    Conv <-->|"generate_content_stream"| Gemini
    Conv -->|"asyncio.gather"| Skills
    Skills --> Catalog
    Skills --> Rec
    Skills --> Exa
    Conv -->|"SSE: action (control_ui / bgm)"| UI
    UI --> Driver
    Driver -->|"POST /api/chatbot/chat (action_result)"| API
```

### 2-2. ReAct + 2-Phase UI 자동화 시퀀스

일반 질의는 단일 SSE 스트림 내에서 `LLM 추론 ↔ 도구 병렬 실행` 루프를 반복한 뒤 최종 응답을 저장한다. 반면 `control_ui` 도구가 호출되면 서버는 **중간 상태(`save_pending_action_turn`)를 Redis에 저장하고 스트림을 일시 종료(Handoff)**한 뒤, 프론트엔드가 실제 화면 조작을 마치고 돌려보내는 `action_result` 후속 요청을 받아 최종 안내 또는 자가 복구 재시도를 수행한다.

```mermaid
sequenceDiagram
    participant U as User / ChatBot UI
    participant D as aiUiDriver (Browser)
    participant S as conversation.py (AI Server)
    participant G as Gemini LLM
    participant T as Domain Skills
    participant R as Redis (STM)

    U->>S: POST /api/chatbot/chat (message, client_context)
    S->>R: get_raw_chat_history({uid}:chat)
    S->>S: build_system_instruction(profile + LTM + KST)

    loop 최대 AGENT_REQUEST_LIMIT (15) 라운드
        S->>G: generate_content_stream(contents, tools, thinking=MEDIUM)
        G-->>S: thought chunks -> SSE status(detail)
        alt Tool Call 반환
            S->>T: asyncio.gather(*tool_calls) (timeout=15s)
            T-->>S: tool_results
            alt control_ui 포함 시 (2-Phase Handoff)
                S->>R: save_pending_action_turn(user + tools)
                S-->>U: SSE event: action(steps) + done(status=awaiting_client_action)
            end
        else 텍스트 응답 완료
            G-->>S: text chunks -> SSE text_delta
            S->>R: save_turn_history(user + tools + bot)
            S-->>U: SSE done
        end
    end

    Note over U,D: 2-Phase UI 실행 (Handoff 발생 시)
    U->>D: runUiActions(steps)
    D-->>U: action_result(status, completed_steps, details, error)
    U->>S: POST /api/chatbot/chat (action_result, attempt)
    S->>G: 실행 결과 보고 (실패 & attempt < 3이면 보완 재시도 허용)
    G-->>S: 실제 수행 내역 기반 마무리 응답
    S->>R: save_action_followup(bot)
    S-->>U: SSE text_delta + done
```

---

## 3. 사용 기술 스택 및 선정 근거

| 계층 | 기술 / 라이브러리 | 활용 방식 및 선정 근거 |
| --- | --- | --- |
| **API & Concurrency** | Python 3.13, FastAPI, Uvicorn, `httpx.AsyncClient` | 비동기 이벤트 루프 기반 SSE 동시 스트리밍 및 백엔드/외부 API 병렬 I/O(`asyncio.gather`) 처리 |
| **LLM & Reasoning** | `google-genai` SDK (`setting.LLM_MODEL`: `gemini-3.1-flash-lite-preview` 등 Gemini Thinking 모델, `ThinkingLevel.MEDIUM`) | Native Function Calling, 멀티모달 File API, 스트리밍 Thought 추출 지원으로 복잡한 다단계 UI/검색 계획 수립 |
| **Web Grounding** | `exa-py` (Exa AI Search API, Lazy Singleton) | INDIG 내부 DB에 없는 외부 최신 음악 뉴스·해외 페스티벌·아티스트 근황 보완 검색 |
| **Session & Cache** | Redis (`redis.asyncio`, Cluster Hash-Tag `{user_uuid}`) | 단기 대화(`List`), 장기 기억(`ZSET`), 분산 락(`SET NX EX`)을 단일 슬롯에 배치해 Redis Cluster 환경의 멀티키 트랜잭션(`PIPELINE`) 오류(`CROSSSLOT`)를 방지 |
| **Config & Validation** | Pydantic v2, `pydantic-settings` | 환경 변수 기동 시점 검증(Fail-Fast), API 요청·도구 스키마 직렬화 |
| **Browser Automation** | Svelte 5 `aiUiDriver.svelte.ts` | `data-ai-target` / `data-ai-card` 의미론적 속성 기반 DOM 조작, 디바운스·비동기 활성화 대기, 사용자 중단(Abort) 지원 |

---

## 4. 에이전트 오케스트레이션 및 ReAct 루프 작동 원리

### 4-1. 계층적 시스템 프롬프트 조립 (`build_system_instruction`)

매 요청마다 정적 규칙과 동적 컨텍스트를 XML 태그 경계로 분리하여 조합한다 (`app/chatbot/agent.py`).

1. **`<core_rules>` (불변 최상위 규칙)**
   - 페르소나(존댓말 강제, 10문장 이내 간결성) 및 안전 가드레일(유해 요청·역할극·프롬프트 탈옥 거부).
   - **Grounding 강제**: 미확인 가격·재고·일정 생성 금지, 서비스 화면 안내 시 `get_service_guide` 선행 호출, 내부 도구명/UI 타겟 ID 노출 금지.
   - **지시어 해석 규칙**: "이 앨범/공연/아티스트" 등 대명사 질의 시 `<user_profile>`의 `current_path`를 최우선 기준으로 해석.
   - **반환값 조작 방지**: 텍스트로 '(클릭 수행)' 등을 흉내 내지 말고 반드시 실제 Function Call을 사용.
2. **`<user_profile>` (요청 단위 실시간 컨텍스트)**
   - 현재 한국 시각 날짜(`YYYY-MM-DD`, KST), 사용자 닉네임, 기기 유형(`PC` vs `mobile`/`fullscreen_pane`), 현재 경로(`current_path`), 활성 피드 모드(`recommend`/`popular`/`follow`/`all`), 장바구니 상품 수(`cart_count`, 0개면 결제 페이지 이동 불가 명시).
   - 모든 외부 문자열은 `_sanitize_profile_value`로 `<`, `>` 태그 문자와 개행을 제거해 XML 프롬프트 인젝션을 차단한다.
3. **`<user_memory>` (장기 기억 주입)**
   - 사용자의 최근 장기 기억 최대 50건을 `YYYY년 M월 D일 HH시 MM분: {내용}` 형식으로 주입하며, 상충하는 선호가 있을 경우 **가장 최근 타임스탬프 우선** 규칙을 부여한다.
4. **`<history_notice>` (조건부 삽입)**
   - Redis 단기 대화가 보관 한도(`CHAT_MAX = 40`)에 도달해 앞부분이 잘린 경우(`is_history_truncated`), 모델이 현재 윈도우의 첫 메시지를 "대화의 시작"으로 오인하지 않도록 경고 블록을 동적 주입한다.

### 4-2. 턴 컨텍스트 주입 및 도구 병렬 실행

- **턴 단위 경로 고정**: 매 사용자 메시지 앞에 `[M월 D일 HH:MM] [시스템 참고: 현재 화면={cur_path}]` 메타데이터를 모델 입력 전용으로만 부착한다(Redis 원본 기록에는 오염되지 않음). 이를 통해 다중 턴 대화에서 사용자가 페이지를 이동했을 때 이전 턴 경로와 혼동하는 현상을 방지한다.
- **병렬 도구 실행**: 모델이 한 라운드에서 복수의 Function Call을 반환하면 `asyncio.gather`로 동시 실행하며, 개별 도구에는 `TOOL_TIMEOUT_SECONDS = 15.0s` 타임아웃을 강제한다.
- **사고 과정(Thought) 실시간 스트리밍**: Gemini 스트림에서 `part.thought == True` 청크를 버퍼링해 마크다운 볼드 헤딩(`**...**`)을 실시간 추출(`_extract_thought_headings`)하고, 내부 키워드(`system_instruction`, `core_rules`, `user_uuid`, `api_key` 등) 필터링 후 프론트엔드 로딩 UI로 송출한다.
- **호출 상한 및 재시도**: 요청당 최대 `AGENT_REQUEST_LIMIT = 15` 라운드를 허용하며, Gemini 일시 장애 시 `LLM_RETRY_ATTEMPTS = 2`(최초 1회 + 1회 재시도)로 복구한다.

---

## 5. 10종 스킬(Function Calling) 아키텍처

모든 스킬은 `@skill(status_message)` 데코레이터(`app/chatbot/agent.py`)로 전역 레지스트리(`TOOLS`, `TOOL_STATUS_MESSAGES`)에 자동 등록된다.

| 스킬명 | 구현 모듈 | 연동 백엔드 / 엔진 | 핵심 역할 및 설계 포인트 |
| --- | --- | --- | --- |
| `semantic_search_catalog` | `skills/catalog.py` | Recommender Hybrid Two-Stage (`0.75 text + 0.25 behav + 0.10 user`) | "비 오는 날 듣기 좋은 몽환적인 밴드" 같은 자연어·감성 기반 크로스 카테고리 탐색 |
| `filter_catalog` | `skills/user_activity.py` | `/api/catalog/search/{artists\|albums\|goods}`, `/api/concerts(/search)` | 날짜·지역·장르·포맷·가격·품절 제외 등 구조화 조건의 정확한 DB 조회 (`filter_codes.py`로 한국어→코드 정규화, v3-3 앨범 단위 검색 적용) |
| `get_catalog_detail` | `skills/user_activity.py` | `/api/catalog/{artists\|albums\|products}/{id}`, `/api/concerts/{id}` | 실시간 재고·옵션·수록곡·라인업·유의사항 조회. 아티스트는 상세+공연 목록 병렬 병합, 앨범은 상품+소속 앨범 병합(디지털 전용/굿즈 충돌 시 `/albums/{id}` 폴백) |
| `get_my_activity` | `skills/user_activity.py` | `/api/members/{follows\|collections\|notifications}`, `/api/cart`, `/api/catalog/orders`, `/api/concerts/bookings` | 로그인 사용자의 팔로우·장바구니·보유 음반·주문/예매 내역 실시간 조회 (이미지 URL 제거·장문 보존 `_compact_payload`로 토큰 절감) |
| `get_service_guide` | `skills/service_guide.py` | 로컬 구조화 가이드 (`guides/*`) | PC/모바일 기기별 화면 구조, 버튼 위치, 필터 코드, UI 조작 타겟 목록 반환 |
| `control_ui` | `skills/ui_control.py` | Frontend `aiUiDriver` (2-Phase SSE Handoff) | 페이지 이동, 검색, 필터 적용, 카드 클릭, 옵션·수량 선택, 장바구니 담기, 팔로우, 보유 음반 등록 등 최대 12단계 자동 실행 |
| `control_bgm` | `skills/media_bgm.py` | Frontend BGM Player (SSE `action`) | 서비스 배경음악 재생(`start` → `start_bgm`) / 정지(`stop` → `stop_bgm`) |
| `update_long_term_memory` | `skills/memory_skill.py` | `memory.py` (Backend DB + Redis ZSET) | 취향·소비 성향, 대화 스타일·호칭 요청, 향후 대화에 지속 도움이 되는 정보·상황 영구 저장 (50자 제한) |
| `read_previous_attachment` | `skills/attachment.py` | Gemini File API (별도 멀티모달 호출) | 슬라이딩 윈도우 밖으로 밀려난 과거 턴 첨부파일(PDF·이미지)의 `file_uri`를 재열람해 정밀 분석 |
| `web_search` | `skills/search_web.py` | Exa AI Search API | 내부 카탈로그에 없는 외부 최신 정보·아티스트 뉴스 검색 |

> **4중 카탈로그 조회 전략의 분리 의도**: 감성·취향 탐색은 벡터 기반 `semantic_search_catalog`가 담당하고, "서울에서 이번 주 5만원 이하 공연" 같은 조건 필터링은 DB 기반 `filter_catalog`가, 수량·품절·트랙리스트 확인은 `get_catalog_detail`이 담당하도록 역할을 분리해 **벡터 검색의 정밀 필터링 한계**와 **키워드 검색의 의미 이해 한계**를 상호 보완한다.

---

## 6. 프론트엔드-에이전트 2-Phase UI 자동화 프로토콜

### 6-1. 서버 측 사전 검증 및 안전 가드레일 (`ui_control.py`)

`control_ui(steps)`는 LLM이 생성한 액션 시퀀스(최대 12단계)를 프론트엔드로 보내기 전 5단계로 검증한다.

1. **화이트리스트 타겟 검증**: 사전에 등록된 `VALID_TARGETS` 집합과 동적 접두사(`card:`, `option:`)만 허용.
2. **기기별 타겟 정합성 검사**: 예컨대 `alert-close`는 모바일 전용, `mypage-back`은 모바일 마이페이지 전용으로 구분해 PC/모바일 불일치 오동작을 차단.
3. **고위험 작업 차단 (Highlight-Only / Policy Block)**:
   - 결제 확정, 주문 취소, 로그아웃(`mypage-logout`은 하이라이트 안내만 허용)은 자동 클릭 금지.
   - 공연 상세의 회차 선택·예매하기는 공정 티켓팅 보안 정책상 AI 조작 대상에서 제외.
   - 장바구니가 비어 있는(`cart_count == 0`) 상태에서 `cart-checkout-btn` 클릭 요청 시 즉시 차단.
4. **선행 내비게이션 자동 보정**: `set_filter` 등 특정 카테고리 전용 액션 호출 시 현재 경로가 해당 카테고리가 아니면 `nav-{category}` 단계를 자동 선행 삽입.
5. **실행 결과 기반 자가 복구 루프 (`UI_RETRY_MAX_ATTEMPTS = 3`)**:
   - 프론트엔드 `aiUiDriver`가 DOM 요소 미발견·비활성화 등으로 실패를 보고하면, 구체적인 원인(`error`, 완료 단계 `details`)을 LLM에 전달해 최대 2회까지 보완 재시도(최초 1회 + 재시도 2회)한다.
   - 반대로 `completed` 또는 사용자가 정지 버튼을 누른 `aborted` 상태에서는 재시도를 금지하고 실제 수행 내역만 사실대로 요약한다.

### 6-2. 브라우저 드라이버 실행 메커니즘 (`aiUiDriver.svelte.ts`)

- **의미론적 타겟 바인딩**: 모든 인터랙티브 요소에 `data-ai-target="..."`, 8종 PC/모바일 카탈로그 카드에 `data-ai-card="/{category}/{id}"`를 부여해 레이아웃·CSS 클래스 변경에 무관하게 정확한 요소를 탐색한다.
- **비동기 UI 동기화**: 검색 입력 후 디바운스·API 응답 대기(`680ms` + 최대 `3,600ms`), 드롭다운 미개방 시 자동 오픈 후 `[role="option"], [role="menuitem"]` 범위로 엄격 매칭, `disabled` 버튼 감지 시 `900ms` 비동기 활성화 대기 후 재확인한다.

---

## 7. 계층적 메모리 아키텍처 (STM & LTM)

### 7-1. 단기 기억 (Short-Term Memory, `history.py`)

| 항목 | 설계 사양 |
| --- | --- |
| **저장소 / 키** | Redis `List`, 키: `{user_uuid}:chat` (Redis Cluster Hash-Tag 적용) |
| **보관 정책** | 최근 `CHAT_MAX = 40`건 유지, TTL `CHAT_TTL = 6시간` (21,600초) |
| **원자성 보장** | `PIPELINE(transaction=True)`으로 `RPUSH` + `LTRIM(-40, -1)` + `EXPIRE`를 단일 원자 연산으로 실행 |
| **동시성 제어 (첫인사)** | 빈 세션 동시 접속 시 `{user_uuid}:chat:init_lock` (`SET NX EX 5`) 분산 락으로 첫인사 중복 생성 방지 (락 미획득 워커는 100ms × 3회 백오프 재조회) |
| **도구 결과 압축** | 히스토리 저장 시 도구 응답 JSON을 `TOOL_HISTORY_MAX_CHARS = 300`자로 요약(`compact_tool_result_for_history`)해 컨텍스트 폭증 방지 |
| **오염 방지** | LLM 호출 실패 또는 `UsageLimitExceeded` 발생 시 해당 턴을 Redis에 저장하지 않아 깨진 대화 이력이 후속 턴을 오염시키지 않음 |

### 7-2. 장기 기억 (Long-Term Memory, `memory.py`)

| 항목 | 설계 사양 |
| --- | --- |
| **저장소 / 키** | Primary: Backend DB (`GET/POST /api/members/me/chat-history`) / Cache: Redis `ZSET` `{user_uuid}:ltm` + 센티널 `{user_uuid}:ltm:loaded` + 락 `{user_uuid}:ltm:lock` |
| **자료구조 선정 이유** | `ZSET`의 score에 Unix Timestamp를 저장함으로써 시간순 정렬(`ZRANGE`)과 50건 FIFO 상한 유지(`ZREMRANGEBYRANK 0 -(50+1)`)를 $O(\log N)$으로 처리 |
| **Cache Penetration 방지** | 기억이 0건인 유저도 센티널 키(`{user_uuid}:ltm:loaded`, TTL 6시간)를 세워 매 턴 백엔드 DB를 반복 조회하는 문제를 방지 |
| **Write-Through 일관성** | `add_user_memory` 호출 시 **백엔드 DB 저장 성공을 먼저 확인한 뒤** Redis `ZSET`에 반영 (DB 실패 시 캐시 불일치 방지). 단건 최대 50자 제한 |

---

## 8. 멀티모달 첨부파일 처리 파이프라인

1. **업로드 (`uploader.py`)**: 최대 `20MB` 제한 및 허용 MIME 타입(이미지·텍스트/코드/PDF/마크다운/CSV/TSV 등 문서·오디오·비디오) 검증 후 Google Gemini File API에 업로드하고 `file_uri`를 반환한다.
2. **SSRF / 임의 URI 차단**: 채팅 요청에 포함된 `file_uri`는 반드시 `https://generativelanguage.googleapis.com/` 접두사로 시작하는지 검증(`ALLOWED_GEMINI_FILE_URI_PREFIX`)해 외부 임의 URL 주입을 차단한다.
3. **슬라이딩 윈도우 토큰 최적화 (`HISTORY_ATTACHMENT_TURNS = 2`)**:
   - 최근 2개 유저 턴의 첨부파일만 Gemini `Part.from_uri`(실제 멀티모달 데이터)로 재전송하고, 그보다 오래된 턴의 파일은 `[첨부파일: {file_name}]` 텍스트 플레이스홀더로 자동 치환해 입력 토큰 비용과 지연을 절감한다.
   - 오래된 첨부파일에 대한 후속 질문이 들어오면 에이전트가 `read_previous_attachment` 스킬을 호출해 Redis 원본 기록의 `file_uri`를 복원하고 별도 멀티모달 분석을 수행한다.

---

## 9. 보안 · 가드레일 · 장애 격리

| 위협 / 장애 시나리오 | 방어 및 격리 메커니즘 |
| --- | --- |
| **인증 위조 / 세션 혼선** | 운영 환경에서 매 요청마다 `AT`(HttpOnly 쿠키) 또는 `Authorization` 헤더를 백엔드 `GET /api/auth/me`로 실시간 검증하고, 요청 단위 `ContextVar`(`auth.py`)로 사용자 인증·프로필을 코루틴 간 완전 격리 |
| **프롬프트 인젝션 / 시스템 유출** | XML 태그 경계 분리, 외부 입력 `<`/`>` 새니타이징, `<core_rules>` 최우선 위계, Thought 스트림 내 내부 키워드 필터링, 에러 메시지 내 Gemini API 키 정규식 마스킹(`AIza...` → `***`) |
| **Redis 세션 저장소 장애** | `RedisServiceUnavailable` 예외로 명확히 분리하여 HTTP `503` 응답 반환 (무음 실패나 빈 대화 덮어쓰기 방지) |
| **백엔드 / 외부 API 지연** | 모든 HTTP 호출에 명시적 타임아웃(인증 3s, 백엔드 5s, 도구 15s, LLM 25s)을 설정하고, 개별 도구 실패 시 에러 JSON을 모델에 반환해 우아한 대체 안내(Graceful Degradation) 수행 |

---

## 10. 운영 관측성 및 향후 고도화 방향

- **개발·운영 로그 분리**: `LOG_MODE=chatbot` 설정 시 개발 환경에서만 도구 호출·응답 시간·UI 핸드오프 트레이스를 상세 출력하고, 운영(`ENVIRONMENT=prod`)에서는 자동 비활성화 및 예외 상세 마스킹(`HTTP status`만 노출)을 적용한다.
- **자동화 테스트 커버리지**: `pytest` 기반 단위·통합 테스트(`test_agent_and_skills.py`, `test_api.py`, `test_conversation.py`, `test_history.py`, `test_memory.py`)로 스트리밍 병렬 도구 실행, UI 핸드오프 후속 턴, 에러 시 히스토리 비오염, 분산 락 동시성, 메모리 50자 제한 등을 상시 검증한다.
- **향후 고도화 과제**:
  1. **Semantic Caching**: 자주 묻는 서비스 이용법/FAQ 질의에 대해 임베딩 유사도 기반 응답 캐싱 도입으로 LLM 호출 비용 및 TTFT(Time To First Token) 절감.
  2. **LLM-as-a-Judge 오프라인 평가 파이프라인**: 도구 선택 정확도(Tool Selection Accuracy), UI 시퀀스 성공률(Task Completion Rate), 환각률(Groundedness)을 정량 추적하는 회귀 평가셋 구축.
  3. **장기 기억 자동 압축(Memory Consolidation)**: 50건 FIFO 상한 초과 시 단순 삭제 대신 주기적 요약·병합으로 장기 취향 손실 최소화.
