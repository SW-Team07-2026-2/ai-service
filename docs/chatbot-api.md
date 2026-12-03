# INDIG AI Service - 챗봇 API 명세서

- **인증**: 모든 `/api/chatbot/**` 요청은 로그인 필수 (`AT` 쿠키 또는 `Authorization: Bearer <token>` 헤더).
- **에러**: 비로그인·토큰 만료 `401`, 입력값 오류 `400`, 첨부파일 용량(20MB) 초과 `413`, 외부 연동(Gemini 업로드 등) 실패 `502`, Redis 연결 불가 `503`.

---

## 엔드포인트 요약

| Method | Endpoint | 인증 | 방식 | 호출 시점 / 용도 |
| :--- | :--- | :---: | :---: | :--- |
| **`GET`** | `/api/chatbot/chat` | 로그인 | JSON | 챗봇 열기 시 최근 대화 기록 조회 (없으면 첫인사 자동 생성) |
| **`DELETE`** | `/api/chatbot/chat` | 로그인 | JSON | 대화 초기화 (단기 기록 삭제 후 새 첫인사 생성) |
| **`POST`** | `/api/chatbot/chat/upload` | 로그인 | Multipart | 채팅 첨부파일 업로드 (최대 20MB, 48시간 임시 보관) |
| **`POST`** | `/api/chatbot/chat` | 로그인 | **SSE** | 질문 전송 및 실시간 답변·UI 액션 스트리밍 |
| **`GET`** | `/health/liveness` | 공개 | JSON | 프로세스 생존 확인 (`{"status": "UP"}`) |
| **`GET`** | `/health/readiness` | 공개 | JSON | Redis 연결 확인 (정상 `200`, 불가 `503`) |

---

## 1. `GET /api/chatbot/chat`

최근 최대 40개 항목(TTL 6시간) 중 사용자·봇 메시지를 반환합니다.

### Response (`200 OK`)
> `messages` 각 항목에는 기본 필드(`id`, `role`, `text`, `time`) 외에 첨부파일(`attachments`) 및 실행된 액션(`action`, `actions`)이 포함될 수 있습니다.

```json
{
  "count": 1,
  "total_count": 1,
  "has_truncated": false,
  "messages": [
    {
      "id": "msg-a1b2c3d4e5f6",
      "role": "bot",
      "text": "안녕하세요! ...",
      "time": "오후 3:20"
    }
  ]
}
```

---

## 2. `DELETE /api/chatbot/chat`

단기 대화 기록을 초기화하고 새 첫인사를 생성해 반환합니다. 응답 형식은 `GET /api/chatbot/chat`과 동일합니다.

---

## 3. `POST /api/chatbot/chat/upload`

### Request (`multipart/form-data`)
- `file`: AI 서버 기준 최대 **20MB** (허용 MIME: `image/*`, `text/*`, `audio/*`, `video/*`, `application/pdf`, `application/rtf`, `application/xml`, `application/json`, `application/javascript`, `text/x-python`, `application/x-sh`, `text/csv`, `text/markdown`, `text/tab-separated-values`)
  > 운영 Gateway(`nginx`) 프록시 환경에서는 요청 본문 제한(`1MiB`, 프론트 `GATEWAY_MAX_UPLOAD_BYTES`)이 먼저 적용됩니다.

### Response (`200 OK`)
반환 객체를 그대로 `POST /api/chatbot/chat`의 `attachments` 배열에 넣어 전송합니다.
```json
{
  "file_uri": "https://generativelanguage.googleapis.com/v1beta/files/...",
  "file_name": "poster.png",
  "media_type": "image/png",
  "url": "https://generativelanguage.googleapis.com/v1beta/files/...",
  "name": "poster.png",
  "type": "image/png"
}
```

---

## 4. `POST /api/chatbot/chat` (SSE)

### Request (`application/json`)
```json
{
  "message": "서울 인디록 공연 찾아줘",
  "attachments": [],
  "client_context": {
    "nickname": "인디팬",
    "device": "pc",
    "current_path": "/concert",
    "chat_presentation": "floating_panel",
    "feed_mode": "recommend",
    "bgm_playing": false
  },
  "action_result": null
}
```
- `message`: 사용자 질문 (서버 최대 **110자**, `CHAT_MAX_MESSAGE_LENGTH=110`). `action_result` 후속 보고 시 빈 문자열 허용.
- `attachments`: `upload` 응답 배열 (선택).
- `client_context`: 현재 사용자·화면 상태 (`nickname`, `current_path`, `device`, `chat_presentation`, `bgm_playing`, `cart_count`, `feed_mode` 등, 선택).
- `action_result`: 프론트 UI 자동 조작 완료/실패 후 후속 보고 객체 (`status`: `"completed" | "aborted" | "failed"`, `completed_steps`, `total_steps`, `details`, `error`, `attempt`, 선택).

### Response (`text/event-stream`)

| `event` | `data` 예시 | 설명 |
| :--- | :--- | :--- |
| **`status`** | `{"status": "thinking", "message": "...", "detail": "..."}` / `{"status": "tool_calling", "tool": "...", "message": "...", "detail": "..."}` | 사고·도구 호출·결과 요약 진행 상태 |
| **`text_delta`** | `{"content": "..."}` | 스트리밍 답변 조각 |
| **`action`** | `{"action": "stop_bgm"}` / `{"action": "ui_sequence", "await_result": true, "steps": [...]}` | 프론트 UI 조작·BGM 제어 명령 |
| **`done`** | `{"status": "completed"}` / `{"status": "awaiting_client_action"}` / `{"status": "limit_exceeded"}` / `{"status": "timeout"}` | 스트림 종료 상태 |
| **`error`** | `{"error": "...", "code": "..."}` | 오류 |

---

## 5. 챗봇 → 메인 백엔드 호출 경로

| 경로 | 용도 | 인증 |
| :--- | :--- | :--- |
| `GET /api/auth/me` | 유저 로그인 검증 | 유저 `AT` 쿠키 / Bearer |
| `GET`/`POST /api/members/me/chat-history` | 장기 기억 조회·저장 | 유저 쿠키 + `X-XSRF-TOKEN` |
| `GET /api/catalog/**`, `GET /api/concerts`, `GET /api/members/**`, `GET /api/cart` | 챗봇 도구(스킬) 실시간 조회 | 공개 / 유저 쿠키 |
