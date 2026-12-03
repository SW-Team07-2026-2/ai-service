# INDIG AI 추천 서비스 상세 작동 명세서

INDIG 추천 엔진(`/api/recommender/**`)의 3단 저장소 아키텍처, 서버 최초 기동(Cold Start)부터 정상 서빙·장애 자동 복구까지의 라이프사이클, BPR + Hard Negative 학습 파이프라인, 그리고 주요 시나리오별 실제 작동 흐름과 계산 결과를 코드 기준으로 정리한 기술 문서입니다.

---

## 1. 아키텍처 및 3단 저장소 역할 분리

```mermaid
flowchart LR
    subgraph RDB["메인 백엔드 DB (Source of Truth)"]
        CAT["카탈로그 · 공연 원본\n(/api/catalog/**, /api/concerts)"]
        MET["전 회원 행동 메트릭\n(/ingest/metrics, /ingest/members/{id}/metrics)"]
        EMB["유저 취향 장기 백업\n(GET/PUT /ingest/members/{id}/embedding)"]
    end

    subgraph QDRANT["Qdrant Cloud (AWS 서울 · 영속 벡터 DB)"]
        COL["컬렉션: indig_items\n• Named Vector 'text': 768d Cosine\n• Named Vector 'rec': 128d Cosine\n• Payload Index 14종 (필터링)"]
    end

    subgraph REDIS["Redis (초고속 실시간 캐시 · 랭킹)"]
        R1["유저 취향 상태 ({uid}:rec:taste, TTL 24h)"]
        R2["버전별 후보 캐시 ({uid}:rec:cand:v{ver}:{cat}, TTL 2m)"]
        R3["실시간 글로벌/팬덤 트렌드 ZSET (rec:trend:*)"]
        R4["인기 캐시(30s) · 쿼리 임베딩 캐시(30m) · 분산 락 · 버전 카운터"]
    end

    AI["ai-service (FastAPI)"]
    CAT -->|"1시간 증분 동기화 / Studio 단건 Upsert"| AI
    MET -->|"15초 유저 동기화 / BPR 학습 / 14일 트렌드 부트스트랩"| AI
    AI <-->|"15분 Write-Back / 복구"| EMB
    AI <-->|"Named Vectors Upsert · Delete · Scroll · HNSW Query"| COL
    AI <-->|"실시간 서빙 캐시 · 트렌드 · 멀티 Pod 버전 동기화"| REDIS
```

| 저장소 | 담당 데이터 | 비고 |
| :--- | :--- | :--- |
| **Qdrant Cloud** *(필수)* | 아이템 영속 벡터(`text` 768d + `rec` 128d) + 메타데이터 + Payload Index 14개 | `QDRANT_URL`, `QDRANT_API_KEY` 미설정 시 **서버 기동 즉시 중단(Fail-Fast)** |
| **Redis** *(필수)* | 유저 취향 상태, 버전별 F5 후보 캐시, 분산 락, 실시간 글로벌/팬덤 트렌드 ZSET, 쿼리 임베딩 캐시, 멀티 Pod 버전 카운터(`rec:index:version`) | 연결 불가 시 로컬 메모리 단독 서빙을 금지하고 `503` 차단 |
| **메인 백엔드 DB** | 원본 카탈로그, 전 회원 행동 메트릭 원장, 유저 취향 벡터 장기 백업 | HMAC-SHA256 Base64 서명(`/ingest/**`)으로 연동 |

---

## 2. 최초 기동(Startup) → 초기 동기화 → 장애 자동 복구 파이프라인

### ① 서버 기동 (`service.startup()`)
1. **환경 변수 필수 검증 (`app/config.py`)**: `QDRANT_URL`, `QDRANT_API_KEY`, `REDIS_URL`, `GEMINI_API_KEY` 등이 비어 있으면 에러 로그를 출력하고 프로세스를 즉시 종료합니다.
2. **필수 저장소 헬스 체크**: `server_redis.ping()`과 `qdrant_store.ping()`을 순차 확인합니다.
   - **둘 중 하나라도 연결 불가**: 백엔드 수집·임베딩 호출을 **전혀 수행하지 않고** `[Recommender 서비스 중단]` 에러 로그를 남긴 채 30초 복구 대기 루프로 진입합니다.
3. **Qdrant 컬렉션 로드**: Qdrant에 이미 포인트가 있으면 `scroll_all_points()`로 `ItemIndex`를 즉시 적재하고 서빙 준비 완료(`READY`, 불필요한 Gemini 임베딩 0회).
4. **초기 동기화 (컬렉션이 비어 있는 최초 기동 시)**:
   - 백엔드 5개 공개 목록 API(`/api/catalog/artists`, `/albums`, `/physical-albums`, `/goods`, `/api/concerts`)를 병렬 페이지네이션 수집.
   - 앨범·아티스트 상세 API를 동시성 8(`Semaphore(8)`)로 보강해 트랙별 `tempo`·`emotions`(13종 한국어 확장)·`styles`(12종 한국어 확장)·수록곡명·`bio` 결합.
   - 각 아이템의 텍스트 문서 해시(`embed_hash`)를 계산해 신규·변경 항목만 Gemini `gemini-embedding-001`(768d) 임베딩 후 고정 직교 투영(`project_text_to_rec`)으로 초기 128d `rec` 벡터 생성.
   - Qdrant에 배치 Upsert + `rec:index:version` 증가 + 최근 14일 `/ingest/metrics` 기반 **글로벌 트렌드 부트스트랩(`bootstrap_global_trends`)** 실행.

### ② 런타임 장애 차단(Fail-Closed) 및 30초 자동 복구
- 모든 추천 서빙 API(`/{tab}`, `/popular/{tab}`, `/similar/**`, `/onboarding/similar`, `/semantic-search`, `/feedback`)는 `ReadyGuard`에서 `is_redis_available()`과 `is_ready()`를 검사합니다.
- Redis 장애 또는 인덱스 미준비 시 **로컬 메모리에 데이터가 남아 있더라도 `503 Service Unavailable`로 차단**합니다.
- 백그라운드 `_catalog_sync_loop`가 **30초마다**(`REC_RECOVERY_RETRY_INTERVAL_SECONDS = 30`) Redis·Qdrant 복구를 감지해, 복구 즉시 Qdrant에서 재로드(0회 임베딩)하고 서버 재시작 없이 자동으로 `200 OK` 서빙을 재개합니다.

---

## 3. 행동 반영 소요 시간 요약

| 시나리오 | 반영 위치 | 소요 시간 | 이유 |
| :--- | :--- | :--- | :--- |
| **① 내 행동** (굿즈·공연·아티스트 조회, 팔로우, 장바구니 등) | 내 추천 탭 | **최대 15초** | `METRICS_REFRESH_INTERVAL_SECONDS = 15초`([service.py](file:///c:/Users/wnsdn/DEV/Web/sw-academy-workspace/ai_server/app/recommender/service.py)). 15초 후 추천 탭을 열거나 새로고침하면 백엔드 메트릭을 당겨와 내 후보 캐시를 즉시 무효화하고 새 추천을 계산 |
| **② 다른 사람들의 행동** (추천 탭을 이용하는 유저들) | 인기 탭 | **최대 30초** *(필터 시 즉시)* | 다른 유저들이 행동 후 15초 내 Redis 트렌드 ZSET에 누적되고, 인기 탭 캐시(`REC_POPULAR_CACHE_TTL = 30초`)가 만료되면 반영 |
| **③ 다른 사람들의 행동** | 다른 사람의 추천 탭 (급상승 슬롯 / 팬덤 트렌드) | **최대 2분** *(본인 행동·필터 시 15초)* | 각 유저의 추천 후보 캐시(`REC_CANDIDATE_TTL = 2분`) 만료 시 최신 트렌드가 반영됨 |
| **④ 추천 탭을 아예 안 열고 상세만 보고 나간 유저들의 행동** | 인기 탭 · 글로벌 트렌드 | **최대 1시간** *(관리자 `sync`/`train` 시 즉시)* | 1시간 주기 동기화의 `bootstrap_global_trends()`가 `/ingest/metrics`에서 전 회원 행동 전량을 집계해 반영 |
| **⑤ 128d 행동 임베딩 모델 자체 재학습** *(예: 락→재즈 노선 전환 학습)* | 전체 추천·유사·자연어 검색 | **관리자 `train` 실행 시 즉시** (수 초 완료) | Studio 관리자 화면에서 BPR 학습을 실행하면 Qdrant의 `rec` 128d 벡터가 즉시 갱신됨 |

---

## 4. 행동 가중치 및 128d BPR + Hard Negative 학습 파이프라인

### 행동 태그 가중치 (`app/recommender/taste.py`)

| 구분 | 태그 (`metricType`) | 내부 가중치 | 비고 |
| :--- | :--- | :---: | :--- |
| **강한 긍정** | `PURCHASE`, `BOOKING` | `+5.0` | 예매 완료 공연은 추천 목록에서 자동 제외 |
| | `FOLLOW` | `+4.5` | 아티스트 친화도 및 크로스 카테고리 전이 핵심 |
| | `CART_ADD` | `+3.5` | 재방문(Sticky) 대상 |
| | `SHARE`, `DWELL (≥ 30,000ms)` | `+3.0` | 30초 이상 정독 시 깊은 관심 가산 |
| **일반 긍정** | `DWELL (3,000~29,999ms)`, `SEARCH_CLICK` | `+2.5` | `DWELL` `metricValue` 단위는 밀리초(ms) |
| | `RECOMMEND_CLICK`, `EXTERNAL_LINK_CLICK`, `SEARCH` | `+2.0` | `SEARCH`는 `targetId=null`이므로 벡터 계산 시 스킵 |
| | `PREVIEW_PLAY` | `+1.5` | 미리듣기 재생 |
| | `DETAIL_VIEW` | `+1.0` | 상세 페이지 진입 |
| **부정 (Hard Negative)** | `CART_REMOVE` | `-1.0` | 장바구니 삭제 |
| | `SKIP` | `-1.5` | 빠른 스킵 |
| | `BOUNCE` 또는 `DWELL (< 3,000ms)` | `-2.0` | **3초 미만 이탈 시 자동 `BOUNCE` 변환** |
| | `UNFOLLOW` | `-4.0` | 언팔로우 |
| | `DISLIKE` | `-5.0` | 관심없음 (추천 후보 영구 제외) |

### BPR + Hard Negative 자체 학습 (`POST /api/recommender/admin/train`)
1. **전 회원 실데이터 수집**: `ingest_client.fetch_all_metrics()`가 `GET /ingest/metrics?from=...&to=...&limit=1000`을 최근 180일 범위·커서 페이징으로 전량 조회.
2. **삼중항(Triple) 및 평가셋 구성 (`trainer.py`)**:
   - 유저별 `(item_idx, 누적 가중치)` 집계 (`SEARCH` 등 `targetId=null` 제외).
   - **실제 Hard Negative**: 순 가중치 `< 0` 아이템(`BOUNCE`/`DISLIKE`/`UNFOLLOW`/`SKIP`/`CART_REMOVE`)에 **2.0배 가중치** 부여.
   - **시간순 Leave-One-Out 평가셋**: 긍정 아이템이 2개 이상인 유저의 가장 최근 긍정 아이템을 학습에서 제외해 `Hit Rate@10`, `NDCG@10` 오프라인 평가.
   - *(로컬/초기 환경처럼 실데이터가 2명·10삼중항 미만일 때만 장르·아티스트 클러스터 합성 데이터 `synthetic_fallback`으로 자동 폴백)*
3. **순수 NumPy SGD 학습 및 텍스트 블렌딩**:
   - PyTorch 없이 순수 NumPy로 수 초 내 BPR 손실 최소화 → 최종 128d 벡터:
     $$\mathbf{v}_{\text{rec}} = \text{L2Norm}\!\left(\alpha \cdot \mathbf{v}_{\text{text\_proj}} + (1 - \alpha) \cdot \mathbf{v}_{\text{behav}}\right) \quad (\text{기본 } \alpha = 0.55)$$
   - 행동 데이터가 아직 없는 신규(Cold) 아이템도 `text_proj`를 유지해 품질 저하 방지.
4. **배포 전파**: 갱신된 128d `rec` 벡터를 Qdrant에 Upsert → 최근 메트릭으로 글로벌 트렌드 갱신 → `rec:index:version` 증가 → 인기 캐시 초기화 → 버전별 후보 캐시 자동 무효화.
5. **Studio 실제 학습 응답 예시 (`POST /api/recommender/admin/train?epochs=100&lr=0.05&alpha=0.4`)**:
   ```json
   {
     "ok": true,
     "index_version": 78,
     "elapsed_ms": 4769.9,
     "num_items": 2310,
     "epochs": 100,
     "final_loss": 0.0008,
     "alpha": 0.4,
     "data_source": "real_metrics",
     "metrics_count": 1669,
     "real_users": 9,
     "training_triples": 589,
     "hit_rate_at_10": 0.1111,
     "ndcg_at_10": 0.0351
   }
   ```

---

## 5. 시나리오별 작동 파이프라인 & 실제 결과

### 시나리오 1. 개인화 추천 탭 (`GET /api/recommender/{tab}`) — 로그인 유저
1. **멀티 Pod 버전 동기화**: `ensure_latest_index()`가 Redis `rec:index:version`이 로컬보다 높으면 Qdrant에서 즉시 핫 리로드.
2. **유저 취향 로드 (`load_or_init_user_taste`)**:
   - Redis 캐시 히트 + 15초 경과 시 `/ingest/members/{userId}/metrics`를 당겨와 취향 벡터·아티스트/장르 친화도·재방문 횟수 재계산 + `synced_metric_ids` 중복 제거 후 글로벌/팬덤 트렌드 ZSET 반영 + 후보 캐시 무효화.
   - Redis 미스 시 `/ingest/members/{userId}/embedding` DB 백업 복구 → 없으면 메트릭으로 초기화.
3. **후보 스코어링 (`score_personalized_candidates`)**:
   $$\text{Total} = 0.45 \cdot s_{\text{taste}} + 0.20 \cdot s_{\text{artist\_aligned}} + 0.15 \cdot s_{\text{fandom\_lift}} + 0.10 \cdot s_{\text{global\_hot}} + 0.10 \cdot s_{\text{fresh}} + s_{\text{context}} + s_{\text{fatigue/sticky}} + p_{\text{inactive}}$$
   - `s_artist_aligned`: 아티스트 친화도 × `(0.4 + 0.6 × 장르 일치율)` → **같은 아티스트라도 유저 장르에 맞는 앨범을 분리 추천**.
   - `s_fatigue/sticky`: 재방문(`revisit >= 1`)은 최대 `+0.35` Sticky 우대, 클릭 없이 2회 이상 노출만 되면 `-0.18 × (impressions - 1)`(최대 `-0.60`) 피로도 페널티.
   - `p_inactive`: 품절 앨범·굿즈나 마감 공연은 숨기지 않고 `-0.80` 페널티로 하단 배치(인기 탭과 전체 개수 일치).
4. **F5 새로고침 & 페이지네이션 (`page == 0` vs `page >= 1`)**:
   - `page == 0`: Sticky 항목은 상단 유지, 나머지 항목에 `±0.12` 지터 적용 → 아티스트 다양성 캡(일반 2개, Sticky 3개) → 글로벌 급상승(`global_hot >= 0.4`) 슬롯 5·12번 주입 → 전체 정렬 풀을 Redis `{uid}:rec:cand:v{ver}:{cat}`에 2분 캐싱 (동시 F5 연타 시 분산 락 `rec:lock`으로 Cache Stampede 방지).
   - `page >= 1`: 캐시된 정렬 풀을 그대로 `[page*size : (page+1)*size]` 슬라이싱 → 무한 스크롤 시 페이지 간 중복·누락 0건.
5. **응답 예시**:
   ```json
   {
     "items": [
       {
         "item_id": 201,
         "target_type": "CONCERT",
         "score": 0.8421,
         "reason_type": "FAVORITE_ARTIST",
         "reason_text": "자주 본 한로로 관련 추천",
         "data": {"id": 201, "title": "한로로 단독 공연", "saleStatus": "ON_SALE"}
       }
     ],
     "page": 0,
     "size": 20,
     "hasNext": true,
     "degraded": false
   }
   ```

### 시나리오 2. 전체 인기 탭 (`GET /api/recommender/popular/{tab}`) — 비개인화 · 실시간 트렌드
- INDIG는 회원 전용 서비스이며, **인기 탭**은 내 개인 취향과 무관하게 *"요즘 다른 사용자들이 INDIG에서 무엇을 많이 보고 찾는지"* 전체 인기 순위를 확인하고 싶을 때 사용합니다.
- 점수 공식:
  $$\text{Score} = 0.60 \times \text{실시간 트렌드(ZSET)} + 0.30 \times \text{popularity\_prior(팔로워)} + 0.10 \times \text{신규(14일 이내)} + (-0.50 \text{ if 품절/마감})$$
- **결과**: 팔로우 수가 0명인 신인 아티스트라도 최근 클릭·조회·구매·예매 트렌드가 급상승하면(`0.60`점) 팔로우 1위(`0.30`점)를 제치고 인기 1위에 노출됩니다. (무필터 조회 시 Redis 30초 캐싱)

### 시나리오 3. 크로스 카테고리 전이 & 팬덤 회피
- **크로스 카테고리 전이**: 유저가 아티스트 A의 굿즈를 구매하면 `artist_affinity[A]`와 유저 128d 벡터가 갱신되어, 공연 탭·앨범 탭에서도 아티스트 A의 공연/음반이 상위에 추천됩니다 (`reason_type: "FAVORITE_ARTIST"`).
- **팬덤 회피**: 아티스트 C 팬들이 B를 자주 이탈(`BOUNCE`/`DISLIKE`)하면 `rec:trend:fan_of:{artistId}`에 음수 점수가 누적되어, C를 좋아하기 시작한 새 회원에게는 `s_fandom_lift < 0`이 적용되어 B의 노출 순위가 자동으로 하락합니다.

### 시나리오 4. 장르/분위기 노선 전환 시 하이브리드 자연어 시맨틱 검색 (`POST /api/recommender/semantic-search`)
- **상황**: 초기 프로필은 `'락'`/`'슬픔'`이지만 최근 `'재즈'`/`'밝음'` 팬들이 대거 유입되어 BPR 학습으로 `rec` 128d 벡터가 재즈·밝음 쪽으로 이동한 아티스트 A.
- **파이프라인**:
  1. 쿼리(`"비 오는 날 잔잔한 재즈"`)를 Gemini 768d 임베딩 (Redis 30분 캐싱).
  2. **Qdrant HNSW `text` 768d 검색**으로 텍스트가 일치하는 앵커 Top-5 추출 → 앵커들의 128d `rec` 중심 벡터 계산.
  3. **Qdrant HNSW `rec` 128d 검색**으로 행동 공간상 재즈 클러스터에 있는 아이템(아티스트 A 포함) 추출.
  4. 최종 합산: `0.75 × s_text + 0.25 × s_behav + 0.10 × s_user_taste` → 텍스트가 `'락'`이더라도 행동이 `'재즈'`로 이동한 아티스트 A가 자연어 `'재즈'` 검색에 정상 노출됩니다.
  5. *(Gemini 임베딩 API 장애 시 자동으로 `keyword_fallback_search`로 폴백해 `degraded: true` 반환)*

### 시나리오 5. v2 칩 필터 · 공연 날짜 범위 필터 · v3-3 앨범 묶음/디지털 분리
- 백엔드에 재요청하지 않고, Qdrant에서 동기화된 **전체 카탈로그 100%를 대상으로** 같은 칩 OR / 다른 칩 AND 규칙 적용 (`matches_filters`):
  - 아티스트: `genre`, `gender`, `composition`
  - 공연: `genre`, `type`, `region`, `saleStatus`, `from`/`to`(`YYYY-MM-DD`)
  - 앨범: `format`, `minPrice`/`maxPrice`, `excludeSoldOut` (하나라도 활성화 시 `isDigitalOnly` 앨범 자동 제외)
  - 굿즈: `category`, `minPrice`/`maxPrice`, `excludeSoldOut`
- **앨범 단위 중복 제거 (`deduplicate_album_entries`)**: `PHYSICAL_ALBUM` 추천·인기·유사 결과는 동일 `albumId`를 가진 복수 판본(LP·CD·카세트) 중 최고 점수 대표 1건만 유지하고 형제 판본을 `albumMeta.physicalAlbums`에 포함해 1페이지(`size=20`)당 서로 다른 20개 앨범을 보장합니다.
- 필터가 활성화된 요청은 후보 캐시를 우회해 필터 조건에 맞는 전체 후보를 실시간 개인화 점수순으로 정렬해 반환합니다.

### 시나리오 6. 상세 페이지 유사 추천 & 가입 온보딩
- **상세 유사 추천 (`GET /api/recommender/similar/{target_type}/{item_id}`)**: 앵커 아이템의 `0.55 × rec_sim + 0.30 × co_score + 0.15 × genre_mood_overlap + 0.15 × same_artist` *(비-ARTIST 동일 아티스트)* `(+ 0.15 × user_taste, 로그인 시)`로 같은 카테고리 유사 추천 반환 (`PHYSICAL_ALBUM`은 `productId`와 `albumId` 모두 호환).
- **가입 온보딩 (`GET /api/recommender/onboarding/similar`)**: 선택한 아티스트와 유사한 인디 밴드를 체인 형태로 추천 (`exclude` 목록 중복 제거, 미선택 시 인기순).

### 시나리오 7. Studio 관리자 운영 파이프라인 (`X-Admin-Secret` 필수)
- **단건 등록·수정 (`POST /admin/items/{type}/{id}/upsert`)**: 해당 아이템 1건만 백엔드 상세 조회·임베딩 후 **Qdrant 포인트 1건만 부분 Upsert** + `rec:index:version` 증가 + 인기 캐시 초기화 (수백 ms 내 전 Pod 반영).
- **단건 삭제 (`DELETE /admin/items/{type}/{id}`)**: Qdrant 포인트 1건 즉시 삭제 + 버전 증가.
- **전체 동기화 (`POST /admin/sync`)**: 변경분만 증분 임베딩 → Qdrant 배치 Upsert → 백엔드에서 사라진 `stale_keys` 자동 배치 삭제(`delete_items`) → 14일 글로벌 트렌드 부트스트랩.
- **기타 운영 제어**: `GET /admin/status`(Qdrant 상태·타입별 건수·마지막 동기화/백업 시각), `POST /admin/train`(실데이터 BPR 학습), `POST /admin/reload-artifact`(Qdrant 강제 리로드), `POST /admin/flush-writeback`(dirty 유저 벡터 DB 즉시 백업), `POST /admin/cache/clear`(인기 캐시 초기화).
