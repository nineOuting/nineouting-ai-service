# nineouting-ai-service

AI 회의 중재 어시스턴트의 **AI 서비스**. 백엔드가 보내는 회의 전사 줄을 안건별로 분류하고 요약·결정 상태·의견·할 일을 안건 보드로 정리한다. 회의가 끝나면 회의록 초안을 만들고, 지난 회의록과 첨부 자료를 검색해 챗봇 질문에 답한다.

- 언어와 프레임워크: Python, FastAPI
- 이 저장소의 역할: 전사 입력 수신, 안건 분류, 안건별 요약·상태 판정·의견·할 일 정리, 회의록 초안, 회의록 양식 가져오기, RAG 검색과 챗봇
- 이 저장소가 하지 않는 것: 음성 인식(STT 서버), 회의·사용자 데이터 저장(백엔드), 배포 설정(클라우드)

## 서비스 안에서의 위치

```mermaid
flowchart LR
    A["브라우저"] -->|"음성 (WebSocket)"| B["STT 서버"]
    B -->|"전사 줄 0.5초"| C["백엔드"]
    C -->|"회의 알림: 즉시<br>줄 묶음: 10초"| D["AI 서비스<br>(이 저장소)"]
    C -->|"안건 목록·사용자가 고친 내용"| D
    D -->|"회의 중 요약, 안건 분류, 안건 보드: PUT"| C
    C -->|"회의록 초안 요청, 문서 넣기, 챗봇 질문"| D
    D -->|"회의록 초안, 문서 처리 결과: 콜백"| C
```

- 백엔드가 AI 서비스로 **밀어 주는(push)** 방식이다. 요청은 받는 즉시 응답하고, 요약은 뒤에서 처리한다.
- 회의 중 요약은 AI 서비스가 백엔드로 `PUT`으로 보낸다 (요약이 바뀔 때마다). 형식은 `docs/api/output-contract.md`에 있다.
- 안건 목록(전체)과 사람이 고친 분류는 백엔드가 AI 서비스로 보내고, 줄별 안건 분류 결과는 AI 서비스가 백엔드로 `PUT`한다. 형식은 `docs/api/agenda-contract.md`에 있다.
- 안건별 요약·상태·의견·할 일, 미결 안건, 오늘 회의 요약은 안건 보드 하나에 담아 `PUT`한다.
- 회의록 초안(`minutes/`)과 RAG·챗봇(`rag/`)은 같은 서버의 `/internal/minutes`, `/internal/rag` 주소로 받는다.

## 현재 상태

| 기능 | 상태 | 설명 |
|---|---|---|
| 전사 입력 수신 | 구현 | 회의 알림(시작·멈춤·재개·종료)과 줄 묶음을 받는 FastAPI 서버 |
| 입력 변환 | 구현 | 백엔드 형식(camelCase)을 요약 코드 내부 형식으로 변환 |
| 끝난 회의 요약 | 구현, 1차 평가 완료 | 회의가 끝난 뒤 전사 전체를 요약 |
| 회의 중 주기 요약 | 구현, 1차 평가 완료 | 회의 중 2분 구간을 1분마다 갱신 |
| 회의 중 요약 전달 | 구현 | 요약이 바뀔 때마다 백엔드로 PUT. 실패하면 재시도 3회 (`BACKEND_BASE_URL`을 설정했을 때) |
| 묶음 번호 확인과 재시작 복구 | 구현 | 번호가 이어지지 않으면 `409` + `expectedBatch`, 백엔드가 그 번호부터 다시 보냄 |
| 토큰 사용량 지표 | 구현 | OpenTelemetry `gen_ai.client.token.usage`, `GET /metrics` |
| 프롬프트 캐시 지표 | 구현 | 입력 토큰 중 캐시에서 읽은 수 `ai.llm.input_tokens.cache_read`, 캐시에 쓴 수 `ai.llm.input_tokens.cache_write`(카운터, 속성은 토큰 사용량 지표와 같음). 적중률 = cache_read ÷ `gen_ai.client.token.usage`(input)의 합. 응답에 캐시 칸이 없으면 세지 않고, 쓰기 토큰은 공급자가 알려 줄 때만 센다. 읽은 토큰은 일반 입력보다 싸고 쓴 토큰은 더 비쌀 수 있으므로(공급자 가격표 확인) DEV에서 `/metrics`로 적중률과 쓰기량을 본 뒤 호출 구조(지시문을 앞에 고정)를 조정한다. 회의 진행 중 처리 호출만 대상(RAG·회의록 초안 제외). gpt-6-luna 는 읽기·쓰기 토큰을 모두 알려 준다(2026-11-24 실측: 처음 호출은 입력 3,470토큰 중 3,467이 쓰기, 같은 앞부분의 두 번째 호출은 3,458이 읽기) |
| Bedrock 호출 | 미구현 | 리전·모델 ID 확인 후 추가 |
| 안건 자동 분류 | 구현, 1차 평가 완료 | 줄마다 안건 하나 또는 해당 없음. 직전 대화와 사람이 고친 예를 함께 보여 줌. 사람이 고친 줄은 고정. 결과는 새로 분류했거나 바뀐 줄만 PUT (`docs/eval/agenda-classification-eval-v1.md`) |
| 안건별 요약 | 구현, 1차 평가 완료 | 안건마다 그 안건의 줄만 모아 2~3문장으로 요약하고 문장마다 근거 줄을 붙임. 사람이 고친 문장은 고정하고 근거가 달라지면 "확인 필요" 표시. 안건 보드 전체 상태를 PUT (`docs/api/agenda-summary-contract.md`, 평가 `docs/eval/agenda-summary-eval-v1.md`) |
| 안건 상태 판정 | 구현 | 안건마다 아직 안 다룸·논의 중·결정·미결·결정 확인 필요 중 하나와 근거 줄을 안건 보드에 담음. 줄이 있는 안건만 모델이 결정 여부를 판정하고, 결정에는 근거 줄이 필수. AI가 낸 결정은 이후 재판정에서 바꾸지 않고, 사용자가 정한 상태를 우선함 (`docs/api/agenda-status-contract.md`) |
| 안건별 의견·할 일 정리 | 구현, 1차 평가 완료 | 안건마다 주요 의견·근거와 할 일(담당자·기한)을 안건 보드에 담음. 의견과 할 일은 모델을 따로 부르고 그 안건의 원문 줄만 입력으로 씀. 참석자 명단은 안건 목록 요청의 선택 필드로 받아 담당자 이름을 코드로 맞춤. 사람이 고친 항목은 고정하고 근거가 달라지면 "확인 필요" 표시 (`docs/api/agenda-opinions-contract.md`, 평가 `docs/eval/agenda-items-eval-v1.md`) |
| 주제 변경 감지·새 안건 제안 | 구현, 평가 전 | 등록된 안건과 관계없는 이야기(해당 없음)가 끊김 없이 60초 이어지면 안건 보드 `offTopic`에 새 안건 제안(제목 포함)을 담음. 무시한 뒤 180초 더 이어지면 "지금 다른 이야기" 알림. 감지는 분류 결과만 읽고, 모델은 제목을 만들 때 한 번만 부름 (`docs/api/agenda-offtopic-contract.md`) |
| 전사 속 용어 | 구현, 합성 평가 통과, 형식 v1.0 확정. 기본값은 꺼짐, 운영 환경은 켬 | 회의 중 전사에 나온 낯선 용어와 한 줄 뜻의 목록을 안건과 상관없이 따로 보냄. 화면은 이 목록으로 전사에서 용어를 칠하고 마우스를 올리면 뜻을 보여 줌. 팀 용어집에 있는 말은 모델 없이, 없는 말은 모델로 찾아 코드가 근거를 확인함. `TRANSCRIPT_TERMS=1`일 때만 동작 (`docs/api/transcript-terms-contract.md`) |
| 미결 안건 추출 | 구현, 모델 호출 없음 | 종료 버튼을 누르면 안건 상태를 종료 확정으로 가정해 다음 회의로 넘길 후보(미결·아직 안 다룸·결정 확인 필요)와 지금까지의 논의 요약(AI-03 요약 문장)을 안건 보드 `leftover`에 담음. 종료 직전 마지막 판정(flush)을 한 번 하고, 이어서 논의하기로 거둘 수 있음 (`docs/api/agenda-leftover-contract.md`) |
| 오늘 회의 요약 정리본 | 구현, 모델 호출 없음 | 종료 버튼을 누르면(미결 안건과 같은 시점) 안건마다 상태·판정 근거·요약 문장·의견·할 일을 묶은 정리본을 안건 보드 `todaySummary`에 담음. 새로 요약하지 않고 보드의 값을 복사해 배치만 하며 결정 문장은 만들지 않음(회의록 초안이 판정 근거로 씀) (`docs/api/agenda-today-summary-contract.md`) |
| 회의록 초안 | 구현 | 회의 끝 요약(`todaySummary`)과 양식을 받아 칸마다 근거가 붙은 줄 목록을 만들고 콜백으로 돌려줌. 칸 배치, 표 채우기, 받아쓰기 오류 교정, 문장 다듬기에 모델을 쓰고 결과는 코드로 검사함. `MINUTES_DATABASE_URL`이 있을 때만 켜짐 (`minutes/README.md`, `docs/api/minutes-draft-contract.md`) |
| 회의록 양식 가져오기 | 구현 | 양식 파일(PDF, 워드)에서 항목의 제목, 기록 방식, 표 열 개수, 머리글·바닥글을 읽음 (`docs/api/template-import-contract.md`) |
| RAG 문서 넣기·검색·답변 | 구현 | 확정 회의록과 첨부 문서(PDF, 워드, 엑셀, 텍스트)를 나눠 pgvector에 저장하고, 검색한 근거의 번호를 붙여 답함 (`rag/README.md`) |
| 회의 중 챗봇 | 구현 | 지난 회의록, 첨부 자료, 진행 중인 회의, 일반 지식으로 답함. 답을 나눠 보내는 스트리밍 주소도 있음 (`docs/api/rag-chat-contract.md`, `docs/api/rag-chat-stream-contract.md`) |

`LLM_PROVIDER`의 기본값은 `echo`(모델을 부르지 않는 테스트용)이고, 운영 환경은 `openai`를 쓴다. 첫 평가(`docs/eval/`의 안건 분류·안건 요약)는 Gemini로 했다.

## 폴더 구조

| 경로 | 내용 |
|---|---|
| `server/` | 수신 서버. `main.py`는 주소, `service.py`는 회의별 상태·묶음 번호 확인, `publisher.py`는 요약 전송, `metrics.py`는 토큰 지표, `selftest.py`는 자체 시험 |
| `summary/meeting_summary.py` | 끝난 회의 요약 |
| `summary/meeting_live_summary_v2.py` | 회의 중 주기 요약 |
| `summary/agenda_classifier.py` | 안건 자동 분류 |
| `summary/eval_agenda.py` | 안건 분류 평가 (기본은 비용 0, 유료 호출은 옵션을 켜야 함) |
| `summary/agenda_summarizer.py` | 안건별 요약 |
| `summary/agenda_status.py` | 안건 상태 판정, 결정 고정, 사용자가 정한 상태 반영 |
| `summary/agenda_opinions.py`, `summary/agenda_todos.py` | 안건별 의견 정리, 할 일 추출 |
| `summary/agenda_offtopic.py` | 주제 변경 감지·새 안건 제안 |
| `summary/agenda_leftover.py` | 미결 안건 추출 (종료 버튼 요청 상태, 넘길 후보 거르기. 모델을 부르지 않음) |
| `summary/agenda_today_summary.py` | 오늘 회의 요약 정리본 조합 (안건별 묶음. 모델을 부르지 않음) |
| `summary/eval_today_summary.py` | 정리본 정합성 점검 (확정 정답으로 만든 보드로 조합이 맞는지 확인. 모델 호출 없음, 비용 0원) |
| `summary/eval_agenda_offtopic.py` | 주제 변경 감지 평가 (오경보 확인은 비용 0, 제목 점검은 유료 옵션) |
| `summary/eval_ragas_summary.py` | 저장한 안건 요약 결과를 ragas Faithfulness로 다시 채점 (문장별 인용 충실도, 안건별 핵심 포함). 여러 버전을 한 번에 비교. `--dry-run`은 비용 0, 채점은 유료 옵션. 의존성은 `requirements-eval.txt` |
| `summary/input_adapter.py` | 입력 변환 (전사 줄, 안건 목록, 고친 분류) |
| `minutes/` | 회의록 초안 (접수 주소, 대기열·작업자, 칸 배치)과 양식 가져오기. 설명은 `minutes/README.md` |
| `rag/` | 문서 읽기·나누기·임베딩·검색, 답변, 회의 중 챗봇. 설명은 `rag/README.md` |
| `shared/` | `rag/`와 `minutes/`가 같이 쓰는 AI 연결·콜백 코드, 개인정보 가리기. 설명은 `shared/README.md` |
| `docs/api/input-contract.md` | **백엔드 → AI 서비스 입력 형식** (필드, 규칙, 협의 상태) |
| `docs/api/output-contract.md` | **AI 서비스 → 백엔드 회의 중 요약 형식** |
| `docs/api/agenda-contract.md` | **안건 목록·분류 결과·고친 분류 형식** |
| `docs/api/` 나머지 | 안건 보드의 각 칸, 회의록 초안, 양식 가져오기, 챗봇, 전사 속 용어 형식 |
| `docs/eval/` | 평가 결과 |
| `examples/api/` | 입력·출력 형식 예시 JSON |
| `Dockerfile`, `requirements.txt`, `.env.example` | 실행·배포용 |

## 다른 팀이 알아야 할 것

### 백엔드

- 입력 형식은 `docs/api/input-contract.md`를 기준으로 한다. 예시는 `examples/api/`에 있다.
- 받는 주소는 아래와 같다.

| 용도 | 주소 |
|---|---|
| 회의 알림 | `POST /internal/meetings/{meetingId}/events` |
| 줄 묶음 | `POST /internal/meetings/{meetingId}/batches` |
| 수신 현황 (전사 내용 없음) | `GET /internal/meetings/{meetingId}/status` |
| 안건 목록 전체 (덮어쓰기) | `PUT /internal/meetings/{meetingId}/agendas` |
| 사람이 고친 분류 | `POST /internal/meetings/{meetingId}/agenda-corrections` |
| 사람이 고친 요약 | `POST /internal/meetings/{meetingId}/agenda-summary-edits` |
| 사람이 고친 의견·할 일 | `POST /internal/meetings/{meetingId}/agenda-item-edits` |
| 사람이 고친 결정 내용 | `POST /internal/meetings/{meetingId}/decision-edits` |
| 사용자가 정한 결정할 사항 상태 | `POST /internal/meetings/{meetingId}/status-edits` |
| 새 안건 제안을 무시했다는 알림 | `POST /internal/meetings/{meetingId}/off-topic-actions` |
| 종료 버튼·이어서 논의하기 알림 | `POST /internal/meetings/{meetingId}/end-requests` |
| 회의록 초안 요청 | `POST /internal/minutes/drafts` |
| 회의록 양식 가져오기 | `POST /internal/minutes/template-imports` |
| RAG 문서 넣기 | `POST /internal/rag/documents` |
| RAG 문서 상태 조회·지우기 | `GET`, `DELETE /internal/rag/documents/{sourceType}/{docId}` |
| 워크스페이스 문서 전체 지우기 | `DELETE /internal/rag/workspaces/{workspaceId}` |
| RAG 답변 | `POST /internal/rag/answer` |
| 회의 중 챗봇 (한 번에, 스트리밍) | `POST /internal/rag/chat`, `POST /internal/rag/chat/stream` |
| 상태 확인 | `GET /health` |

- 응답 (자세한 내용은 입력 형식 문서 7장)

| 상황 | 응답 |
|---|---|
| 정상 접수 | `200` + `{"accepted": true}` |
| `batch` 번호가 이어지지 않음, 재시작해서 모르는 회의 | `409` + `{"expectedBatch": N}`. N번부터 보냈던 그대로 다시 보낸다 |
| 형식 오류, 주소와 본문의 `meetingId` 불일치 | `400` + `{"error": "INVALID_INPUT"}` |
| 아직 받을 수 없음 (종료 중, LLM 설정 누락) | `503`. 10초 뒤 다시 보낸다 |

- `batch` 번호는 1부터 빠짐없이 이어져야 한다. 같은 번호를 다시 보내면 무시한다.
- `end` 알림 뒤에 도착한 줄 묶음은 무시하므로, 마지막 줄 묶음을 먼저 보낸 뒤 `end`를 보낸다.
- 회의 중 요약은 AI 서비스가 `PUT {백엔드 주소}/internal/meetings/{meetingId}/live-summary`로 보낸다 (`docs/api/output-contract.md`).
- 줄별 안건 분류 결과는 `PUT {백엔드 주소}/internal/meetings/{meetingId}/agenda-classification`으로 보낸다. 새로 분류했거나 바뀐 줄만 담고, 회의 종료 뒤에는 `final: true` 결과를 보낸다. 안건 목록이 아직 없으면 줄을 모아 두었다가 목록이 오면 분류한다 (`docs/api/agenda-contract.md`).
- 안건별 요약은 `PUT {백엔드 주소}/internal/meetings/{meetingId}/agenda-board`로 보낸다. 안건 목록의 모든 안건을 담은 전체 상태이고, 담을 값이 바뀌었을 때만 보내며 1초에 한 번보다 자주 보내지 않는다. 가장 큰 `version`이 최신이다 (`docs/api/agenda-summary-contract.md`).
- 새 안건 제안은 같은 안건 보드의 `offTopic`에 담는다. 제안이 없으면 `null`이고, 사용자가 제안을 닫으면 백엔드가 `POST .../off-topic-actions`로 알린다 (`docs/api/agenda-offtopic-contract.md`).
- 미결 안건 목록은 같은 안건 보드의 `leftover`에 담는다. 종료 버튼 요청이 없으면 `null`, 남은 안건이 없으면 `agendas`가 빈 배열이다. 사용자가 회의 종료를 누르면 백엔드가 `POST .../end-requests`(`request`)로, 이어서 논의하기를 고르면 `cancel`로 알린다. `end`는 회의가 정말 끝날 때만 보낸다 (`docs/api/agenda-leftover-contract.md`).
- 전사 속 용어 목록은 `PUT {백엔드 주소}/internal/meetings/{meetingId}/transcript-terms`로 보낸다. 안건 보드와 따로, 안건이 없는 회의에서도 나간다. 이 회의에서 찾은 용어 전체이고, 바뀌었을 때만 보내며 1초에 한 번보다 자주 보내지 않는다. 회의가 끝나면 `final: true`로 한 번 보낸다. 가장 큰 `version`이 최신이다. `TRANSCRIPT_TERMS=1`일 때만 보낸다 (`docs/api/transcript-terms-contract.md`).
- 오늘 회의 요약 정리본은 같은 안건 보드의 `todaySummary`에 담는다. 채워지는 시점은 `leftover`와 같고(종료 버튼 요청 뒤, 이어서 논의하기를 받으면 `null`, 회의가 끝나면 마지막 값), 만들다 실패하면 이 칸만 `null`로 나간다 (`docs/api/agenda-today-summary-contract.md`).
- 일시적 실패(408, 429, 5xx, 연결 오류)는 1, 2, 4초 간격으로 3번 다시 보내고, 그 밖의 4xx는 버린다. 백엔드가 어떤 4xx를 돌려주는지는 연동 때 확인한다.

### 클라우드

- 이미지는 `Dockerfile`로 만들고 포트는 `8000`이다. 배포 설정은 cn 팀이 맡는다.
- 설정은 환경변수로 주입한다 (아래 표). 비밀키는 이미지에 넣지 않는다.
- 토큰 사용량 지표는 `GET /metrics`(Prometheus 형식)로 열려 있고, `OTEL_EXPORTER_OTLP_ENDPOINT`를 설정하면 OTLP로도 보낸다. 작업 종류는 `ai.task` 속성이며 `live_summary`(회의 중 요약), `draft`(끝난 회의 요약), `agenda_classification`(안건 분류), `agenda_summary`(안건별 요약), `agenda_status`(안건 상태 판정), `agenda_opinions`(안건별 의견 정리), `agenda_todos`(안건별 할 일 추출), `agenda_offtopic`(새 안건 제목 제안) 여덟 가지다.
- CPU·메모리 요구량은 측정 전이다.

| 환경변수 | 설명 | 기본값 |
|---|---|---|
| `LLM_PROVIDER` | `echo`, `gemini`, `anthropic`, `openai` | `echo` |
| `LLM_MODEL` | 모델 이름 | 없음 |
| `LLM_FALLBACK_MODEL` | 폴백 모델. 기본 모델 호출이 예외로 실패하면 이 모델로 한 번 더 부름. 검증 실패(근거 오류 등)는 폴백하지 않음. 서버에서만 적용(평가 스크립트·CLI는 폴백 안 함) | 없음 (폴백 안 함) |
| `LLM_FALLBACK_PROVIDER` | 폴백 모델의 공급자 (`gemini`, `anthropic`, `openai`) | 기본 모델과 같음 |
| `LLM_FALLBACK_COOLDOWN_SEC` | 기본 모델이 실패한 뒤 이 시간 동안은 기본 모델을 건너뛰고 폴백만 부름. 끝나면 한 번 다시 시험 | 60 |
| `LLM_TIMEOUT_SEC`, `LLM_MAX_RETRIES` | OpenAI 요청 제한 시간(초)과 SDK 자동 재시도 횟수. 안 넣으면 SDK 기본값(제한 시간 10분, 재시도 2번)이라 폴백까지 오래 걸림. 폴백을 쓰면 제한 시간 60, 재시도 1 정도를 권장 | SDK 기본값 |
| `LLM_MAX_CONCURRENT`, `LLM_QUEUE_TIMEOUT_SEC`, `LLM_QUEUE_WARN_SEC` | **회의 진행 중 모델 호출의 서버 전체 동시 수 상한**(`summary/call_limit.py`). 회의 하나가 동시에 최대 5~6개를 부르므로(`AGENDA_PARALLEL=1`) 회의가 늘면 OpenAI 분당 제한(429)에 닿을 수 있다. 상한을 넘는 호출은 줄을 서서 자리가 나면 나간다(대체로 먼저 온 순서, 회의별 공평함은 보장하지 않음). `LLM_MAX_CONCURRENT` 0 이면 상한 없음(기본, 예전 동작), 1~1000 정수. `LLM_QUEUE_TIMEOUT_SEC` 는 기다리는 최대 시간(기본 0 = 끝까지). 넘으면 이 호출만 실패로 처리하고(모델 실패가 아니라 폴백·기본 모델 쉬기는 하지 않음), 회의 단계는 기존 실패 처리를 따른다. `LLM_QUEUE_WARN_SEC`(기본 10) 이상 기다린 호출은 경고 로그. RAG 답변과 회의록 초안은 대상이 아니다(요청 단위로 적게 나가고 사용자가 기다리는 호출). 상한을 켜기 전에도 나가 있는 수는 지표로 센다: `ai.llm.calls.in_flight`, `ai.llm.calls.waiting`, `ai.llm.calls.in_flight_peak`, `ai.llm.calls.limit`. DEV 에서 `in_flight_peak` 을 재 본 뒤 상한을 정한다. 틀린 값이면 서버가 뜨지 않는다 | 0 (상한 없음) |
| `LLM_REASONING_EFFORT`, `LLM_REASONING_EFFORT_<작업>` | OpenAI 추론 강도(`reasoning_effort`). 안 넣으면 모델 기본값(gpt-6-luna는 medium). 작업별 값(예: `LLM_REASONING_EFFORT_AGENDA_STATUS`, 작업 이름은 대문자)이 공통 값보다 우선. 폴백 모델에는 넣지 않음. 모델이 받는 값인지 먼저 시험할 것 | 모델 기본값 |
| `BATCH_COALESCE_MAX` | 처리가 도착 속도를 못 따라가 대기열에 줄 묶음이 밀렸을 때, 한 번에 합쳐서 처리할 최대 개수(1~10). 밀린 묶음의 줄을 순서대로 모두 넣은 뒤 분류와 안건 단계를 한 번만 돌아 모델 호출이 줄고 따라잡는다. 종료·종료 버튼 같은 다른 일감을 만나면 거기서 멈춰 순서를 지킨다. 한 묶음의 처리 시간 자체는 줄지 않는다. `1` 또는 안 넣으면 지금처럼 하나씩 | `1` |
| `MEETING_RETAIN_SEC` | 끝난 회의의 상태를 메모리에 남겨 두는 시간(초). 지나면 상태와 일꾼 스레드를 정리하고, 정리한 회의로 뭐가 와도 끝난 회의로 보고 무시한다. 받는 요청마다 한 번 훑으며 따로 타이머는 없다. `0`이면 정리하지 않는다(예전 동작). 정리 뒤에는 `GET .../status`가 404다 | 3600 |
| `MEETING_WORKER_REST_SEC` | 회의에 일감이 이 시간(초) 동안 없으면 그 회의의 일꾼 스레드(전사 속 용어 일꾼 포함)를 쉬게 한다(0~86400). `end` 없이 조용해진 회의의 스레드가 계속 남지 않게 한다. 회의 상태는 지우지 않으므로 다음 묶음·알림이 오면 일꾼을 다시 띄워 이어서 처리한다(재전송 없음). `AGENDA_IDLE_FLUSH_SEC`를 함께 켜면 기다리던 줄을 처리한 뒤에 쉰다. 쉰 횟수는 `GET .../status`의 `workerRests`. `end` 없는 회의의 상태는 여전히 메모리에 남는다 | 0 (꺼짐) |
| `AGENDA_PARALLEL` | `1`이면 분류를 마친 직후의 안건 단계(상태 판정, 안건 요약, 의견, 할 일, 주제 변경)를 동시에 돌리고, 모두 끝난 뒤에 미결 안건과 보드를 한 번만 보냄. 단계들이 서로의 결과를 읽지 않아 결과는 같고 묶음당 처리 시간만 줄어듦. 동시에 나가는 모델 호출이 회의당 최대 5개라 API 속도 제한을 확인할 것. `0` 또는 안 넣으면 지금처럼 차례로 | `0` |
| `WINDOW_SEC` | 요약 구간 길이(초) | 120 |
| `REFRESH_SEC` | 구간 갱신 주기(초) | 60 |
| `MAX_CALLS_PER_MEETING` | 회의당 모델 호출 상한 | 60 |
| `BACKEND_BASE_URL` | 회의 중 요약을 보낼 백엔드 주소. 비우면 보내지 않음 | 없음 |
| `LIVE_SUMMARY_PATH` | 요약을 보낼 경로 | `/internal/meetings/{meeting_id}/live-summary` |
| `AGENDA_CLASSIFICATION_PATH` | 안건 분류 결과를 보낼 경로 (`BACKEND_BASE_URL`과 같은 주소로) | `/internal/meetings/{meeting_id}/agenda-classification` |
| `CLASSIFY_REFRESH_SEC` | 안건 분류 모델 호출 간격(음성 시간 초) | 30 |
| `MAX_CLASSIFY_CALLS_PER_MEETING` | 회의당 안건 분류 호출 상한 | 200 |
| `AGENDA_BOARD_PATH` | 안건 보드를 보낼 경로 (`BACKEND_BASE_URL`과 같은 주소로) | `/internal/meetings/{meeting_id}/agenda-board` |
| `TRANSCRIPT_TERMS_PATH` | 전사 속 용어 목록을 보낼 경로 (`BACKEND_BASE_URL`과 같은 주소로) | `/internal/meetings/{meeting_id}/transcript-terms` |
| `AGENDA_SUMMARY_REFRESH_SEC` | 안건에 새 줄이 1개뿐일 때 요약을 기다리는 시간(음성 시간 초). 2개 이상이면 바로 요약 | 60 |
| `MAX_AGENDA_SUMMARY_CALLS_PER_MEETING` | 회의당 안건별 요약 호출 상한 (비용을 추정한 뒤 다시 정함) | 300 |
| `AGENDA_UNASSIGNED_SEGMENT_SEC` | 안건 없이 시작한 회의의 전체 묶음 요약을 나누는 회의 시간 구간(음성 시간 초). 구간마다 따로 요약. `0`이면 나누지 않고 회의 전체를 문장 3개까지 요약 (`docs/api/no-agenda-contract.md`) | 300 |
| `AGENDA_UNASSIGNED_SEGMENT_SENTENCES` | 전체 묶음 구간마다 문장 수. 1 이상의 정수 | 1 |
| `AGENDA_SUMMARY_PROMPT` | 안건 요약 프롬프트 버전. `v1`은 지금 방식(받아쓰기 오류를 고쳐 쓰지 않고 명사형 어미). `v7`은 맥락으로 분명한 받아쓰기 오류를 고쳐 쓰고 정정 목록을 검사하며 해요체로 씀. `v8`은 `v7`에 더해 마침표까지 해요체로 쓰고 숫자·날짜·요일을 「」나 환산 없이 전사 표기 그대로 씀. 합성 대본 4개 평가에서 일부 기준(몰래 교정 0, 핵심 포함)이 미달이었고 실제 회의로는 아직 확인하지 않았음. 값이 `v1`~`v8`이 아니면 시작할 때 설정 오류. 실제 회의로 확인하기 전에는 `v1` | `v1` |
| `LIVE_SUMMARY_PROMPT` | 회의 중 주기 요약 프롬프트 버전. 기본 `v1`은 지금 방식(명사형 어미, 숫자를 「」로 인용하고 괄호로 환산). `v2`는 해요체 + 마침표, 숫자·날짜·요일을 전사 표기 그대로 쓰고 끊긴 마지막 한마디는 새 항목으로 만들지 않음. 값이 `v1`·`v2`가 아니면 시작할 때 설정 오류. 실제 회의로 확인하기 전이라 기본은 `v1` | `v1` |
| `AGENDA_STATUS_REFRESH_SEC` | 안건에 새 줄이 1개뿐일 때 상태 판정을 기다리는 시간(음성 시간 초). 2개 이상이면 바로 판정 | 60 |
| `AGENDA_STATUS_RECHECK_DECIDED` | `1`이면 AI가 낸 결정이 잠긴 안건은 새 줄이 1개여도 기다리지 않고 바로 다시 판정한다 (결정을 뒤집는 재논의를 빨리 "확인 필요"로 알림). `0`이면 예전처럼 기다린다. 모델 호출이 늘 수 있다 (안건마다 묶음당 최대 1번) | 1 |
| `AGENDA_IDLE_FLUSH_SEC` | 켜면(1~600) 줄 묶음이 이 시간(실제 초) 동안 안 오거나 `pause` 알림을 받았을 때, 안건 분류·상태·안건 요약의 대기(분류 30초, 새 줄 1개면 60초)를 건너뛰고 한 번 처리함. 말이 멈추거나 일시정지하면 방금 한 말이 다음 줄이 올 때까지 반영되지 않던 것을 줄임. 종료를 확정하지 않고, 같은 상태에서는 한 번만 하며, 대기 중인 줄이 없으면 모델을 부르지 않음. 의견·할 일의 대기는 그대로임. 횟수는 상태 조회 `idleFlushes`. 호출이 조금 늘 수 있어 실제 회의로 확인하기 전에는 `0`(꺼짐). 줄 묶음이 약 10초마다 오므로 10보다 크게 둠 | `0` |
| `MAX_AGENDA_STATUS_CALLS_PER_MEETING` | 회의당 안건 상태 판정 호출 상한 (비용을 추정한 뒤 다시 정함) | 300 |
| `AGENDA_OPINION_REFRESH_SEC` | 안건에 새 줄이 4개 미만일 때 의견 정리를 기다리는 시간(음성 시간 초). 4개 이상이면 바로 정리 | 60 |
| `AGENDA_OPINION_MIN_LINES` | 의견 정리를 시작하는 안건의 최소 줄 수 | 4 |
| `MAX_AGENDA_OPINION_CALLS_PER_MEETING` | 회의당 의견 정리 호출 상한 (비용을 추정한 뒤 다시 정함) | 300 |
| `AGENDA_OPINION_PROMPT` | 안건 의견 정리 프롬프트 버전. `v1`은 지금 방식(받아쓰기 오류를 고쳐 쓰지 않고 원문을 「」로 인용). `v2`는 안건 요약 `v8`처럼 맥락으로 분명한 받아쓰기 오류를 고쳐 쓰고 정정 목록을 코드가 검사하며, 숫자·날짜·요일은 「」 없이 전사 표기 그대로 씀. 합성 대본으로도 아직 평가하지 않았고 실제 회의로도 확인하지 않았음. `v3`는 `v1` 기준으로 논의에 나온 사실·현황(이미 한 일, 공유된 것, 전달된 방침, 금액)도 근거로 담고, 답이 나온 우려·질문은 물음과 답을 묶어 의견으로 씀("합의되지 않은 의견" 칸에는 안 풀린 것만). `AGENDA_OPINION_MIN_LINES=2`와 함께 실제 회의 2건으로 평가함. 값이 `v1`·`v2`·`v3`가 아니면 시작할 때 설정 오류 | `v1` |
| `AGENDA_TODO_REFRESH_SEC` | 안건에 새 줄이 4개 미만일 때 할 일 추출을 기다리는 시간(음성 시간 초). 4개 이상이면 바로 추출 | 60 |
| `MAX_AGENDA_TODO_CALLS_PER_MEETING` | 회의당 할 일 추출 호출 상한 (비용을 추정한 뒤 다시 정함) | 300 |
| `AGENDA_TODO_PROMPT` | 안건 할 일 추출 프롬프트 버전. `v1`은 지금 방식. `v2`는 의견의 `v2`와 같은 받아쓰기 맥락 교정과 숫자 표기 규칙을 씀(이름과 기한은 고치지 않고 근거 줄의 글자 그대로). 평가·실회의 확인 전. `v3`는 `v1` 기준으로 일하는 방식·태도에 대한 말과 이미 끝낸 일을 빼고, 보고·전달 같은 짧은 예정은 넣으며, 문장에 담당자·받아쓰기 설명을 섞지 않음(실제 회의 2건 평가). 값이 `v1`·`v2`·`v3`가 아니면 시작할 때 설정 오류 | `v1` |
| `AGENDA_OFFTOPIC_SEC` | 해당 없음이 이만큼 이어지면 새 안건 제안(음성 시간 초) | 60 |
| `AGENDA_OFFTOPIC_LONG_SEC` | 제안을 무시한 뒤 이만큼 더 이어지면 "지금 다른 이야기" 알림(초) | 180 |
| `MAX_AGENDA_OFFTOPIC_CALLS_PER_MEETING` | 회의당 새 안건 제목 호출 상한 (평가 뒤 다시 정함) | 20 |
| `TRANSCRIPT_TERMS` | `1`이면 전사 속 용어를 켬: 용어 목록을 따로 보내고 용어 후보를 찾는 모델도 부름. `0`이나 비우면 끔(목록을 보내지 않고 모델도 안 부름). `0`·`1`이 아니면 시작할 때 설정 오류. 실제 회의로 용어 후보를 평가하기 전에는 `0` | `0` |
| `TRANSCRIPT_TERMS_GLOSSARY_PATH` | 팀 용어집 JSON 경로. 용어집에 있는 말은 모델 없이 목록에 넣고 `name`(화면에 보일 이름)·`aliases`(같은 뜻의 다른 표기)도 낸다. 경로가 있는데 파일이 없거나 형식이 틀리면 시작할 때 설정 오류. 비우면 모델 길만. `TRANSCRIPT_TERMS=1`일 때만 읽음 | 없음 |
| `TRANSCRIPT_TERMS_REFRESH_SEC` | 새 줄이 모자라도 이만큼(음성 시간 초) 지나면 용어 후보를 찾음. 기본은 새 줄이 든 묶음마다 찾으므로 거의 쓰이지 않음 | 60 |
| `MAX_TRANSCRIPT_TERMS_CALLS_PER_MEETING` | 회의당 용어 후보 찾기 호출 상한 (넘으면 모델 길만 멈추고 용어집 길은 계속) | 400 |
| `LLM_REASONING_EFFORT_TRANSCRIPT_TERMS` | 용어 후보 찾기 모델의 추론 강도. 켤 때 `low`로 넣음(평가한 설정, `docs/eval/transcript-terms-eval-v1.md`). 비우면 모델 기본값 | 모델 기본값 |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 토큰 지표를 OTLP(HTTP)로도 보낼 주소 | 없음 |
| `LOG_LEVEL` | 로그 수준 | `INFO` |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` | `LLM_PROVIDER`에 맞는 키가 필요. 없으면 `503` | 없음 |

회의록 초안(`MINUTES_*`)과 RAG(`RAG_*`)의 환경변수는 `minutes/README.md`, `rag/README.md`에 있다.

### 로그와 개인정보

- 로그와 상태 조회에는 전사 내용을 남기지 않는다. 회의 번호, 묶음 번호, 개수, 예외 이름만 남긴다.
- 회의 중재 AI(`summary/`, `server/`)가 외부 모델로 보내는 글은 `summary/meeting_summary.py` 의 `call_llm` 한 곳에서 `shared/masking.py` 의 `masked_call` 로 개인정보를 가린 뒤 나가고, 답에서 되돌린다. 분류·상태·요약·의견·할 일·주제 변경·회의 중 주기 요약·끝난 회의 요약과 폴백 모델 호출이 모두 이 길을 지난다. 가리다 오류가 나면 모델을 부르지 않는다. `system` 글은 고정 문구라 가리지 않는다. 사람 이름과 단서 없는 짧은 숫자는 가리지 못한다 (자세한 범위는 `shared/README.md`).

## 실행과 시험

모델을 호출하지 않으므로 비용이 들지 않는다.

```bash
# 요약 코드 자체 시험
cd summary
python3 meeting_summary.py --selftest
python3 meeting_live_summary_v2.py --selftest
python3 agenda_status.py --selftest
python3 agenda_opinions.py --selftest
python3 agenda_todos.py --selftest
python3 agenda_offtopic.py --selftest
python3 agenda_leftover.py
python3 agenda_today_summary.py
python3 input_adapter.py
```

```bash
# 수신 서버 (저장소 루트에서)
pip install -r requirements.txt
python3 -m server.selftest
cp .env.example .env
uvicorn server.main:app --port 8000
curl localhost:8000/health
```

```bash
# 종료 처리 시간 재기: 전사를 서버 입구에 20초 묶음으로 흘려 보내고, 종료 신호 뒤 최종 보드(회의록 재료)가 나오기까지의 시간을 잰다 (저장소 루트에서)
# 모델 없이 배선만 점검 (비용 0)
python3 -m server.try_timing --transcript data/eval_v2/a_1014_mentor.jsonl --agendas data/eval_v2/a_agendas.json --speed 0
# 실제 모델, 실시간 속도, DEV 와 같은 설정 (유료, 회의 길이만큼 걸린다)
python3 -m server.try_timing --transcript data/eval_v2/a_1014_mentor.jsonl --agendas data/eval_v2/a_agendas.json --provider openai --model gpt-6-luna --dev --paid-ok
# 앞 5분만, 최종 보드로 회의록 초안까지 이어서 (유료). 먼저 --estimate-only 를 붙이면 호출 수와 비용 어림만 보여 주고 끝난다
python3 -m server.try_timing --transcript data/eval_v2/a_1014_mentor.jsonl --agendas data/eval_v2/a_agendas.json --provider openai --model gpt-6-luna --dev --paid-ok --max-minutes 5 --draft
# 호출 없이 대기열만 계산 (비용 0)
python3 -m server.sim_queue
```

```bash
# 예시 요청 보내기
curl -X POST localhost:8000/internal/meetings/m_1234/events \
  -H 'content-type: application/json' -d @examples/api/meeting-event-start.json

# 예시 묶음의 번호는 7이라 처음 보내면 409 + {"expectedBatch": 1} 로 답한다
curl -i -X POST localhost:8000/internal/meetings/m_1234/batches \
  -H 'content-type: application/json' -d @examples/api/lines-batch-basic.json

# 번호를 1로 바꿔 보내면 받는다
sed 's/"batch": 7/"batch": 1/' examples/api/lines-batch-basic.json | curl -X POST \
  localhost:8000/internal/meetings/m_1234/batches -H 'content-type: application/json' -d @-

curl localhost:8000/internal/meetings/m_1234/status
curl localhost:8000/metrics
```

## 브랜치와 PR 규칙

- `main`: 정식 릴리스 브랜치. `develop`을 머지하면 정식 버전이 만들어진다.
- `develop`: 작업 기준 브랜치. 머지하면 검증 이미지와 사전 릴리스가 만들어진다.
- `feature/*`: 기능 단위로 만들고 `develop`으로 PR을 올린다.
- 커밋 메시지는 `feat:`, `fix:`, `docs:` 접두사에 명사형·평서체로 쓴다.

## 주의

- API 키는 코드나 파일에 쓰지 않고 환경변수로만 설정한다. `.env`는 저장소에 올리지 않는다.
- 전사 파일과 실행 결과에는 개인 대화가 담겨 있으므로 올리지 않는다 (`.gitignore`에 등록되어 있다).
