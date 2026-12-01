# INDIG AI Service - 이름 변경, 추천 연결 작업 기록

> chatbot-service 를 ai-service 로 바꾸고, 추천(`/api/recommender`)을 Gateway 와 `/ingest` 에 연결하는 작업입니다.
> 다른 담당자와 에이전트가 무엇이 왜 바뀌었는지 알 수 있게 남깁니다. 단계가 끝날 때마다 1장 상태 표를 고칩니다.
> 비밀 값은 이 문서, 커밋, 로그 어디에도 적지 않습니다. 키 이름만 적습니다.

## 0. 먼저 읽을 것

- 챗봇과 추천 로직은 바꾸지 않습니다. 이 레포에서 바뀌는 코드는 `app/recommender/ingest_client.py` 두 군데와 CI 설정뿐입니다.
- 공개 경로 `/api/chatbot/**` 는 그대로이고 `/api/recommender/**` 가 새로 열립니다. 프론트는 바뀌는 것이 없습니다.
- 아래 두 가지는 Gateway 규칙에 맞춘 것입니다. 되돌리면 추천의 회원 데이터 연동(`/ingest`)이 끊깁니다.
  - `/ingest` 서명은 Base64 입니다. 16진수 문자열이면 401 입니다.
  - `/ingest` 호출에는 `Host` 헤더를 덮어쓰지 않습니다. `BACKEND_HOST`(`api.indig.co.kr`)를 붙이면 404 입니다.
- Redis 이름 `redis-chatbot` 과 ingest 키 ID `recommender-2026-11` 은 그대로 씁니다.

## 1. 진행 상태

| 단계 | 내용 | 상태 |
| :--- | :--- | :--- |
| 1 | Terraform: ECR `indig-ai`, CI 권한(GitHub OIDC)에 `ai-service` 추가 | 대기 |
| 2 | GitHub 레포 이름 `chatbot-service` -> `ai-service` | 대기 |
| 3 | manifests: `services/ai` 추가, Gateway NetworkPolicy 허용 추가 | 대기 |
| 4 | 이 레포: 작업 브랜치 -> `develop_sjw` -> `main` (이미지 `indig-ai`) | 대기 |
| 5 | PC Secret `app-secrets` 에 `ai.*` 키 추가 | 대기 |
| 6 | manifests-onprem: `apps/ai.yaml`, Redis 설정 -> PC 에서 ai-service 기동 | 대기 |
| 7 | gateway: `/api/chatbot` -> ai-service, `/api/recommender/**` 추가 | 대기 |
| 8 | 옛 chatbot 리소스 정리 (manifests, manifests-onprem, Gateway NetworkPolicy) | 대기 |
| 9 | manifests-aws 반영 (AWS 가 꺼져 있어 적용은 안 함) | 대기 |
| 10 | 옛 ECR, 옛 비밀 키 삭제, 모든 레포 develop = main | 대기 |

## 2. 이름 변경

| 항목 | 이전 | 이후 |
| :--- | :--- | :--- |
| GitHub 레포 | `chatbot-service` | `ai-service` (예전 주소는 GitHub 가 넘겨 줌) |
| ECR 이미지 | `indig-chatbot` | `indig-ai` |
| Deployment, Service, 라벨 `app` | `chatbot-service` | `ai-service` |
| ConfigMap | `chatbot-config` | `ai-config` |
| NetworkPolicy | `chatbot-policy` | `ai-policy` |
| manifests 경로 | `services/chatbot/` | `services/ai/` |
| Argo CD 앱 | `chatbot` | `ai` |
| Secret 키 | `chatbot.gemini.api-key`, `chatbot.exa.api-key` | `ai.gemini.api-key`, `ai.exa.api-key` |
| Redis | `redis-chatbot` | 그대로 |
| 공개 경로 | `/api/chatbot/**` | 그대로, `/api/recommender/**` 추가 |
| ingest 키 ID | `recommender-2026-11` | 그대로 |

## 3. 이 레포에서 바뀌는 것

### 3-1. `app/recommender/ingest_client.py`

`build_ingest_headers` 두 군데만 고칩니다. 호출 순서, 재시도, 데이터 처리는 그대로입니다.

| | 이전 | 이후 | 이유 |
| :--- | :--- | :--- | :--- |
| 서명 | `hmac.new(...).hexdigest()` | `base64.b64encode(hmac.new(...).digest()).decode()` | Gateway `IngestSignatureVerifier` 는 서명을 Base64 로 읽음. 16진수면 401 |
| Host | `BACKEND_HOST` 가 있으면 `Host` 로 붙임 | 붙이지 않음 | Gateway `IngestFilter` 는 Host 가 `gateway`, `gateway.indie`, `gateway.indie.svc`, `gateway.indie.svc.cluster.local` 일 때만 받음 |

Gateway 서명 규칙 (참고):

```
서명할 문자열 = METHOD \n PATH?QUERY \n X-Ingest-Timestamp \n X-Ingest-Nonce \n sha256hex(본문)
키           = INGEST_MEMBER_SECRET 문자열의 UTF-8 바이트 (32바이트 이상)
서명         = Base64( HMAC-SHA256(키, 서명할 문자열) )
```

### 3-2. CI, Dockerfile, 문서

- `.github/workflows/ci.yml`: 이미지 `indig-chatbot` -> `indig-ai`, 태그를 고칠 파일 `services/chatbot/kustomization.yaml` -> `services/ai/kustomization.yaml`.
  GitHub Secret 이름(`AWS_ECR_PUSH_ROLE_ARN`, `MANIFESTS_DEPLOY_KEY`)은 그대로입니다.
- `Dockerfile` 빌드 예시 주석의 이미지 이름.
- `docs/deploy.md`: 운영 값 표 (`BACKEND_URL`, Secret 키 이름, manifests 경로, ECR 이름).

## 4. 호출 경로와 Host 헤더

ai-service 는 클러스터 안에서 Gateway(`http://gateway:8080`)를 부릅니다. Gateway 는 경로마다 받는 Host 가 다릅니다.

| 호출 | 경로 | 보내는 Host | 틀리면 |
| :--- | :--- | :--- | :--- |
| 로그인 확인 | `GET /api/auth/me` | `api.indig.co.kr` (`BACKEND_HOST`) | Gateway 가 거절 (`/api/**` 는 `api.indig.co.kr` 만 받음) |
| 장기 기억 조회, 저장 | `/api/members/me/chat-history` | `api.indig.co.kr` | 같음 |
| 카탈로그 동기화 | `GET /api/catalog/**`, `GET /api/concerts` | `api.indig.co.kr` | 같음 |
| 회원 메트릭, 취향 벡터 | `/ingest/members/**` | 덮어쓰지 않음 (`gateway:8080`) | Host 가 `api.indig.co.kr` 이면 404, 서명이 틀리면 401 |

- 이전에는 `BACKEND_URL=https://api.indig.co.kr` 로 바깥(Cloudflare)을 돌아 들어왔습니다. 이 주소로는 `/ingest` 를 부를 수 없어서(바깥에서 403) 내부 주소로 바꿉니다.
- 새 `/ingest` 호출을 추가할 때도 Host 를 덮어쓰지 않습니다.

## 5. Gateway 변경 (gateway 레포)

| 경로 | 대상 | 로그인 | 분당 한도 (회원 ID, 비로그인은 IP) |
| :--- | :--- | :--- | :--- |
| `/api/chatbot/**` | `lb://ai-service` (이전 `chatbot-service`) | 필요 (그대로) | 5 (그대로), 응답 30초 |
| `GET /api/recommender/status`, `/popular/**`, `/similar/**`, `/onboarding/similar` | `lb://ai-service` | 선택 | 120 |
| `POST /api/recommender/semantic-search` | `lb://ai-service` | 선택 | 10 (따로 셈) |
| `GET /api/recommender/{tab}`, `POST /api/recommender/feedback` | `lb://ai-service` | 필요 | 120 |
| `/api/recommender/admin/**` | 바깥에서 404 | - | - |

- 로그인 열은 담당자가 정한 구분(`docs/recommender-api.md` 인증 열, `app/recommender/api.py` 의 `UserUUID` / `OptionalUserUUID`)을 옮긴 것입니다. Gateway 가 새로 정하는 것이 아닙니다.
- Gateway 는 처음 보는 `/api` 경로를 로그인 필수로 막습니다. 그래서 담당자가 공개로 둔 경로만 Gateway 비로그인 허용 목록에 넣고, 나머지는 Gateway 기본값(로그인 필수)으로 둡니다.
- 로그인 여부의 최종 판단은 지금처럼 ai-service 코드가 합니다. 담당자가 구분을 바꾸면 Gateway 를 그에 맞춰 고칩니다.
- 관리자 API 는 클러스터 안에서만 부릅니다. 운영에 `RECOMMENDER_ADMIN_SECRET` 을 넣지 않으므로 지금은 503 입니다.
- Gateway 의 Java 라우트에는 공통 필터(default-filters)가 붙지 않습니다. 추천 라우트에 아래를 직접 넣습니다.
  - CORS 헤더 중복 제거: 챗봇 라우트와 같은 `dedupeResponseHeader("Access-Control-Allow-Origin Access-Control-Allow-Credentials", "RETAIN_UNIQUE")`. ai-service(FastAPI)도 CORS 헤더를 붙여서, 빼면 브라우저가 CORS 오류를 냅니다.
  - 응답 시간 상한: Gateway 기본은 5초입니다. 추천 라우트는 10초로 따로 두고, 서킷 브레이커 `recommender` 를 씁니다.
- 쿠키(`AT`, `RT`, `XSRF-TOKEN`)는 경로 `/`, 도메인 `.indig.co.kr` 이라 `/api/recommender` 에도 따로 설정 없이 붙습니다. 보안 응답 헤더(HSTS, nosniff 등)는 Gateway 가 모든 응답에 붙입니다.
- POST 는 다른 API 와 같이 `XSRF-TOKEN` 쿠키와 `X-XSRF-TOKEN` 헤더가 필요합니다.
- ai-service 장애 때는 기존 챗봇과 같은 방식으로 서킷 브레이커와 fallback 응답을 씁니다.

## 6. 매니페스트

| 레포 | 바뀌는 것 |
| :--- | :--- |
| `manifests` (공용) | `services/ai/` 추가 (kustomization, deployment, service, configmap, networkpolicy). `services/gateway/networkpolicy.yaml` 에 ai-service -> gateway:8080 들어오기, gateway -> ai-service 나가기 추가 (옛 ai-service 설명 주석도 고침). 8단계에서 `services/chatbot/` 삭제 |
| `manifests-onprem` (PC) | `apps/ai.yaml` 추가 (`llm.model` 패치, 기존 chatbot 과 같은 AWS 배치 호환 affinity). `platform-base/redis/redis-chatbot.yaml` 설정과 접근 정책. `scripts/3-secrets.sh` 키 목록. 8단계에서 `apps/chatbot.yaml` 삭제 |
| `manifests-aws` (AWS) | `apps/ai.yaml` 추가 (AWS 배치 affinity), `apps/chatbot.yaml` 삭제. `platform/redis/redis-chatbot.yaml` 설정과 접근 정책. `scripts/apply-secrets.sh`, `scripts/restore-secrets.sh`, `secrets/README.md` 키 이름 |

ai-service NetworkPolicy: 들어오기는 Gateway -> 8000, 나가기는 `redis-chatbot`:6379, gateway:8080, 외부 443 (Gemini, Exa).

- Redis 접근 정책 `redis-chatbot-policy` 는 `app: chatbot-service` 만 받습니다. `app: ai-service` 를 추가하지 않으면 ai-service 가 Redis 에 붙지 못해 Ready 가 되지 않습니다. 전환 동안은 두 라벨을 다 두고, 8단계에서 `chatbot-service` 를 뺍니다.
- PC 의 AWS 배치 호환 affinity 를 빼는 일은 Pod 재시작이 따르는 별도 작업이라, `apps/ai.yaml` 에도 기존 chatbot 과 같은 패치를 그대로 둡니다.
- Argo 앱 `chatbot` 에는 리소스 삭제 finalizer 가 없습니다. `apps/chatbot.yaml` 만 지우면 Application 만 사라지고 chatbot-service Deployment, Service, ConfigMap, NetworkPolicy 는 남아서 계속 돕니다. 8단계에서 finalizer(`resources-finalizer.argocd.argoproj.io`)를 먼저 넣어 동기화한 뒤 지웁니다.
- `manifests/services/ai-service/`, Secret `ai-service-secrets`, `manifests-aws/scripts/apply-kt-secrets.sh` 는 옛 계획(KT 를 클러스터에 붙이던 때)의 ai-service 이고, 이번 ai-service 와 관계없습니다. 손대지 않습니다. `apply-kt-secrets.sh` 가 끝에 안내하는 `rollout restart deployment ai-service` 는 이제 이번 ai-service 를 재시작하므로 따라 하지 마세요.

## 7. 운영 설정값 (`ai-config`, Secret `app-secrets`)

| 환경 변수 | 값, 출처 |
| :--- | :--- |
| `ENVIRONMENT` | `prod` |
| `CORS_ORIGINS` | `https://indig.co.kr` (그대로) |
| `REDIS_URL` | `redis://redis-chatbot:6379/0` (그대로) |
| `BACKEND_URL` | `http://gateway:8080` (이전 `https://api.indig.co.kr`) |
| `BACKEND_HOST` | `api.indig.co.kr` (새로 넣음) |
| `LLM_MODEL` | 환경 패치 (PC 는 `gemini-4-hydrogen`) |
| `INGEST_MEMBER_KEY_ID` | `recommender-2026-11` (새로 넣음) |
| `INGEST_MEMBER_SECRET` | `app-secrets` 의 `ingest.member-keys.recommender-2026-11` (Gateway 가 검증에 쓰는 같은 키) |
| `GEMINI_API_KEY` | `app-secrets` 의 `ai.gemini.api-key` |
| `EXA_API_KEY` | `app-secrets` 의 `ai.exa.api-key` |
| `RECOMMENDER_ADMIN_SECRET` | 넣지 않음 |
| `REC_ARTIFACT_DIR` | 기본값 `/tmp/indig_recommender` (`/tmp` 는 emptyDir) |

## 8. 자원

| | 이전 chatbot | ai-service (PC, AWS 같은 값) |
| :--- | :--- | :--- |
| 메모리 요청 / 한도 | 448Mi / 448Mi | 448Mi / 768Mi |
| CPU 요청 / 한도 | 100m / 500m | 100m / 1000m |
| redis-chatbot | maxmemory 64mb, `allkeys-lru`, 128Mi | maxmemory 128mb, `volatile-lru`, 192Mi |

- 근거: 2026-11-27 ~ 11-30 PC 실측 최대치는 챗봇 105Mi, redis-chatbot 12Mi 입니다.
- 추천이 더해진 뒤 예상은 평소 150~200Mi, 아이템 2,500개 동기화 순간 300Mi 안팎입니다.
- 값은 공용 `services/ai` 기본값에 두고 환경 패치로 덮어쓰지 않습니다. 배포 뒤 `memory.peak` 로 다시 재서 맞춥니다.

## 9. Redis 데이터

| 데이터 | TTL | 사라지면 |
| :--- | :--- | :--- |
| 대화 화면 기록 `{uuid}:chat` (최근 40개) | 6시간 | 원본 없음. 새 첫인사부터 다시 시작 |
| 장기 기억 `{uuid}:ltm` (최근 50개) | 6시간 | 원본은 Member DB. 다음 대화 때 다시 읽어 채움 |
| 추천 색인 스냅샷 `rec:index:snapshot` | 없음 | ai-service 메모리 색인은 그대로. 다음 동기화 때 다시 저장 |
| 회원 취향 벡터 | 24시간 | 15분마다 Member 로 백업됨 |
| 후보, 인기 목록, 검색어 임베딩, 트렌드 | 10분, 3분, 30분, 24시간 | 다시 계산 |

- 정책을 `volatile-lru` 로 바꾸는 이유: 메모리가 차면 TTL 있는 키만 밀어냅니다. TTL 없는 색인 스냅샷이 밀려나 Gemini 로 전부 다시 임베딩하는 일을 막습니다.
- 6단계에서 Redis 가 재시작되면 대화 화면 기록만 비워집니다.

## 10. 배포 순서와 롤백

- 6단계까지는 기존 chatbot-service 가 그대로 사용자를 받고, ai-service 는 옆에 따로 뜹니다 (같은 Redis).
- 7단계 Gateway 전환 뒤 문제가 생기면 Gateway 라우트만 `chatbot-service` 로 되돌리면 됩니다.
- 8단계에서 기존 chatbot 을 지운 뒤에는 이전 이미지로 다시 배포해야 돌아갈 수 있습니다.
- 배포는 PC 만 합니다. AWS 는 꺼져 있어 `manifests-aws` 는 다음에 켤 때 적용됩니다.

## 11. 담당자, 다른 에이전트에게

- 4단계가 `main` 에 들어갈 때까지 `develop_sjw` 에 푸시하지 말아 주세요. 끝나면 알려 드립니다.
- 4단계는 `develop_sjw` -> `main` 으로 합칩니다. 끝나면 `develop` 을 `main` 과 같게 맞추고, PR #11 (`develop_sjw` -> `develop`) 은 닫습니다.
- 레포 이름이 바뀐 뒤 로컬 remote 를 바꿔 주세요: `git remote set-url origin git@github.com:SW-Team07-2026-2/ai-service.git`
- `ingest_client.py` 의 서명(Base64)과 Host 처리를 되돌리지 마세요 (3-1).
- 크롤링 데이터(약 2,500개)를 승인하기 전에 볼 것:
  - 임베딩을 32개씩 쉬지 않고 연속 호출합니다. Gemini 무료 등급 분당 한도에 걸릴 수 있고, 걸리면 그 회차 동기화는 실패하고 이전 색인으로 1시간 뒤 다시 시도합니다.
  - 카탈로그 목록은 종류별로 최대 1,000개(50개 x 20쪽)까지만 읽습니다.
- 회원 탈퇴 때 챗봇 Redis 대화 기록을 지우는 처리는 아직 없습니다 (TTL 6시간으로 사라짐).

## 변경 기록

- 2026-11-30: 문서 작성. 계획 확정, 작업 시작 전.
