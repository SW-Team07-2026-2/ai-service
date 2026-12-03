# INDIG AI Service - 환경 변수

## 빠른 시작 (`.env` 예시)

```ini
# 1. 서버 기본 설정 (필수)
ENVIRONMENT=prod
CORS_ORIGINS=https://indig.co.kr
REDIS_URL=redis://localhost:6379/0
BACKEND_URL=http://gateway:8080

# 2. AI · 외부 검색 · 벡터 DB (필수)
LLM_MODEL=gemini-3.1-flash-lite-preview
GEMINI_API_KEY=...
EXA_API_KEY=...
QDRANT_URL=https://your-cluster.ap-northeast-2-0.aws.cloud.qdrant.io
QDRANT_API_KEY=...

# 3. 선택 · 운영 연동 설정
BACKEND_HOST=api.indig.co.kr
INGEST_MEMBER_KEY_ID=
INGEST_MEMBER_SECRET=
RECOMMENDER_ADMIN_SECRET=
QDRANT_COLLECTION=indig_items
LOG_MODE=
```

---

## 환경 변수 상세

### 필수

| 변수명 | 예시값 | 설명 |
| :--- | :--- | :--- |
| **`ENVIRONMENT`** | `dev` / `prod` | 실행 환경. `dev` 포함 시 Swagger(`/docs`, `/redoc`) 활성화, `prod` 포함 시 비활성화. |
| **`CORS_ORIGINS`** | `https://indig.co.kr` | 허용할 프론트엔드 Origin 목록 (쉼표 구분). |
| **`REDIS_URL`** | `redis://localhost:6379/0` | 챗봇 대화 기록·장기 기억 캐시, 추천 유저 취향 캐시·버전별 후보 캐시·실시간 트렌드 저장용 Redis 주소. |
| **`BACKEND_URL`** | `http://gateway:8080` | 메인 백엔드(Gateway) 베이스 URL. |
| **`LLM_MODEL`** | `gemini-3.1-flash-lite-preview` | 챗봇 응답 생성에 사용할 Gemini 모델 식별자 (`google-genai` SDK 형식, 예: `gemini-3.1-flash-lite-preview`, `gemini-flash-lite-latest`). |
| **`GEMINI_API_KEY`** | `AIzaSy...` | Gemini 텍스트·멀티모달 대화 및 추천 임베딩(`gemini-embedding-001`) 호출용 API 키. |
| **`EXA_API_KEY`** | `...` | 챗봇 실시간 웹 검색(Exa AI) 호출용 API 키. |
| **`QDRANT_URL`** | `https://...cloud.qdrant.io` | Qdrant Cloud 벡터 DB URL (**필수**, 미설정 시 서버 기동 중단). Named Vectors(`text` 768d + `rec` 128d) 영속 저장 및 HNSW ANN 검색. |
| **`QDRANT_API_KEY`** | `...` | Qdrant Cloud 인증용 API 키 (**필수**, 미설정 시 서버 기동 중단). |

### 선택 (운영 권장)

| 변수명 | 기본값 | 설명 |
| :--- | :--- | :--- |
| **`BACKEND_HOST`** | `""` | 클러스터 내부 Gateway 호출 시 전달할 `Host` 헤더 (미설정 시 생략). |
| **`INGEST_MEMBER_KEY_ID`** | `""` | 백엔드 `/ingest/**` HMAC 인증용 키 ID (`ingest.member-keys.*`). |
| **`INGEST_MEMBER_SECRET`** | `""` | 위 키 ID에 대응하는 HMAC-SHA256 시크릿. |
| **`RECOMMENDER_ADMIN_SECRET`** | `""` | `/api/recommender/admin/**` 호출 시 검증할 `X-Admin-Secret` 값. 운영(`prod`)에서 미설정 시 관리자 API `503` 차단. |
| **`QDRANT_COLLECTION`** | `indig_items` | Qdrant 컬렉션 이름. |
| **`LOG_MODE`** | `""` | 개발(`dev`) 전용 상세 로그 모드 (`chatbot` \| `recommend` \| 빈 값: 기본 로그만). 운영(`prod`)에서는 무시됨. |
