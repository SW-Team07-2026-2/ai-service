# INDIG AI Service - 추천 API 명세서

- **인증**: 로그인 필수 경로는 `AT` 쿠키(또는 `Authorization: Bearer <token>`)로 메인 백엔드 `GET /api/auth/me` 검증. 공개(로그인 선택) 경로는 쿠키가 있으면 미세 개인화 적용.
- **관리자 경로**: `/api/recommender/admin/**`는 클러스터 내부/Studio 전용이며 `X-Admin-Secret` 헤더 검증(외부 Gateway 차단 권장).
- **에러**: `400`(잘못된 필터/가격 범위), `401`(인증 실패), `403`(관리자 시크릿 불일치), `404`(대상 없음), `503`(운영 관리자 시크릿 미설정).

---

## 엔드포인트 요약

### 1. 서비스 API (`/api/recommender/**`)

| Method | Endpoint | 인증 | 호출 시점 / 용도 |
| :--- | :--- | :---: | :--- |
| **`GET`** | `/api/recommender/status` | 공개 | 추천 인덱스 준비 상태 확인 |
| **`GET`** | `/api/recommender/{tab}` | 로그인 | 로그인 유저 개인화 추천 목록 (`추천` 피드) |
| **`GET`** | `/api/recommender/popular/{tab}` | 공개 | 전체 인기 목록 (`인기` 피드 — 내 취향과 무관한 공통 실시간 인기순) |
| **`GET`** | `/api/recommender/similar/{target_type}/{item_id}` | 공개(로그인 선택) | 상세 페이지 하단 비슷한 아이템 가로레일 |
| **`GET`** | `/api/recommender/onboarding/similar` | 공개 | 회원가입 온보딩(`/welcome`) 유사 아티스트 추가 추천 |
| **`POST`** | `/api/recommender/semantic-search` | 공개(로그인 선택) | 자연어 기반 시맨틱 검색 |

### 2. 관리자 API (`/api/recommender/admin/**`, `X-Admin-Secret` 필수)

| Method | Endpoint | 호출 시점 / 용도 |
| :--- | :--- | :--- |
| **`GET`** | `/api/recommender/admin/status` | 카테고리별 인덱싱 건수, Qdrant 저장소 상태, 인덱스 버전, 마지막 동기화·백업 시각 조회 |
| **`POST`** | `/api/recommender/admin/sync` | 전체 카탈로그·공연 즉시 증분 재동기화 (변경분 임베딩 + 잔여 포인트 자동 정리) |
| **`POST`** | `/api/recommender/admin/items/{target_type}/{item_id}/upsert` | Studio에서 아이템 등록·수정 직후 단건 즉시 임베딩 및 Qdrant 반영 |
| **`DELETE`** | `/api/recommender/admin/items/{target_type}/{item_id}` | Studio에서 아이템 삭제·비공개 직후 Qdrant 및 인덱스에서 즉시 제거 |
| **`POST`** | `/api/recommender/admin/train` | 실 행동 메트릭(`/ingest/metrics`) 기반 NumPy BPR 자체 학습 실행 및 Qdrant 벡터 갱신·전파 (`?epochs=20&lr=0.05&alpha=0.55`) |
| **`POST`** | `/api/recommender/admin/reload-artifact` | Qdrant 중앙 컬렉션 강제 무중단 핫 리로드 |
| **`POST`** | `/api/recommender/admin/flush-writeback` | Redis dirty 유저 취향 벡터 즉시 백엔드 DB 백업 |
| **`POST`** | `/api/recommender/admin/cache/clear` | 전 카테고리 인기 목록 캐시 즉시 초기화 |
| **`GET`** | `/api/recommender/admin/boost` | 현재 등록된 아티스트 소프트 부스트 목록 및 남은 시간 조회 |
| **`POST`** | `/api/recommender/admin/boost` | 아티스트 단위 일시적 소프트 부스트 등록·수정 (하위 앨범·굿즈·공연 자동 적용) |
| **`DELETE`** | `/api/recommender/admin/boost/{artist_id}` | 특정 아티스트 소프트 부스트 즉시 해제 |

---

## 공통 경로 값

- **`tab`**: `artists` | `physical-albums` | `goods` | `concerts`
- **`target_type`**: `ARTIST` | `PHYSICAL_ALBUM` | `GOODS` | `CONCERT`

---

## API 상세

### 1. `GET /api/recommender/{tab}` · `GET /api/recommender/popular/{tab}`

#### Query Parameters
- 페이징: `page` (기본 `0`, `>= 0`), `size` (기본 `20`, `1~50`)
- 필터 (v2 칩 필터 호환, 콤마 또는 반복 파라미터 모두 지원):
  - `artists`: `genre`, `gender`, `composition`
  - `physical-albums`: `format`, `minPrice`, `maxPrice`, `excludeSoldOut`
  - `goods`: `category`, `minPrice`, `maxPrice`, `excludeSoldOut`
  - `concerts`: `saleStatus`, `type`, `region`, `genre`, `from` (`YYYY-MM-DD`), `to` (`YYYY-MM-DD`)

#### Response (`200 OK`)
```json
{
  "items": [
    {
      "item_id": 201,
      "target_type": "CONCERT",
      "score": 0.8421,
      "reason_type": "FAVORITE_ARTIST",
      "reason_text": "자주 본 한로로 관련 추천",
      "data": { "...기존 v2 목록 항목 DTO..." }
    }
  ],
  "page": 0,
  "size": 20,
  "hasNext": true,
  "degraded": false
}
```
> Redis 연결 불가 또는 인덱스 미준비 시 `503 Service Unavailable`을 반환하며, 장애 해소 시 재시작 없이 자동 회복됩니다.

---

### 2. `GET /api/recommender/similar/{target_type}/{item_id}`
- Query: `size` (기본 `10`, `1~30`).
- Response: 위 `RecommendationPage` 형식 (`PHYSICAL_ALBUM`은 `productId` 또는 `albumId` 모두 조회 가능).

---

### 3. `GET /api/recommender/onboarding/similar`
- Query: `artistId` (선택, 없으면 인기순), `exclude` (쉼표 구분 제외 ID), `size` (기본 `24`, `1~50`).
- Response: `{"items": [ArtistItem, ...]}`

---

### 4. `POST /api/recommender/semantic-search`
- Request: `{"query": "비 오는 날 잔잔한 인디", "categories": ["artists", "concerts"], "size": 10}` (`categories` 생략 시 전체 카테고리, `size` 기본 `10`, 허용 `1~30`).
- Response: `{"query": "...", "items": [RecommendedItem, ...], "degraded": false}` (임베딩 장애 시 키워드 폴백과 함께 `degraded: true`)

---

### 5. `POST /api/recommender/feedback` *(선택 · 직접 행동 반영용)*
> 운영·프론트엔드 환경에서는 주로 `POST /api/members/me/metrics` → 백엔드 `/ingest/members/{userId}/metrics` 파이프라인으로 행동이 동기화되며, 필요 시 실시간 직접 반영용으로 이 엔드포인트를 호출할 수 있습니다.

- Request: `{"target_type": "CONCERT", "target_id": 201, "metric_type": "DETAIL_VIEW", "metric_value": 1, "artist_id": null}`
- Response: `202 Accepted` `{"ok": true}`

---

### 6. 아티스트 소프트 부스트 관리 (`/api/recommender/admin/boost`, `X-Admin-Secret` 필수)

#### `POST /api/recommender/admin/boost` — 부스트 등록 / 수정
- 아티스트 ID 1건을 등록하면 개인화 추천(`/{tab}`) 및 인기 목록(`/popular/{tab}`)에서 해당 아티스트와 하위 앨범·굿즈·공연 점수가 일시적으로 가산됩니다. (등록 즉시 인기 캐시 초기화, 품절/마감 항목 제외, 페스티벌 등 다중 출연 공연은 최댓값 적용)
- Request:
```json
{
  "artist_id": 2,
  "weight": 0.25,
  "duration_seconds": 86400,
  "starts_at": null,
  "ends_at": null,
  "categories": null,
  "memo": "신보 프로모션"
}
```
  - `weight`: 가산 강도 (`0.0` 초과 ~ `1.0`, 기본 `0.20`)
  - 시간 설정: `duration_seconds` (`60` ~ `7776000`초 / 90일) 또는 `starts_at`/`ends_at` (ISO 8601, 타임존 생략 시 KST) 중 선택. 둘 다 생략 시 기본 24시간.
  - `categories`: 생략 시 전체 4개 탭 자동 적용, 지정 시 해당 탭(`artists` | `physical-albums` | `goods` | `concerts`)만 적용.
- Response (`200 OK`):
```json
{
  "artist_id": 2,
  "weight": 0.25,
  "categories": null,
  "starts_at": 1796394000.0,
  "ends_at": 1796480400.0,
  "starts_at_kst": "2026-12-04T23:20:00+09:00",
  "ends_at_kst": "2026-12-05T23:20:00+09:00",
  "remaining_seconds": 86400,
  "active": true,
  "memo": "신보 프로모션"
}
```

#### `GET /api/recommender/admin/boost` — 활성/예약 부스트 목록 조회
- Request: 헤더 `X-Admin-Secret`만 전달 (바디 없음)
- Response (`200 OK`): `{"items": [ArtistBoostInfo, ...]}` (만료 항목 자동 제외)

#### `DELETE /api/recommender/admin/boost/{artist_id}` — 부스트 조기 해제
- Request: 경로 파라미터 `artist_id`, 헤더 `X-Admin-Secret` (해제 즉시 인기 캐시 초기화)
- Response (`200 OK`): `{"ok": true, "removed": true, "artist_id": 2}`

---

## 추천 서버 → 메인 백엔드 호출 경로

| 경로 | 용도 | 인증 |
| :--- | :--- | :--- |
| `GET /api/catalog/**`, `GET /api/concerts` | 1시간 주기 카탈로그·공연 증분 동기화 | 공개 |
| `GET /ingest/metrics?from=...&to=...&limit=1000` | BPR 자체 학습용 전 회원 행동 메트릭 커서 전량 수집 | HMAC (`ingest.member-keys.*`) |
| `GET /ingest/members/{userId}/metrics?limit=100` | 유저 행동 메트릭 15초 주기 동기화 | HMAC (`ingest.member-keys.*`) |
| `GET`/`PUT /ingest/members/{userId}/embedding` | 유저 취향 벡터 복구 · 15분 주기 백업 | HMAC (`ingest.member-keys.*`) |

> **HMAC 헤더**: `X-Ingest-Key-Id`, `X-Ingest-Timestamp`, `X-Ingest-Nonce`, `X-Ingest-Signature`  
> **서명 문자열**: `METHOD\nPATH+QUERY\nTIMESTAMP\nNONCE\nSHA256(BODY_HEX)`  
> **서명 인코딩 & Host 규칙**: HMAC-SHA256 다이제스트를 **Base64**로 인코딩(`hex` 사용 시 `401`)하며, `/ingest/**` 호출 시에는 `BACKEND_HOST`로 `Host` 헤더를 덮어쓰지 않고 내부 Gateway 호스트를 유지합니다.
