# INDIG 개인화 추천 & 시맨틱 검색 엔진 심화 기술 문서 (Technical Whitepaper)
  
> **기준 코드베이스**: `ai_server/app/recommender/*`, `ai_server/app/config.py`  
> **문서 목적**: INDIG의 **Zero-PyTorch 경량 하이브리드 추천 및 시맨틱 검색 엔진**의 전체 아키텍처, 이중 벡터(Dual-Vector) 표현, 실시간 유저 취향 모델링, 다중 신호 리랭킹 수식, 순수 NumPy 기반 BPR-MF + Hard Negative 자체 학습 알고리즘, Qdrant Cloud 영속화 및 멀티 Pod 동기화 메커니즘을 구현 코드 수준으로 상세히 기술한다.

---

## 1. 개요 및 설계 철학

INDIG는 **아티스트(`ARTIST`) · 앨범(`PHYSICAL_ALBUM`, 피지컬+디지털 전용 포함) · 굿즈(`GOODS`) · 공연(`CONCERT`)**의 4개 이종(Heterogeneous) 도메인이 아티스트 중심으로 연결된 **회원 전용 인디 음악 플랫폼**이다. 추천 엔진은 다음 네 가지 공학적 요구사항을 동시에 충족하도록 설계되었다.

1. **Zero-PyTorch 경량 컨테이너 서빙**: 운영 Docker 이미지에 PyTorch/CUDA 등 대용량 런타임(~2GB+)을 포함하지 않고, **Gemini Embedding API + Qdrant Cloud + 순수 NumPy BLAS 행렬 연산**만으로 서빙과 협업 필터링 학습(BPR-MF)을 모두 수행한다.
2. **이중 벡터 공간(Dual-Vector Space) 분리**:
   - **시맨틱 공간 ($\mathbf{v}_{\text{text}} \in \mathbb{R}^{768}$)**: 자연어 질의와 음악적 감성·장르·무드·트랙 메타데이터를 정밀 매칭.
   - **행동·추천 공간 ($\mathbf{v}_{\text{rec}} \in \mathbb{R}^{128}$)**: 크로스 카테고리 협업 필터링(BPR-MF) 및 실시간 유저 취향 벡터 내적을 고속 수행.
3. **콜드 스타트(Cold-Start)와 실시간 반응성의 결합**: 신규 아이템·신규 유저는 텍스트 투영 벡터로 즉시 추천 가능하며(Content-Based), 행동이 쌓일수록 15초 주기 실시간 메트릭 반영과 BPR 협업 필터링으로 개인화 정밀도를 점진적으로 고도화한다.
4. **멀티 Pod 수평 확장 및 장애 격리**: Qdrant Cloud를 단일 영속 벡터 저장소(Single Source of Truth)로 두고, Redis의 `rec:index:version` 원자 카운터와 버전 분리 캐시 키로 K8s 다중 Pod 간 인덱스 일관성을 보장한다.

---

## 2. 전체 시스템 아키텍처 및 데이터 파이프라인

```mermaid
flowchart TD
    subgraph Backend["Backend Gateway & DB"]
        CatAPI["Catalog / Concert API\n(artists, albums, physicals, goods, concerts)"]
        Ingest["HMAC-SHA256 Ingest API\n(/ingest/metrics, /ingest/members)"]
        Studio["Admin Studio\n(단건 Upsert / 전체 Sync / 학습 실행)"]
    end

    subgraph OfflineSync["동기화 · 임베딩 · 학습 파이프라인"]
        Sync["catalog_sync.py\n(전량 페이지네이션 + 상세 병합 + SHA256 증분 해시)"]
        Emb["embedding.py\n(gemini-embedding-001 768d + 128d 투영)"]
        Train["trainer.py\n(Pure NumPy BPR-MF + Hard Negative + LOO 평가)"]
    end

    subgraph Storage["영속 벡터 DB & 실시간 상태 저장소"]
        Qdrant["Qdrant Cloud (AWS Seoul)\nNamed Vectors: text(768d) + rec(128d)\n+ 14 Payload Indexes (HNSW Cosine)"]
        Redis["Redis Cluster\nUserTaste / Fandom&Global Trend ZSET\nVersioned Candidate Cache / Distributed Lock"]
    end

    subgraph Serving["Online Serving (Multi-Pod FastAPI + NumPy)"]
        Idx["ItemIndex (In-Memory NumPy Matrices)\nrec:version 폴링 기반 원자적 핫스왑"]
        Taste["taste.py\n(15초 주기 메트릭 동기화 + EMA + 15분 Write-Back)"]
        Score["scoring.py + service.py\n(다중 신호 리랭킹 + v3-3 필터 + albumId 중복 제거)"]
        API["recommender/api.py\n(/recommend, /popular, /similar, /search, /feedback)"]
    end

    CatAPI --> Sync
    Sync --> Emb
    Emb -->|"Batch Upsert + Stale Delete"| Qdrant
    Ingest -->|"Cursor Paginated Metrics"| Train
    Train -->|"Blended 128d rec_matrix"| Qdrant
    Studio -->|"Sync / Upsert / Train"| Sync
    Studio --> Train

    Qdrant -->|"scroll_all_points (부팅/버전 변경 시)"| Idx
    Qdrant -.->|"HNSW Search (선택적 대량 탐색)"| Score
    Ingest <-->|"15s Pull / 15m Write-Back"| Taste
    Taste <--> Redis
    Idx --> Score
    Redis <--> Score
    Score --> API
```

---

## 3. 사용 기술 스택 및 인프라 설계

| 계층 | 기술 / 스펙 | 선정 근거 및 세부 구성 |
| --- | --- | --- |
| **임베딩 모델** | Google `gemini-embedding-001` (`output_dimensionality=768`, Matryoshka Representation Learning) | 다국어(한국어 인디 음악 도메인) 표현력이 우수하며, MRL 특성상 앞 128차원 슬라이스만으로도 높은 의미 보존율 확보 |
| **영속 벡터 DB** | **Qdrant Cloud** (AWS Seoul `ap-northeast-2`, 필수 기동 모드) | 무거운 SDK 대신 기존 `httpx.AsyncClient`로 REST API 직접 호출. Named Vectors(`text`: 768d Cosine, `rec`: 128d Cosine) + 14개 Payload Index 구성. 결정적 `UUIDv5(NAMESPACE_URL, f"indig:item:{item_key}")` 포인트 ID로 멱등 Upsert 보장 |
| **인메모리 서빙** | `NumPy` (`float32` L2 정규화 행렬) | 1,000~10,000 아이템 규모에서 BLAS 행렬-벡터 곱(`M @ q`)이 **< 1ms**로 동작해 네트워크 왕복 없이 초저지연 리랭킹 및 다중 칩 필터링 가능 |
| **실시간 상태/캐시** | **Redis Cluster** (`{user_uuid}:*` Hash-Tag) | 유저 취향 JSON(24h), 후보군 버전 캐시(2m), 인기 목록 캐시(30s), 쿼리 임베딩 캐시(30m), 팬덤/글로벌 트렌드 `ZSET`, F5 Stampede 방지 분산 락(`SET NX EX 5`) |
| **서버 간 인증** | **HMAC-SHA256** (`X-Key-Id`, `X-Timestamp`, `X-Signature`) | AI 서버 ↔ 백엔드 `/ingest/**` 대량 회원 행동 메트릭 조회 및 Write-Back 백업 시 요청 위변조·재전송 공격 방지 |
| **자체 학습 엔진** | **Pure NumPy BPR-MF** (`trainer.py`) | PyTorch 없이 CPU 단일 코어에서 수 초 내(603아이템·20에포크 기준 ~2.7초) 협업 필터링 학습 및 Leave-One-Out 오프라인 평가 완료 |

---

## 4. 이중 벡터 표현 및 임베딩 파이프라인

### 4-1. 도메인 특화 문서 빌더 및 한국어 동의어 확장 (`embedding.py`)

인디 음악 도메인의 코드형 태그(`SHOEGZE`, `DREAMY`, `MELANCHOLY`, `GUITAR_DRIVEN` 등)는 원문 영어 코드만 임베딩할 경우 한국어 자연어 질의("비 오는 날 듣기 좋은 몽환적인 기타 사운드")와의 의미 거리가 벌어질 수 있다. 이를 해결하기 위해 5종 도메인 매핑 사전(`GENRE_KO_MAP`, `MOOD_KO_MAP`, `TEMPO_KO_MAP`, `EMOTION_KO_MAP`, `STYLE_KO_MAP`)으로 각 코드를 `CODE(한국어 동의어 군)` 형태로 확장해 문서(`text_doc`)를 구성한다.

| 대상 카테고리 | 문서에 포함되는 핵심 정보 |
| --- | --- |
| **아티스트 (`ARTIST`)** | 아티스트명, 기본 장르(동의어 확장), 레이블, 데뷔 연도, 소개(`bio`), **최신 발매 앨범 최대 4장**의 제목·장르·트랙 무드/템포/감정/스타일·수록곡(최대 6곡)·설명. 특히 가장 최신 앨범은 `최근 주력 스타일:` 헤더로 1회 더 강조해 아티스트의 장르 전환을 반영 |
| **앨범 (`PHYSICAL_ALBUM`)** | 피지컬 판본(LP/CD/CASSETTE)뿐 아니라 **피지컬이 없는 디지털 전용 앨범(`isDigitalOnly: true`)도 포함**. 포맷·이름, 아티스트명, 앨범+트랙 장르, 수록곡 전체의 무드·템포·감정·스타일(중복 제거), 수록곡 제목(최대 12곡), 설명. 응답 `payload`에 `albumMeta`(표지·유형·형제 `physicalAlbums` 최대 4개)를 내장해 프론트 N+1 호출 제거 |
| **굿즈 (`GOODS`)** | 상품명, 카테고리, 아티스트명, 아티스트 장르 폴백, 설명 |
| **공연 (`CONCERT`)** | 공연명, 유형(`SOLO`/`FESTIVAL`), 출연 라인업 아티스트, 장르, 지역·공연장명, 일정, 설명 |

### 4-2. SHA-256 증분 임베딩 (`embed_hash`)

카탈로그 동기화(`sync_catalog_to_index`) 시 각 아이템의 `text_doc`에 대해 16자리 SHA-256 해시(`embed_hash`)를 계산한다. 기존 Qdrant/인덱스에 동일한 `item_key`와 `embed_hash`가 이미 존재하면 Gemini Embedding API 호출을 건너뛰고 기존 768차원 벡터를 재사용해 외부 API 비용과 동기화 시간을 대폭 절감한다.

### 4-3. 768d → 128d 투영 (`project_text_to_rec`)

텍스트 임베딩 행렬 $\mathbf{T} \in \mathbb{R}^{N \times 768}$은 다음 규칙으로 추천 공간 $\mathbf{R}_{\text{text}} \in \mathbb{R}^{N \times 128}$로 투영된다.
- **학습된 투영기(`projector`) 존재 시**: 2-Layer MLP + LayerNorm + ReLU 순전파 후 L2 정규화
  $$\mathbf{h} = \text{ReLU}\!\left(\text{LayerNorm}(\mathbf{T}\mathbf{W}_1^\top + \mathbf{b}_1)\right), \qquad \mathbf{R}_{\text{text}} = \text{norm}_2\!\left(\mathbf{h}\mathbf{W}_2^\top + \mathbf{b}_2\right)$$
- **초기 상태(투영기 미존재 시)**: `gemini-embedding-001`의 Matryoshka(MRL) 특성을 활용해 앞 128차원을 슬라이싱하고 L2 정규화
  $$\mathbf{R}_{\text{text}} = \text{norm}_2\!\left(\mathbf{T}_{:, 0:128}\right)$$

---

## 5. 실시간 유저 취향 모델링 (`taste.py`)

### 5-1. 17종 행동 메트릭 가중치 및 `DWELL` 자동 판별

사용자의 암시적·명시적 행동은 양수(선호)와 음수(비선호/이탈) 가중치로 매핑된다. 특히 체류 시간(`DWELL`, 단위 `ms`)은 길이에 따라 자동 분기된다.

| 행동 유형 (`metricType`) | 가중치 ($w$) | 특이 규칙 |
| --- | :---: | --- |
| `PURCHASE`, `BOOKING` | **+5.0** | `purchased_items` 기록 + 전 카테고리 후보 캐시 즉시 무효화 |
| `FOLLOW` | **+4.5** | 후보 캐시 즉시 무효화 |
| `CART_ADD` | **+3.5** | 후보 캐시 즉시 무효화 |
| `SHARE` | **+3.0** | `revisit_counts` 증가 |
| `DWELL` (깊은 열람, $\ge 30\text{s}$) | **+3.0** | `DWELL_DEEP_THRESHOLD_MS = 30,000ms` |
| `DWELL` (일반, $3\text{s} \le t < 30\text{s}$) | **+2.5** | 후보 캐시 즉시 무효화 |
| `SEARCH_CLICK` | **+2.5** | `revisit_counts` 증가 |
| `RECOMMEND_CLICK`, `SEARCH`, `EXTERNAL_LINK_CLICK` | **+2.0** | `ALBUM` 검색 메트릭도 `physical-albums` 트렌드로 매핑 |
| `PREVIEW_PLAY` | **+1.5** | `revisit_counts` 증가 |
| `DETAIL_VIEW` | **+1.0** | 후보 캐시 즉시 무효화 |
| `CART_REMOVE` | **-1.0** | 음수 피드백 |
| `SKIP` | **-1.5** | 음수 피드백 |
| `BOUNCE` 또는 `DWELL` ($0 < t < 3\text{s}$) | **-2.0** | `DWELL_BOUNCE_THRESHOLD_MS = 3,000ms` 자동 이탈 변환 |
| `UNFOLLOW` | **-4.0** | 강한 음수 피드백 + 후보 캐시 즉시 무효화 |
| `DISLIKE` | **-5.0** | `disliked_items` 등록(추천 제외) + 후보 캐시 즉시 무효화 |

### 5-2. 시간 감쇠(Exponential Time Decay) 및 실시간 EMA 벡터 갱신

유저 취향의 최신성을 유지하기 위해 반감기 $T_{1/2} = 72\text{시간}$의 지수 시간 감쇠 계수를 적용한다.

$$\lambda(\Delta t) = 0.5^{\Delta t / 72}$$

피드백 이벤트 $(i, w)$ 발생 시 기존 유저 벡터 $\mathbf{u}_{t-1} \in \mathbb{R}^{128}$와 아이템 벡터 $\mathbf{v}_i \in \mathbb{R}^{128}$의 실시간 갱신(EMA)은 학습률 $\eta = 0.25\;(w > 0)$ / $\eta = 0.15\;(w < 0)$를 사용해 다음과 같이 계산한다.

$$\mathbf{u}_t = \text{norm}_2\!\left(\lambda(\Delta t)\,\mathbf{u}_{t-1} + \eta \cdot \frac{w}{5.0}\,\mathbf{v}_i\right)$$

- 유저 벡터가 없는 초기(Cold-Start) 첫 이벤트에서는 $\mathbf{u}_0 = \text{norm}_2(\mathbf{v}_i)\;(w > 0)$ 또는 $\mathbf{u}_0 = \text{norm}_2(-0.3\,\mathbf{v}_i)\;(w < 0)$로 초기화한다.
- $w > 0$이면 유저 벡터가 $\mathbf{v}_i$ 방향으로 끌어당겨지고, $w < 0$이면 반대 방향으로 밀어내는(Push-away) 효과가 발생한다.
- 동시에 `artist_affinity`($+w$), `genre_affinity`($+0.5w$), `preferred_regions`($+1.0$, $w>0$ 시)와 Redis의 팬덤 트렌드(`rec:trend:fan_of:{artistId}`) 및 글로벌 트렌드(`rec:trend:global:{category}`) `ZSET`을 즉시 갱신한다.

### 5-3. 15초 주기 실시간 메트릭 풀링 & 15분 주기 Write-Back

- **실시간 동기화 (`METRICS_REFRESH_INTERVAL_SECONDS = 15.0`)**: 추천 요청 시 마지막 동기화로부터 15초 이상 경과했으면 백엔드 `/ingest/members/{userId}/metrics`를 당겨와 `rebuild_taste_from_metrics`로 취향을 최신화한다. `synced_metric_ids`(최근 200건)로 중복 집계를 차단한다.
- **Write-Back 백업 (`REC_WRITEBACK_INTERVAL_SECONDS = 900s`)**: 취향이 변경된 유저를 Redis `rec:dirty_users` Set에 마킹하고, 백그라운드 워커가 15분 주기로 일괄 배치 백업한다.

---

## 6. 다중 신호 하이브리드 리랭킹 알고리즘 (`scoring.py`, `service.py`)

### 6-1. 개인화 추천 총점 공식 (`score_personalized_candidates`)

유저 $u$와 후보 아이템 $i$에 대한 최종 점수 $S_{\text{rec}}(u, i)$는 8개 신호의 선형 결합으로 계산된다.

$$S_{\text{rec}}(u, i) = 0.45\,s_{\text{taste}} + 0.20\,s_{\text{artist\_aligned}} + 0.15\,s_{\text{fandom}} + 0.10\,s_{\text{global}} + 0.10\,s_{\text{fresh}} + s_{\text{context}} + s_{\text{sticky/fatigue}} + p_{\text{inactive}}$$

각 항의 정의는 다음과 같다.

1. **벡터 취향 유사도 ($s_{\text{taste}}$)**: L2 정규화된 128차원 코사인 내적 $\mathbf{u}^\top \mathbf{v}_i$.
2. **장르 정합 아티스트 친화도 ($s_{\text{artist\_aligned}}$)**: 동일 아티스트의 장르 전환 시 이질적 앨범을 구분하기 위해 아티스트 친화도에 장르 정합 비율 $g(u, i) \in [0, 1]$을 곱해 보정한다.
   $$s_{\text{artist\_aligned}} = \frac{\max_{a \in A_i} \text{aff}_u(a)}{\max_{a'} \text{aff}_u(a')} \cdot \bigl(0.4 + 0.6 \cdot g(u, i)\bigr)$$
3. **팬덤 상대 상승도 ($s_{\text{fandom}}$, Fandom Lift)**: 유저가 좋아하는 상위 3명 아티스트의 팬덤 트렌드 $F_i$를 전체 인기 $G_i$로 정규화해, 전체적으로만 인기 있는 항목보다 **내 취향 팬덤에서 유독 뜨거운 항목**에 가산점을 준다.
   $$s_{\text{fandom}} = \begin{cases} \min\!\left(1.0,\;\dfrac{F_i}{\max(0, G_i) + 1.0}\right) & (F_i > 0) \\ \max\!\left(-1.0,\;\dfrac{F_i}{|F_i| + 3.0}\right) & (F_i < 0) \\ 0 & (F_i = 0) \end{cases}$$
4. **글로벌 트렌드 ($s_{\text{global}}$)** & **신보 가산점 ($s_{\text{fresh}}$)**: $s_{\text{global}} = \min(1.0, G_i / G_{\max})$, 발매 7일 이내 미확인 신보이면 $s_{\text{fresh}} = 1.0$.
5. **시공간 맥락 부스트 ($s_{\text{context}}$)**:
   - 심야(KST 23:00~04:00): `CALM`/`DREAMY`/`DARK`/`WARM` 무드 또는 앨범에 $+0.08$
   - 주말(금·토·일): 공연 또는 `ENERGETIC`/`BRIGHT`/`GROOVY` 무드에 $+0.08$
   - 선호 지역 공연: $+\min(0.10,\; 0.04 \ln(1 + \text{region\_score}))$
6. **비대칭 재방문 vs 노출 피로도 ($s_{\text{sticky/fatigue}}$)**:
   - 사용자가 반복 클릭·열람한 항목($r_i \ge 1$)은 **Sticky Revisit** 보너스 $+\min(0.35,\; 0.10 \ln(1 + r_i))$ 부여
   - 클릭 없이 2회 이상 단순 노출만 된 항목($m_i \ge 2$)은 **Impression Fatigue** 감점 $-\min(0.60,\; 0.18(m_i - 1))$ 부여
7. **비활성(품절/종료) 하단 페널티 ($p_{\text{inactive}}$)**: 명시적 `excludeSoldOut` 필터가 꺼져 있을 때 품절/종료 항목을 숨기지 않고 자연스럽게 목록 하단으로 배치하기 위해 $-0.80$ 적용.

### 6-2. 인기 · 유사 · 시맨틱 검색 공식

| 엔드포인트 / 기능 | 스코어링 공식 | 핵심 후처리 |
| --- | --- | --- |
| **인기 탭 (`get_popular`)** | $S_{\text{pop}}(i) = 0.60\,s_{\text{trend}} + 0.30\,\dfrac{\ln(1+P_i)}{\ln(1+P_{\max})} + 0.10\,s_{\text{fresh}} - 0.50\,\mathbb{I}[\neg \text{active}_i]$ | 기동 시 14일 글로벌 메트릭 부트스트랩(`bootstrap_global_trends`), 30초 Redis 캐시 |
| **상세 유사 (`get_similar_items`)** | $S_{\text{sim}}(a, i) = 0.55\,\mathbf{v}_a^\top \mathbf{v}_i + 0.30\,s_{\text{co}} + 0.15\,(0.6\,O_{\text{genre}} + 0.4\,O_{\text{mood}}) + 0.15\,\mathbb{I}[\text{same\_artist}] + 0.15\,\mathbf{u}^\top \mathbf{v}_i$ *(단, $O$: 앵커 대비 속성 겹침 비율)* | 기준 아이템 및 동일 `albumId` 형제 판본 완전 제외 + `albumId` 중복 제거 후 정확히 `size`개 반환 |
| **시맨틱 검색 (`semantic_search`)** | Two-Stage Hybrid: 1단계 Qdrant `text` 768d Top-$K$ → 상위 5개 `rec` 128d 중심벡터 2단계 HNSW 확장 후 $S_{\text{search}}(q, i) = 0.75\,s_{\text{text}} + 0.25\,s_{\text{behav}} + 0.10\,s_{\text{user}}$ | 쿼리 임베딩 30분 Redis 캐시, 임베딩 API 실패 시 토큰 매칭 `keyword_fallback_search` 자동 폴백 |

### 6-3. 리랭킹 후처리 파이프라인

1. **앨범 단위 중복 제거 (`deduplicate_album_entries`)**: `PHYSICAL_ALBUM` 카테고리(추천·인기·유사)에서 같은 `albumId`를 공유하는 복수 판본(LP·CD·카세트) 중 최고 점수 대표 1건만 유지해 **1페이지 `size=20` = 서로 다른 앨범 20장**을 보장한다(대표 항목의 `albumMeta.physicalAlbums`에 형제 판본 정보가 모두 내장됨).
2. **v3-3 실물 필터 정합성 (`matches_filters`)**: `format`, `minPrice`, `maxPrice(<150,000)`, `excludeSoldOut=true` 중 하나라도 활성화되면 `isDigitalOnly` 앨범을 제외한다.
3. **다양성 캡 (`apply_diversity_cap`)**: 동일 아티스트가 화면을 도배하지 않도록 일반 아티스트는 최대 2건(`REC_MAX_ARTIST_PER_PAGE = 2`), 반복 진입(Sticky) 아티스트는 최대 3건(`REC_MAX_STICKY_ARTIST_PER_PAGE = 3`)으로 제한한다.
4. **Global Hot 슬롯 주입 (`inject_global_hot_slots`)**: 1페이지의 5번째·12번째 슬롯(index 4, 11)에 글로벌 급상승 항목을 중복·누락 없이 배치해 Filter Bubble을 완화한다.
5. **F5 새로고침 지터 (`build_ordered_refresh_pool`)**: `page == 0` 요청 시 점수에 균등 분포 $\epsilon \sim \mathcal{U}(-0.12, +0.12)$ 지터를 더해 새로고침 시 신선한 순서를 제공하고, 생성된 정렬 풀을 버전별 Redis 캐시에 저장해 `page >= 1` 무한 스크롤 시 중복·누락 없는 일관된 페이지네이션을 보장한다.

---

## 7. 자체 경량 협업 필터링 학습 엔진: Pure NumPy BPR-MF (`trainer.py`)

운영 컨테이너에 PyTorch를 탑재하지 않고도 실제 사용자 행동 데이터로부터 협업 필터링 임베딩을 학습하기 위해 **Bayesian Personalized Ranking (BPR-MF) + Explicit Hard Negative** 학습기를 순수 NumPy로 구현했다.

### 7-1. 학습 삼중항(Triplet) 구성 및 Hard Negative 가중치

백엔드 `/ingest/metrics`에서 커서 기반 페이지네이션으로 전량 수집한 행동 로그를 유저별·아이템별 순 가중치 $W_{u,i} = \sum w$로 집계한다.

- **긍정 샘플 ($i \in \mathcal{I}_u^+$)**: $W_{u,i} > 0$인 아이템. 시간순 마지막 긍정 아이템은 **Leave-One-Out (LOO) 오프라인 평가용 홀드아웃**으로 분리한다($|\mathcal{I}_u^+| \ge 2$일 때).
- **강도 가중치**: $s_{u,i} = \min\!\bigl(2.5,\; 1.0 + 0.45 \ln(1 + W_{u,i})\bigr)$
- **실제 Hard Negative ($j \in \mathcal{I}_u^-$)**: 순 가중치 $W_{u,j} < 0$인 명시적 부정 행동(`BOUNCE`, `DISLIKE`, `UNFOLLOW`, `SKIP`, `CART_REMOVE`) 아이템을 최대 2건 샘플링해 **$2.0\times$ 가중치**($w_{u,i,j} = 2.0\,s_{u,i}$)를 부여한다.
- **미관측 Negative**: 미관측 아이템에서 긍정 1건당 $K=3$건을 균등 샘플링한다($w_{u,i,j} = s_{u,i}$).
- **콜드 스타트 안전 폴백**: 실제 유효 유저 $< 2$명 또는 삼중항 $< 10$건일 때만 장르·아티스트 클러스터 기반 합성 데이터(`synthetic_fallback`)로 자동 폴백한다.

### 7-2. 수치 안정적 BPR 손실 함수 및 SGD 업데이트

유저 벡터 $\mathbf{u} \in \mathbb{R}^{128}$, 긍정 아이템 벡터 $\mathbf{p} \in \mathbb{R}^{128}$, 부정 아이템 벡터 $\mathbf{n} \in \mathbb{R}^{128}$에 대해 선호도 차이를 $\hat{x}_{uij} = \mathbf{u}^\top (\mathbf{p} - \mathbf{n})$라 할 때, 가중 BPR 목적 함수는 다음과 같다.

$$\mathcal{L}_{\text{BPR}} = \frac{1}{|\mathcal{D}|} \sum_{(u, i, j, w) \in \mathcal{D}} w \cdot \ln\!\left(1 + e^{-\hat{x}_{uij}}\right) + \frac{\lambda}{2}\left(\|\mathbf{u}\|_2^2 + \|\mathbf{p}\|_2^2 + \|\mathbf{n}\|_2^2\right)$$

오버플로우 방지를 위해 $\hat{x}_{uij} \ge 0$과 $\hat{x}_{uij} < 0$ 분기에서 $\sigma(-\hat{x}_{uij})$와 $\ln(1 + e^{-\hat{x}_{uij}})$를 수치 안정적으로 계산하고, 학습률 $\eta$ (`lr=0.05`)와 L2 정규화 $\lambda = 10^{-4}$로 SGD 업데이트를 수행한다.

$$\Delta = \eta \cdot w \cdot \sigma(-\hat{x}_{uij})$$
$$\mathbf{u} \leftarrow \mathbf{u} + \Delta(\mathbf{p} - \mathbf{n}) - \eta\lambda\mathbf{u}, \qquad \mathbf{p} \leftarrow \mathbf{p} + \Delta\mathbf{u} - \eta\lambda\mathbf{p}, \qquad \mathbf{n} \leftarrow \mathbf{n} - \Delta\mathbf{u} - \eta\lambda\mathbf{n}$$

### 7-3. 콘텐츠-행동 임베딩 블렌딩 및 오프라인 평가

학습 종료 후 행동 임베딩 $\mathbf{R}_{\text{behav}}$와 텍스트 투영 임베딩 $\mathbf{R}_{\text{text}}$를 하이퍼파라미터 $\alpha \in [0, 1]$ (기본 `0.55`)로 선형 결합해 **신규·저빈도 아이템의 의미 표현을 보존하면서 인기·협업 신호를 융합**한다.

$$\mathbf{R}_{\text{final}} = \text{norm}_2\!\Bigl(\alpha\,\text{norm}_2(\mathbf{R}_{\text{text}}) + (1 - \alpha)\,\text{norm}_2(\mathbf{R}_{\text{behav}})\Bigr)$$

이후 홀드아웃 평가 쌍 $\mathcal{E}$에 대해 **Hit Rate@10**과 **NDCG@10**을 자동 산출해 관리자 스튜디오에 반환한다.

$$\text{HR@10} = \frac{1}{|\mathcal{E}|}\sum_{(u, i^*) \in \mathcal{E}} \mathbb{I}[\text{rank}_{u}(i^*) \le 10], \qquad \text{NDCG@10} = \frac{1}{|\mathcal{E}|}\sum_{(u, i^*) \in \mathcal{E}} \frac{\mathbb{I}[\text{rank}_{u}(i^*) \le 10]}{\log_2(\text{rank}_{u}(i^*) + 1)}$$

---

## 8. 분산 캐싱 · 멀티 Pod 버전 동기화 · 장애 복구

| 메커니즘 | 구현 세부 사항 |
| --- | --- |
| **멀티 Pod 인덱스 동기화** | 동기화/학습 완료 시 Qdrant에 반영 후 Redis `rec:index:version`을 `INCR` 한다. 다른 Pod들은 요청 시 `ensure_latest_index()`로 로컬 버전과 Redis 버전을 비교해 불일치하면 Qdrant `scroll_all_points`로 인메모리 행렬을 원자적으로 핫스왑한다. |
| **버전 분리 후보 캐시** | 캐시 키를 `{user_uuid}:rec:cand:v{index_version}:{category}`(TTL 2분)로 구성해, 색인 버전이 올라가면 구버전 캐시 삭제 비용 없이 즉시 자연 무효화된다. |
| **F5 Cache Stampede 방지** | 동일 유저의 동시 다발적 새로고침 시 `{user_uuid}:rec:cand:{category}:lock`(`SET NX EX 5`) 분산 락을 획득한 1개 코루틴만 스코어링을 수행하고, 나머지는 80ms × 3회 대기 후 캐시 결과를 재사용한다. |
| **Stale 포인트 자동 정리** | 전체 동기화 시 Qdrant 기존 포인트 키 집합과 현재 백엔드 카탈로그 키 집합의 차집합(`stale_keys`)을 계산해 삭제된 아이템을 Qdrant에서 자동 제거한다. |
| **Fail-Fast & 자동 복구** | `QDRANT_URL`/`QDRANT_API_KEY` 미설정 시 서버 기동을 즉시 중단(Fail-Fast). 기동 시 Qdrant/인덱스 미준비 상태에서는 `503 Service Unavailable`로 차단하고, 백그라운드 워커가 30초 주기로 자동 복구를 재시도한다. |

---

## 9. 성능 · 복잡도 분석 및 향후 고도화 방향

### 9-1. 시간 · 공간 복잡도 및 실측 성능

아이템 수 $N$, 텍스트 차원 $D_t = 768$, 추천 차원 $D_r = 128$, 학습 삼중항 수 $T$, 에포크 수 $E$일 때:

| 연산 | 시간 복잡도 | 메모리 / 실측 지표 |
| --- | :---: | --- |
| **인메모리 NumPy 벡터 검색** | $O(N \cdot D_r)$ | $N=2,000$ 기준 `rec_matrix` $\approx 1.0\text{MB}$, 내적 연산 **< 1ms** |
| **Qdrant Cloud HNSW 검색** | $O(\log N \cdot D_r)$ | AWS Seoul(`ap-northeast-2`) 실측 왕복 **~9.6–11.4ms** |
| **Pure NumPy BPR-MF 학습** | $O(E \cdot T \cdot D_r)$ | 운영 실측($N=2,310, T=589, E=100, \alpha=0.4$): **4.77s (`4769.9ms`)**, `final_loss=0.0008`, `HR@10=0.1111`, `NDCG@10=0.0351` |
| **인메모리 전체 행렬 점유량** | $O(N(D_t + D_r))$ | $N=10,000$ 기준 `float32` $\approx 35.8\text{MB}$ (경량 컨테이너 수용 가능) |

### 9-2. 현재 한계 및 향후 고도화 로드맵

1. **초대규모 카탈로그($N > 10^5$) 대응**: 현재는 전량 인메모리 NumPy 스캔이 가장 빠르지만, 아이템이 수십만 건 이상으로 확장되면 1단계 후보 추출(Retrieval)을 Qdrant HNSW + Payload Pre-filtering으로 완전 이관하고, 2단계 리랭킹만 상위 $K=200$ 후보에 대해 NumPy로 수행하는 2-Stage 구조로 자연스럽게 전환할 수 있다(`qdrant_store.search_vectors` 인터페이스 기구축 완료).
2. **비선형 Two-Tower / Sequence 모델 확장**: 행동 로그가 수십만 건 이상 누적되면 외부 오프라인 학습 파이프라인에서 PyTorch 기반 SASRec/Two-Tower 모델로 `text_projector`(`w1, b1, ln_w, ln_b, w2, b2`)와 `rec` 벡터만 학습해 Qdrant에 적재하면 서빙 컨테이너 변경 없이 모델 업그레이드가 가능하다.
3. **온라인 A/B 테스트 프레임워크**: 현재 오프라인 LOO 평가(`HR@10`, `NDCG@10`)에 더해, `user_uuid` 해시 기반 버킷 분기로 가중치 조합($\alpha$, Fandom Lift, Exploration 슬롯)의 실제 CTR·장바구니 전환율을 검증하는 온라인 실험 계층 추가를 권장한다.
