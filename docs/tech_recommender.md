# AI Server — Recommender & Model Training Technical Analysis

본 문서는 `ai_server`의 추천 엔진(`app/recommender/*`)과 오프라인 모델 학습 스크립트(`train/indie_rec_net.py`)의 실행 코드 및 설정 파일만을 분석하여 작성한 기술 명세이다.

---

## 1. 개요 및 시스템 경계

추천 서브시스템은 인디 음악 카탈로그(`ARTIST`, `PHYSICAL_ALBUM`, `GOODS`, `CONCERT`)에 대해 다음 기능을 제공한다.

- **서빙 엔드포인트(`/api/recommender/*`)**: 개인화 추천 피드, 인기 랭킹, 아이템 유사 추천, 온보딩 유사 아티스트 탐색, 2-Stage 하이브리드 시맨틱 검색, 실시간 행동 피드백 수집.
- **내부 호출 연동**: 챗봇 스킬 `semantic_search_catalog`(`app/chatbot/skills/catalog.py`)가 동일 프로세스 내 `recommender_service.semantic_search(...)`를 직접 호출한다.
- **외부 데이터/스토리지 경계**:
  - **Backend Catalog API**: 카탈로그 메타데이터 풀/단건 동기화
  - **Backend Ingest API (`/ingest/**`)**: HMAC-SHA256 서명 기반 사용자 행동 메트릭 조회 및 사용자 취향 임베딩 백업(Read/Write-Back)
  - **Google Gemini Embedding API**: `gemini-embedding-001` 768차원 텍스트 임베딩 생성
  - **Qdrant Cloud REST API**: 듀얼 네임드 벡터(`text` 768d, `rec` 128d) 영속 저장 및 ANN 검색
  - **Redis**: 사용자 취향 상태, 후보/인기/쿼리 임베딩 캐시, 팬덤·글로벌 트렌드 ZSET, 아티스트 부스트, 멀티 파드 인덱스 버전 동기화

---

## 2. 사용 기술 스택 및 의존성

### 2.1 런타임 vs 오프라인 학습 의존성

| 구분 | 라이브러리 / 도구 | 실제 역할 |
|---|---|---|
| 런타임 수치/벡터 연산 | `numpy>=2.5.5` | L2 정규화, 768d/128d 행렬 내적(`matrix @ q`), 인서버 BPR SGD 학습, `.npz` 직렬화 |
| 임베딩 생성 | `google-genai>=2.31.0` | `client.aio.models.embed_content` (`gemini-embedding-001`, `output_dimensionality=768`) |
| 벡터 DB / HTTP 통신 | `httpx>=0.28.1` | Qdrant Cloud REST API 직접 호출(`qdrant_store.py`) 및 Backend API 호출(`app/server/http.py`) |
| 인메모리 DB | `redis>=8.1.0` | `redis.asyncio` 기반 취향·트렌드·캐시·락·버전 관리 (지수 백오프 3회 재시도) |
| 웹/검증 프레임워크 | `fastapi>=0.143.5`, `pydantic>=2.14.1` | 18개 추천/관리 라우트 및 스키마 검증 |
| 오프라인 학습 전용 | `torch` (동적 임포트) | `train/indie_rec_net.py` 내부에서만 `import torch` 수행 (`pyproject.toml` 미포함) |

- **패키징 특이사항**: `pyproject.toml`에는 `torch`, `qdrant-client`, `sentence-transformers`, `scikit-learn`, `scipy`, `faiss`, `openai`가 전혀 선언되어 있지 않다. Qdrant는 공식 Python SDK 대신 `httpx` REST 클라이언트로 직접 통신하며, `Dockerfile`은 `app/`만 복사하므로 `train/` 스크립트는 런타임 컨테이너에 포함되지 않는다.

---

## 3. 전체 아키텍처 및 런타임 생명주기 (`app/main.py`, `app/recommender/service.py`)

```mermaid
flowchart TD
    BackendCat["Backend Catalog API"] -->|"Paginated & Detail Fetch"| Sync["catalog_sync.py"]
    BackendIng["Backend Ingest API (HMAC)"] <-->|"Metrics Pull / Embedding Write-Back"| Ingest["ingest_client.py"]
    Sync -->|"embed_content (768d)"| GeminiEmb["Gemini Embedding API"]
    Sync -->|"Upsert text(768d) + rec(128d)"| Qdrant["Qdrant Cloud (REST)"]
    Trainer["trainer.py (Admin NumPy BPR)"] -->|"Update rec(128d)"| Qdrant
    Qdrant -->|"Scroll on Startup / Version Bump"| Index["In-Memory ItemIndex (NumPy)"]
    Redis["Redis (Taste / Cache / Trend / Version / Boost)"] <-->|"Read / Write / Lock"| Service["RecommenderService"]
    Index <-->|"Exact Cosine / Candidate Pool"| Service
    Qdrant <-->|"Semantic Search (2-Stage ANN)"| Service
    Service --> RecAPI["/api/recommender/*"]
    Service --> ChatbotSkill["Chatbot semantic_search_catalog"]
```

### 3.1 `startup()` / `shutdown()` 및 백그라운드 루프

- **Startup (`app/main.py` -> `recommender_service.startup()`)**:
  1. `redis.ping()` 및 `qdrant_store.ping()` 확인 후, 둘 다 정상이면 `_load_index_from_storage()`를 호출해 Qdrant의 모든 포인트를 스크롤하여 프로세스 싱글턴 `ItemIndex`에 적재하고 Redis `rec:index:version`과 동기화한다(`max(ver, 1)`).
  2. 두 개의 `asyncio.Task`를 백그라운드로 실행한다:
     - **`_writeback_loop()`**: `REC_WRITEBACK_INTERVAL_SECONDS`(`900`초)마다 `flush_dirty_user_embeddings(limit=100)`를 실행해 `rec:dirty_users` 세트의 사용자 128d 벡터를 Backend `/ingest/members/{userId}/embedding`에 비동기 백업한다.
     - **`_catalog_sync_loop(run_immediately=...)`**: 인덱스가 비어 있고 Redis/Qdrant가 정상이며 `REC_AUTO_SYNC_ON_STARTUP=True`이면 즉시 1회 실행한다. 이후 인덱스 준비 상태면 `REC_CATALOG_SYNC_INTERVAL_SECONDS`(`3600`초), 미준비 상태면 `REC_RECOVERY_RETRY_INTERVAL_SECONDS`(`30`초) 주기로 반복하며, Qdrant에서 적재를 우선 시도한 뒤 비어 있을 때만 `sync_catalog_items()`를 호출한다.
- **Shutdown**: 백그라운드 태스크 취소/대기 후 미반영 사용자 최대 `50`명을 `flush_dirty_user_embeddings(limit=50)`로 플러시하고 `qdrant_store.close_client()`를 호출한다.
- **멀티 파드 핫-리로드 (`ensure_latest_index`)**: `5.0`초(`_VERSION_CHECK_INTERVAL_SECONDS`) 레이트 리미트로 Redis `rec:index:version`을 확인하며, 원격 버전이 로컬 `idx.version`보다 크면 Qdrant로부터 전체 포인트를 다시 로드한다.

---

## 4. API 인터페이스 및 인증/가드 체계 (`api.py`, `schemas.py`)

라우터 프리픽스는 `/api/recommender`이다.

### 4.1 인증 및 가드 의존성

- **`UserUUID` (`app/server/auth.py:get_user_uuid`)**: 프로덕션(`"pro" in ENVIRONMENT`)에서는 `AT` -> `access_token` -> `Bearer` 순으로 추출한 토큰을 `GET {BACKEND_URL}/api/auth/me`(`3.0`초 타임아웃)로 검증해 `user_uuid`를 얻고, 비프로덕션에서는 `X-User-Id` 헤더(기본 `"test_id"`)를 사용한다.
- **`OptionalUserUUID`**: `get_user_uuid`를 감싸 `HTTPException` 발생 시 `None`을 반환한다.
- **`AdminGuard` (`_verify_admin`)**: `X-Admin-Secret` 헤더를 `hmac.compare_digest`로 `RECOMMENDER_ADMIN_SECRET`과 비교한다. 비밀키가 비어 있으면 프로덕션에서는 `503`, 개발 환경에서는 허용하며 불일치 시 `403`을 반환한다.
- **`ReadyGuard` (`_require_recommender_ready`)**: `redis.ping()` 실패 시 `503`, 인덱스 미준비 시 `ensure_latest_index(force=True)` 재시도 후에도 미준비면 `503`을 반환한다.

### 4.2 엔드포인트 명세 (총 18개)

| 구분 | 메서드 | 경로 | 가드 | 파라미터 / 요청 스키마 | 응답 / 상태 코드 |
|---|---|---|---|---|---|
| 상태 | `GET` | `/api/recommender/status` | 없음 | — | `status` (`"READY"`\|`"NOT_READY"`), `item_count`, `index_version`, `ingest_configured`, `last_sync_error` |
| 서빙 | `GET` | `/api/recommender/{tab}` | `Ready`, `UserUUID` | `tab: RecommendCategory`, `V2Filters`, `page>=0`, `size(1..50)` | `RecommendationPage` |
| 서빙 | `GET` | `/api/recommender/popular/{tab}` | `Ready` | `tab: RecommendCategory`, `V2Filters`, `page>=0`, `size(1..50)` | `RecommendationPage` |
| 서빙 | `GET` | `/api/recommender/similar/{target_type}/{item_id}` | `Ready`, `OptionalUserUUID` | `target_type: TargetType`, `item_id: int`, `size(1..30, def 10)` | `RecommendationPage` |
| 서빙 | `GET` | `/api/recommender/onboarding/similar` | `Ready` | `artistId?: int`, `exclude: str`, `size(1..50, def 24)` | `{"items": list[dict]}` |
| 서빙 | `POST` | `/api/recommender/semantic-search` | `Ready`, `OptionalUserUUID` | `SemanticSearchRequest` (`query 1..200`, `categories?`, `size 1..30`) | `SemanticSearchResponse` |
| 피드백 | `POST` | `/api/recommender/feedback` | `Ready`, `UserUUID` | `FeedbackRequest` (`target_type`, `target_id`, `metric_type`, `metric_value>=0`, `artist_id?`) | `202 Accepted`, `{"ok": true}` |
| 관리 | `GET` | `/api/recommender/admin/status` | `Admin` | — | 상태 + `counts_by_type`, `storage="qdrant"`, `qdrant_collection`, `scheduler_running`, KST 시각 |
| 관리 | `POST` | `/api/recommender/admin/sync` | `Admin` | — | `{"ok": true, "synced_count": int}` |
| 관리 | `POST` | `/api/recommender/admin/items/{target_type}/{item_id}/upsert` | `Admin` | `target_type`, `item_id` | `{"ok": true, "item_key": str}` (`404` 미존재 시) |
| 관리 | `DELETE` | `/api/recommender/admin/items/{target_type}/{item_id}` | `Admin` | `target_type`, `item_id` | `{"ok": true, "removed": bool, "item_key": str}` |
| 관리 | `POST` | `/api/recommender/admin/reload-artifact` | `Admin` | — | Qdrant 강제 리로드, `404` (0건 시) |
| 관리 | `POST` | `/api/recommender/admin/train` | `Admin` | Query: `epochs=20(1..100)`, `lr=0.05(0..1]`, `alpha=0.55(0..1]` | 학습 요약 JSON (`503` 실패 시) |
| 관리 | `POST` | `/api/recommender/admin/flush-writeback` | `Admin` | — | `{"ok": true, "flushed": int}` |
| 관리 | `POST` | `/api/recommender/admin/cache/clear` | `Admin` | — | `{"ok": true}` |
| 관리 | `GET` | `/api/recommender/admin/boost` | `Admin` | — | `{"items": list[ArtistBoostInfo]}` |
| 관리 | `POST` | `/api/recommender/admin/boost` | `Admin` | Body: `ArtistBoostRequest` (`weight (0,1]`, `duration_seconds 60..7776000`) | `ArtistBoostInfo` (`400` 검증 오류 시) |
| 관리 | `DELETE` | `/api/recommender/admin/boost/{artist_id}` | `Admin` | `artist_id: int` | `{"ok": true, "removed": bool, "artist_id": int}` |

- **`V2Filters` 쿼리 검증 (`_extract_v2_filters`)**: CSV 파라미터(`genre`, `gender`, `composition`, `format`, `category`, `saleStatus`, `type`, `region`)를 대문자 중복 제거 리스트로 파싱하며, `maxPrice < 150_000`이면서 `minPrice > maxPrice`이면 HTTP `400`을 반환한다.
- **핵심 Enum (`schemas.py`)**:
  - `RecommendCategory`: `"artists" | "physical-albums" | "goods" | "concerts"`
  - `TargetType`: `"ARTIST" | "ALBUM" | "TRACK" | "PHYSICAL_ALBUM" | "GOODS" | "CONCERT"`
  - `MetricType` (17종): `DETAIL_VIEW`, `DWELL`, `PREVIEW_PLAY`, `SEARCH_CLICK`, `RECOMMEND_CLICK`, `SHARE`, `EXTERNAL_LINK_CLICK`, `CART_ADD`, `CART_REMOVE`, `SEARCH`, `FOLLOW`, `UNFOLLOW`, `PURCHASE`, `BOOKING`, `BOUNCE`, `SKIP`, `DISLIKE`
  - `ReasonType` (8종): `TASTE_MATCH`, `FAVORITE_ARTIST`, `FANDOM_TREND`, `GLOBAL_HOT`, `FRESH_RELEASE`, `CONTEXT_BOOST`, `EXPLORATION`, `SEMANTIC_MATCH`

---

## 5. 카탈로그 수집·동기화 및 벡터/캐시 저장소 파이프라인

```mermaid
flowchart LR
    FetchList["5 Paginated List APIs"] --> FetchDet["Detail APIs (Semaphore 8)"]
    FetchDet --> BuildDocs["Build ItemRecord & text_doc"]
    BuildDocs --> HashCheck{"sha256[:16] == old.embed_hash?"}
    HashCheck -->|"Yes"| Reuse["Reuse text_vector & rec_vector"]
    HashCheck -->|"No"| Embed["embed_texts (batch 32) + project_text_to_rec"]
    Reuse --> Rebuild["Rebuild ItemIndex + Stale Diff"]
    Embed --> Rebuild
    Rebuild --> QdrantUp["Qdrant Upsert (100/batch) & Delete Stale"]
    QdrantUp --> Bump["INCR rec:index:version + Trends + Cache Clear"]
```

### 5.1 카탈로그 동기화 (`app/recommender/catalog_sync.py`)

- **일괄 수집 (`fetch_all_catalog_records`)**:
  1. 공용 `get_backend_client()`로 5개 페이지네이션 엔드포인트(`/api/catalog/artists`, `/api/catalog/albums`, `/api/catalog/physical-albums`, `/api/catalog/goods`, `/api/concerts`, `size=50`)를 병렬 수집한다.
  2. `asyncio.Semaphore(8)` 제한 하에 `/api/catalog/albums/{id}`와 `/api/catalog/artists/{id}` 상세 정보를 병렬 보강한다.
  3. 레코드 매핑:
     - `ARTIST:{id}`: `gender`, `composition`, `popularity_prior = float(followerCount or 0)`
     - `PHYSICAL_ALBUM:{id}`: 부모 앨범 메타와 최대 4개 형제 `physicalAlbums`를 `payload["albumMeta"]`에 포함, `is_active = not bool(soldOut)`
     - **디지털 전용 앨범**: 어떤 피지컬 음반에도 참조되지 않은 앨범은 `PHYSICAL_ALBUM:album-{alb_id}` 키(`target_type="PHYSICAL_ALBUM"`, `payload["isDigitalOnly"]=True`, `is_active=True`)로 인덱싱한다.
     - `GOODS:{id}`: 아티스트 장르 상속, `is_active = not bool(soldOut)`
     - `CONCERT:{id}`: 라인업 아티스트, `venue.region`, `is_active = (saleStatus.upper() != "CLOSED")`, `released_at = startsAt`
- **증분 임베딩 (`sync_catalog_to_index`)**: `sha256(text_doc.strip())[:16]` 해시가 기존 `ItemIndex` 메타데이터와 일치하면 기존 `text_vector`/`rec_vector`를 재사용하고, 신규·변경 문서만 Gemini 임베딩 API를 호출한다. 사라진 키(`stale_keys`)는 Qdrant에서 삭제한 뒤 `rec:index:version`을 증가시키고, 최근 14일 글로벌 트렌드 부트스트랩 및 인기 캐시 초기화를 수행한다.
- **단건 업서트 (`upsert_single_item_from_backend`)**: `ARTIST`(`/api/catalog/artists/{id}`), `PHYSICAL_ALBUM`/`GOODS`(`/api/catalog/products/{id}` 및 앨범 보강), `CONCERT`(`/api/concerts/{id}`)를 단건 조회해 인덱스와 Qdrant를 갱신한다.

### 5.2 행동 메트릭 수집 및 HMAC 서명 (`app/recommender/ingest_client.py`)

`INGEST_MEMBER_KEY_ID`와 `INGEST_MEMBER_SECRET`이 모두 설정된 경우에만 활성화된다.

- **HMAC-SHA256 서명 (`build_ingest_headers`)**:
  - 정규 문자열: `"{METHOD}\n{path_with_query}\n{timestamp}\n{nonce}\n{sha256(body_bytes).hexdigest()}"`
  - 헤더 4종: `X-Ingest-Key-Id`, `X-Ingest-Timestamp` (epoch초), `X-Ingest-Nonce` (`uuid4().hex`), `X-Ingest-Signature` (Base64 인코딩). 일반 `/api/**` 호출과 달리 `Host` 헤더는 첨부하지 않는다.
- **엔드포인트**:
  - `GET /ingest/metrics?from=...&to=...&limit=1..1000` (커서 기반 `nextCursor`/`hasNext`, 기본 180일, `max_pages=100`, 트렌드 부트스트랩 시 `20`)
  - `GET /ingest/members/{userId}/metrics?limit=100`
  - `GET /ingest/members/{userId}/embedding` / `PUT /ingest/members/{userId}/embedding`
- **HTTP 재시도 부재**: `catalog_sync.py`, `ingest_client.py`, `qdrant_store.py` 모두 HTTP 전송 계층 재시도/백오프 로직이 없다(오직 `app/server/redis.py`만 지수 백오프 3회 재시도를 구성한다).

### 5.3 Qdrant, 인메모리 인덱스 및 Redis 스키마

- **Qdrant (`app/recommender/qdrant_store.py`)**:
  - 전용 `httpx.AsyncClient(timeout=10.0, max_connections=20, max_keepalive_connections=10)`, `api-key` 헤더 인증.
  - 컬렉션명: `QDRANT_COLLECTION` (기본 `"indig_items"`), 404 시 `PUT /collections/{col}`로 자동 생성.
  - 네임드 벡터: `"text"`(`size=768`, `Cosine`), `"rec"`(`size=128`, `Cosine`).
  - 포인트 ID: `uuid.uuid5(uuid.NAMESPACE_URL, f"indig:item:{item_key}")`.
  - 페이로드 인덱스 14개(`keyword` 11종, `integer` `artist_ids`/`price`, `bool` `is_active`) 및 페이로드 키 23개 저장. 배치 업서트 `100`건, 삭제 `200`건, 스크롤 `200`건(최대 `500`페이지).
- **인메모리 `ItemIndex` (`app/recommender/index.py`)**: `_text_matrix (N, 768)`과 `_rec_matrix (N, 128)` `float32` 행렬을 보관하고 브루트포스 행렬 내적 코사인 유사도 검색을 수행한다. 디스크 `.npz`/`metadata.json` 및 Redis Base64-zlib 스냅샷 메서드가 구현되어 있으나, 실제 서비스 코드(`service.py`)는 Qdrant만 영속 저장소로 사용한다.
- **Redis 키 전체 목록 (`store.py`, `embedding.py`)**:

| Redis 키 패턴 | 자료구조 | TTL | 용도 |
|---|---|---|---|
| `{{{uid}}}:rec:taste` | String (JSON) | `86400s` (24h) | `UserTasteState` 저장 |
| `rec:dirty_users` | Set | 없음 | Backend Write-Back 대기 사용자 UUID |
| `{{{uid}}}:rec:cand:v<ver>:<cat>` | String (JSON) | `120s` (2m) | 사용자별·버전별·카테고리별 추천 후보 풀 캐시 |
| `{{{uid}}}:rec:cand:<cat>:lock` | String (`"1"`) | `5s` | 캐시 스탬피드 방지 락 (`NX`) |
| `rec:popular:<cat>` | String (JSON) | `30s` | 카테고리별 인기 랭킹 캐시 |
| `rec:trend:fan_of:<artist_id>` | ZSET | `86400s` (24h) | 아티스트 팬덤 기반 아이템 트렌드 점수(양/음수 델타) |
| `rec:trend:global:<cat>` | ZSET | `86400s` (24h) | 카테고리 글로벌 트렌드 점수(양수 델타만 누적) |
| `rec:index:version` | String (Int) | 없음 | `INCR` 기반 클러스터 인덱스 버전 |
| `rec:boost:artists` | String (JSON) | `max_remaining+60s` | 운영자 아티스트 부스트 맵 |
| `rec:qemb:<sha256[:16]>` | String (JSON) | `1800s` (30m) | 정규화된 검색 쿼리 768d 임베딩 캐시 |

---

## 6. 임베딩, 텍스트 템플릿 및 사용자 취향(Taste) 파이프라인

### 6.1 임베딩 생성 및 차원 투영 (`app/recommender/embedding.py`)

- **모델 및 정규화**: `gemini-embedding-001` (`output_dimensionality=768`), 배치 크기 `32`. 빈 문자열은 `"인디 음악"`으로 대체하며 출력은 `float32` L2 정규화(`norm > 1e-12`)를 거친다. `embed_query`는 공백 정규화 및 소문자화 후 `rec:qemb:*`에 30분 캐싱한다.
- **한국어 태그 확장 및 문서 템플릿**: 7종의 도메인 코드 매핑 테이블(`GENRE` 23, `MOOD` 12, `TEMPO` 4, `EMOTION` 13, `STYLE` 12, `GENDER` 3, `COMPOSITION` 2)을 사용해 `CODE(한글 키워드)` 형태로 확장한다.
  - `build_artist_doc`: 기본 정보 + 최신순 최대 4개 앨범의 트랙/태그 요약(가장 최신 앨범 태그는 상단에 `최근 주력 스타일`로 중복 강조).
  - `build_physical_album_doc`: 포맷, 아티스트, 앨범/트랙 확장 태그, 최대 12개 트랙명, 설명.
  - `build_goods_doc`: 굿즈 카테고리, 아티스트 및 아티스트 장르, 설명.
  - `build_concert_doc`: 공연 유형, 출연진, 공연/아티스트 장르, 공연장, 소개.
- **768d -> 128d 투영 (`project_text_to_rec`)**:
  - `projector` 가중치(`w1, b1, w2, b2`, 선택적 `ln_w, ln_b`)가 존재하면 NumPy 순전파(`Linear -> LayerNorm -> ReLU -> Linear -> L2Norm`)를 수행한다.
  - `projector`가 `None`이면 앞 128차원만 절단(`arr[:, :128]`)하여 L2 정규화하는 폴백을 사용한다.

### 6.2 사용자 취향 모델링 (`app/recommender/taste.py`)

- **상호작용 가중치 (`METRIC_WEIGHTS`)**:
  - 양수: `DETAIL_VIEW` (`1.0`), `PREVIEW_PLAY` (`1.5`), `RECOMMEND_CLICK` / `SEARCH` / `EXTERNAL_LINK_CLICK` (`2.0`), `DWELL` (`2.5`, 단 `metric_value >= 30000.0`ms면 `3.0`으로 상향), `SEARCH_CLICK` (`2.5`), `SHARE` (`3.0`), `CART_ADD` (`3.5`), `FOLLOW` (`4.5`), `PURCHASE` / `BOOKING` (`5.0`).
  - 음수: `CART_REMOVE` (`-1.0`), `SKIP` (`-1.5`), `BOUNCE` (`-2.0`, `DWELL`에서 `0 < metric_value < 3000.0`ms도 `BOUNCE`로 치환), `UNFOLLOW` (`-4.0`), `DISLIKE` (`-5.0`).
- **시간 감쇠 (`scoring.time_decay_factor`)**: 반감기 72시간 지수 감쇠를 적용한다 (`updated_at <= 0`이면 `1.0`).
  $$\text{decay} = 0.5^{\max\left(0,\; \frac{t_{\text{now}} - t_{\text{updated}}}{3600}\right) / 72.0}$$
- **온라인 피드백 벡터 업데이트 (`apply_feedback_to_user`)**:
  - `artist_affinity`와 `genre_affinity`에 `decay`를 곱하고 절대값 `<= 0.05`인 항목은 프루닝한다.
  - 학습률 `lr`은 양수 피드백 `0.25`, 음수 피드백 `0.15`를 사용하며 아이템 128d 벡터 $v_{\text{item}}$에 대해 다음과 같이 갱신한다(콜드스타트 시 양수는 $v_{\text{item}}$, 음수는 $-0.3\,v_{\text{item}}$의 L2 정규화):
    $$u' = \text{L2Norm}\left(u \cdot \text{decay} + \text{lr} \cdot \frac{\text{weight}}{5.0} \cdot v_{\text{item}}\right)$$
  - `artist_affinity`(`+weight`), `genre_affinity`(`+0.5 * weight`), `preferred_regions`(`+1.0` if `weight > 0`), `revisit_counts`, `purchased_items`/`disliked_items`(각 최근 100개 상한)를 갱신하고 Redis 저장 시 `mark_dirty=True`로 표시한다.
  - `CACHE_INVALIDATING_METRICS`(`DETAIL_VIEW`, `DWELL`, `CART_ADD`, `FOLLOW`, `UNFOLLOW`, `PURCHASE`, `BOOKING`, `DISLIKE`, `BOUNCE`)에 해당하면 4개 카테고리 후보 캐시를 모두 무효화한다.
- **4단계 취향 로드 및 동기화 체인 (`load_or_init_user_taste`)**:
  1. Redis `{uid}:rec:taste` 조회 -> `ingest` 활성 상태이고 마지막 동기화 후 `15.0`초(`METRICS_REFRESH_INTERVAL_SECONDS`) 경과 시 `/ingest/members/{uid}/metrics`로 재계산(`impression_counts`, `seen_fresh_items`, 기존 `disliked_items`는 보존).
  2. Backend 백업(`/ingest/members/{uid}/embedding`) 조회 -> 최신이면 Redis 캐싱(`mark_dirty=False`), 오래됐으면 메트릭 재동기화.
  3. Backend 메트릭(`/ingest/members/{uid}/metrics?limit=100`)으로 초기 취향 구축(`rebuild_taste_from_metrics`, 시간 감쇠 없는 선형 합산 후 L2 정규화, 최근 200개 `metricId` 중복 제거) 후 `mark_dirty=True`.
  4. 모두 없으면 빈 `UserTasteState`(`vector=[]`) 콜드스타트 상태로 시작한다.

---

## 7. 후보 검색, 스코어링 및 리랭킹 파이프라인 (`service.py`, `scoring.py`)

### 7.1 (A) 개인화 추천 (`GET /api/recommender/{tab}`)

- **캐시 및 락**: 필터가 없을 때 `{uid}:rec:cand:v<ver>:<cat>`(`120`초 TTL)를 우선 조회하며, 미스 시 `5`초 NX 락을 획득한다(락 경합 대기자는 `0.08`초 x 3회 폴링).
- **후보 풀 생성 (`asyncio.to_thread` 내 인메모리 `ItemIndex` 연산)**:
  - 필터 있음: 해당 `target_type`, 비-`disliked`, `matches_filters`를 만족하는 전체 레코드.
  - 필터 없음: (1) `idx.search(state.vector, top_k=50)`, (2) 상위 5개 호감 아티스트 아이템, (3) 팬덤 트렌드 상위 15 + 글로벌 트렌드 상위 15, (4) 페이지네이션 완전성을 위한 해당 `target_type` 전체 레코드의 합집합.
  - `disliked_items` 및 기구매 `CONCERT` 아이템은 하드 필터로 제외한다.
- **9항 선형 스코어링 수식 (`score_personalized_candidates`)**:
  $$S = 0.45\,s_{\text{taste}} + 0.20\,s_{\text{artist\_aligned}} + 0.15\,s_{\text{fandom\_lift}} + 0.10\,s_{\text{global\_hot}} + 0.10\,s_{\text{fresh}} + s_{\text{context}} + s_{\text{fatigue/sticky}} + s_{\text{boost}} + p_{\text{inactive}}$$
  - $s_{\text{taste}} = v_{\text{rec}} \cdot u_{\text{vec}}$ (콜드스타트 시 `0.0`)
  - $s_{\text{artist\_aligned}} = s_{\text{artist\_aff}} \cdot (0.4 + 0.6 \cdot \text{genre\_match\_ratio})$ (아티스트 호감도 최대 정규화 $\times$ 장르 정렬도, 장르 데이터 없으면 `0.5`)
  - $s_{\text{fandom\_lift}}$ (상위 3개 아티스트 팬덤 ZSET 합산): 음수면 $\max(-1.0,\; \text{raw\_fan}/(|\text{raw\_fan}| + 3.0))$, 양수면 $\min(1.0,\; \text{raw\_fan}/(\max(0,\text{raw\_glob}) + 1.0))$
  - $s_{\text{global\_hot}} = \min(1.0,\; \max(0, \text{raw\_glob}) / \max_{\text{pos}} \text{glob})$
  - $s_{\text{fresh}}$: `-30.0 <= age_days <= 7.0`이고 `seen_fresh_items`에 없으면 `1.0`, 아니면 `0.0`
  - $s_{\text{context}}$ (KST 기준): 심야(`>= 23시` 또는 `< 4시`)에 `{CALM, DREAMY, DARK, WARM}` 또는 `PHYSICAL_ALBUM` `+0.08`; 주말(`금/토/일`)에 `CONCERT` 또는 `{ENERGETIC, BRIGHT, GROOVY}` `+0.08`; 선호 지역 매칭 시 $+\min(0.10,\; 0.04 \cdot \ln(1 + \text{reg\_score}))$
  - $s_{\text{fatigue/sticky}}$: 재방문(`revisits >= 1`) 시 $+\min(0.35,\; 0.10 \cdot \ln(1 + \text{revisits}))$, 재방문 없이 노출 `>= 2`회 시 $-\min(0.60,\; 0.18 \cdot (\text{impressions} - 1))$
  - $s_{\text{boost}}$: 활성(`is_active`) 아이템의 아티스트별 운영자 부스트 최대값
  - $p_{\text{inactive}}$: 비활성 아이템(`not is_active`)이면 `-0.80`
- **리랭킹, 다양성 및 사유 선택**:
  - `PHYSICAL_ALBUM`은 `albumId`당 최고 점수 에디션 1개만 남기는 `deduplicate_album_entries`를 거친다.
  - `page == 0` 요청 시 재방문(`sticky`) 아이템을 선두에 두고 비-스티키 점수에 `uniform(-0.12, 0.12)` 지터를 더해 재정렬한 뒤, 아티스트당 페이지 상한(`2`개, 스티키는 `3`개)을 적용(초과분은 후미 배치)하고, `global_hot >= 0.4` 및 `fandom_lift >= -0.1` 조건을 만족하는 아이템을 슬롯 `(4, 11)`에 `reason_type="GLOBAL_HOT"`으로 주입한다.
  - `pick_reason`은 `0.20*s_artist_aligned`, `0.15*max(0, s_fandom)`, `0.10*s_fresh`, `0.10*s_global`, `0.45*max(0, s_taste)` 중 최댓값에 대응하는 `ReasonType`을 선택한다.
  - 서빙 후 `impression_counts`와 `seen_fresh_items`(최근 200개)를 Redis에 비더티(`mark_dirty=False`) 갱신한다.

### 7.2 (B) 인기 / (C) 유사 / (D) 온보딩 / (E) 하이브리드 시맨틱 검색

- **(B) 인기 랭킹 (`GET /api/recommender/popular/{tab}`, 필터 미지정 시 30s 캐시)**:
  $$S_{\text{pop}} = 0.60 \cdot \frac{\text{trend}}{\max\text{trend}} + 0.30 \cdot \frac{\ln(1+\text{prior})}{\ln(1+\max\text{prior})} + 0.10 \cdot \mathbb{I}[\text{fresh}] + s_{\text{boost}} - (0.50 \text{ if inactive})$$
  이후 앨범 중복 제거 및 아티스트당 최대 `2`개 다양성 캡을 적용한다.
- **(C) Item-to-Item 유사 추천 (`GET /api/recommender/similar/{target_type}/{item_id}`)**:
  인메모리 128d `idx.search(anchor_vec, top_k=max(size*3, 30))` 후보에 대해 공동 팬덤 트렌드 `s_co`, 장르(`0.6`)+무드(`0.4`) 겹침 `s_overlap`, 아티스트 성별(`0.5`)+구성(`0.5`) 일치도 `s_artist_attr`, 동일 아티스트 보너스(`0.15`, `ARTIST` 제외), 로그인 사용자 취향(`0.15 * (v_rec · u_vec)`, `GOODS` 제외)을 조합한다.
  - `ARTIST`: $0.45\,\text{sim} + 0.25\,s_{\text{co}} + 0.15\,s_{\text{overlap}} + 0.15\,s_{\text{artist\_attr}} + s_{\text{user}}$
  - `GOODS`: $0.65\,\text{sim} + 0.35\,s_{\text{co}} + \text{same\_artist\_bonus}$
  - 그 외: $0.55\,\text{sim} + 0.30\,s_{\text{co}} + 0.15\,s_{\text{overlap}} + \text{same\_artist\_bonus} + s_{\text{user}}$
- **(D) 온보딩 유사 아티스트 (`GET /api/recommender/onboarding/similar`)**: `artistId`가 없으면 `popularity_prior` 내림차순, 지정되면 `0.80 * sim + 0.20 * artist_attribute_similarity`로 순위화한다.
- **(E) 하이브리드 시맨틱 검색 (`POST /api/recommender/semantic-search`)**:
  1. `embed_query`로 768d 쿼리 벡터를 얻는다(임베딩 API 장애 시 토큰 부분 문자열 매칭 `keyword_fallback_search` 수행 후 `degraded=True` 반환).
  2. **Stage 1 (Text ANN)**: Qdrant `"text"` 벡터 검색(`top_k=max(size*3, 30)`, 비어 있으면 인메모리 `idx.search_text` 폴백).
  3. **Stage 2 (Behavior Expansion)**: 상위 5개 텍스트 히트의 `rec` 벡터 평균(L2 정규화 `cluster_center`)으로 Qdrant `"rec"` 벡터 확장 검색(인메모리 `idx.search` 폴백).
  4. **Stage 3 (Fusion)**: 두 단계 결과의 합집합에 대해 결합 점수를 계산한다.
     $$S_{\text{sem}} = 0.75\,s_{\text{text}} + 0.25\,s_{\text{behav}} + (0.10 \cdot v_{\text{rec}} \cdot u_{\text{vec}} \text{ if logged in})$$
- **필터 규칙 (`scoring.matches_filters`)**: 같은 필터 칩 내 값은 OR, 서로 다른 필터 칩 간은 AND로 평가한다. `excludeSoldOut=True` 시 음반/굿즈에서 `isDigitalOnly` 항목도 제외하며, `maxPrice >= 150_000`이면 가격 상한 필터를 해제한다.

---

## 8. 모델 학습 파이프라인 (`app/recommender/trainer.py`, `train/indie_rec_net.py`)

### 8.1 온라인 인서버 NumPy BPR SGD (`trainer.py`, `POST /api/recommender/admin/train`)

- **실행 트리거**: 자동 스케줄 없이 운영자 API 호출로만 온디맨드 실행한다.
- **학습 데이터 구축**:
  - 최근 180일 `/ingest/metrics`(최대 `100`페이지 x `1000`건)를 조회하여 `resolve_metric_weight` 순합산이 양수인 아이템은 긍정(최신 순), 음수인 아이템은 `hard_negs`로 분류한다.
  - 긍정이 2개 이상인 사용자는 마지막 긍정 아이템을 Leave-One-Out 평가셋으로 분리한다. 각 학습 긍정 샘플마다 `pos_strength = min(2.5, 1.0 + log1p(score) * 0.45)`와 최대 2개의 Hard Negative(`2.0 * pos_strength`) 및 최대 3개의 미관측 Negative(`pos_strength`) 트리플을 생성한다.
  - 실측 사용자 `< 2`명(`_MIN_REAL_USERS`) 또는 트리플 `< 10`개(`_MIN_REAL_TRIPLES`)이면 주 장르/동일 아티스트 기반 합성 데이터(`synthetic_fallback`)로 폴백한다.
- **순수 NumPy SGD 수식 (`train_numpy_bpr`, 기본 `epochs=20`, `lr=0.05`, `reg=1e-4`, `alpha=0.55`)**:
  $$\Delta = u_v \cdot (p_v - n_v), \quad \text{step} = \text{lr} \cdot w_{\text{neg}} \cdot \sigma(-\Delta)$$
  $$u_v \leftarrow u_v + \text{step}\,(p_v - n_v) - \text{lr}\cdot\text{reg}\cdot u_v$$
  $$p_v \leftarrow p_v + \text{step}\,u_v - \text{lr}\cdot\text{reg}\cdot p_v, \qquad n_v \leftarrow n_v - \text{step}\,u_v - \text{lr}\cdot\text{reg}\cdot n_v$$
- **결과 반영**: `final_rec = l2_normalize(alpha * text_proj + (1 - alpha) * l2_normalize(behav_vecs))`로 최종 아이템 벡터를 합성하고 `hit_rate_at_10`, `ndcg_at_10` 평가 후 로컬 `ItemIndex` 교체, Qdrant 업서트 및 `rec:index:version` 증가로 전체 파드에 핫-리로드한다.

### 8.2 오프라인 PyTorch 모델 (`train/indie_rec_net.py`)

- **신경망 구조 (`IndieRecNet(nn.Module)`)**:
  - 텍스트 투영 MLP: `Linear(text_dim, 256) -> LayerNorm(256) -> ReLU -> Dropout(0.2) -> Linear(256, 128) -> L2Norm`
  - 협업 임베딩: `item_behavior: Embedding(num_items, 128)`, `user_embedding: Embedding(num_users, 128)` (표준편차 `0.05` 정규분포 초기화)
  - 융합 계수: 학습 가능 파라미터 `alpha_logit` ($\alpha = \sigma(\text{alpha\_logit})$)
  - 아이템 최종 벡터: $\text{L2Norm}(\alpha \cdot \text{project\_text}(t_i) + (1 - \alpha) \cdot \text{L2Norm}(b_i))$
- **손실 및 학습 설정**: Weighted BPR Loss `(-F.logsigmoid(pos_score - neg_score) * w).mean()` (하드 네거티브 `hard_neg_weight=2.5`), `AdamW(lr=1e-3, weight_decay=1e-4)`, `epochs=25`, `batch_size=128`, 합성 사용자 `200`명(사용자당 12개 트리플, 35% 비선호 클러스터 하드 네거티브). `ItemIndex.save`로 `vectors.npz`(투영 MLP 가중치 `proj_w1`..`proj_b2` 포함) 및 `metadata.json`을 저장한다.

---

## 9. 설정 파라미터 및 구현상 특이사항

### 9.1 환경 변수 및 상수 (`app/config.py`)

- **환경 변수**: `ENVIRONMENT`, `REDIS_URL`, `BACKEND_URL`, `GEMINI_API_KEY`, `QDRANT_URL`, `QDRANT_API_KEY`(필수), `LOG_MODE = ""` (`"recommend"`), `BACKEND_HOST = ""`, `QDRANT_COLLECTION = "indig_items"`, `INGEST_MEMBER_KEY_ID = ""`, `INGEST_MEMBER_SECRET = ""`, `RECOMMENDER_ADMIN_SECRET = ""`.
- **주요 상수 (`Constants` / `service.py`)**: `REC_EMBEDDING_MODEL = "gemini-embedding-001"`, `REC_TEXT_EMBED_DIM = 768`, `REC_EMBED_DIM = 128`, `REC_CANDIDATE_POOL_SIZE = 50`, `REC_CANDIDATE_TTL = 120`, `REC_CANDIDATE_LOCK_TTL_SECONDS = 5`, `REC_POPULAR_CACHE_TTL = 30`, `REC_QUERY_CACHE_TTL = 1800`, `REC_USER_TASTE_TTL = 86400`, `REC_WRITEBACK_INTERVAL_SECONDS = 900`, `REC_CATALOG_SYNC_INTERVAL_SECONDS = 3600`, `REC_RECOVERY_RETRY_INTERVAL_SECONDS = 30`, `REC_AUTO_SYNC_ON_STARTUP = True`, `REC_MAX_ARTIST_PER_PAGE = 2`, `REC_MAX_STICKY_ARTIST_PER_PAGE = 3`, `REC_QDRANT_TIMEOUT_SECONDS = 10.0`, `METRICS_REFRESH_INTERVAL_SECONDS = 15.0`, `_VERSION_CHECK_INTERVAL_SECONDS = 5.0`.

### 9.2 구현상 특이사항 및 제약

1. **단건 아티스트 속성 조회 결함 (`app/recommender/catalog_sync.py`)**: `upsert_single_item_from_backend` 경로에서 `gender`/`composition`이 비어 있을 때 호출하는 `_fetch_single_artist_attributes`가 `_fetch_paginated(..., max_pages=1)`를 호출하나, `_fetch_paginated` 시그니처에는 `max_pages` 매개변수가 정의되어 있지 않아 해당 분기 진입 시 `TypeError`가 발생한다.
2. **투영 MLP(`projector`) 서빙 미연동**: `IndieRecNet`과 `ItemIndex.save`/`load`는 `proj_w1..proj_b2` 가중치를 직렬화할 수 있고 `project_text_to_rec`도 NumPy MLP 추론을 구현했으나, 실제 Qdrant 기반 서빙(`qdrant_store.py`)은 `projector` 가중치를 저장하거나 복원하지 않는다. 따라서 런타임에서 `idx.projector`는 항상 `None`이며, 신규 동기화 아이템은 128차원 앞부분 절단 폴백을 사용하고 `/admin/train`은 Qdrant의 `rec` 벡터만 직접 덮어쓴다.
3. **오프라인 PyTorch 학습 스크립트 격리**: `train/indie_rec_net.py`는 `pyproject.toml` 및 `Dockerfile`에 포함되지 않은 `torch`에 의존하며, 자동 파이프라인이나 서빙 API에 연결되어 있지 않다.
4. **HTTP 재시도 정책 비대칭**: Redis 클라이언트는 지수 백오프 3회 재시도를 갖지만, `catalog_sync.py`, `ingest_client.py`, `qdrant_store.py`의 `httpx` 호출에는 재시도/서킷브레이커가 구현되어 있지 않다.
5. **미사용 저장소 메서드**: `ItemIndex` 클래스에 로컬 파일(`.npz`/`metadata.json`) 저장 및 Redis Base64-zlib 스냅샷 메서드가 구현되어 있으나, `service.py`는 Qdrant 단일 저장소 경로만 사용한다.
