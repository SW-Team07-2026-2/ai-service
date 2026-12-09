# AI Server — Chatbot & Shared Infrastructure Technical Analysis

본 문서는 `ai_server`의 챗봇 서비스(`app/chatbot/*`) 및 공용 FastAPI 서버 인프라(`app/main.py`, `app/config.py`, `app/server/*`)의 실행 코드와 설정 파일만을 분석하여 작성한 기술 명세이다.

---

## 1. 개요 및 시스템 경계

`indig-ai`(`version = "0.1.0"`)는 단일 FastAPI 프로세스 내에서 **챗봇 서비스(`/api/chatbot/*`)**와 **추천 서비스(`/api/recommender/*`)**를 함께 호스팅한다. 챗봇 서브시스템의 책임과 외부 연동 경계는 다음과 같다.

- **대화 오케스트레이션 및 LLM 추론**: Google GenAI SDK(`google-genai`)를 사용하여 Gemini 모델(`setting.LLM_MODEL`)과 다중 라운드 수동 함수 호출(Manual Tool Loop) 및 Server-Sent Events(SSE) 스트리밍을 수행한다.
- **멀티모달 파일 업로드**: 클라이언트가 전송한 첨부파일을 서버 메모리 청크 검증 후 Google Gemini File API로 직접 업로드하고, 반환된 `generativelanguage.googleapis.com` URI를 대화 컨텍스트(`types.FileData`)에 결합한다.
- **내부 및 외부 데이터 연동**:
  - **Backend Gateway(`BACKEND_URL`)**: 사용자 인증 검증(`/api/auth/me`), 장기 메모리(LTM) 영속 저장/조회(`/api/members/me/chat-history`), 카탈로그/공연/사용자 활동 조회.
  - **Redis(`REDIS_URL`)**: 단기 대화 이력 리스트(`{{{user_uuid}}}:chat`), 장기 메모리 Sorted Set 캐시(`{{{user_uuid}}}:ltm`), 분산 초기화/하이드레이션 락 관리.
  - **Exa Search API(`EXA_API_KEY`)**: 실시간 웹 검색 도구(`web_search`).
  - **내부 추천 엔진(`app.recommender.service`)**: 시맨틱 카탈로그 검색 도구(`semantic_search_catalog`)가 동일 프로세스 내 `recommender_service.semantic_search(...)`를 직접 호출한다.
- **클라이언트 UI 원격 제어**: `control_ui`, `control_bgm` 스킬이 SSE `action` 이벤트를 방출하며, `await_result=True`인 UI 시퀀스의 경우 프론트엔드 실행 결과를 후속 `POST /api/chatbot/chat` 요청의 `action_result`로 회수하여 후속 응답 또는 재시도를 수행한다.

---

## 2. 사용 기술 스택 및 빌드/배포 파이프라인

### 2.1 런타임 및 개발 의존성 (`pyproject.toml`)

- **Python**: `>=3.13`
- **테스트 러너 설정**: `pytest` (`pythonpath = ["."]`, `asyncio_mode = "auto"`)

| 분류 | 패키지 | 버전 제약 (`pyproject.toml`) | 실제 코드 사용처 |
|---|---|---|---|
| 웹 프레임워크 / ASGI | `fastapi` | `>=0.143.5` | 라우터, 의존성 주입(`Depends`), 파일 업로드, CORS |
| ASGI 서버 | `uvicorn[standard]` | `>=0.54.0` | `app.main:app` 실행 및 `uvicorn.error` 로거 |
| SSE 스트리밍 | `sse-starlette` | `>=3.5.0` | `EventSourceResponse`, `ServerSentEvent` |
| LLM / 임베딩 SDK | `google-genai` | `>=2.31.0` | `genai.Client`, `generate_content_stream`, `files.upload` |
| 웹 검색 SDK | `exa-py` | `>=2.27.0` | `AsyncExa` 기반 웹 검색(`skills/search_web.py`) |
| HTTP 클라이언트 | `httpx` | `>=0.28.1` | 공용 비동기 Backend API 클라이언트(`app/server/http.py`) |
| 인메모리 DB 클라이언트 | `redis` | `>=8.1.0` | `redis.asyncio` 클라이언트 및 파이프라인/ZSET/락 |
| 스키마 / 설정 | `pydantic`, `pydantic-settings`, `python-dotenv` | `>=2.14.1`, `>=2.16.0`, `>=1.2.4` | 요청 검증, `.env` 및 환경변수 바인딩 |
| 멀티파트 파싱 | `python-multipart` | `>=0.0.33` | `UploadFile` 파일 업로드 엔드포인트 |
| 수치 연산 | `numpy` | `>=2.5.5` | 추천 엔진 및 내장 `semantic_search_catalog` 의존 |
| 개발/테스트 | `pytest`, `pytest-asyncio` | `>=9.1.1`, `>=1.4.0` | 비동기 단위/통합 테스트 |

### 2.2 컨테이너 이미지 (`Dockerfile`)

2단계 멀티스테이지 빌드를 사용한다.

1. **Build Stage (`python:3.13-slim`)**:
   - `ghcr.io/astral-sh/uv:latest`에서 `/uv` 바이너리를 `/bin/uv`로 복사한다.
   - `UV_COMPILE_BYTECODE=1`, `UV_LINK_MODE=copy` 설정 후 `pyproject.toml`, `uv.lock` 기준으로 `uv sync --frozen --no-dev --no-install-project`를 실행해 `/app/.venv`를 생성한다.
2. **Runtime Stage (`python:3.13-slim`)**:
   - 비루트 사용자 `app`(`uid 10001`)을 생성하고 `USER 10001`로 전환한다.
   - `/app/.venv`와 `app/` 소스 디렉터리만 복사한다(`train/` 디렉터리는 이미지에 포함되지 않는다).
   - 환경 변수 `PATH="/app/.venv/bin:$PATH"`, `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`을 설정한다.
   - `EXPOSE 8000` 후 `CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]`로 기동한다.

### 2.3 CI/CD 파이프라인 (`.github/workflows/ci.yml`)

- **트리거**: `main` 브랜치 `push` 및 `pull_request`
- **`test` Job (`ubuntu-latest`)**:
  - `actions/checkout@v4` 및 `astral-sh/setup-uv@v6`로 `uv sync --frozen`을 수행한다.
  - 더미 환경 변수(`ENVIRONMENT=prod` 포함 필수 변수 일체)를 주입한 상태에서 `uv run --frozen python -c "import app.main"` 임포트 스모크 테스트만 실행하며, `pytest`는 실행하지 않는다.
- **`deploy` Job (`needs: test`, `main` push 전용)**:
  - AWS OIDC(`aws-actions/configure-aws-credentials@v4`, `ap-northeast-2`) 및 `amazon-ecr-login@v2`로 ECR 인증을 수행한다.
  - QEMU/Buildx(`docker/build-push-action@v6`)로 `linux/amd64,linux/arm64` 멀티 아키텍처 이미지를 빌드하여 `<ecr>/indig-ai:<github.sha>`로 푸시한다.
  - `SW-Team07-2026-2/manifests` 저장소(`main`)를 체크아웃하여 `services/ai/kustomization.yaml`의 `newName`/`newTag`를 `sed`로 갱신하고, `indie-ci` 계정으로 커밋/푸시(최대 3회 `git pull -q --rebase && git push -q` 재시도)한다.

---

## 3. 공용 서버 인프라 및 아키텍처

```mermaid
flowchart LR
    Client["Client (Web / Capacitor App)"] -->|"HTTPS / SSE + Cookie (AT)"| FastAPI["FastAPI (app/main.py)"]
    FastAPI --> Auth["Auth & ContextVars (app/server/auth.py)"]
    Auth -->|"GET /api/auth/me (prod)"| Backend["Backend Gateway (BACKEND_URL)"]
    FastAPI --> ChatbotAPI["Chatbot Router (/api/chatbot)"]
    FastAPI --> HealthAPI["Health Router (/health/*)"]
    ChatbotAPI --> Loop["Agent Loop (conversation.py)"]
    Loop -->|"generate_content_stream"| Gemini["Google Gemini API"]
    ChatbotAPI -->|"files.upload (max 20 MiB)"| GeminiFiles["Gemini File API"]
    Loop <-->|"List (chat) / ZSET (ltm)"| Redis["Redis (app/server/redis.py)"]
    Loop --> Skills["Skill Dispatcher (10 Tools)"]
    Skills -->|"GET / POST (LTM, Activity, Catalog)"| Backend
    Skills -->|"AsyncExa.search"| Exa["Exa Search API"]
    Skills -->|"semantic_search"| Recommender["Recommender Service (In-Process)"]
```

### 3.1 애플리케이션 초기화 및 Lifespan (`app/main.py`)

- **OpenAPI 문서 노출 제어**: `setting.is_production`이 `True`이면 `docs_url=None`, `redoc_url=None`, `openapi_url=None`으로 비활성화하고, 비프로덕션에서는 `/docs`, `/redoc`, `/openapi.json`을 연다.
- **CORS 미들웨어**: `CORSMiddleware`에 `allow_origins=setting.CORS_ORIGINS.split(",")`, `allow_credentials=True`, `allow_methods=["*"]`, `allow_headers=["*"]`를 적용한다.
- **마운트 라우터**:
  1. `app.server.api.router` (prefix 없음)
  2. `app.chatbot.api.router` (`/api/chatbot`)
  3. `app.recommender.router` (`/api/recommender`)
- **`lifespan` 실행 순서**:
  - **Startup**: `await redis.ping()` 호출 후(연결 실패 시 경고 로그만 기록하고 기동을 중단하지 않음) `await recommender_service.startup()`을 실행한다.
  - **Shutdown**:
    1. `await recommender_service.shutdown()`
    2. `await skill.drain_background_tasks()` — 비동기 장기 메모리 쓰기 등 백그라운드 태스크를 최대 `timeout=5.0`초 대기 후 잔여 태스크 취소
    3. `await http.close()` — 공용 `httpx.AsyncClient` 종료
    4. `await redis.close()` — Redis 커넥션 풀 종료

### 3.2 헬스체크 (`app/server/api.py`)

루트 경로(`/`)는 정의되어 있지 않으며, 두 개의 프로브 엔드포인트만 제공한다.

- `GET /health/liveness`: 항상 HTTP `200`, `{"status": "UP"}` 반환
- `GET /health/readiness`: `await ping()` 결과에 따라 HTTP `200` `{"status": "UP", "components": {"redis": "UP"}}` 또는 HTTP `503` `{"status": "DOWN", "components": {"redis": "DOWN"}}` 반환

### 3.3 인증, 요청 컨텍스트 및 공용 클라이언트

- **인증 및 사용자 식별 (`app/server/auth.py` — `get_user_uuid`)**:
  - 토큰 추출 우선순위: 쿠키 `AT`(`AUTH_COOKIE_NAME`) -> 쿠키 `access_token`(`LEGACY_COOKIE_NAME`) -> `Authorization: Bearer <token>` 헤더(단, `"cookie_session"` 리터럴 값은 무시).
  - **비프로덕션(`not setting.is_production`)**: 백엔드 호출 없이 `X-User-Id` 헤더 값(없으면 `"test_id"`)을 `user_uuid`로 사용한다.
  - **프로덕션(`setting.is_production`)**: 토큰 누락 시 `401`을 반환한다. 유효 토큰이 있으면 공용 클라이언트로 `GET {BACKEND_URL}/api/auth/me` (`timeout=3.0`초, `Authorization: Bearer {token}`, `Cookie: AT={token}; access_token={token}`, 선택적 `Host: BACKEND_HOST`)를 호출한다.
    - 오류 매핑: `httpx.HTTPError` -> `503`, `401/403` -> `401`, 그 외 비-200 및 JSON/ID 누락 -> `502`, `data.get("isSuccess") is False` -> `401`.
    - ID 추출 우선순위: `result.userId` -> `result.id` -> `data.userId` -> `data.id`.
    - 닉네임 추출 우선순위: `result.nickname` -> `data.nickname` -> `""`.
  - **요청 범위 `ContextVar` (5종)**: `_current_user_uuid`, `_current_user_nickname`, `_current_cookie_header`, `_current_xsrf_token`, `_current_client_context`.
  - **`build_backend_auth_headers(*, include_csrf=False, auth=None)`**: `BACKEND_HOST`가 설정되어 있으면 `Host` 헤더를 추가하고, `Cookie`와 `include_csrf=True`일 때 `X-XSRF-TOKEN` 헤더를 조립한다.
- **공용 HTTP 클라이언트 (`app/server/http.py`)**: 모듈 싱글턴 `httpx.AsyncClient(timeout=5.0)`을 사용한다. 별도 커스텀 `limits`, `base_url`, 전송 계층 재시도 정책은 설정되어 있지 않다.
- **공용 Redis 클라이언트 (`app/server/redis.py`)**: `redis.asyncio.from_url(setting.REDIS_URL, decode_responses=True, max_connections=20, retry_on_timeout=True, retry=Retry(backoff=ExponentialBackoff(), retries=3))`로 초기화된다. 모든 챗봇 키는 Redis Cluster 슬롯 코로케이션을 위해 해시 태그 `{{{user_uuid}}}` 접두사를 사용한다.

---

## 4. API 명세 및 SSE 스트리밍 프로토콜 (`app/chatbot/api.py`)

모든 `/api/chatbot/*` 엔드포인트는 `Depends(get_user_uuid)`로 인증된 `user_uuid`를 주입받는다.

### 4.1 엔드포인트 목록

| 메서드 | 경로 | 입력 | 응답 / 상태 코드 |
|---|---|---|---|
| `GET` | `/api/chatbot/chat` | Query/Body 없음 | `200` JSON (`count`, `total_count`, `has_truncated`, `messages[]`), Redis 장애 시 `503` |
| `DELETE` | `/api/chatbot/chat` | Query/Body 없음 | Redis 대화/초기화 락 키 삭제 후 초기 인사말 재생성, `200` JSON (`GET`과 동일 포맷), `503` |
| `POST` | `/api/chatbot/chat/upload` | `multipart/form-data` (`file: UploadFile`) | `200` `{"file_uri", "file_name", "media_type", "url", "name", "type"}`; `413`(20 MiB 초과), `400`(미지원 MIME), `502`(Gemini File API 오류) |
| `POST` | `/api/chatbot/chat` | `application/json` (`ChatRequest`) | `sse_starlette.sse.EventSourceResponse` (UTF-8 JSON `ServerSentEvent`) |

- **`GET/DELETE /api/chatbot/chat` 응답 구조**:
  - `count`: 사용자/봇 메시지만 카운트한 정수
  - `total_count`: `tool` 레코드를 포함한 Redis 리스트 전체 길이
  - `has_truncated`: `total_count >= 40` (`CHAT_MAX`) 여부 불리언
  - `messages[]`: `{ id, role ("user"|"bot"), text, time (KST "오전/오후 H:MM"), attachments?, actions?, action? }`

### 4.2 요청 스키마 및 검증 규칙

- **`ChatRequest`**:
  - `message: str = ""` (`max_length=110`, `CHAT_MAX_MESSAGE_LENGTH`)
  - `attachments: list[ChatAttachment] = []`
  - `client_context: ClientContext | None = None`
  - `action_result: ActionResultPayload | None = None`
- **`ChatAttachment`**:
  - `file_uri`, `file_name`, `media_type`, `url`, `name`, `type` (모두 `str | None = None`)
  - `@model_validator(mode="after")`: `file_uri` 또는 `url` 값이 비어 있지 않고 `https://generativelanguage.googleapis.com/`로 시작해야 통과한다.
- **`ClientContext`**:
  - `nickname: str | None` (`max_length=50`)
  - `current_path: str = "/"` (`max_length=200`)
  - `device: Literal["pc", "mobile"] = "pc"`
  - `chat_presentation: Literal["floating_panel", "fullscreen_pane"] | None = None`
  - `bgm_playing: bool | None = None`
  - `cart_count: int | None = None`
  - `feed_mode: Literal["recommend", "popular", "follow", "all"] | None = None`
- **`ActionResultPayload`**:
  - `status: Literal["completed", "aborted", "failed"]`
  - `completed_steps: int = 0` (`0..20`), `total_steps: int = 0` (`0..20`)
  - `details: list[str] = []`, `error: str | None` (`max_length=300`), `attempt: int = 1` (`1..3`)

### 4.3 SSE 이벤트 규격 (`conversation.py`, `api.py`)

| Event (`event:`) | 발생 시점 | Payload (`data:`) 구조 |
|---|---|---|
| `status` | 턴 시작, 모델 Thought 요약, 도구 호출 시작/종료, 도구 후 재사고 | `{"status": "thinking" \| "tool_calling", "message": "<str>", "tool"?: "<name>", "detail"?: "<str \| list[str]>"}` |
| `text_delta` | 모델의 일반 텍스트 응답 청크 수신 시 | `{"content": "<str>"}` |
| `action` | `control_bgm` 또는 `control_ui` 결과 전달 시 (`message_for_ai` 제거) | `{"action": "start_bgm" \| "stop_bgm"}` 또는 `{"action": "ui_sequence", "await_result": true, "steps": [...]}` |
| `done` | 정상 완료, 클라이언트 액션 대기, 라운드 한도 초과, 타임아웃 | `{"status": "completed" \| "awaiting_client_action" \| "limit_exceeded" \| "timeout", "code"?: "GEMINI_TIMEOUT", "detail"?: "<str>"}` |
| `error` | Redis 저장/조회 실패, LLM/런타임 예외, SSE 생성기 폴백 | `{"error": "<str>", "code"?: "REDIS_UNAVAILABLE" \| "GEMINI_<status>" \| "GEMINI_API_ERROR", "detail"?: "<str>", "status"?: <int>}` |

---

## 5. 에이전트 실행 및 도구 호출 파이프라인 (`agent.py`, `conversation.py`)

```mermaid
sequenceDiagram
    participant U as "Frontend Client"
    participant C as "conversation.py"
    participant R as "Redis (history / ltm)"
    participant G as "Gemini (LLM_MODEL)"
    participant S as "Skills (asyncio.gather)"

    U->>C: "POST /api/chatbot/chat (message / action_result)"
    C->>R: "Load {{{uid}}}:chat & {{{uid}}}:ltm"
    C->>C: "Assemble System Instruction + Contents"
    loop "Up to 15 Rounds (AGENT_REQUEST_LIMIT)"
        C->>G: "generate_content_stream (tools, thinking)"
        G-->>C: "thought -> SSE status / text -> SSE text_delta / function_call"
        alt "No function_call"
            C-->>U: "SSE action (non-awaiting) + save_turn_history"
            C-->>U: "SSE done (completed)"
        else "function_calls present"
            C->>S: "Execute single or parallel (15s timeout/tool)"
            S-->>C: "Tool results & pending_actions"
            alt "Any pending action has await_result=true"
                C-->>U: "SSE action (ui_sequence)"
                C->>R: "save_pending_action_turn (no bot text)"
                C-->>U: "SSE done (awaiting_client_action)"
            else "Continue round"
                C->>C: "Append model parts + function_response parts"
            end
        end
    end
```

### 5.1 LLM 설정 및 시스템 프롬프트 조립 (`agent.py`)

- **SDK 및 모델**: `uploader.get_genai_client()`를 통해 지연 초기화된 `genai.Client(api_key=setting.GEMINI_API_KEY)` 싱글턴을 사용하며, 모델명은 `setting.LLM_MODEL`이다.
- **`build_generate_config` 파라미터**:
  - `max_output_tokens = 4096`
  - `thinking_config = types.ThinkingConfig(thinking_level=..., include_thoughts=True)` — 기본 `constant.LLM_THINKING_LEVEL = "MEDIUM"`, 단 재시도 불가한 `action_result` 후속 턴(`is_action_followup and not can_retry_ui`)에서는 `"LOW"`로 낮춘다.
  - `tools`: 기본 `list(TOOLS.values())`, 재시도 불가한 `action_result` 후속 턴에서는 `[]`로 비활성화한다.
  - `automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)` — 수동 루프 제어.
  - `http_options = types.HttpOptions(timeout=25_000, retry_options=types.HttpRetryOptions(attempts=2))`
- **시스템 인스트럭션 동적 조립 (`build_system_instruction`)**:
  1. `SYSTEM_INSTRUCTION` (`BOT_NAME = "딘디"`): `<core_rules>`(페르소나, 존댓말, 탈옥/시스템 프롬프트 방어, 환각 금지, 내부 ID/타겟 미노출, `get_service_guide`+`control_ui` 연동 규칙, `current_path` 기반 판단, LTM 저장 트리거, `"아그라드라"`->`"v1.6"` 트리거).
  2. `<user_profile>`: 현재 KST 날짜(`YYYY-MM-DD`), `<`/`>`가 제거되고 50자로 절단된 닉네임(`get_current_user_nickname() or client_context["nickname"]`), 디바이스 및 `current_path`, `feed_mode` 레이블, `cart_count`(0이면 빈 장바구니 결제 불가 안내 포함).
  3. `<user_memory>`: `await get_user_memories(user_uuid)` 결과를 KST 타임스탬프 불릿 목록으로 삽입(비어 있으면 생략).
  4. `<history_notice>`: `len(raw_history) >= 40`일 때 `conversation.py`에서 `TRUNCATED_HISTORY_NOTICE`를 추가한다.

### 5.2 스트리밍 루프, 사고 과정 필터링 및 오류 처리 (`conversation.py`)

1. **초기 입력 가드**: `message_text`와 유효 첨부파일이 모두 비어 있고 `is_action_followup`도 거짓이면 이벤트를 방출하지 않고 즉시 종료한다.
2. **이력 및 후속 턴 결합**:
   - `action_result`가 있고 `status == "failed"`이며 `attempt < 3`(`UI_RETRY_MAX_ATTEMPTS`)이면 `can_retry_ui = True`로 설정되어 도구 호출 및 `ui_sequence` 재시도를 허용한다.
   - `raw_history_to_contents(..., allow_trailing_user=is_action_followup)`로 변환한다. 후속 턴에서 `history_contents[-1].role == "user"`이면 `_format_action_result_prompt` 텍스트를 해당 마지막 `user` `Content`의 `parts`에 추가해 Gemini의 user/model 교대 규칙을 유지한다.
3. **라운드 루프 (`round_idx = 1..15`, `AGENT_REQUEST_LIMIT = 15`)**:
   - 매 청크마다 `await is_disconnected_check()`를 확인해 연결이 끊어졌으면 루프를 중단한다.
   - `chunk.candidates[0].content.parts` 순회:
     - 모든 원본 `part`를 `model_parts`에 보존(thought 서명 및 function call 포함).
     - `part.thought and part.text`: 정규식 `_THOUGHT_HEADING_RE`로 `**제목**`을 추출하고, `_INTERNAL_LEAK_KEYWORDS`(`system_instruction`, `core_rules`, `user_memory`, `user_uuid`, `file_uri`, `api_key`)가 포함된 문자열을 걸러낸 뒤 `status(thinking)` 이벤트를 보낸다. 마크다운 볼드 헤딩이 전혀 없으면 6자 이상 첫 줄(`_extract_fallback_thought_summary`)을 사용한다.
     - `part.text and not part.thought`: `accumulated_bot_text`에 누적하고 즉시 `text_delta`로 방출한다.
     - `part.function_call`: `function_calls` 큐에 수집한다.
   - **빈 응답/Malformed 재시도**: `not function_calls`이고 `accumulated_bot_text`가 비어 있으며 `"MALFORMED"` 종료 사유이거나 `model_parts`가 비어 있으면 동일 라운드에서 1회 재시도한다(`malformed_retried = True`).
4. **도구 실행 (`execute_tool`)**:
   - 호출 전 각 도구별 `TOOL_STATUS_MESSAGES`와 인자 요약(`_format_tool_call_detail`)을 `status(tool_calling)`으로 방출한다.
   - 도구가 1개면 직접 호출, 2개 이상이면 `asyncio.gather(*tasks)`로 병렬 실행한다.
   - `agent.execute_tool`은 비동기(`inspect.iscoroutinefunction`) 도구에 `asyncio.wait_for(..., timeout=15.0)`(`TOOL_TIMEOUT_SECONDS`)을 적용하고, 동기 도구는 인라인 실행하며 타임아웃/예외를 `{"error": ...}` 딕셔너리로 변환한다.
   - 결과 중 `"action"` 키가 포함된 딕셔너리는 `message_for_ai`를 제거한 사본을 `pending_actions`에 적재한다.
5. **클라이언트 UI 액션 핸드오프**:
   - `(not is_action_followup or can_retry_ui)`이고 `pending_actions` 중 `await_result=True`인 항목이 있으면:
     1. 적재된 모든 `pending_actions`를 `action` SSE 이벤트로 방출한다.
     2. 봇 텍스트 없이 `save_pending_action_turn` 또는 `save_pending_action_followup`으로 Redis에 턴을 저장한다.
     3. `done({"status": "awaiting_client_action"})`을 방출하고 제너레이터를 즉시 종료한다.
6. **종료 및 예외 방어**:
   - 15라운드 초과 시 `UsageLimitExceeded` 처리로 안내 문구 `text_delta`와 `done({"status": "limit_exceeded"})`을 보낸다.
   - `_API_KEY_RE`(`AIza[0-9A-Za-z\-_]{20,}`)로 API 키를 마스킹(`***`)하며, 프로덕션 환경에서 HTTP 상태 코드가 있는 예외는 상세 스택 대신 `"{ExcType} (HTTP {status})"`로 치환해 노출한다. 타임아웃 계열 예외는 `done({"status": "timeout", "code": "GEMINI_TIMEOUT"})`을 보낸다.

---

## 6. 스킬(Tool) 및 온디맨드 가이드 서브시스템

### 6.1 스킬 등록 및 디스패치 (`skill.py`, `skills/__init__.py`)

- `skill(status_message)` 데코레이터는 함수를 `agent.TOOLS[func.__name__]`와 `agent.TOOL_STATUS_MESSAGES[func.__name__]`에 등록한다.
- `app/chatbot/__init__.py` 임포트 시 `skills/__init__.py`가 8개 스킬 모듈을 일괄 임포트하며, `ensure_skills_loaded()`가 폴백 로더 역할을 수행한다.
- `google-genai`의 `tools=list(TOOLS.values())`에 파이썬 함수 객체를 직접 전달해 타입 어노테이션과 시그니처로부터 함수 선언 스키마를 자동 추출한다.

### 6.2 등록 스킬 전체 명세 (총 10종)

| 스킬 함수 | 소스 파일 | 실행 방식 | 주요 파라미터 | 동작 및 호출 대상 |
|---|---|---|---|---|
| `read_previous_attachment` | `skills/attachment.py` | `async` | `question: str`, `file_name: str = ""` | Redis `raw_history`에서 최근->과거 순으로 사용자 `attachments`를 탐색(`file_name` 부분 일치 또는 공백/`_`/`-` 제거 일치, 미지정 시 가장 최근 파일). Gemini `generate_content`(`MODEL_NAME`, `ThinkingLevel.LOW`, `max_output_tokens=4096`)에 `FileData`로 재질의 |
| `semantic_search_catalog` | `skills/catalog.py` | `async` | `query: str`, `categories?: list[Literal[...]]`, `size: int = 5` | `size`를 `[1, 10]`으로 제한 후 내부 `app.recommender.service.semantic_search(...)` 직접 호출. `{"query", "degraded", "items"}` 반환 |
| `control_bgm` | `skills/media_bgm.py` | `sync` | `bgm_action: Literal["stop", "start"]` | 외부 I/O 없음. `{"action": f"{bgm_action}_bgm", "message_for_ai": ...}` 반환 (`await_result` 없이 턴 종료 시 방출) |
| `update_long_term_memory` | `skills/memory_skill.py` | `async` | `information: str` | `ContextVar`에서 `user_uuid` 및 인증 헤더를 캡처해 `asyncio.create_task(add_user_memory(...))` 백그라운드 태스크 생성 및 `_background_tasks` 세트 추적 |
| `web_search` | `skills/search_web.py` | `async` | `query: str` | `AsyncExa(setting.EXA_API_KEY)` 지연 싱글턴으로 `exa.search(..., num_results=5, type="auto", user_location="KR", max_age_hours=168, text/highlights max_characters=300)` 호출. `[0-9]` 인용 표식 제거 |
| `get_service_guide` | `skills/service_guide.py` | `sync` | `topic: GuideTopic = "overview"` | `client_context` `ContextVar`와 `guides.get_service_guide_payload(topic, ...)`를 호출해 가이드, `user_state`, 허용 `ui_targets` 및 `dynamic_targets` 문법 반환 |
| `control_ui` | `skills/ui_control.py` | `sync` | `steps: list[UiActionStep]` | 최대 12단계(`click\|type\|highlight\|set_filter`) 검증 후 `{"action": "ui_sequence", "await_result": True, "steps": [...]}` 반환 |
| `get_my_activity` | `skills/user_activity.py` | `async` | `target: Literal["follows", "cart", "collections", "orders", "bookings", "notifications", "following_concerts"]` | Backend `GET` (`/api/members/follows`, `/api/cart`, `/api/members/collections`, `/api/catalog/orders`, `/api/concerts/bookings`, `/api/members/notifications`, `/api/concerts/following`) 후 `_compact_payload` 압축 반환 |
| `get_catalog_detail` | `skills/user_activity.py` | `async` | `category: Literal["artist", "concert", "album", "goods"]`, `item_id: int` | Backend `GET`: `goods`(`/api/catalog/products/{id}`), `concert`(`/api/concerts/{id}`), `album`(`products/{id}` + `albumId` 존재 시 `albums/{albumId}` 병합), `artist`(`artists/{id}` + `concerts?artistId={id}&size=10` 병렬 조회) |
| `filter_catalog` | `skills/user_activity.py` | `async` | `category`, `q`, `date_from`, `date_to`, `regions`, `genres`, `statuses`, `concert_types`, `include_ended`, `forms`, `min_price`, `max_price`, `exclude_sold_out`, `artist_genders`, `artist_types`, `size=10` | `filter_codes.py`로 코드 정규화(`size` `1..20`, `q` 50자 제한). Backend `GET`: `/api/catalog/search/{artists\|albums\|goods}` 또는 날짜 지정 시 `/api/concerts` (미지정 시 `/api/concerts/search`, `include_ended=False`이고 날짜만 있으면 기본 `ON_SALE,SCHEDULED`) |

- **페이로드 압축 (`_compact_payload`, `skills/user_activity.py`)**: LLM 컨텍스트 폭발을 막기 위해 응답 JSON을 재귀적으로 최대 깊이 `4`, 리스트 최대 `20`개, `_SKIP_IMAGE_KEYS` 및 `data:image/` 문자열 제거, 일반 문자열 `240`자(`_LONG_TEXT_KEYS`는 `1500`자) 절단 처리한다.

### 6.3 온디맨드 가이드 및 UI 제어 검증 (`app/chatbot/guides/*`)

- **온디맨드 주입**: 서비스 매뉴얼과 UI 타겟 ID는 기본 `SYSTEM_INSTRUCTION`에 상주하지 않으며, 모델이 `get_service_guide(topic)`를 호출할 때만 필요한 토픽(`"overview" | "navigation" | "catalog" | "mypage" | "cart_booking" | "bgm_chat" | "all"`)이 반환된다.
- **정적 `UI_TARGETS` 레지스트리 (총 39개)**:
  - `navigation.py` (10개): `nav-home`, `nav-artist`, `nav-concert`, `nav-album`, `nav-goods`, `nav-mypage`, `nav-cart`, `nav-alert`, `profile-menu`(PC 전용), `bgm-toggle`
  - `catalog.py` (16개): `search-input`, `search-clear`, `filter-toggle`, `filter-reset`, `feed-option`(Mobile 전용), `content-refresh`(PC 전용), `detail-back`, `detail-share`, `artist-follow`, `album-collection`, `detail-primary-option`, `detail-option-select`, `detail-qty-minus`, `detail-qty-plus`, `detail-add-cart`, `detail-go-cart`
  - `mypage.py` (7개): `mypage-menu-account`, `mypage-menu-collection`, `mypage-menu-order`, `mypage-menu-ticket`, `mypage-menu-address`, `mypage-back`(Mobile 전용), `mypage-logout`(Mobile 전용, `highlight_only`)
  - `commerce.py` (6개): `cart-select-all`, `cart-clear-all`(`highlight_only`), `cart-checkout-btn`, `checkout-pay-btn`(`highlight_only`), `alert-read-all`, `alert-close`(Mobile 전용)
- **`control_ui` 가드 및 보정 로직 (`skills/ui_control.py`)**:
  - 동적 타겟은 `card:`, `chip:`, `option:` 접두사와 `len <= 60` 조건만 허용한다.
  - 현재 `device`(`pc`/`mobile`)에서 지원하지 않는 정적 타겟은 거부한다.
  - `safety == "highlight_only"` 타겟에 `click`이 요청되면 자동으로 `highlight`로 강등한다.
  - `cart_count == 0` 상태에서 `cart-checkout-btn` 클릭 요청 시 차단하고 에러를 반환한다.
  - `card:/<cat>/...` 형태의 카드를 클릭할 때 현재 경로가 해당 카테고리가 아니면 선행 `click nav-<cat>` 스텝을 자동 삽입한다.
  - `set_filter` 액션의 필터 페이로드는 `guides/filter_codes.py`의 별칭 매핑 테이블(`GENRE_LOOKUP` 23종, `REGION_LOOKUP` 17종, `ALBUM_FORM_LOOKUP` 3종, `GOODS_FORM_LOOKUP` 9종, 가격 범위 `0..150_000`, 날짜 정규식 `^\d{4}-\d{2}-\d{2}$` 등)로 정규화된다.

---

## 7. 상태·메모리·파일 업로드 파이프라인

### 7.1 단기 대화 이력 (`app/chatbot/history.py`)

- **Redis 키 및 자료구조**:
  - `{{{user_uuid}}}:chat`: JSON 직렬화 레코드의 Redis **List**
  - `{{{user_uuid}}}:chat:init_lock`: 콜드스타트 인사말 중복 생성 방지용 String (`SET NX EX 5`)
- **쓰기 파이프라인 (`append_chat_items`)**:
  - `user`/`bot` 레코드에 `msg-<12hex>` ID를 부여하고 단일 Redis 트랜잭션 파이프라인(`RPUSH` -> `LTRIM -40 -1` -> `EXPIRE 21600`)을 실행한다. `CHAT_MAX = 40`은 `user`, `tool`, `bot` 레코드를 모두 합산한 상한이다.
- **초기 인사말 생성 (`get_raw_chat_history`)**:
  - 리스트가 비어 있으면 `{uid}:chat:init_lock` 획득 후 재확인하여 `agent.GREETING`(3종) 중 무작위 1개를 `role="bot"`으로 삽입한다. 락 획득 실패 시 `0.1s` 간격으로 3회 폴링 후 여전히 비어 있으면 직접 삽입한다.
- **LLM 컨텍스트 복원 (`raw_history_to_contents`)**:
  - **멀티모달 윈도우링**: 최근 `HISTORY_ATTACHMENT_TURNS = 2`개의 사용자 턴에 대해서만 `types.FileData`를 유지하고, 그보다 오래된 턴의 첨부파일은 `[이전 첨부파일: <파일명>]` 텍스트 노트로 축약한다(과거 첨부 상세 내용은 `read_previous_attachment` 스킬로 재조회).
  - **도구 이력 인라인 병합**: `role="tool"` 항목은 `message_for_ai`를 제거하고 `300`자(`TOOL_HISTORY_MAX_CHARS`)로 절단해 직전 `user` `Content` 내부에 `[시스템 참고: ...]` 텍스트 `Part`로 병합한다.
  - 연속 `bot` 레코드는 하나의 `model` `Content`로 합치고, 선두의 비-일반 사용자 엔트리(초기 인사말 등) 및 후미의 비-`model` 엔트리(`allow_trailing_user=True` 제외)를 제거한다.

### 7.2 장기 메모리 (`app/chatbot/memory.py`)

- **저장 계층**: Backend DB(`/api/members/me/chat-history`)가 원본(Source of Truth)이며, Redis는 6시간 TTL의 Read/Write-Through 캐시로 동작한다.
- **Redis 키 및 자료구조**:
  - `{{{user_uuid}}}:ltm`: Redis **Sorted Set (ZSET)** (`member = {"t": timestamp, "m": text}`, `score = epoch float`, 최대 `LTM_MAX = 50`개 유지 via `ZREMRANGEBYRANK 0 -51`)
  - `{{{user_uuid}}}:ltm:loaded`: `"1"` 센티넬 키(빈 메모리 캐시 히트와 캐시 미스 구분)
  - `{{{user_uuid}}}:ltm:lock`: 스탬피드 방지 락 (`SET NX EX 5`)
- **쓰기(`add_user_memory`)**: 입력을 `50`자(`LTM_MAX_CONTENT_LENGTH`)로 절단해 `POST /api/members/me/chat-history`(`include_csrf=True`, `spokenAt` KST ISO-8601)로 전송하며, 백엔드가 `200`/`201` 및 `isSuccess != False`로 응답한 경우에만 Redis ZSET과 센티넬을 갱신한다.
- **읽기(`get_user_memories`)**: `{uid}:ltm:loaded` 존재 시 `ZRANGE 0 -1`과 TTL 연장으로 즉시 반환한다. 미스 시 분산 락(`0.15s` x 3회 폴링 대기) 하에 `GET /api/members/me/chat-history`를 조회해 최근 50건을 ZSET에 적재한다.

### 7.3 미디어 업로드 파이프라인 (`app/chatbot/uploader.py`, `app/chatbot/api.py`)

- **크기 제한 및 스트리밍 읽기**: `api.py`의 `_read_upload_with_limit`가 `file.size` 검사 후 `1 MiB`(`1024 * 1024`) 청크 단위로 읽어 `MAX_FILE_SIZE_BYTES = 20 MiB`(`20_971_520`) 초과 시 즉시 `413`을 반환하며, `uploader.py`에서도 2차 크기 검증을 수행한다.
- **MIME 결정 및 화이트리스트 (`validate_file_type`)**:
  - `content_type`이 비어 있거나 `application/octet-stream`이면 `EXTENSION_MIME_MAP`(30개 확장자)과 `mimetypes.guess_type` 순으로 추론한다.
  - 허용 prefix(`image/`, `text/`, `audio/`, `video/`) 또는 허용 정확 MIME(`application/pdf`, `application/rtf`, `application/xml`, `application/json`, `application/javascript`, `application/x-javascript`, `application/x-python-code`, `application/x-sh`, `text/csv`, `text/markdown`, `text/tab-separated-values`)에 해당하지 않으면 `400`을 반환한다.
- **저장소**: 자체 S3/GCS/백엔드 저장소 없이 `client.aio.files.upload(file=io.BytesIO(file_bytes), ...)`로 Google Gemini File API에 직접 업로드한다.

---

## 8. 설정 파라미터 및 구현상 특이사항

### 8.1 주요 환경 변수 및 하드코딩 상수 (`app/config.py`)

- **환경 변수 (`Settings`)**: `settings_customise_sources` 우선순위는 `init_settings` -> `.env` -> OS `env_settings` -> `file_secret_settings` 순이다.
  - 필수 변수: `ENVIRONMENT`(`"dev"` 또는 `"pro"` 포함 필수), `REDIS_URL`, `CORS_ORIGINS`, `BACKEND_URL`, `LLM_MODEL`, `GEMINI_API_KEY`, `EXA_API_KEY`, `QDRANT_URL`, `QDRANT_API_KEY`
  - 선택 변수: `LOG_MODE = ""` (`"chatbot"` 지정 시 비프로덕션 상세 로그 활성화), `BACKEND_HOST = ""`
- **주요 챗봇/서버 상수 (`Constants`)**:
  - 인증/백엔드: `AUTH_HTTP_TIMEOUT_SECONDS = 3.0`, `BACKEND_HTTP_TIMEOUT_SECONDS = 5.0`
  - 단기/장기 기억: `CHAT_MAX = 40`, `CHAT_MAX_MESSAGE_LENGTH = 110`, `CHAT_TTL = 21600`, `CHAT_INIT_LOCK_TTL_SECONDS = 5`, `LTM_MAX = 50`, `LTM_TTL = 21600`, `LTM_MAX_CONTENT_LENGTH = 50`, `LTM_LOCK_TTL_SECONDS = 5`
  - 에이전트/업로드: `AGENT_REQUEST_LIMIT = 15`, `UI_RETRY_MAX_ATTEMPTS = 3`, `TOOL_TIMEOUT_SECONDS = 15.0`, `TOOL_HISTORY_MAX_CHARS = 300`, `LLM_TIMEOUT_MS = 25_000`, `LLM_RETRY_ATTEMPTS = 2`, `LLM_THINKING_LEVEL = "MEDIUM"`, `MAX_FILE_SIZE_BYTES = 20_971_520`, `HISTORY_ATTACHMENT_TURNS = 2`

### 8.2 구현상 특이사항 및 제약

1. **`.env` 파일 우선순위**: `Settings.settings_customise_sources`에서 `dotenv_settings`가 OS `env_settings`보다 앞에 배치되어 있어, 컨테이너/호스트에 `.env` 파일이 존재하면 OS 환경 변수를 덮어쓴다.
2. **CI 테스트 범위**: `.github/workflows/ci.yml`의 `test` 잡은 `import app.main` 스모크 검증만 수행하며 `tests/` 디렉터리의 `pytest` 스위트를 실행하지 않는다.
3. **턴 단위 동시성 락 부재**: `history.py`의 인사말 초기화와 `memory.py`의 LTM 하이드레이션에는 Redis 분산 락(`SET NX EX 5`)이 적용되어 있으나, `POST /api/chatbot/chat` 스트리밍 요청 자체에는 사용자별 직렬화 락이 없어 동일 사용자가 동시에 복수 스트리밍 요청을 보낼 수 있다.
4. **파일 크기 안내 문구와 실제 상한 불일치**: `guides/navigation.py`의 `BGM_CHAT_GUIDE` 텍스트 문자열에는 업로드 한도가 `"최대 1MB"`로 기술되어 있으나, 실제 서버 검증 상수(`MAX_FILE_SIZE_BYTES`)는 `20 MiB`(`20_971_520`바이트)로 구현되어 있다(프론트엔드 게이트웨이 업로드 가드 1 MiB와 별개).
5. **업로드 MIME 판별 경계**: `ChatAttachment`는 `https://generativelanguage.googleapis.com/` URI 접두사만 검증하므로, 클라이언트가 `/upload`를 거쳐 발급받은 Gemini File URI만 챗봇 컨텍스트에 전달할 수 있다.
