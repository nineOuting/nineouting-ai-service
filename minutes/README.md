# minutes

회의록 초안 (AI-10). 회의 끝 요약(안건 보드 `todaySummary`)과 사용자가 고른 양식을 받아, 양식에서 AI가 채우는 필드마다 근거가 붙은 줄 목록을 만든다. 사용자가 채우는 필드와 머리글·바닥글은 받은 그대로 돌려준다. 명세는 `docs/api/minutes-draft-contract.md`.

## 현재 상태

| 단계 | 상태 |
|---|---|
| 재료 만들기 (요약 → 줄 재료), 칸 배치(AI), 코드 검사, 줄 글 | 구현. AI 는 칸 고르기만 한다. 줄 글은 모두 코드가 정한다 (명세 v0.8: 결정 줄은 요약의 `decisionText` 그대로) |
| 결정할 사항 단위 (명세 v0.8) | 구현 (SCRUM-123). 결정·미결·결정 확인 필요 줄을 사항마다 만들고 출처에 `decisionPointId`. 전환 기간에는 안건의 `decisionPoint` 글 하나도 받는다. 요약에 사항별 결과(`decisionPoints`)가 없으면 `400` |
| 안건 없는 회의 (명세 5.2 `unassigned`) | 구현 (SCRUM-503). 안건에 속하지 않은 요약·의견·할 일을 안건 내용 뒤에 안건 제목 없이 넣고, 출처의 `agendaId`는 `null`. 칸이 없거나 `null`이면 지금과 같다. 이 칸을 보내는 쪽(SCRUM-504·505)은 아직이라 실제 회의로는 확인하지 못함 |
| 접수 주소 `POST /internal/minutes/drafts`, 대기열·작업자, 결과 콜백 | 구현 |
| 양식 필드 (명세 v0.7: 필드마다 글/표·AI 채움 설정, 머리글·바닥글. v0.8: 필드 설명) | 구현 (SCRUM-113, 123). AI 에는 AI 가 채우는 필드만 칸으로 넘기고, 설명이 있으면 칸 이름 뒤에 붙인다. v0.6 요청(`template.items`)은 결과도 v0.6 모양 |
| AI 가 채우는 표 필드 (명세 7.6) | 구현 (SCRUM-114, `table.py`). 배치 뒤 재료가 놓인 표 필드마다 AI 를 한 번 더 불러 열 이름과 칸 값을 정한다. 칸 값은 재료 조각에서만 뽑는다 (코드 검사). 번호 열(No·번호 등)은 코드가 1부터 채운다 (SCRUM-487). 표 하나라도 실패하면 초안 전체가 실패 |
| STT 오인식 교정 (명세 7.7) | 구현 (SCRUM-150, `correction.py`). 처음 초안에서 칸을 고르기 전에 AI 를 한 번 더 불러 "잘못 적힌 말 → 맞는 표기" 쌍만 받는다. 맞는 표기는 요청 안(요약 글의 「」 밖, 안건 제목, 결정할 사항)의 것을 먼저 쓰고, 없으면 앞뒤 글로 분명할 때만 짐작한다 (SCRUM-151). 소리가 비슷한 쌍만 코드가 `[테라폼]` 모양으로 반영한다 (줄 글과 표 칸 모두, SCRUM-218·487). 원래 말은 근거 전사 줄로 확인한다. 실패하면 교정 없이 간다. 다시 배치에서는 하지 않는다. 맞는 표기가 요청 안에 있던 쌍은 결과 `corrections` 로도 돌려준다 (명세 5.11, SCRUM-474) |
| 문장 다듬기 (명세 7.8) | 구현 (SCRUM-218, `polish.py`). 배치 뒤·표 채우기 전에 글·표 필드의 줄을 개조식 "~함/~음"·아라비아 숫자·대괄호 표시(`[맞는 표기]`, `[불확실한 말?]`)로 다시 쓴다. 코드가 숫자·표시·영어 낱말·길이를 검사해 걸린 줄은 원문(읽은 값만 바꾼 글). 실패하면 원문. 표 칸은 다듬은 글에서 뽑는다 (SCRUM-487). 사람이 고친 항목·다시 배치는 다듬지 않는다 |
| 양식 변경 시 다시 배치 (`previousLines`) | 구현 (SCRUM-98, `relayout.py`). 고친 줄·새로 쓴 줄은 글 그대로 칸만 다시 고름. 처음 초안과 지시문을 따로 씀 (`prompts/relayout/`) |
| 양식 가져오기 (REQ-195, SCRUM-289) | 모듈, 손 시험 도구, 서버 주소(`POST /internal/minutes/template-imports`, 동기, `import_api.py`) 구현 (`template_import.py`). 양식 파일에서 항목(제목, 기록 방식, 표 열 개수, 설명, 머리글·바닥글)을 읽어 `template.fields` 모양으로 만든다. AI 는 줄 번호만 고르고 글은 코드가 원문에서 가져온다. 실제 양식 PDF 로는 아직 평가하지 않았다. **서비스에서 받는 형식은 PDF·워드만이다** (기획 결정 2026-11-24. 엑셀·글 파일은 읽는 코드만 있고 `MINUTES_IMPORT_FORMATS`로 켠다). 계약은 `docs/api/template-import-contract.md` (서버 주소 형식은 AI 쪽 제안을 통보한 것, 백엔드 합의 전) |
| 근거·맥락 연결 (AI-11) | ai-service API 없음. 결과의 `sources`·`transcriptSeqs` 를 백엔드가 따라간다 |

## 흐름

```
백엔드 ──POST /internal/minutes/drafts──▶ 접수 (api.py): 형식 검사 → minutes_jobs 에 넣기 → 202
                                          │
                                 작업자 (worker.py): 꺼내기 → 초안 만들기 (draft.py) → 콜백 → 끝내기
                                          │
백엔드 ◀──POST {callbackUrl}───────────────┘  SUCCEEDED (sections, unplaced, unplacedLines, corrections) / FAILED (error.code)
```

| 파일 | 하는 일 |
|---|---|
| `request.py` | 요청 형식 검사 (명세 2.1, 7.5 상한) |
| `materials.py` | 요약 항목·결정할 사항 → 재료 (명세 7.1). 줄 글을 코드가 정한다 |
| `correction.py`, `prompts/correction/v*.md` | STT 오인식 교정: AI 에게 쌍만 묻고, 쌍마다 코드로 검사해 통과한 것만 재료 글과 표 조각에 반영 (명세 7.7) |
| `placement.py` | AI 에게 칸을 고르게 하고 결과를 코드로 검사, 걸리면 이유를 붙여 다시 시킴 (명세 7.2·7.3) |
| `lines.py` | 필드별 줄 목록과 `content` 만들기 (AI 가 고른 기준으로 줄 묶기). 사용자가 채우는 필드는 받은 글 그대로 |
| `draft.py` | 위를 묶어 결과 JSON 하나를 만든다 (`make_draft`) |
| `jobs.py`, `worker.py` | 대기열 표와 작업자 |
| `api.py`, `runtime.py` | 접수 주소와 `server/main.py` 에 붙이는 곳 |
| `llm_config.py` | 초안 AI 설정 고르기. AI 연결(`shared/llm.py`)과 콜백 보내기(`shared/callback.py`)는 RAG 와 같이 쓰는 공용 코드다 |
| `prompts/placement/v*.md` | 칸 배치 지시문 (처음 초안). `MINUTES_PROMPT_VERSION` 이 없으면 번호가 가장 큰 파일 |
| `table.py`, `prompts/table/v*.md` | AI 가 채우는 표 필드: 열 이름과 칸 값을 AI 에게 묻고, 칸 값이 재료 조각에 있는지 검사 (명세 7.6) |
| `relayout.py`, `prompts/relayout/v*.md` | 양식 변경 시 다시 배치: 이전 줄 → 재료, 다시 배치 지시문. 처음 초안 지시문과 거의 같은 글이라 규칙을 고치면 두 파일을 같이 고친다 |

## 서버에 붙이기

`server/main.py` 는 `MINUTES_DATABASE_URL` 이 있을 때만 초안 기능을 붙인다. 없으면 이 주소는 404 이고, 요약·RAG 는 그대로다. RAG 와 같은 PostgreSQL 을 써도 되지만 연결 풀·마이그레이션·설정은 따로다.

```bash
cd <저장소 루트> && set -a && . ./.env && set +a      # DB 접속 정보와 AI 설정 (rag/README.md 의 "DB")
export MINUTES_DATABASE_URL="$RAG_DATABASE_URL"        # 로컬에서는 RAG 개발 DB 를 같이 써도 된다
.venv/bin/python -m minutes.migrate                    # minutes_jobs 표 (새 마이그레이션이 있을 때마다)
.venv/bin/uvicorn server.main:app --port 8000          # 로그에 "회의록 초안 작업자 시작" 이 나오면 준비 끝
```

| 환경변수 | 설명 | 기본값 |
|---|---|---|
| `MINUTES_DATABASE_URL` | 대기열 DB. 있으면 초안 기능이 켜진다 | 없음 |
| `MINUTES_CALLBACK_ALLOWED_HOSTS` | 콜백을 보낼 수 있는 `호스트:포트` (쉼표 구분). 운영에서는 반드시 넣는다. 비우면 모두 허용 (개발용) | 없음 |
| `MINUTES_LLM_PROVIDER`, `MINUTES_LLM_MODEL` | 초안 AI 공급자·모델. 운영 값은 `openai`, `gpt-5.6-luna`. **꼭 넣는다.** 둘을 한 묶음으로 쓰고, RAG 답변 설정(`RAG_LLM_*`)은 따르지 않는다. 없거나 모델만 넣거나 틀리면 서버는 뜨고 시작 로그에 `회의록 초안 설정 오류` 가 남고 초안 주소만 503 (`llm_config.py`). 시험용 가짜 AI 는 `fake` 를 직접 적는다 | 없음 (넣지 않으면 503) |
| `OPENAI_API_KEY` | OpenAI API 키. RAG 답변과 같이 쓴다. 이미지에 넣지 않고 실행할 때 비밀값으로 넣는다 | 없음 |
| `MINUTES_LLM_TIMEOUT_S` | AI 응답 시간 제한(초) | 60 |
| `MINUTES_LLM_FALLBACK_PROVIDER`, `MINUTES_LLM_FALLBACK_MODEL` | 폴백 모델. 기본 모델 호출이 실패하면(호출 오류 전부: 연결 실패, 시간 초과, 빈 응답, 429·5xx, 404·401 같은 설정 오류도. 실패마다 경고 로그가 남는다) 같은 입력으로 한 번 더 부른다. **공급자와 모델은 함께 넣는다.** 넣지 않으면 폴백 없이 쓴다 (RAG 폴백 설정은 따르지 않는다. 시작 로그에 `(폴백 없음)`). 폴백이 기본 모델과 같으면 폴백 없이 쓴다. 틀리면 초안 주소만 503. 서버와 따로 띄운 작업자에서만 쓰고 평가·손 시험 도구는 폴백하지 않는다. 형식 검사 실패에는 폴백하지 않는다. 폴백이 답하면 로그에 `fallback_calls=N` | 없음 (폴백 없음) |
| `MINUTES_LLM_FALLBACK_COOLDOWN_S` | 기본 모델이 실패한 뒤 기본 모델을 건너뛰고 폴백만 부르는 시간(초) | 60 |
| `MINUTES_PROMPT_VERSION`, `MINUTES_RELAYOUT_PROMPT_VERSION`, `MINUTES_TABLE_PROMPT_VERSION`, `MINUTES_CORRECTION_PROMPT_VERSION`, `MINUTES_POLISH_PROMPT_VERSION` | 처음 초안·다시 배치·표 채우기·오인식 교정·문장 다듬기 지시문 버전 (예: `v10`, `v4`, `v1`, `v1`, `v1`). v7·v1 은 결정 문장을 다듬던 때의 글이라 지금 코드와 맞지 않는다 (답의 글은 버린다) | 가장 큰 번호 |
| `MINUTES_CORRECTION` | `0` 이면 STT 오인식 교정(명세 7.7)을 하지 않는다. 초안마다 AI 호출이 1번 준다 (실제 회의에서 교정 호출이 20~30초 걸렸다, 2026-11-04 측정). 요약 단계가 오인식을 충분히 잡게 되면 끈다. `0`·`1` 말고 다른 값이면 서버는 뜨고 시작 로그에 `회의록 초안 설정 오류` 가 남고 초안 주소만 503 | `1` (켬) |
| `MINUTES_POLISH` | `0` 이면 AI 문장 다듬기(명세 7.8)를 하지 않는다. 읽은 값이 붙은 수 인용을 바꾸는 코드 정리만 한다. 초안마다 AI 호출이 1~2번 준다 (검사에 걸린 줄을 한 번 더 묻는다. 실제 회의 33줄에서 초안이 82~105초에서 31~44초로 준다, 2026-11-11 측정). `0`·`1` 말고 다른 값이면 서버는 뜨고 시작 로그에 `회의록 초안 설정 오류` 가 남고 초안 주소만 503 | `1` (켬) |
| `MINUTES_POLISH_CHUNK` | 문장 다듬기에서 다듬을 줄이 이 수(5-200)를 넘으면 이 줄 수씩 나눠 **동시에** 부른다. 호출 하나의 출력이 줄 수에 비례해 길어져 시간 제한(`MINUTES_LLM_TIMEOUT_S`)에 닿는 것을 막고, 걸리는 시간을 조각 하나 수준으로 줄인다. 조각마다 따로 다시 쓰고 검사하고 다시 묻고, 조각 하나가 실패하면 그 조각의 줄만 ①의 글로 간다. 동시에 부르는 조각은 최대 8개다. 입력 토큰은 조각마다 지시문을 다시 보내 조금 늘어난다. 실제 회의로 확인하기 전에는 `0`. `0` 이나 비우면 한 번에 부른다. 5-200 이 아니거나 정수가 아니면 서버는 뜨고 시작 로그에 `회의록 초안 설정 오류` 가 남고 초안 주소만 503 | `0` (나누지 않음) |
| `MINUTES_IMPORT_TIMEOUT_S`, `MINUTES_IMPORT_MAX_MB`, `MINUTES_IMPORT_MAX_CONCURRENT`, `MINUTES_IMPORT_PROMPT_VERSION`, `MINUTES_IMPORT_FORMATS` | 양식 가져오기: AI 호출 하나의 시간 제한(초), 받는 파일 크기 상한(MB), 동시에 처리하는 양식 수(넘으면 503 BUSY), 지시문 버전, 받는 파일 형식(쉼표로: pdf, docx, xlsx, text. 그 밖은 unsupported_format). 파일은 서명 주소(`fileUrl`)로 받고 허용 저장소는 RAG 업로드와 같은 `RAG_UPLOAD_ALLOWED_HOSTS`(없으면 503 NOT_READY). 값이 틀리면 서버는 뜨고 이 주소만 503 | 30, 20, 4, `v1`, `pdf,docx` |
| `MINUTES_WORKER_IN_PROCESS` | `0` 이면 서버 안에서 작업자를 띄우지 않는다 (`python -m minutes.worker` 로 따로) | `1` |
| `MINUTES_DB_POOL_MAX`, `MINUTES_DB_POOL_TIMEOUT_S` | 접수 주소의 DB 연결 수, 연결을 기다리는 초 | 3, 5 |
| `MINUTES_DB_STATEMENT_TIMEOUT_MS`, `MINUTES_DB_IDLE_TX_TIMEOUT_MS`, `MINUTES_DB_CONNECT_TIMEOUT_S` | DB 시간 제한 | 30000, 60000, 10 |

## 작업자

| 규칙 | 내용 |
|---|---|
| 꺼내기 | `FOR UPDATE SKIP LOCKED`. 작업자를 여럿 띄워도 같은 작업을 두 번 잡지 않는다. `running` 으로 10분 넘게 멈춘 작업은 다시 잡는다 |
| 한 번에 | 작업자 하나는 한 번에 요청 하나를 처리한다. 여러 개가 오면 표에 쌓였다가 순서대로 나간다 |
| AI 실패·검사 실패 | 초안 만들기 안에서 처리하고 `FAILED` 결과로 콜백한다 (`LLM_TIMEOUT`, `LLM_FAILED`, `CHECK_FAILED`) |
| 예상하지 못한 오류 | 30초·2분 뒤 다시, 3번째도 실패하면 `INTERNAL_ERROR` |
| 콜백 | 408·429·5xx·연결 오류만 3번 재시도(1·2·4초). 끝내 못 보내면 작업을 `failed` 로 끝내고, 같은 `requestId` 가 다시 오면 새로 받는다 |
| 정리 | 끝난 작업은 `payload`(요약 내용)를 비우고, 7일 뒤 줄을 지운다 |
| 로그 | 요약·칸 이름·초안 글은 남기지 않는다. 작업·요청 번호, 시도 횟수, 결과, 오류 코드, 걸린 시간만 |

## 손으로 시험하기

서버 없이 요청 JSON 하나로 초안을 만들어 칸별 글을 본다.

```bash
.venv/bin/python -m minutes.try_draft                           # 합성 요청, 가짜 AI (비용 없음)
.venv/bin/python -m minutes.try_draft --real                    # 실제 AI (MINUTES_LLM_*. 환경변수가 없으면 .env). 호출마다 요금이 나간다
.venv/bin/python -m minutes.try_draft --file 요청.json --real --show-io   # AI 입력·출력·토큰까지
```

양식 가져오기: 양식 파일 한 개(PDF, docx, xlsx, txt·md·csv)를 읽는다. 먼저 모델 없이 꺼낸 줄을 본다 (비용 0).

```bash
.venv/bin/python -m minutes.try_template_import 양식.pdf                 # 줄 보기만. 표가 어떻게 나오는지 먼저 확인
.venv/bin/python -m minutes.try_template_import 양식.pdf --real --show-io  # 실제 AI. 호출 1번 이상, 요금이 나간다
```

- 실제 AI 를 쓰면 요약 내용이 공급자(Google)로 전송된다
- 실제 회의 데이터는 레포 밖에 두고 `--file` 로 경로만 넘긴다

## 지시문 평가

합성 요청을 여러 번 돌려 재료가 정답 칸에 들어간 횟수를 세고, 지시문 버전끼리 비교한다 (`eval_draft.py`).
사례 파일(요청 + 정답표)은 `minutes/tests/fixtures/eval_*.json` 에 둔다. 형식은 `eval_draft.py` 머리에 있다.

```bash
.venv/bin/python -m minutes.eval_draft minutes/tests/fixtures/eval_basic.json --dry-run    # AI 없이 정답표와 재료가 맞물리는지
.venv/bin/python -m minutes.eval_draft minutes/tests/fixtures/eval_basic.json --runs 20    # 실제 AI. 호출마다 요금이 나간다
.venv/bin/python -m minutes.eval_draft 사례.json --prompt v8 v9 --relayout-prompt v2 v3   # 버전을 번갈아 비교
.venv/bin/python -m minutes.eval_draft minutes/tests/fixtures/eval_stt.json --runs 10     # 오인식 교정 (교정 맞음 열)
```

- AI 설정은 손 시험 도구와 같다. 결과는 `data/eval/minutes/{사례}-{시각}/` 에 남는다 (git 이 무시함)
- 토큰은 공급자가 알려 준 입력·출력 수 그대로다. 캐시 할인은 반영하지 않으므로 비용으로 바꾸면 상한값이다

## 시험

```bash
.venv/bin/python -m pytest minutes/tests
```

- DB 시험은 시작할 때 마이그레이션을 직접 돌린다. 시험 DB 는 `MINUTES_TEST_DATABASE_URL`(없으면 `RAG_TEST_DATABASE_URL`)을 쓰고, 시험마다 그리고 끝날 때 `minutes_jobs` 만 비운다. DB 가 없으면 건너뛰고, `MINUTES_REQUIRE_DB=1` 이면 실패시킨다
- AI 는 가짜를 쓴다. 비용이 없다
- 시험 샘플은 합성 데이터만 `minutes/tests/fixtures/` 에 둔다
