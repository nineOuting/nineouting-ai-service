# 회의록 초안 API 명세 (AI-10·AI-11) v0.9 초안

> 회의록 초안을 만드는 API와, 저장된 회의록을 검색 대상으로 넣을 때 바뀌는 RAG API를 다룬다. 백엔드(minutes-service)의 연동 형식 5.1(생성 요청)·5.2(결과 콜백)를 기준으로 하고, 원안에 없던 칸과 규칙은 **[ai-service 제안]**으로 표시한다. 확정되면 이 문서를 최신 전체본 하나로 교체한다.
> 요청 안의 요약 형식은 회의 끝 요약 명세 `agenda-today-summary-contract.md`(AI-08), 전사 줄(`seq`)의 정의는 `input-contract.md`를 따른다.

- 근거: PRD AI-10 회의록 초안, AI-11 근거·맥락 연결, LLM 공통 규칙(R1~R12), 백엔드 연동 형식 4장·5.1·5.2, RAG 명세
- 지라: SCRUM-95 (에픽), SCRUM-96 (이 문서), SCRUM-97 (초안 생성), SCRUM-98 (다시 배치), SCRUM-99 (근거·맥락 연결), SCRUM-100 (저장된 회의록 검색 대상 넣기), SCRUM-261 (기록 방식별 글 모양), SCRUM-474 (교정 목록), SCRUM-487 (표 번호 열, 표 칸 다듬기), SCRUM-503 (안건 없는 회의)

## 다음 판에 넣을 것 [구현 전]

1번은 2026-11-04 추가. 명세만 정했고 ai-service 코드에는 아직 없다. 백엔드에 전달했고 `transcripts`를 보내는지 답을 기다린다. 보내더라도 당장은 쓰지 않는다 (7.7 끝). 2번은 2026-12-01 구현했다 (SCRUM-474).

| # | 계기 | 바뀐 곳 |
|---|---|---|
| 1 | STT가 영어 기술 용어를 잘못 적은 것이 회의록과 검색 대상까지 퍼진다 (예: Terraform → "테로폰") | 요청 `transcripts`를 오인식 교정에 쓴다 (2.1, 5.10, 7.7, 10장) |
| 2 | STT가 회의 용어(핫워드·단어장)를 회의마다 배우려면 오인식 교정 결과가 목록으로 필요하다. 지금은 교정 결과가 초안 글 안에만 들어간다 (2026-12-01 추가) | 콜백에 `corrections`를 더한다 (3.1, 5.11, 7.7, 11장). 백엔드는 이를 STT 용어 표의 후보로 쓴다 (nineouting-stt `prototype/docs/terms-design.md`) |

## v0.9 이후 더한 것 (2026-12-11) [ai-service 제안]

안건 등록이 선택으로 바뀌어, 안건 없이 진행한 회의도 초안을 만든다 (`no-agenda-contract.md`). 바뀐 곳은 **[변경 12-11]**로 표시했다. 새 칸이 없거나 `null`이면 초안은 지금과 같다.

| # | 계기 | 바뀐 곳 |
|---|---|---|
| 1 | 안건에 속하지 않은 요약·의견·할 일이 온다 | 요청 `summary.unassigned` (5.2). 안건의 항목과 같은 규칙으로 줄을 만들고 안건 내용 뒤에 둔다. 줄 앞에 안건 제목을 붙이지 않는다 (7.1, 7.2) |
| 2 | 그 줄은 가리킬 안건이 없다 | `sources[].agendaId`, `unplaced[].agendaId`가 `null`일 수 있다 (5.6). 다시 배치의 `previousLines`도 같다 |

## v0.9 이후 더한 것 (2026-11-26) [ai-service 제안]

양식 편집 화면의 표가 10행·10열까지 되고, 사용자가 열 이름을 정할 수 있게 바뀐다. 바뀐 곳은 **[변경 11-26]**으로 표시했다.

| # | 계기 | 바뀐 곳 |
|---|---|---|
| 1 | 양식 편집 화면의 표 상한이 10행·10열이 된다 | 요청 `columns` 상한 8 → 10 (5.8, 7.5). 행 수는 지금처럼 보내지 않고, 놓인 항목 수만큼 행이 생긴다 (7.6) |
| 2 | 사용자가 표의 열 이름을 정할 수 있다. 비워 둔 열은 AI가 채운다 | 요청 `template.fields[].columnNames` (5.8). 정한 열은 그 이름 그대로, 빈 열만 AI가 정한다. 모든 열을 정한 표는 빈 칸을 허용한다 (7.6) |

## v0.9에서 바뀐 곳

양식의 기록 방식 4가지를 필드 종류로 받고, 기록 방식마다 글 모양을 다르게 만든다 (2026-11-13, SCRUM-261). 바뀐 곳은 **[변경 v0.9]**로 표시했다.

| # | 계기 | 바뀐 곳 |
|---|---|---|
| 1 | 양식 편집 화면의 기록 방식은 자유 입력형·목록형·체크리스트형·표 4가지인데, 요청은 `text`·`table` 두 가지라 글 필드 세 가지를 구분하지 못했다. 체크리스트형에도 체크박스가 없고 자유 입력형도 목록으로 나왔다 | 필드 `type`을 기록 방식 그대로 `free`·`list`·`checklist`·`table`로 받고 결과에 그대로 돌려준다 (2.1, 5.4, 5.8). **전환 기간**에는 `text`도 받아 `list`로 채운다 |
| 2 | 묶은 필드에서 제목 줄과 그 아래 줄이 모두 `- `라 제목과 내용이 잘 구분되지 않았다 | 목록형·체크리스트형은 제목 줄을 번호(`1.`)로, 그 아래 줄을 `- `·`- [ ] `로 쓴다. 자유 입력형은 굵은 제목 줄 아래에 문단으로 쓴다 (7.2) |
| 3 | 위 모양이 저장된 회의록에 들어온다 | 검색에 넣을 때 번호·체크박스·굵은 제목 줄을 떼고 위 줄을 붙여 읽는다 (4.1) |

- 줄 목록(`evidence`)과 줄 글(`sentence`)은 그대로다. 바뀌는 것은 `content` 글 모양뿐이다
- 모양은 코드가 만든다. AI 호출 횟수는 그대로다
- 체크박스(`- [ ]`)는 GitHub식 마크다운(GFM)의 작업 목록 문법이다. 화면의 마크다운 표시 도구에서 이 문법을 켜야 체크박스로 보인다

## v0.8에서 바뀐 곳

회의 끝 요약의 결정할 사항 단위 판정과 프론트 화면(2026-10-28 반영분)에 맞췄다 (2026-10-29). **[구현 전]** 표시는 명세만 정했고 ai-service 코드에 아직 없는 곳이다. 결정할 사항 단위(1)와 필드 설명은 구현했다 (SCRUM-123). 표의 열 개수와 AI가 채우는 표 필드도 구현했다 (SCRUM-114).

| # | 계기 | 바뀐 곳 |
|---|---|---|
| 1 | 안건의 결정할 사항이 목록(`decisionPoints`)이 되고, 회의 끝 요약이 결정을 **사항마다** 판정해 결정 내용(`decisionText`)을 담는다 (`agenda-contract.md` v0.2, `agenda-today-summary-contract.md` v0.2). 안건의 `statusReason`은 사항 개수 문장이 되어 내용으로 쓸 수 없다 | 요청 `agendas[].decisionPoint` → `decisionPoints[]` (5.1). 결정·미결·결정 확인 필요 줄을 안건마다가 아니라 **사항마다** 만든다 (7.1). 결정 줄은 `decisionText` 그대로이고 AI가 다듬지 않는다 (7.2). 출처에 `decisionPointId` (5.6). 30일 뒤 결정 맥락은 같은 안건의 요약 문장 (9장) |
| 2 | 양식 편집 화면에 필드 설명, 기록 방식 4종, 표의 열 개수, 머리글·바닥글 켜기가 있다 | `template.fields[]`에 `description`, 표 필드의 `columns`(열 개수) (5.8). 기록 방식을 `type`으로 바꾸는 규칙 (5.8). 머리글·바닥글을 끄면 `null` (2.1). 표의 열 수는 사용자가 정한 값을 따르고 열 이름은 AI가 정한다 (7.6) |
| 3 | 회의록에 작성 완료 단계가 있다 (작성 완료 = 바로 확정·공유, 검토 단계 없음). 작성 완료 뒤에도 고칠 수 있고 자동 저장은 없다 | RAG 넣기는 **작성 완료 때 처음**, 그 뒤 저장할 때마다. 작성 중(임시저장)인 회의록은 넣지 않는다 (4.4). v0.7의 "확정 단계가 없다"를 대신한다 |
| 4 | minutes-service가 양식을 바꿀 때 제목이 같은 칸의 글을 남긴다 (REQ-140) | 8.1 참고, 11장 |
| 5 | 실제 회의 녹음으로 끝까지 시험했을 때 요약 문장과 의견이 같은 말을 되풀이했다 (2026-11-04 추가) | 같은 안건의 요약 문장이 근거를 모두 덮는 의견은 줄을 만들지 않는다 (7.1). 요청·응답 형식은 그대로다 |
| 6 | 한 필드 안에서 줄마다 안건 제목이 되풀이돼 읽기 어렵다. 묶는 기준은 필드마다 다르고(할 일은 담당자 등) 양식은 사용자가 바꾼다 (2026-11-04 추가) | 글 필드의 `content`는 **마크다운**이다 (5.4). AI가 필드마다 묶는 기준(안건·담당자·종류·묶지 않음)을 골라 줄을 제목 줄 아래로 묶는다 (7.2). 줄 목록(`evidence`)과 줄 글(`sentence`)은 그대로다. RAG는 들여 쓴 줄에 위 줄을 붙여 읽는다 (4.1). 요청 형식은 그대로다 |
| 7 | STT가 영어 기술 용어를 잘못 적은 것이 요약을 거쳐 회의록과 검색 대상까지 퍼진다 (예: Terraform → "테로폰". 2026-11-04 추가) | 처음 초안에서 필드를 고르기 전에 오인식을 교정한다. 맞는 표기가 요청 안에 있을 때만 `테라폼(STT: 테로폰)` 모양으로 바꾼다 (7.7). 요청·응답 형식은 그대로다 |
| 8 | 오인식인데 맞는 표기가 요청 어디에도 없는 경우가 많았다 (「어그 수정」 등, 2026-11-04 추가) | 앞뒤 글로 원래 말이 분명하면 요청 안의 표기가 없어도 바꾼다 (7.7). 보이는 모양은 같다 |
| 9 | 미결 줄이 회의 전에 쓴 사항 문구뿐이라 무엇이 논의됐고 왜 못 정했는지 회의록에서 알 수 없고, 사람이 고친 판정 내용도 나오지 않았다 (2026-11-06 추가) | 미결 줄 글은 사항 문구가 아니라 `decisionText`다 (7.2). 요청·응답 형식은 그대로다 |
| 10 | 담당자가 1명 이하인 회의에서 AI가 고른 기준에 따라 같은 할 일의 모양이 달랐다 (2026-11-06 추가) | 담당자 기준에서 담당자가 1명 이하이면 안건으로 묶는다 (7.2). 요청·응답 형식은 그대로다 |
| 11 | 한 안건만 든 필드에서 줄마다 같은 안건 제목이 되풀이됐다 (2026-11-06 추가) | 줄이 2개 이상이고 모두 한 안건이면 기준과 상관없이 안건 제목 아래로 묶는다 (7.2). 요청·응답의 칸은 그대로다 |
| 12 | 요약 글은 회의 중 화면용이라 회의록 문서로는 말끝이 섞이고("~라는 말이 나옴", "~했어요"), 숫자가 한글로 적히고, STT 불확실 표시가 제각각이었다 (2026-11-11 추가, SCRUM-218) | 처음 초안에서 글 필드의 줄을 개조식 "~함/~음"·아라비아 숫자로 다듬는다. 전사문 그대로가 아닌 말은 대괄호로 표시한다: AI가 바로잡은 말 `[테라폼]`, STT가 확신하지 못한 말 `[헬륨 셔츠?]` (7.7, 7.8). 다시 배치의 고치지 않은 줄은 이전 줄 글을 그대로 쓴다 (8.3). 요청·응답 형식은 그대로다 |
| 13 | 같은 낱말이 잘못 들은 곳은 `[Terraform]`으로 바로잡히고 맞게 들은 곳은 `[테라폼?]`·에이더블유에스로 남아, 맞게 들은 쪽이 오히려 불확실해 보였다 (2026-11-11 추가, SCRUM-218) | 한글 소리가 영어를 맞게 읽은 것이어도 그 영어가 사용자가 쓴 안건 제목·결정할 사항 문구에 있으면 그 표기로 맞춘다 (7.7). 요청·응답 형식은 그대로다 |

## v0.7에서 바뀐 곳

기획에서 전달받은 두 가지를 반영했다 (2026-10-27). **[구현 전]** 표시는 명세만 정했고 ai-service 코드에 아직 없는 곳이다. 양식 필드·사용자가 채우는 필드·머리글과 바닥글은 구현했다 (SCRUM-113). AI가 채우는 표 필드(7.6)와 RAG 넣기의 머리글·바닥글·표(4.1)도 구현했다 (SCRUM-114, SCRUM-100).

| # | 전달받은 것 | 바뀐 곳 |
|---|---|---|
| 1 | 회의록 양식의 **필드마다 설정**이 있어 AI가 채우거나 사용자가 직접 채운다. 사용자가 양식에 **표 필드**를 넣을 수 있고, 표의 열은 사용자가 정하지 않는다 (AI가 정함). 양식에 **머리글·바닥글**이 있고 사용자가 채우거나 비워 둔다 (AI 영역 아님) | 요청 `template.items`(이름 목록) → `template.fields`(필드 객체, 5.8)와 `template.header`·`footer` (2.1). 결과에 표 필드 모양(5.4, 5.9)과 머리글·바닥글 (3.1). 표 채우기 규칙 (7.6). RAG 넣기에 머리글·바닥글과 표 (4.1) |
| 2 | **회의록 확정 단계가 없다.** 한 번 저장한 뒤에도 계속 고칠 수 있다 | "확정 회의록" → "저장된 회의록". 저장할 때마다 RAG에 다시 넣는 규칙 (4.4). `confirmedAt` → `savedAt` (4.1) |

표는 주고받을 때 마크다운 표로 쓴다 (백엔드 저장 형식과는 따로).

용어: 회의록 양식의 항목을 v0.6까지 "칸"이라 했고 v0.7부터 "필드"라 한다. 8장(다시 배치)의 "칸"은 필드와 같은 뜻이다. 표의 "칸"(cell)과 JSON의 "칸"은 그 말 그대로다.

## 1. API 목록

| # | 장 | 방향 | 메서드 | 주소 | 용도 | 응답 | 상태 |
|---|---|---|---|---|---|---|---|
| 1 | [2장](#2-api-1--초안-생성-요청) | minutes-service → ai-service | `POST` | `/internal/minutes/drafts` | 초안 생성 요청 (양식 변경 시 다시 배치 포함) | `202` / `400` / `503` | **새 API.** 입력의 요약 형식은 AI-08 명세(`agenda-today-summary-contract.md`)를 따른다 |
| 2 | [3장](#3-api-2--초안-결과-콜백) | ai-service → minutes-service | `POST` | `{callbackUrl}` | 초안 결과 알림 | `2xx` | **새 API.** 줄 목록은 정해도 됨, 필드 글은 마크다운 (5.4) |
| 3 | [4장](#4-api-34--rag-api-수정-scrum-100-ai-service-제안) | minutes-service → ai-service | `POST` | `/internal/rag/documents` | 저장된 회의록을 검색 대상으로 넣기 (작성 완료 때와 그 뒤 저장할 때마다) | `202` / `400` / `409` / `503` | **기존 API 수정**: `minutes` 칸 형식만 바뀜 |
| 4 | [4장](#4-api-34--rag-api-수정-scrum-100-ai-service-제안) | minutes-service → ai-service | `POST` | `/internal/rag/answer` | 회의록 질문 답변 | `200` / `400` / `503` | **기존 API 수정**: 근거 위치 종류 하나 추가 |

- 장 순서는 API 번호와 같다: API 1은 2장, API 2는 3장, API 3·4는 4장. 그 뒤로 공통 객체(5장), 오류 코드(6장), 동작 규칙(7~9장)이 이어진다.
- 근거·맥락 연결(AI-11)은 ai-service API가 없다. 2번 결과의 줄마다 붙은 근거 정보를 백엔드가 따라가 보여 준다 (9장).
- 주소: 백엔드 원안은 1번을 `/drafts`로 적었다. ai-service 내부 API 주소 규칙(`/internal/...`)에 맞추자는 [ai-service 제안]이다.

### 공통 규칙

| 항목 | 규칙 |
|---|---|
| 형식 | `Content-Type: application/json`, UTF-8 |
| 필드 이름 | camelCase |
| 번호 | `minutesId`, `meetingId`, `agendaId`, `userId`는 `int` (양수). 요약 항목 `id`와 `requestId`는 `string` |
| 시각 (`datetime`) | ISO-8601 지역 시각 `string` (예: `2026-10-20T14:00:00`) |
| 근거 | 전사 줄 번호(`seq`) `int[]`. `seq`는 시간 순서가 아니므로 구간으로 쓰지 않는다 |
| 타입 표기 | `string`, `int`, `boolean`, `object`, 배열은 `T[]`, null이 올 수 있으면 `T \| null` |
| 오류 본문 | `{"error": "코드", "detail": "이유"}` (기존 API와 같음) |
| 요청 추적 | `X-Request-Id` 헤더 (선택). 받으면 로그에 남기고 결과 콜백에 그대로 붙인다 |

## 2. API 1 — 초안 생성 요청

```
POST /internal/minutes/drafts
Content-Type: application/json
X-Request-Id: (선택)
```

### 2.1 요청 본문

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `requestId` | `string` (UUID) | 예 | 요청 번호. 같은 번호로 다시 오면 다시 만들지 않는다 (2.3) |
| `minutesId` | `int` | 예 | 회의록 번호 |
| `meetingId` | `int` | 예 | 회의 번호 |
| `title` | `string` | 아니요 | 회의 이름. 초안 내용에는 쓰지 않는다 |
| `meetingStartAt` | `string` (datetime) | 아니요 | 회의 시작 시각. 초안 내용에는 쓰지 않는다 |
| `attendees` | `{userId: int, name: string}[]` | 아니요 | 참석자. 초안 내용에는 쓰지 않는다 |
| `template` | `object` | 예 | 회의록 양식 |
| `template.fields` | [`TemplateField[]`](#58-templatefield) | 예 | 필드 목록. 1~20개, 이름은 서로 겹치지 않는다. 사용자가 만든 양식 그대로 담는다. 결과는 이 순서·이름 그대로 돌려준다 |
| `template.header` | `string \| null` | 아니요 | 양식의 머리글. 사용자가 쓴 글 그대로. AI는 쓰지 않고 결과에 그대로 돌려준다. 양식에서 머리글을 껐거나(`enabled: false`) 글이 비었으면 `null` |
| `template.footer` | `string \| null` | 아니요 | 양식의 바닥글. `header`와 같음 |
| `template.items` | `string[]` | 아니요 | v0.6 형식 (필드 이름 목록). **전환 기간**에만 받는다. `fields`가 없으면 이것을 읽어 모든 필드를 `{type: "list", aiFill: true}`로 본다 **[변경 v0.9]**. 이때 **결과도 v0.6 모양**이다 (필드의 `type`·`aiFilled`와 `header`·`footer`가 없음). 둘 다 오면 `fields`를 쓴다 |
| `agendas` | [`Agenda[]`](#51-agenda) | 예 | 안건 번호·제목·결정할 사항 목록. 백엔드의 안건 목록 그대로. 안건 없는 회의는 빈 목록 **[변경 12-11]** |
| `summary` | [`MeetingSummary`](#52-meetingsummary) | 예 | 점검을 마친 회의 끝 요약. ai-service가 안건 보드의 `todaySummary` 칸으로 보낸 값(`final: true`)에 사용자가 고친 내용을 반영한 것 (5.2) |
| `previousLines` | [`PreviousLine[]`](#57-previousline) | 아니요 | 양식을 바꿔 다시 배치할 때 지금 초안의 줄 전부 (8장). 없거나 빈 목록이면 처음 만들기 [ai-service 제안] |
| `transcripts` | [`TranscriptSegment[]`](#510-transcriptsegment-구현-전) | 아니요 | 회의 전사 줄. 백엔드가 저장한 줄을 보낸다. 쓰게 되면 **STT 오인식 교정에서 맞는 표기를 찾는 데만** 쓴다 (7.7). 초안의 내용은 지금처럼 요약에서만 만든다. 지금은 보내도 쓰지 않는다 **[구현 전]** [ai-service 제안] |
| `callbackUrl` | `string` (URL) | 예 | 결과를 보낼 주소. 허용한 호스트만 받는다 (3.3) |

예시:

```json
{
  "requestId": "6f1c2a9e-1b7d-4c55-9d1a-3a8e0f4b2c10",
  "minutesId": 41,
  "meetingId": 31,
  "title": "주간 회의",
  "meetingStartAt": "2026-10-20T14:00:00",
  "attendees": [{"userId": 7, "name": "김철수"}, {"userId": 8, "name": "이영희"}],
  "template": {
    "header": "고객성공팀 주간 회의",
    "footer": "사내 공유용",
    "fields": [
      {"title": "안건별 논의", "description": "안건마다 나온 이야기", "type": "list", "aiFill": true},
      {"title": "결정 사항", "description": "", "type": "free", "aiFill": true},
      {"title": "미결 안건", "description": "정하지 못해 다음에 다룰 것", "type": "checklist", "aiFill": true},
      {"title": "할 일", "description": "", "type": "table", "columns": 4, "aiFill": true},
      {"title": "참석자 메모", "description": "", "type": "free", "aiFill": false, "content": "다음 회의는 장소를 2층 회의실로 옮김"}
    ]
  },
  "agendas": [
    {"agendaId": 101, "title": "배포 일정", "decisionPoints": [{"decisionPointId": 7, "position": 1, "text": "배포 날짜 확정"}]},
    {"agendaId": 102, "title": "예산", "decisionPoints": [{"decisionPointId": 9, "position": 1, "text": "광고 예산 승인"}]}
  ],
  "summary": {
    "agendas": [
      {
        "agendaId": 101,
        "status": "DECIDED",
        "statusReason": {"text": "결정할 사항 1개 중 1개가 결정됨", "evidenceSeqs": [40, 42]},
        "decisionPoints": [
          {"decisionPointId": 7, "status": "DECIDED", "decisionText": "1차 배포를 10월 30일(목)로 정함", "evidenceSeqs": [40, 42], "edited": false, "needsCheck": false}
        ],
        "summary": [
          {"id": "k3f9a1-1", "text": "1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴", "evidenceSeqs": [38, 39], "edited": false, "needsCheck": false}
        ],
        "opinions": [
          {"id": "k3f9a1-7", "text": "목요일은 QA 일정과 겹쳐 부담이 된다는 우려", "kind": "CONCERN", "evidenceSeqs": [41], "edited": false, "needsCheck": false}
        ],
        "todos": [
          {"id": "k3f9a1-10", "task": "QA 일정표 공유", "assigneeName": "김철수", "assigneeStatus": "MATCHED", "assigneeUserId": 7, "dueText": "수요일까지", "evidenceSeqs": [43], "edited": false, "needsCheck": false, "unclear": false}
        ]
      },
      {
        "agendaId": 102,
        "status": "UNDECIDED",
        "statusReason": {"text": "결정할 사항 1개 중 0개가 결정됨 (미결 1개)", "evidenceSeqs": [88]},
        "decisionPoints": [
          {"decisionPointId": 9, "status": "UNDECIDED", "decisionText": "월 사용량을 확인하기 전이라 승인 여부를 정하지 못함", "evidenceSeqs": [88], "edited": false, "needsCheck": false}
        ],
        "summary": [
          {"id": "k3f9a1-3", "text": "광고 예산은 월 사용량을 확인한 뒤 정하기로 함", "evidenceSeqs": [86, 87], "edited": true, "needsCheck": false}
        ],
        "opinions": [],
        "todos": [
          {"id": "u-1", "task": "회의실 예약", "assigneeName": "이영희", "assigneeStatus": null, "assigneeUserId": null, "dueText": null, "evidenceSeqs": [], "edited": true, "needsCheck": false, "unclear": false}
        ]
      }
    ]
  },
  "previousLines": [],
  "callbackUrl": "http://minutes-service:8084/internal/minutes/41/draft-result"
}
```

### 2.2 응답

| 코드 | 경우 | 본문 |
|---|---|---|
| `202` | 접수함. 결과는 API 2로 알린다 | `{"requestId": "...", "status": "ACCEPTED"}` |
| `202` | 같은 `requestId`가 처리 중이거나 성공 결과를 이미 보냄. 다시 만들지 않는다 | `{"requestId": "...", "status": "DUPLICATE"}` [ai-service 제안] |
| `400` | 형식 오류: 필수 칸 없음, 타입 틀림, 필드 이름 겹침, `type`이 `free`·`list`·`checklist`·`table`·`text`가 아님, 상한 초과, 허용하지 않은 `callbackUrl` 등 | `{"error": "INVALID_INPUT", "detail": "이유"}`. 같은 요청은 다시 보내도 같은 결과 |
| `503` | 대기열 DB를 쓸 수 없음, 대기열 표가 없음(배포 때 마이그레이션을 하지 않음, 2.4), AI 설정이 틀림 | `{"error": "NOT_READY", "detail": "이유"}`. 잠시 뒤 다시 요청 |

초안 기능을 켜지 않은 ai-service(2.4)에는 이 주소가 없어 `404`로 답한다.

### 2.3 접수 규칙

| 항목 | 규칙 |
|---|---|
| 처리 | 접수한 요청은 대기열 표(`minutes_jobs`)에 넣고, 작업자가 하나씩 꺼내 처리한 뒤 API 2로 알린다. ai-service가 재시작돼도 대기열의 요청은 남는다 |
| 중복 | `requestId`를 7일 동안 기억한다. 처리 중이거나 성공으로 끝났으면 `DUPLICATE`. **실패로 끝난 요청(API 2 `FAILED`, 콜백 전달 실패)은 같은 `requestId`로 다시 보내면 새로 받는다** |
| 작업자 오류 | 예상하지 못한 오류(DB 끊김 등)는 30초, 2분 뒤에 다시 시도한다. 3번째도 실패하면 `INTERNAL_ERROR`로 알린다. 처리 중 작업자가 멈추면 10분 뒤 다른 작업자가 다시 잡는다 |
| 보관 | 요청 내용은 처리가 끝나면 지운다. `requestId`, 상태, 오류 코드만 남기고 7일 뒤 지운다 |
| 로그 | 요약, 필드 이름, 초안 글, 사용자가 쓴 글을 남기지 않는다. `requestId`, `minutesId`, 개수, 상태, 오류 코드, 걸린 시간만 남긴다 |

### 2.4 켜는 방법과 설정 (ai-service 배포) [ai-service 제안]

초안 기능은 `MINUTES_DATABASE_URL`이 있을 때만 켜진다. 요약·RAG와 따로 켜고 끈다.

| 순서 | 할 일 |
|---|---|
| 1 | 대기열 DB를 정한다. RAG와 같은 PostgreSQL을 써도 되며, 표 이름이 `minutes_`로 시작해 겹치지 않는다. pgvector는 필요 없다 |
| 2 | 처음 배포 전에 같은 이미지로 `python -m minutes.migrate`를 한 번 돌린다 (`minutes_jobs` 표를 만든다). 여러 번 돌려도 된다 |
| 3 | 아래 설정을 넣고 서버를 띄운다 |

| 환경변수 | 설명 | 기본값 |
|---|---|---|
| `MINUTES_DATABASE_URL` | 대기열 DB 주소. 있으면 초안 기능이 켜진다 | 없음 (꺼짐) |
| `MINUTES_CALLBACK_ALLOWED_HOSTS` | API 2를 보낼 수 있는 `호스트:포트` 목록 (쉼표로 구분, 예: `minutes-service:8084`). **운영에서는 반드시 넣는다.** 비우면 모든 주소를 허용한다 (개발용) | 없음 |
| `MINUTES_LLM_PROVIDER`, `MINUTES_LLM_MODEL` | 초안 AI 공급자·모델. 운영 값은 `openai`, `gpt-5.6-luna`. **꼭 넣는다.** RAG 답변 설정(`RAG_LLM_PROVIDER`, `RAG_LLM_MODEL`)은 따르지 않는다. 넣지 않거나 틀리면 서버는 뜨고 초안 요청만 `503 NOT_READY` 로 답한다 | 없음 (넣지 않으면 503) |
| `OPENAI_API_KEY` | OpenAI API 키. RAG 답변과 같이 쓴다. 이미지에 넣지 않고 실행할 때 비밀값으로 넣는다 | 없음 |
| `MINUTES_LLM_TIMEOUT_S` | AI 응답 시간 제한(초) | 60 |
| `MINUTES_LLM_FALLBACK_PROVIDER`, `MINUTES_LLM_FALLBACK_MODEL` | 폴백 모델. 기본 모델 호출이 실패하면(호출 오류 전부: 연결 실패, 시간 초과, 빈 응답, 429·5xx, 404·401 같은 설정 오류도. 실패마다 경고 로그가 남는다) 같은 입력으로 한 번 더 부른다. 공급자와 모델은 함께 넣는다. 넣지 않으면 폴백 없이 쓴다 (RAG 폴백 설정은 따르지 않는다). 폴백까지 실패하면 지금과 같은 오류 코드로 답한다 | 없음 (폴백 없음) |
| `MINUTES_LLM_FALLBACK_COOLDOWN_S` | 기본 모델이 실패한 뒤 폴백만 부르는 시간(초) | 60 |
| `MINUTES_WORKER_IN_PROCESS` | `0`이면 서버 안에서 작업자를 띄우지 않는다 (`python -m minutes.worker`로 따로 띄울 때) | `1` |
| `MINUTES_DB_POOL_MAX` | 접수 주소의 DB 연결 수 상한 | 3 |

## 3. API 2 — 초안 결과 콜백

```
POST {callbackUrl}
Content-Type: application/json
X-Request-Id: (요청에서 받았으면 그대로)
```

### 3.1 본문 — 성공

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `requestId` | `string` | 예 | 요청의 값 그대로 |
| `status` | `string` | 예 | `"SUCCEEDED"` |
| `header`, `footer` | `string \| null` | 예 | 요청의 `template.header`·`footer` 그대로. 없었으면 `null`. v0.6 요청(`template.items`)이면 이 칸이 없다 |
| `sections` | [`Section[]`](#54-section) | 예 | `template.fields`의 순서·이름 그대로. 사용자가 채우는 필드(`aiFill: false`)도 들어 있다 |
| `unplaced` | [`Source[]`](#56-source) | 예 | 어느 칸에도 넣지 못한 요약 항목. 없으면 빈 목록 [ai-service 제안] |
| `unplacedLines` | [`PreviousLine[]`](#57-previousline) | 예 | 다시 배치 때 새 양식에 맞는 칸이 없는 기존 줄. 처음 만들기에서는 항상 빈 목록 [ai-service 제안] |
| `corrections` | [`Correction[]`](#511-correction) | 아니요 | STT 오인식 교정(7.7)에서 통과한 쌍 중 맞는 표기가 요청 안에 있던 것. 교정하지 않았으면 빈 목록. ai-service는 늘 넣지만, 칸이 없으면 빈 목록으로 본다. 백엔드는 STT 용어 학습의 후보로 쓴다 [ai-service 제안] |

예시:

```json
{
  "requestId": "6f1c2a9e-1b7d-4c55-9d1a-3a8e0f4b2c10",
  "status": "SUCCEEDED",
  "header": "고객성공팀 주간 회의",
  "footer": "사내 공유용",
  "sections": [
    {
      "title": "안건별 논의",
      "type": "list",
      "aiFilled": true,
      "content": "1. 배포 일정\n   - 1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴\n   - 목요일은 QA 일정과 겹쳐 부담이 된다는 우려\n2. 예산\n   - 광고 예산은 월 사용량을 확인한 뒤 정하기로 함",
      "evidence": [
        {"sentence": "배포 일정: 1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴", "transcriptSeqs": [38, 39], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "summary", "id": "k3f9a1-1", "decisionPointId": null}]},
        {"sentence": "배포 일정: 목요일은 QA 일정과 겹쳐 부담이 된다는 우려", "transcriptSeqs": [41], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "opinion", "id": "k3f9a1-7", "decisionPointId": null}]},
        {"sentence": "예산: 광고 예산은 월 사용량을 확인한 뒤 정하기로 함", "transcriptSeqs": [86, 87], "edited": true, "needsCheck": false, "sources": [{"agendaId": 102, "kind": "summary", "id": "k3f9a1-3", "decisionPointId": null}]}
      ]
    },
    {
      "title": "결정 사항",
      "type": "free",
      "aiFilled": true,
      "content": "배포 일정: 1차 배포를 10월 30일(목)로 정함.",
      "evidence": [
        {"sentence": "배포 일정: 1차 배포를 10월 30일(목)로 정함", "transcriptSeqs": [40, 42], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "decision", "id": null, "decisionPointId": 7}]}
      ]
    },
    {
      "title": "미결 안건",
      "type": "checklist",
      "aiFilled": true,
      "content": "- [ ] 예산: 월 사용량을 확인하기 전이라 승인 여부를 정하지 못함",
      "evidence": [
        {"sentence": "예산: 월 사용량을 확인하기 전이라 승인 여부를 정하지 못함", "transcriptSeqs": [88], "edited": false, "needsCheck": false, "sources": [{"agendaId": 102, "kind": "undecided", "id": null, "decisionPointId": 9}]}
      ]
    },
    {
      "title": "할 일",
      "type": "table",
      "aiFilled": true,
      "columns": ["안건", "할 일", "담당", "기한"],
      "content": "| 안건 | 할 일 | 담당 | 기한 |\n|---|---|---|---|\n| 배포 일정 | QA 일정표 공유 | 김철수 | 수요일까지 |\n| 예산 | 회의실 예약 | 이영희 |  |",
      "evidence": [
        {"cells": ["배포 일정", "QA 일정표 공유", "김철수", "수요일까지"], "transcriptSeqs": [43], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "todo", "id": "k3f9a1-10", "decisionPointId": null}]},
        {"cells": ["예산", "회의실 예약", "이영희", ""], "transcriptSeqs": [], "edited": true, "needsCheck": false, "sources": [{"agendaId": 102, "kind": "todo", "id": "u-1", "decisionPointId": null}]}
      ]
    },
    {
      "title": "참석자 메모",
      "type": "free",
      "aiFilled": false,
      "content": "다음 회의는 장소를 2층 회의실로 옮김",
      "evidence": []
    }
  ],
  "unplaced": [],
  "unplacedLines": [],
  "corrections": [
    {"heard": "테로폰", "fixed": "Terraform", "reading": "테라폼", "respelled": false, "guessed": false}
  ]
}
```

### 3.2 본문 — 실패

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `requestId` | `string` | 예 | 요청의 값 그대로 |
| `status` | `string` | 예 | `"FAILED"` |
| `error.code` | `string` | 예 | 실패 코드 (6장) |
| `error.message` | `string` | 예 | 사람이 읽는 설명. 요약·초안 내용은 담지 않는다 |

```json
{
  "requestId": "6f1c2a9e-1b7d-4c55-9d1a-3a8e0f4b2c10",
  "status": "FAILED",
  "error": {"code": "LLM_TIMEOUT", "message": "AI 응답 시간 초과"}
}
```

### 3.3 백엔드의 응답과 재전송

| 항목 | 규칙 |
|---|---|
| 백엔드 응답 | `2xx`면 전달 완료. 본문은 읽지 않는다. 백엔드는 `requestId`로 중복을 거른다 |
| 재전송 | `408`·`429`·`5xx`·연결 오류만 다시 보낸다. 3회, 간격 1초·2초·4초 (RAG 넣기 콜백과 같음). 그 밖의 `4xx`는 다시 보내지 않는다 |
| 보낼 곳 | 허용한 호스트(예: `minutes-service:8084`)로만 보낸다. 리다이렉트는 따라가지 않는다 |

## 4. API 3·4 — RAG API 수정 (SCRUM-100) [ai-service 제안]

RAG 명세의 API를 그대로 쓰고, 아래만 **덧붙인다.** 기존 칸과 동작은 없애지 않으므로 지금 쓰는 곳은 그대로 동작한다 (4.3). 새 API는 없다.

ai-service는 이 장의 세 가지(회의록 형식 받기, 필드 이름 근거 위치, 낮은 버전 무시)와 v0.7에서 더한 머리글·바닥글과 표 읽기(4.1)를 구현했다 (SCRUM-100).

| API | 덧붙일 것 | 지금 (RAG 명세) | 이유 | 필요 |
|---|---|---|---|---|
| 3. `POST /internal/rag/documents` (`sourceType=minutes`) | `minutes` 칸에 회의록 형식(4.1)도 받는다 | 회의 중 요약 결과(임시 형식 `schema_version` 0.1)만 받음 | RAG 명세를 만들 때 회의록 형식이 없어 임시 형식을 두었다. 챗봇은 사용자가 저장한 회의록을 찾아야 하고, 회의록은 필드(이름 + 글) 모양이라 임시 형식으로 넣을 수 없다 | **필요.** 없으면 저장된 회의록을 검색할 수 없다 |
| 4. `POST /internal/rag/answer` 응답 | `citations[].location`에 필드 이름 종류(4.2)를 더한다 | 녹음 시간(`type: time`)만 | 회의록 필드에는 녹음 시간이 없어 지금 방식으로는 위치를 보여 줄 수 없다. 줄마다 근거 시간을 담아 보내는 방법도 있으나, 백엔드의 줄 단위 저장이 필요하고 고친 줄은 근거가 맞지 않을 수 있다 (줄 단위 저장이 생기면 다시 검토) | **필요.** 없으면 저장된 회의록 답변에 근거 위치를 보여 줄 수 없다 |
| 3. 같은 API의 버전 규칙 | 회의록은 정수 버전을 비교해, 저장된 것보다 낮은 버전은 무시 | 마지막에 받은 버전이 현재 버전 (순서 비교 없음) | 작성 완료 뒤에도 저장할 때마다 같은 회의록이 다시 들어온다 (4.4). 재시도로 옛 버전이 늦게 도착하면 옛 내용으로 덮어쓴다 | 선택. 백엔드가 순서를 지켜 보내면 빼도 된다 |

응답 코드와 나머지 칸은 RAG 명세 그대로다 (넣기 `202` `{docId, docVersion, status: "accepted"}` 후 완료 콜백, 답변 `200` `{status, answer, citations, errorCode}`).

### 4.1 넣기 요청의 `minutes` 칸

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `formatVersion` | `string` | 예 | `"1.0"` |
| `meetingId` | `int` | 예 | 회의 번호 |
| `meetingStartAt` | `string` (datetime) | 예 | 회의 시작 시각 |
| `savedAt` | `string` (datetime) | 아니요 | 이 버전을 저장한 시각. v0.6의 `confirmedAt`은 받아도 읽지 않는다 |
| `header`, `footer` | `string \| null` | 아니요 | 회의록의 머리글·바닥글. 글이 있으면 각각 검색 단위 하나로 넣는다. 여러 줄이면 공백으로 잇는다 |
| `sections` | `{title: string, content: string}[]` | 예 | 저장된 회의록의 필드 그대로 (사용자가 채운 필드 포함). 표 필드의 `content`는 마크다운 표. 근거 전사 줄은 담지 않는다 |

```json
{
  "docId": 41,
  "docVersion": "5",
  "workspaceId": 3,
  "sourceType": "minutes",
  "title": "주간 회의",
  "minutes": {
    "formatVersion": "1.0",
    "meetingId": 31,
    "meetingStartAt": "2026-10-20T14:00:00",
    "savedAt": "2026-10-21T09:30:00",
    "header": "고객성공팀 주간 회의",
    "footer": "사내 공유용",
    "sections": [
      {"title": "결정 사항", "content": "배포 일정: 1차 배포를 10월 30일(목)로 정함."},
      {"title": "할 일", "content": "| 안건 | 할 일 | 담당 | 기한 |\n|---|---|---|---|\n| 배포 일정 | QA 일정표 공유 | 김철수 | 수요일까지 |\n| 예산 | 회의실 예약 | 이영희 |  |"},
      {"title": "참석자 메모", "content": "다음 회의는 장소를 2층 회의실로 옮김"}
    ]
  },
  "callbackUrl": "http://minutes-service:8084/internal/rag/ingest-result"
}
```

- `docId`는 회의록 번호(`minutesId`), `docVersion`은 저장할 때마다 커지는 정수를 문자열로 보낸다 (4.4)
- `content`의 줄 하나가 검색 단위 하나(청크)가 되고, 필드 이름을 앞에 붙여 검색에 쓴다. 사용자가 추가한 필드도 같은 방식으로 읽는다. "해당 내용 없음" 필드는 넣지 않는다
- 들여 쓴 목록(초안이 안건 등으로 묶은 필드, 7.2)은 하위 줄 하나가 검색 단위 하나이고, 위 줄들을 `: `로 이어 앞에 붙인다 (예: `- 배포 일정` 아래의 `  - 목요일로 정함` → `배포 일정: 목요일로 정함`). 하위 줄이 있는 위 줄은 따로 넣지 않는다. 들여쓰기가 없는 줄은 위처럼 줄마다 넣는다
- 줄 앞 표시는 떼고 읽는다: `- `·`* `·`• `, 번호(`1. `·`1) `), 체크박스(`[ ] `·`[x] `) **[변경 v0.9]**. 예: `1. 배포 일정` 아래의 `   - [ ] QA 일정표 공유` → `배포 일정: QA 일정표 공유`
- 굵은 글만 있는 줄(`**배포 일정**`)은 제목 줄로 보고, 그 아래 줄부터 빈 줄이나 다음 제목 줄 전까지의 줄에 `제목: `을 붙인다. 제목 줄은 따로 넣지 않는다. 아래 줄이 없는 제목 줄은 굵은 표시를 떼고 그대로 넣는다 **[변경 v0.9]**. 예: `**배포 일정**` 다음 줄 `목요일로 정함. QA는 수요일까지.` → `배포 일정: 목요일로 정함. QA는 수요일까지.`
- `content` 안의 마크다운 표(`|`로 시작하는 줄 묶음, 둘째 줄이 `|---|`)는 머리 행 아래의 **행 하나가 검색 단위 하나**가 된다. 행은 `열 이름: 값 | …` 모양으로 넣는다 (예: `할 일: QA 일정표 공유 | 담당: 김철수 | 기한: 수요일까지`). 빈 칸은 뺀다. 칸 안의 `\|`는 칸 구분으로 보지 않는다. 첨부 자료의 워드·엑셀 표와 같은 방식이다. 둘째 줄이 구분 줄이 아니면 표로 보지 않고 줄마다 넣는다
- 머리글·바닥글은 근거 위치 `heading`이 `"머리글"`·`"바닥글"`이다 (4.2)
- 폴더를 옮길 때는 다시 보내지 않는다. 질문할 때 백엔드가 볼 수 있는 회의록(`docs`의 `{"sourceType": "minutes", "docId": 회의록 번호}`)을 넘기므로 폴더 소속은 백엔드만 알면 된다

### 4.2 답변 응답의 근거 위치 — 필드 이름 종류

| 칸 | 타입 | 설명 |
|---|---|---|
| `type` | `string` | `"section"` |
| `heading` | `string` | 필드 이름. 머리글·바닥글에서 나온 답은 `"머리글"`·`"바닥글"` |
| `label` | `string` | 화면에 보여 줄 글 (`heading`과 같음) |

```json
"location": {"type": "section", "heading": "결정 사항", "label": "결정 사항"}
```

RAG 명세의 워드 문서 근거 위치(`{type: "section", heading: "2. 예산 계획", label}`)와 같은 모양이다. 같은 `type` 이면 칸 이름도 같게 하려고, 처음 정한 `section` 칸을 `heading` 으로 바꿨다 (2026-10-26, 백엔드가 쓰기 전).

### 4.3 호환 규칙

지금 RAG API를 부르는 곳은 infra 통합 시험(`nineouting-infra/integration/e2e.py` 6단계)과 ai-service의 시험·손 시험 도구·데모 파일이다. 백엔드는 아직 부르지 않는다 (2026-10-29 확인). 모두 임시 형식을 보낸다.

| 변경 | 규칙 | 기존 호출에 미치는 영향 |
|---|---|---|
| `minutes` 형식 | **전환 기간에는 두 형식을 모두 받는다.** `minutes.formatVersion`이 `"1.0"`이면 회의록 형식, `minutes.schema_version`이 `"0.1"`이면 임시 형식으로 읽는다. 둘 다 아니면 `400` | 없음 |
| 임시 형식 없애기 | 백엔드는 RAG를 아직 부르지 않으므로(2026-10-29 확인) 처음부터 회의록 형식으로 부른다. infra 통합 시험 6단계와 `rag-demo/minutes_demo.json`, ai-service 시험·데모를 회의록 형식으로 바꾸고 나서 없앤다. 없애는 시점은 CN팀과 맞춘다 | 없앨 때 위 호출을 같이 바꾼다 |
| 이미 넣은 회의록 | 다시 넣지 않아도 그대로 검색된다. 근거 위치는 예전처럼 `type: time`으로 나온다 | 없음 |
| 근거 위치 종류 | 한 답변 안에 `type: time`(임시 형식으로 넣은 회의록)과 `type: section`(회의록 형식)이 섞여 나올 수 있다. 화면은 `label`을 보여 주면 두 종류를 같은 방식으로 처리할 수 있다 | 없음 (통합 시험은 이 칸을 보지 않음) |
| 정수 버전 비교 | 저장된 버전과 새 버전이 **모두 정수 모양 문자열**(예: `"5"`)일 때만 비교한다. 하나라도 아니면 지금처럼 마지막에 받은 것이 현재 버전이다. 업로드 문서(`sourceType=upload`, 파일 해시)는 대상이 아니다 | 없음 (통합 시험은 `"1"`) |
| 낮은 버전 요청 | 처리하지 않고 바로 `202` + `{docId, docVersion, status: "ignored"}`로 답한다. 완료 콜백은 보내지 않는다 [ai-service 제안] | 해당 없음 (지금은 낮은 버전을 보내는 곳이 없음) |

### 4.4 작성 완료 뒤 넣기 [ai-service 제안]

회의록은 작성 중(`WRITING`)에 임시저장을 하고, 작성 완료(`CONFIRMED`) 때 확정·공유한다. 작성 완료 뒤에도 고쳐서 저장할 수 있다. 자동 저장은 없고, 사용자가 저장할 때만 저장된다. **작성 완료 때 처음 넣고, 그 뒤에 저장하면 그때마다** 같은 `docId`에 새 `docVersion`으로 넣기 API를 부른다. 작성 중인 회의록은 넣지 않는다. 쓰다 만 내용이 챗봇 답에 나오지 않게 하기 위해서다. ai-service는 회의록마다 최신 버전 하나만 검색 대상으로 둔다 (지금 구현 그대로).

| 경우 | 처리 |
|---|---|
| 새 버전이 옴 | 새 버전의 검색 단위를 만든 뒤, 한 트랜잭션에서 옛 버전을 지우고 새 버전을 넣는다. 그 전까지 질문에는 옛 버전으로 답한다 (반쯤 바뀐 상태는 보이지 않음). 회의록 하나는 보통 몇 초 안에 끝난다 |
| 빠르게 여러 번 저장 (버전 6, 7, 8) | 처리 직전에 최신 버전인지 확인해 6·7은 건너뛰고 8만 처리한다. 6·7의 완료 콜백은 가지 않는다 |
| 옛 버전이 늦게 도착 (8 다음에 7) | 무시하고 `202` + `status: "ignored"`로 답한다 (4.3) |
| 회의록 삭제 | `DELETE /internal/rag/documents/minutes/{docId}` (회의 중 챗봇 명세 9장에서 주소가 바뀜) |

- `docVersion`은 **저장할 때마다 커지는 정수**로 보낸다 (회의록의 `version`, 저장 횟수나 저장 시각 밀리초). 정수가 아니면 순서를 비교하지 못하고 마지막에 받은 것이 현재 버전이 된다. 작성 중의 임시저장으로 커진 번호를 그대로 써도 된다 (건너뛴 번호는 상관없다).
- 초안(API 2 결과)과 작성 중의 임시저장 내용은 넣지 않는다. 작성 완료 전까지 챗봇은 그 회의록을 찾지 못한다.

## 5. 공통 객체

### 5.1 Agenda

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `agendaId` | `int` | 예 | 안건 번호 |
| `title` | `string` | 예 | 안건 제목. 줄 앞에 붙인다 (7.2) |
| `decisionPoints` | `{decisionPointId: int \| string, position: int, text: string}[]` | 예 (전환 기간 예외는 `decisionPoint` 줄) | 결정할 사항 목록. 빈 목록이면 결정할 사항이 없는 안건이고 결정·미결 줄을 만들지 않는다. 백엔드 안건 목록의 모양 그대로다 (`agenda-contract.md` 4.2.1). `text`는 미결·결정 확인 필요 줄의 글이 된다 (7.2). 회의 끝 요약의 사항과 `decisionPointId`로 짝을 맞춘다 |
| `decisionPoint` | `string \| null` | 아니요 | v0.7까지의 형식 (결정할 사항 하나). **전환 기간**에만 받는다. `decisionPoints`가 없고 이것이 있으면 번호 없는 사항 1개(`decisionPointId: null`)로 본다 (`agenda-contract.md`와 같은 규칙). 둘 다 오면 `decisionPoints`를 쓴다. 둘 다 없으면 사항 문구 없이 받는다 (v0.7에서 `decisionPoint`가 선택이었으므로). 이때 미결·결정 확인 필요 줄은 `decisionText`로 만든다 (7.2) |

백엔드 원안의 `status`는 `summary` 안에 있으므로 보내도 쓰지 않는다.

### 5.2 MeetingSummary

회의 끝 요약(AI-08)이 안건 보드의 **`todaySummary` 칸**으로 보낸 값 그대로다. 정의는 `agenda-today-summary-contract.md` 3장에 있다. 백엔드는 회의가 끝난 뒤의 값(`final: true`)을 저장했다가, 점검에서 고친 내용만 반영해 그대로 담는다. 칸을 빼거나 더할 필요는 없다 (초안은 `agendas`와 `unassigned`만 읽는다).

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `agendas` | [`SummaryAgenda[]`](#53-summaryagenda와-요약-항목) | 예 | 안건 순서 그대로. 안건 없는 회의는 빈 목록 |
| `unassigned` | `{summary: SummaryItem[], opinions: Opinion[], todos: Todo[]} \| null` | 아니요 | 안건에 속하지 않은 내용 (`no-agenda-contract.md` 4장). 항목 모양은 5.3과 같고, 항목 `id`는 안건의 항목과도 겹치지 않아야 한다. 안건을 두고 시작한 회의는 `null`이거나 칸이 없다 **[변경 12-11]** |
| `requestRev`, `final`, `meetingId` | `todaySummary` 그대로 | 아니요 | 읽지 않는다. 있어도 되고 없어도 된다. AI-08 명세 9장의 "`requestRev`, `final`을 빼고 `meetingId`를 붙인다"는 하지 않아도 된다 |

공식 예시(`examples/api/agenda-board-today-summary-put.json`)의 `todaySummary`를 그대로 넣어 초안이 만들어지는지 시험으로 확인한다 (`minutes/tests/test_today_summary.py`).

### 5.3 SummaryAgenda와 요약 항목

`SummaryAgenda`:

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `agendaId` | `int` | 예 | 안건 번호 |
| `status` | `string \| null` | 예 | `NOT_STARTED`, `DECIDED`, `UNDECIDED`, `DECISION_CHECK` (`agenda-status-contract.md`). 회의 종료 뒤에는 `DISCUSSING`이 나오지 않는다 (받아도 상태 줄을 만들지 않는다). 결정할 사항이 없는 안건은 `null` (`agenda-status-contract.md` 2.3) |
| `statusReason` | `object \| null` | 아니요 | **읽지 않는다.** 요약 쪽 코드가 만든 사항 개수 문장이다 (AI-08 명세 3.2). v0.7까지는 결정 줄의 재료였다 |
| `decisionPoints` | `DecisionPointResult[]` | 예 | 결정할 사항마다 판정 결과. 결정·미결·결정 확인 필요 줄의 재료 (7.1). 없으면 `400` (v0.7까지의 요약은 결정 줄을 만들 수 없다) |
| `summary` | `SummaryItem[]` | 예 | 안건 보드 요약 문장. 없으면 빈 목록 |
| `opinions` | `Opinion[]` | 예 | 안건 보드 의견. 없으면 빈 목록 |
| `todos` | `Todo[]` | 예 | 안건 보드 할 일. 없으면 빈 목록 |

- 안건의 `status`도 줄을 만들 때 보지 않는다. 사항마다의 `status`를 본다 (7.1). 안건이 미결이어도 그 안에 결정된 사항이 있을 수 있다.

`DecisionPointResult` (정의는 `agenda-status-contract.md` 3.1. 초안이 읽는 칸만 적는다):

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `decisionPointId` | `int \| string \| null` | 예 | 결정할 사항 번호. 요청 `agendas[].decisionPoints[]`의 번호와 같다 |
| `status` | `string` | 예 | `NOT_STARTED`, `UNDECIDED`, `DECIDED`, `DECISION_CHECK` |
| `decisionText` | `string` | 예 | `DECIDED`면 결정 내용, `DECISION_CHECK`면 결정 후보, `UNDECIDED`면 아직 정해지지 않은 내용. 사람이 고쳤으면 고친 글 |
| `evidenceSeqs` | `int[]` | 예 | 근거 전사 줄 |
| `edited`, `needsCheck` | `boolean` | 예 | 요약 항목과 같은 뜻 |

요약 항목 공통 칸 (`SummaryItem`, `Opinion`, `Todo` 모두):

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `id` | `string` | 예 | 회의 안에서 겹치지 않는 항목 번호. 뜻이 없는 문자열이며 사람이 고친 항목도 같은 번호를 유지한다 (안건 보드 규칙). 사람이 점검에서 넣은 항목은 백엔드가 붙이고, ai-service 번호와 겹치지 않게 접두어를 쓴다 (예: `u-1`). 초안 줄의 출처(`sources`)가 이 번호를 가리킨다 |
| `evidenceSeqs` | `int[]` | 예 | 근거 전사 줄. 빈 목록이면 사람이 점검에서 새로 넣은 항목 |
| `edited` | `boolean` | 예 | 사람이 점검에서 고친 항목이면 `true` |
| `needsCheck` | `boolean` | 예 | 고친 항목의 근거가 달라져 확인이 필요하면 `true` |

종류별 칸:

| 객체 | 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|---|
| `SummaryItem` | `text` | `string` | 예 | 요약 문장 |
| `Opinion` | `text` | `string` | 예 | 의견 한 줄 |
| | `kind` | `string` | 예 | `OPINION`(의견), `EVIDENCE`(근거), `CONCERN`(우려), `QUESTION`(질문) |
| `Todo` | `task` | `string` | 예 | 할 일 |
| | `assigneeName` | `string \| null` | 예 | 담당자 이름 (말한 그대로) |
| | `assigneeStatus` | `string \| null` | 예 | `MATCHED`, `UNASSIGNED`, `NOT_IN_ROSTER`, `AMBIGUOUS` (`agenda-opinions-contract.md` 4.2) |
| | `assigneeUserId` | `int \| string \| null` | 예 | 명단과 맞은 사용자 번호 |
| | `dueText` | `string \| null` | 예 | 기한 (말한 그대로, 날짜로 바꾸지 않음) |
| | `unclear` | `boolean` | 예 | 할 일인지 분명하지 않으면 `true`. 줄에 "할 일 확인 필요"를 붙인다 (7.2) |

### 5.4 Section

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `title` | `string` | 예 | 필드 이름 (`template.fields[].title`) |
| `type` | `string` | 예 | `"free"`·`"list"`·`"checklist"`·`"table"`·`"text"` 중 하나. **요청의 값 그대로** (`text`로 왔으면 `text`) **[변경 v0.9]**. v0.6 요청이면 이 칸이 없다 |
| `aiFilled` | `boolean` | 예 | AI가 채운 필드면 `true`. 요청의 `aiFill`이 `false`였으면 `false`. v0.6 요청이면 이 칸이 없다 |
| `columns` | `string[]` | 아니요 | 표 필드를 AI가 채웠을 때만. 열 이름 (7.6). 사용자가 정한 이름(`columnNames`)과 AI가 정한 이름이 자리 순서대로 들어간다 **[변경 11-26]**. 놓인 항목이 없으면 빈 목록 |
| `content` | `string` | 예 | 글 필드: **마크다운.** 모양은 기록 방식(`type`)마다 다르다: 목록형은 `- ` 목록, 체크리스트형은 `- [ ] ` 목록, 자유 입력형은 문단. 묶으면 목록형·체크리스트형은 번호 제목 줄 아래에 들여 쓰고, 자유 입력형은 굵은 제목 줄 아래에 문단으로 쓴다 (7.2) **[변경 v0.9]**. 표 필드: 마크다운 표. AI가 채울 내용이 없으면 `"해당 내용 없음"`. 사용자가 채우는 필드(`aiFilled: false`)는 요청의 `content` 그대로 (없었으면 빈 글) |
| `evidence` | [`Line[]`](#55-line) 또는 [`Row[]`](#59-row) | 예 | **이 필드의 줄 목록.** 글 필드는 줄(`Line`), 표 필드는 행(`Row`) 하나에 하나. 백엔드 원안의 이름을 그대로 쓴다. 줄이 없거나 사용자가 채우는 필드면 빈 목록 |

### 5.5 Line

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `sentence` | `string` | 예 | 줄의 글 (7.2). 묶는 기준과 상관없이 `{안건 제목}: {글}`이다 (`content`에서는 안건으로 묶으면 안건 제목이 빠진다) |
| `transcriptSeqs` | `int[]` | 예 | 근거 전사 줄. 요약 항목의 근거를 코드가 옮긴다. 빈 목록이면 사람이 직접 넣은 항목 |
| `edited` | `boolean` | 예 | 요약 항목의 값 그대로 [ai-service 제안] |
| `needsCheck` | `boolean` | 예 | 요약 항목의 값 그대로 [ai-service 제안] |
| `sources` | [`Source[]`](#56-source) | 예 | 이 줄의 재료. 1개이고, 다시 배치 결과에서 작성자가 새로 쓴 줄만 빈 목록 [ai-service 제안] |
| `draftEdited` | `boolean` | 아니요 | 다시 배치 결과에만 있다. 작성자가 초안에서 고쳤거나 새로 쓴 줄이면 `true` (8장) |

### 5.6 Source

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `agendaId` | `int \| null` | 예 | 안건 번호. 안건에 속하지 않은 내용(`unassigned`)에서 나온 줄은 `null` **[변경 12-11]** |
| `kind` | `string` | 예 | `decision`, `undecided`, `decisionCheck`, `summary`, `opinion`, `todo` (7.1) |
| `id` | `string \| null` | 예 | 요약 항목 번호. 결정할 사항에서 나온 줄(`decision`, `undecided`, `decisionCheck`)은 `null` |
| `decisionPointId` | `int \| string \| null` | 예 | 결정할 사항에서 나온 줄의 사항 번호. 그 밖의 줄은 `null`. 전환 기간에 번호 없는 사항(5.1)에서 나온 줄도 `null` |

### 5.7 PreviousLine

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `title` | `string` | 예 | 그 줄이 지금 들어 있는 필드 이름 |
| `sentence` | `string` | 예 | 줄의 글. 작성자가 고쳤으면 고친 글 |
| `transcriptSeqs`, `edited`, `needsCheck`, `sources` | `Line`과 같음 | 예 | 결과 콜백에서 받아 저장한 값 그대로. 작성자가 새로 쓴 줄은 `transcriptSeqs`·`sources`가 빈 목록 |
| `draftEdited` | `boolean` | 예 | 작성자가 **초안에서** 고쳤거나 새로 쓴 줄이면 `true`. 요약 점검에서 고친 표시인 `edited`와 다르다 |

### 5.8 TemplateField

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `title` | `string` | 예 | 필드 이름. 1~100자, 양식 안에서 겹치지 않는다 |
| `description` | `string` | 아니요 | 양식 편집 화면의 필드 설명. AI가 필드를 고를 때 이름과 함께 본다 (7.2). 표 필드는 열 이름을 정할 때도 본다 (7.6). 없거나 빈 글이면 이름만 본다. 2,000자 이하 |
| `type` | `string` | 예 | 양식의 기록 방식 **[변경 v0.9]**. `"free"`(자유 입력형 `FREE`), `"list"`(목록형 `LIST`), `"checklist"`(체크리스트형 `CHECKLIST`), `"table"`(표 `TABLE`). 앞의 셋은 글 필드로, 같은 줄 목록으로 채우고 글 모양만 다르다 (7.2). AI가 채우는 표 필드(`type: "table"`, `aiFill: true`)는 7.6으로 채운다. **전환 기간**에는 v0.8의 `"text"`도 받아 `"list"`로 채운다. 결과의 `type`에는 받은 값을 그대로 돌려준다 |
| `columns` | `int` | 아니요 | 양식에서 사용자가 정한 표의 열 개수. 1~10 (양식 편집 화면의 상한과 같다) **[변경 11-26]**. 표 필드는 보내야 한다. AI는 이 개수대로 열 이름을 정한다 (7.6). v0.7 요청처럼 없으면 AI가 1~6개 안에서 열 수도 정한다. 행 개수는 보내지 않는다 (놓인 항목 수로 정해진다. 편집 화면의 행 상한 10은 AI 결과에 걸지 않으므로 항목이 11개 이상이면 행도 11개 이상이다). 글 필드에서는 읽지 않는다 |
| `columnNames` | `string[] \| null` | 아니요 | 양식에서 사용자가 정한 표의 열 이름 **[변경 11-26]**. `columns`와 **같은 개수**로, 열 자리마다 이름을 넣고 **AI가 정할 열은 빈 글 `""`**로 둔다 (예: `columns: 4`, `["안건", "", "담당", ""]`). 하나도 정하지 않았으면 칸을 빼거나 `null`·`[]`·모두 `""` 중 아무것이나 보내도 되고, 모두 AI가 정한다 (지금과 같음). 이름은 앞뒤 공백을 떼고 쓰고, 공백만 있으면 빈 글로 본다. 이름은 30자 이하, `\|`와 줄바꿈 없음, 서로 겹치지 않음. 어기거나 개수가 다르면 `400` (일부만 정한 경우 어느 자리인지 알 수 없으므로). AI가 채우는 표 필드(`type: "table"`, `aiFill: true`)에서만 읽는다 |
| `aiFill` | `boolean` | 예 | `true`면 AI가 요약에서 채운다. `false`면 사용자가 채우는 필드로 보고 AI가 쓰지 않는다 |
| `content` | `string` | 아니요 | 사용자가 채우는 필드(`aiFill: false`)에 이미 써 둔 글. 표는 마크다운 표. 결과에 그대로 돌려준다. `aiFill: true` 필드에서는 읽지 않는다 |

### 5.9 Row

표 필드의 행 하나. 요약 항목 하나가 행 하나가 된다 (7.6).

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `cells` | `string[]` | 예 | 칸 글. `columns`와 같은 순서·개수. 맞는 값이 없는 칸은 빈 글 |
| `transcriptSeqs`, `edited`, `needsCheck`, `sources` | `Line`과 같음 | 예 | 근거·표시·출처. 코드가 재료 항목에서 옮긴다 |

### 5.10 TranscriptSegment [구현 전]

STT가 백엔드로 보내는 전사 줄(segment)과 같은 모양이다 (`seq`, `rev`, `text`, `startMs`, `endMs`, `final`, `lowConfidence`, `kind`, `recovered`). 백엔드가 저장한 줄을 그대로 보내면 된다. ai-service는 아래 칸만 읽고 나머지는 무시한다.

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `seq` | `int` | 예 | 줄 번호. 요약 항목의 근거(`evidenceSeqs`)가 가리키는 값 |
| `text` | `string` | 예 | 전사 글. 사용자가 전사를 고친 줄은 고친 글 (지금은 고치는 기능이 없다) |
| `lowConfidence` | `boolean` | 아니요 | STT가 확신하지 못한 줄. `true`인 줄의 표기는 교정에 쓰지 않는다. 없으면 `false` |

- 확정된 줄만 보낸다. 삭제된 줄(`deleted: true`)이 와도 쓰지 않는다.
- 줄 순서는 상관없다 (`seq`로 찾는다).

### 5.11 Correction

STT 오인식 교정(7.7)에서 코드 검사를 통과한 `잘못 적힌 말 → 맞는 표기` 쌍 하나. 초안 글에 넣은 교정 표시(`[Terraform]`, `[테라폼]`. 12-03 전의 표 칸은 `테라폼(STT: 테로폰)`)와 같은 쌍이다. [ai-service 제안]

| 칸 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `heard` | `string` | 예 | 잘못 적힌 말 (한글). 예: `테로폰` |
| `fixed` | `string` | 예 | 맞는 표기 (한글·영어). 예: `Terraform` |
| `reading` | `string \| null` | 예 | `fixed`에 영어가 있으면 AI가 낸 한글 읽는 소리 (7.7 1번에서 이미 받는 값). 예: `테라폼`. `fixed`가 한글뿐이면 `null` |
| `respelled` | `boolean` | 예 | 표기만 맞춘 쌍이면 `true` (읽는 소리가 `heard`와 같음. 예: 에이더블유에스 → AWS, 7.7 표기 맞춤) |
| `guessed` | `boolean` | 예 | 맞는 표기가 요청 안에 없어 앞뒤 글로 짐작했으면 `true` (7.7 로그의 `guessed`와 같은 기준). 지금은 짐작한 쌍을 보내지 않으므로 늘 `false`다 (아래) |

예시:

```json
"corrections": [
  {"heard": "테로폰", "fixed": "Terraform", "reading": "테라폼", "respelled": false, "guessed": false},
  {"heard": "쿠버내티스", "fixed": "쿠버네티스", "reading": null, "respelled": false, "guessed": false},
  {"heard": "에이더블유에스", "fixed": "AWS", "reading": "에이더블유에스", "respelled": true, "guessed": false}
]
```

- **짐작한 쌍(`guessed: true`)은 보내지 않는다.** 초안 글에는 반영하지만(7.7), 맞는 표기가 틀릴 수 있다. 받는 쪽은 같은 쌍이 회의 두 번에서 나오면 STT 용어로 켜므로 근거 있는 쌍만 넘긴다.
- 같은 쌍(`heard`+`fixed`)은 한 번만 넣는다. 순서는 의미 없다.
- 최대 200개. `heard`·`fixed`가 100자를 넘는 쌍은 뺀다 (meeting-service 검사와 같은 값. 잘라 보내지 않는다). 지금 한 번의 교정에서 받는 쌍은 20개까지라 넘을 일은 없다.
- 받는 쪽(STT 용어 학습)의 쓰임: `reading`이 있으면 발음 = `reading`, 표기 = `fixed`. `null`이면 발음 = `fixed`, 표기 없음. 같은 쌍이 회의 두 번 이상에서 나와야 쓰는 등의 기준은 받는 쪽이 정한다 (nineouting-stt `prototype/docs/terms-design.md`).

## 6. 오류 코드

| 코드 | 어디로 | 경우 |
|---|---|---|
| `INVALID_INPUT` | API 1 응답 `400` | 요청 형식 오류 |
| `NOT_READY` | API 1 응답 `503` | 대기열 DB·대기열 표·AI 설정을 쓸 수 없음 |
| `INPUT_TOO_LONG` | API 2 실패 | 요약 항목이 상한을 넘음. 백엔드 원안의 `TRANSCRIPT_TOO_LONG` 대신 [ai-service 제안] |
| `LLM_TIMEOUT` | API 2 실패 | AI가 정해진 시간 안에 답하지 않음 (한 번 더 불러도 실패한 경우, 7.5) |
| `LLM_FAILED` | API 2 실패 | AI 호출 오류 (한 번 더 불러도 실패한 경우, 7.5) |
| `CHECK_FAILED` | API 2 실패 | 다시 시켜도 7.3의 검사를 통과하지 못함 |
| `INTERNAL_ERROR` | API 2 실패 | 예상하지 못한 오류로 3번 시도해도 만들지 못함 (2.3). 같은 `requestId`로 다시 요청할 수 있다 [ai-service 제안] |

## 7. 동작 규칙 — 초안 만들기 (API 1·2)

**초안의 내용은 점검을 마친 요약(`summary`)에서만 만든다.** 요약에 없는 내용은 만들지 않고, 맞는 내용이 없는 필드는 "해당 내용 없음"으로 둔다 (PRD AI-10). AI(LLM)는 필드 고르기, 표의 열 이름 정하기와 칸 값 뽑기(7.6), 오인식 찾기(7.7), 글·표 필드의 문장 다듬기(7.8)에만 쓰고, 나머지는 코드가 채운다. 문장 다듬기는 내용을 바꾸지 않고 모양만 바꾸며, 코드가 검사해 걸린 줄은 원문을 쓴다. **사용자가 채우는 필드(`aiFill: false`)는 AI가 쓰지 않고 받은 글 그대로 돌려준다.**

### 7.1 재료

요약 항목 하나가 초안의 줄 하나가 된다.

| 재료 (`kind`) | 어디서 | 줄의 근거 |
|---|---|---|
| `decision` | `status`가 `DECIDED`인 **결정할 사항** 하나 (`decisionPoints[]`) | 그 사항의 `evidenceSeqs` |
| `undecided` | `status`가 `UNDECIDED`인 결정할 사항 하나 | 그 사항의 `evidenceSeqs` |
| `decisionCheck` | `status`가 `DECISION_CHECK`인 결정할 사항 하나 | 그 사항의 `evidenceSeqs` |
| `summary` | 안건의 `summary[]` 문장 하나 | 그 문장의 `evidenceSeqs` |
| `opinion` | 안건의 `opinions[]` 하나 | 그 항목의 `evidenceSeqs` |
| `todo` | 안건의 `todos[]` 하나 | 그 항목의 `evidenceSeqs` |

- 결정·미결·결정 확인 필요 줄은 **안건마다가 아니라 결정할 사항마다** 만든다 (v0.8). 회의 끝 요약이 결정을 사항마다 판정하기 때문이다. 한 안건 안에 결정된 사항과 미결 사항이 섞일 수 있고, 근거와 고친 표시도 사항마다 다르다. 사항 줄의 `edited`·`needsCheck`는 그 사항의 값 그대로다.
- 안건에 속하지 않은 내용(`summary.unassigned`)의 요약 문장·의견·할 일도 같은 규칙으로 재료가 된다. 결정할 사항이 없어 결정·미결·결정 확인 필요 줄은 없다 **[변경 12-11]**.
- `NOT_STARTED`인 사항은 줄을 만들지 않는다. 안건의 상태(`status`)는 보지 않는다. 요약 문장·의견·할 일은 안건 상태와 상관없이 재료가 된다.
- 결정 내용은 요약 쪽이 사항마다 쓴 `decisionText`다 (AI-08 명세 3.2). 초안은 새로 쓰거나 다듬지 않는다.
- **의견 중 같은 안건의 요약 문장이 이미 담은 것은 줄을 만들지 않는다.** 의견의 근거 줄(`evidenceSeqs`)이 모두 같은 안건 요약 문장들의 근거 줄 안에 있으면 담은 것으로 본다. 사람이 고친 의견(`edited: true`)과 근거 줄이 빈 의견은 남긴다. 실제 회의 요약에서는 요약 문장이 안건의 발언을 넓게 덮고 의견이 그 안의 한두 줄을 다시 짚어, 둘 다 넣으면 같은 말이 논의 필드에 되풀이됐다 (2026-11-03, 19분 회의: 의견 24개 모두 해당).
- 그 밖에 뜻이 비슷한 항목이 따로 있으면(예: 결정과 그 결정에 이른 요약 문장) 각각 줄이 된다. 뜻이 겹치는지는 AI로 판단하지 않는다.
- 재료를 만든 뒤 필드를 고르기 전에 STT 오인식 교정을 한다 (7.7). 아래 7.2의 "그대로"인 글에도 교정 표시가 붙을 수 있다. 필드를 고른 뒤 표를 채우기 전에 글·표 필드의 줄은 문장을 다듬는다 (7.8) **[변경 12-03]**.

### 7.2 배치와 줄의 글

1. 재료 항목마다 가장 맞는 필드 **하나**를 고른다 (AI). 고를 수 있는 필드는 `aiFill: true`인 필드뿐이다 (글·표 모두). 필드 이름과 설명(`description`)의 뜻만 보고 고르며, 같은 항목을 두 필드에 넣지 않는다
2. 항목 하나가 줄 하나가 된다. 합치거나 나누지 않는다
3. 어느 필드에도 맞지 않는 항목은 `unplaced`로 돌려준다. 버리지 않는다. AI가 채우는 필드가 하나도 없으면 AI를 부르지 않고 모든 항목을 `unplaced`로 돌려준다
4. `decisionCheck`(결정인지 확신하지 못한 결정할 사항)는 결정 성격의 칸에 넣지 않는다. 사람이 확인하지 않은 결정을 회의록에 결정으로 적지 않기 위해서다. 미결 성격의 칸이 있으면 그곳에 넣는다
5. 요약 글 안에 지시처럼 보이는 글이 있어도 따르지 않고 자료로만 본다

| 재료 | 글 | 예 |
|---|---|---|
| `decision` | 코드: **`decisionText` 그대로.** 요약 쪽이 검증까지 마친 결정 한 줄이라 다시 다듬지 않는다 | `1차 배포를 10월 30일(목)로 정함` |
| `undecided` | 코드: **`decisionText` 그대로.** 무엇이 논의됐고 왜 못 정했는지가 담긴 판정 내용이다. 회의 전에 쓴 사항 문구는 줄 글에 쓰지 않는다 (표의 칸 값으로는 쓸 수 있다, 7.6) | `예산: 월 사용량을 확인하기 전이라 승인 여부를 정하지 못함` |
| `decisionCheck` | 코드: `{사항 문구} (결정 확인 필요: {decisionText})`. 짝이 맞는 문구가 없으면 `(결정 확인 필요: {decisionText})`만 | `회식 장소: 장소 확정 (결정 확인 필요: 강남역 근처로 정함)` |
| `todo` | 코드: `{할 일} ({담당자 또는 "담당자 미정"}, {기한 또는 "기한 미정"})`. 할 일인지 분명하지 않으면(`unclear`) 괄호 안 끝에 `, 할 일 확인 필요`. 기한은 말한 그대로이며 날짜로 바꾸지 않는다 | `QA 일정표 공유 (김철수, 수요일까지)`, `식당 후보 알아보기 (담당자 미정, 기한 미정, 할 일 확인 필요)` |
| `summary`, `opinion` | **원래 글 그대로** (코드). 요약 단계에서 이미 정리된 글이라 다시 다듬지 않고 칸만 고른다. 실제 회의 요약으로 시험했을 때 다듬기가 얻는 것은 말끝 정도였고, STT 불확실 표시 삭제·내용 누락·겹문장("이야기가 나왔다는 의견이 나옴")이 생겼다 | `1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴` |
| 사람이 고친 항목 (`edited: true`) | 종류와 상관없이 고친 글 그대로 (코드). 사람이 고친 결정 내용은 `decisionText`에 이미 들어 있다 | |

- 위 표는 글 필드의 줄이다. 표 필드에 놓인 항목은 7.6으로 행을 만든다
- 코드가 줄 앞에 안건 제목을 붙인다: `{안건 제목}: {글}`. 안건에 속하지 않은 내용은 글만 쓴다 **[변경 12-11]**
- 칸 안의 줄 순서: 안건 순서 → 같은 안건 안에서 결정할 사항 줄(`decision`·`undecided`·`decisionCheck`, 사항의 `position` 순) → `summary` → `opinion` → `todo` → 같은 종류 안에서는 요약의 순서. 안건에 속하지 않은 내용은 모든 안건 뒤에 둔다 **[변경 12-11]**

**글 필드 안에서 줄 묶기.** AI가 필드를 고를 때 필드마다 묶는 기준도 하나 고른다 (필드 이름·설명과 그 필드에 넣은 항목을 보고). 글은 코드가 만든다.

| 기준 | 제목 줄 | 제목 아래 줄 | 제목이 없는 줄 |
|---|---|---|---|
| 안건 | 안건 제목 | 안건 제목을 뗀 글 | 작성자가 새로 쓴 줄, 안건에 속하지 않은 내용 |
| 담당자 | 할 일의 담당자 | 줄 글 그대로 | 담당자가 없는 할 일, 할 일이 아닌 줄 |
| 종류 | 결정·미결·결정 확인 필요·요약·의견·할 일 (의견의 세부 종류는 "의견" 하나) | 줄 글 그대로 | 작성자가 새로 쓴 줄 |
| 묶지 않음 | — | 줄 글 그대로 | — |

**기록 방식마다 글 모양** **[변경 v0.9]**. 위 묶음을 마크다운으로 쓰는 방법이 기록 방식(`type`)마다 다르다.

| 기록 방식 | 묶었을 때 | 묶지 않았을 때 | 제목이 없는 줄 (묶었을 때) |
|---|---|---|---|
| 목록형 `list` (`text`) | 제목 줄 `{번호}. {제목}`, 그 아래 줄 `- {글}` | 줄마다 `- {글}` | 묶음 뒤에 `- {글}` |
| 체크리스트형 `checklist` | 제목 줄 `{번호}. {제목}`, 그 아래 줄 `- [ ] {글}` | 줄마다 `- [ ] {글}` | 묶음 뒤에 `- [ ] {글}` |
| 자유 입력형 `free` | 제목 줄 `**{제목}**`, 다음 줄에 그 아래 줄들을 이은 문단 하나 | 모든 줄을 이은 문단 하나 | 묶음 뒤에 이은 문단 하나 |

목록형:
```
1. 배포 일정
   - 1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴
   - 목요일은 QA 일정과 겹쳐 부담이 된다는 우려
2. 예산
   - 광고 예산은 월 사용량을 확인한 뒤 정하기로 함
```

체크리스트형:
```
1. 김철수
   - [ ] 배포 일정: QA 일정표 공유 (김철수, 수요일까지)
2. 이영희
   - [ ] 예산: 회의실 예약 (이영희, 기한 미정)
```

자유 입력형:
```
**배포 일정**
1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴. 목요일은 QA 일정과 겹쳐 부담이 된다는 우려.

**예산**
광고 예산은 월 사용량을 확인한 뒤 정하기로 함.
```

- 번호는 1부터 묶음 순서대로 매긴다. 그 아래 줄은 번호 표시 폭만큼 들여 쓴다 (`1. ` 아래는 공백 3칸, `10. ` 아래는 4칸). 마크다운에서 하위 목록으로 붙게 하기 위해서다
- 체크박스는 늘 체크하지 않은 상태(`[ ]`)로 쓴다
- 문단은 줄 글을 공백 하나로 잇는다. 마침표(`.`·`!`·`?`)로 끝나지 않는 줄은 끝에 `.`을 붙인다. AI가 문장을 다시 쓰지 않으므로 문장이 매끄럽게 이어지지는 않는다. 묶음 사이는 빈 줄 하나로 나눈다
- 줄이 1개면 묶지 않은 모양으로 쓴다 (목록형 `- {안건 제목}: {글}`, 체크리스트형 `- [ ] {안건 제목}: {글}`, 자유 입력형 `{안건 제목}: {글}.`)
- v0.8까지의 모양(제목 줄도 `- `, 들여쓰기 2칸)은 쓰지 않는다. 검색(4.1)은 예전 모양도 읽는다

- 제목 줄은 처음 나온 순서, 제목 아래는 위의 줄 순서다. 제목이 없는 줄은 묶음 뒤에 들여 쓰지 않고 둔다
- 제목 값이 1개 이하이면 묶지 않는다. 단, 담당자 기준에서 담당자가 1명 이하이면 안건으로 묶는다
- 줄이 2개 이상이고 모두 한 안건이면 기준과 상관없이 안건 제목 아래로 묶는다 (제목 줄이 하나여도). 묶지 않으면 줄마다 같은 안건 제목이 되풀이된다. 줄이 1개면 묶지 않는다
- AI가 기준을 주지 않았거나 읽을 수 없는 기준이면 그 필드는 묶지 않는다. 다시 시키지 않는다 (결과가 묶지 않은 모양과 같아 손해가 없다)
- 표 필드는 묶지 않는다 (7.6)
- 어떤 필드에 어떤 기준을 쓸지는 정해 두지 않는다. 양식의 필드는 사용자가 바꾸기 때문이다

### 7.3 코드 검사

AI의 결과를 검사하고, 걸리면 걸린 이유를 붙여 다시 시킨다. 정해진 횟수 안에 통과하지 못하면 `CHECK_FAILED`로 답한다.

| 검사 | 걸리는 경우 |
|---|---|
| 필드 | 양식에 없는 필드 이름을 씀, 또는 사용자가 채우는 필드(`aiFill: false`)를 고름 |
| 항목 | 요약에 없는 항목을 가리킴 |
| 한 번만 | 같은 항목이 두 번 이상 쓰임 |
| 빠짐 | 어느 칸에도, `unplaced`에도 없는 항목이 있음 |
| 빈 줄 | 글이 비었거나 줄바꿈이 들어 있음 |
| 표 | 7.6의 검사 |

### 7.4 화면에 따라 바뀔 수 있는 것 [화면 대기]

| 항목 | 지금 정한 기본값 | 바뀔 수 있는 것 |
|---|---|---|
| `content` | 기록 방식별 마크다운 (7.2의 묶기와 모양) | 줄 단위 화면이면 백엔드가 `evidence`만 써도 된다 |
| 할 일 줄 | 글 필드에서는 `{할 일} ({담당자}, {기한})` 한 줄 | 양식에서 표 필드로 만들면 7.6의 행이 된다 |
| 묶는 기준 | AI가 필드마다 고름 (7.2) | 양식 화면에 묶는 기준 설정이 생기면 그 값을 쓴다 |
| `unplaced`, `unplacedLines` | 결과에 담는다 | 보여 줄 자리가 없으면 백엔드가 쓰지 않으면 된다 |

`content`는 `evidence`에서 만든 편의용이다. 화면이 정해져도 줄 목록(`evidence`)은 그대로다.

### 7.5 상한 [ai-service 제안]

| 항목 | 상한 | 넘으면 |
|---|---|---|
| `template.fields` 수 | 20 | `400` |
| 필드 이름 길이 | 100자 (minutes-service 칸 이름 길이와 같음) | `400` |
| 사용자가 채우는 필드의 `content`, 머리글·바닥글 길이 | 20,000자 | `400` |
| 필드 설명(`description`) 길이 | 2,000자 | `400` |
| 표의 열 수 (`columns`) | 1~10 (5.8) | `400` |
| 표의 열 이름 길이 | 30자 (7.6) | 검사 실패로 다시 시킴 |
| AI에 넘기는 항목 수 | 300. 처음 초안은 요약 항목 수, 다시 배치는 `previousLines` 줄 수 (이전 초안에 없던 요약 항목은 AI에 넘기지 않으므로 세지 않음) | `INPUT_TOO_LONG` |
| `previousLines` 수 | 600 | `400` |
| `previousLines` 줄 글 길이 | 2,000자 | `400` |
| AI 응답 시간 | 한 번에 60초 | 다시 부름 |
| AI 호출 수 | 배치 1번 + **재료가 놓인 AI 채움 표 필드마다 1번** (7.6) | |
| 호출 실패(시간 초과·오류) 뒤 다시 부르기 | 1번. 같은 입력으로 부른다. 접수 후 콜백으로 알리는 기능이라 화면에서 기다리는 RAG 답변(다시 부르지 않음)과 다르게 둔다 | `LLM_TIMEOUT` / `LLM_FAILED` |
| 폴백 모델 (설정했을 때) | 기본 모델 호출이 실패하면 같은 호출 안에서 폴백 모델을 1번 부른다. 그래서 AI 호출 한 번이 최대 120초(시간 제한 60초 × 2)까지 걸릴 수 있다. 기본 모델이 실패한 뒤 60초 동안은 폴백만 부르므로, 위의 다시 부르기는 폴백으로 간다 | 폴백까지 실패하면 위와 같음 |
| 검사 실패 후 다시 시키기 | 2번. 호출 실패 뒤 다시 부르기와 따로 센다 | `CHECK_FAILED` |

위 상한은 정해 둔 설계값이다. 아래는 2026-10-23에 `gemini-3.5-flash-lite`로 잰 **측정값**이며, 크기마다 한 번씩만 쟀다.

| 요약 항목 수 | 초안 만들기 시간 (대기·콜백 제외) | AI 호출 | 입력 / 출력 토큰 | 결과 |
|---|---|---|---|---|
| 100 | 5.8초 | 1번 | 6,719 / 2,398 | 성공, 넣지 못한 항목 0 |
| 300 (상한) | 11.4초 | 1번 | 18,475 / 5,233 | 성공, 넣지 못한 항목 0 |

- 300개 요청은 실제 회의 요약 하나와 합성 요청을 이어 붙여 만들었다. 상한에서도 시간 제한(60초)에 여유가 있다.
- 한 번씩 잰 값이라 AI 응답 시간의 흔들림은 반영하지 않았다. 운영 지표가 쌓이면 다시 본다.

### 7.6 표 필드 채우기 [ai-service 제안]

AI가 채우는 표 필드(`type: "table"`, `aiFill: true`)는 열의 **개수**만 사용자가 정하고(`columns`) 열 이름은 정하지 않는다. 배치(7.2)가 끝난 뒤, 표 필드마다 AI를 한 번 더 불러 열 이름과 칸 값을 정한다. 배치와 한 번에 하지 않는 것은, 실제 요약으로 맞춰 둔 배치 품질을 흔들지 않기 위해서다.

1. 그 표 필드의 이름·설명(`description`)과 놓인 재료 항목들을 보고 **열 이름을 정한다** (AI). 개수는 `columns` 그대로다. `columns`가 없으면 AI가 1~6개로 정한다. 예: 할 일 항목이고 `columns`가 4면 `안건`, `할 일`, `담당`, `기한`
2. **항목 하나가 행 하나**가 된다. 양식에서 정한 행 개수는 따르지 않는다. 행 수를 맞추려면 항목을 버리거나 빈 행을 넣어야 하기 때문이다. 행의 칸 값은 그 항목의 재료 글(요약 문장, 할 일, 담당자, 기한, 안건 제목, 결정할 사항 문구, 결정 내용)에서 **뽑기만 한다** (AI). 맞는 값이 없으면 빈 칸으로 둔다. 요약 문장·할 일·결정 내용 같은 내용 글은 **다듬은 글(7.8)**이다 **[변경 12-03]**
3. 근거·표시·출처는 코드가 항목에서 옮긴다 (줄과 같음)
4. 놓인 항목이 없는 표 필드는 AI를 부르지 않고 `content: "해당 내용 없음"`, `columns: []`, `evidence: []`로 둔다
5. 행 순서는 7.2의 줄 순서와 같다
6. **번호 열 [변경 12-03]**: 열 이름이 번호 열(공백·마침표를 떼고 대소문자를 무시해 `No`, `#`, `번호`, `순번`, `연번`, `일련번호`, `Num`, `Number`)이면 칸 값은 코드가 행 순서대로 1부터 넣는다. 칸 값은 재료 글에서만 뽑으므로 AI는 번호를 넣을 수 없어 빈 칸이 되었다(디자인 QA 138, SCRUM-487). 사용자가 정한 열이든 AI가 정한 열이든 같다. `순서`는 글이 들어갈 수 있어 번호 열로 보지 않는다
7. 표 하나라도 검사를 끝내 통과하지 못하거나 AI 호출이 실패하면 **초안 전체가 실패**한다 (`CHECK_FAILED`, `LLM_TIMEOUT`, `LLM_FAILED`). 그 표만 비워 보내면 사용자가 모르고 빈 표를 받기 때문이다

검사 (걸리면 이유를 붙여 다시 시킨다. 7.5의 다시 시키기 횟수를 따른다):

| 검사 | 걸리는 경우 |
|---|---|
| 열 | 열 수가 `columns`와 다름 (`columns`가 없으면 1~6개가 아님), 이름이 비었거나 겹침, 30자 초과, 사용자가 정한 열(`columnNames`)의 이름이 받은 것과 다름 **[변경 11-26]** |
| 행 | 그 필드에 놓인 항목마다 정확히 한 행이 아님 (빠짐·중복·없는 항목) |
| 칸 수 | 행의 칸 수가 열 수와 다름 |
| 칸 값 | 재료 글에 없는 글. 띄어쓰기 차이는 허용하지만, 재료에 없는 숫자·날짜·이름은 안 된다. 번호 열은 보지 않는다(코드가 채움) **[변경 12-03]** |
| 모양 | 칸 값에 줄바꿈이나 `\|`가 들어 있음 |
| 빈 행 | 한 행의 칸이 모두 비었음. 열 이름을 사용자가 **모두** 정한 표는 검사하지 않는다 **[변경 11-26]** |
| 내용 없는 행 | 행의 칸이 안건·종류·표시뿐이고 항목의 내용(결정할 사항, 결정 내용, 할 일, 요약 문장 등)이 없음. 실제 AI로 시험했을 때 종류가 섞인 표에서 `안건`·`종류` 두 열만 만든 일이 있었다. 열 이름을 사용자가 **모두** 정한 표는 검사하지 않는다 **[변경 11-26]** |
| STT 표시 | `「…」` 안의 말을 칸에 쓰면서 `「」`를 뺌 |

- 열 이름은 회의마다 달라질 수 있다. 검색(4.1)은 마크다운 표의 머리 행을 읽으므로 영향이 없다.
- 사용자가 채우는 표 필드(`aiFill: false`)는 위 과정 없이 받은 `content` 그대로 돌려준다.
- 사용자가 열 이름을 정한 표 (`columnNames`) **[변경 11-26]**: 1에서 정한 열은 그 이름을 그 자리에 그대로 쓰고, 빈 열만 AI가 이름을 정한다. 칸 값은 정한 열에도 그 이름에 맞는 재료 글만 넣고, 맞는 글이 없으면 빈 칸이다. 모든 열을 사용자가 정했고 열이 재료와 맞지 않으면(예: 할 일 표에 `예산`·`비고`) AI가 채울 글이 없으므로, 빈 행과 내용 없는 행을 허용해 초안이 실패하지 않게 한다. 결과의 `columns`(5.4)에는 정한 이름과 AI가 정한 이름이 자리 순서대로 들어간다.
- 실제 AI 측정 (2026-11-26, gpt-5.6-luna, 표 지시문 table-v2, 합성 요청 `eval_table_names.json`, 경우마다 3판): 일부만 정함·모두 정함·맞지 않는 이름·10열(이름 없음) 12판 모두 성공. 정한 이름은 모두 그 자리에 들어갔고 칸 값도 열에 맞았다(일부만 정함에서 `담당`을 1번 열로 둔 경우 포함). 맞지 않는 이름(`예산`·`비고`)은 빈 칸으로 끝났다. 10열 표는 재료 조각이 5개 안팎이라 나머지 열이 빈 칸이고, 다시 시키기가 늘어 초안 시간 중앙값이 37.9초였다(다른 경우 9.6~14.5초)

### 7.7 STT 오인식 교정

처음 초안에서 재료(7.1)를 만든 뒤, 필드를 고르기(7.2) 전에 한 번 한다. 요약 글에 STT가 잘못 적은 것으로 보이는 말이 있으면 원래 글을 남긴 채 바꾼다. 같은 요청 안에 맞게 적힌 표기가 있으면 그 표기를 쓰고, 없으면 앞뒤 글로 원래 말이 분명할 때만 바꾼다 (SCRUM-151). 원래 글이 남으므로 짐작이 틀려도 회의록을 보는 사람이 판단할 수 있다.

1. AI에게 재료 글, 안건 제목, 결정할 사항 문구, 줄을 만들지 않은 의견을 보여 주고 `잘못 적힌 말 → 맞는 표기` 쌍만 받는다. 맞는 표기에 영어가 있으면 한글로 읽는 소리도 받는다. 글을 다시 쓰게 하지 않는다
2. 코드가 쌍마다 검사해 하나라도 걸리면 그 쌍만 버린다

| 검사 | 내용 |
|---|---|
| 맞는 표기의 출처 | 검사하지 않는다. AI에게는 요청 안의 표기를 먼저 쓰게 하고, 코드는 요청 안에 있었는지만 세어 로그에 남긴다(`guessed` = 요청 안에 없던 수). 요청 안이란 `summary` 안의 모든 글(요약 문장, 의견, 할 일, 결정 내용. 사람이 고친 항목과 7.1에서 줄을 만들지 않은 의견 포함)의 「」 밖, 안건 제목, 결정할 사항 문구다. 「」 안의 글은 요청 안의 표기로 세지 않는다 (요약 쪽이 STT를 확신하지 못해 원문 그대로 옮긴 글이다). 영어 표기는 사용자가 쓴 안건 제목·결정할 사항 문구에 있을 때만 요청 안의 표기로 센다 |
| 영어 표기 | 맞는 표기에 영어가 있으면(예: `Terraform`, `Helm 차트`) 소리는 AI가 낸 읽는 소리(예: 테라폼)로 비교한다. 읽는 소리가 잘못 적힌 말과 같으면 아래 '표기 맞춤' 검사를 한다 |
| 표기 맞춤 | 읽는 소리가 잘못 적힌 말과 같은 쌍(예: 에이더블유에스 → AWS, 테라폼 → Terraform)은 오인식이 아니라 표기만 맞추는 것이다. 영어 표기가 사용자가 쓴 안건 제목·결정할 사항 문구에 낱말로 있을 때만 받고, 소리 검사는 하지 않는다 (SCRUM-218). 안건에 없는 영어로는 바꾸지 않는다 (예: 안건에 PPT 가 없으면 피피티는 그대로). 안건 없는 회의는 견줄 안건 글이 없어 표기 맞춤을 하지 않는다 **[변경 12-11]**. 개수는 로그의 `respelled` 로 센다. 실제 회의에서 같은 낱말이 잘못 들은 곳은 `[Terraform]`, 맞게 들은 곳은 `[테라폼?]`·에이더블유에스로 갈려 맞게 들은 쪽이 오히려 불확실해 보였다 |
| 잘못 적힌 말 | 사람이 고치지 않은 재료 글에 있다 |
| 글자 | 잘못 적힌 말과 읽는 소리는 한글(띄어쓰기 포함), 맞는 표기는 한글·영어다. 두 글자 이상이며, 서로 다르고 한쪽이 다른 쪽을 품지 않는다 |
| 숫자 | 둘 다 숫자와 수 낱말(하나, 다섯 개, 이 주 등)이 없다 |
| 소리 | 자모로 풀어 비교한 비슷함이 글자 수가 같으면 0.5 이상, 다르면(2자 차이까지) 0.6 이상이다 (예: 테로폰·테라폼 0.71, 기능면 시선·기능 명세 0.62, 예산·일정 0.17). STT는 글자 수를 바꿔 적기도 한다. 뜻을 바꾸는 교정을 막는다 |

3. 통과한 쌍은 사람이 고치지 않은 재료의 글에서 `[{맞는 표기}]`로 바꾼다 (SCRUM-218). 영어 표기도 같다 (`[Terraform]`). 대괄호는 전사문 그대로가 아니라 AI가 바로잡은 말이라는 표시다. 잘못 적힌 원래 말은 줄 글에 남지 않고, 줄의 근거 전사 줄로 확인한다. **「」 안이든 밖이든 같은 모양이다.** 실제 회의 요약에서는 오인식이 모두 「」 안에 있었다 (2026-11-03, 19분 회의). 줄 글(`sentence`)과 필드 글(`content`)에 같은 글이 들어간다. 표 칸 값(7.6)도 같은 `[{맞는 표기}]` 모양이다 **[변경 12-03]** (전에는 표 칸이 다듬기 범위 밖이라 `{맞는 표기}(STT: {잘못 적힌 말})`였다)

```
「테로폰」 모듈은 다음 주에 정리  →  「[테라폼]」 모듈은 다음 주에 정리  →(7.8)  [테라폼] 모듈을 다음 주에 정리함.
쿠버내티스 설정 파일 정리        →  [쿠버네티스] 설정 파일 정리
「에이더블유에스」를 맡아 해보기  →  「[AWS]」를 맡아 해보기   (안건에 AWS 가 있을 때. 표기 맞춤)
```

- 요청 안에 맞는 표기가 없으면 앞뒤 글로 원래 말이 분명할 때만 바꾼다. 무슨 말인지 알 수 없거나 여러 말이 떠오르면 바꾸지 않는다. 보이는 모양은 요청 안의 표기로 바꿀 때와 같다 (`[버그 수정]`)
- 사람이 고친 항목(`edited: true`)은 바꾸지 않는다
- AI 호출이 실패하거나 답을 읽을 수 없으면 다시 시키지 않고 **교정 없이** 초안을 만든다. 교정 때문에 초안이 실패하지 않는다
- 다시 배치(8장)에서는 하지 않는다. 이전 줄은 이미 교정된 글이거나 사람이 고친 글이다
- ai-service 배포 설정으로 끌 수 있다 (`MINUTES_CORRECTION=0`). 요약 단계가 오인식을 충분히 잡게 되면 끈다. 끄면 초안 글은 교정 전과 같다
- 요청·응답 형식은 그대로다. 글 안에 교정 표시가 붙을 뿐이다. 줄 글과 표 칸 값에는 맞는 표기만 남으므로 RAG에서 잘못 적힌 원래 말로는 찾을 수 없다
- `transcripts`는 지금 쓰지 않는다. 실제 회의(19분)로 재 보니 전사 원문으로 새로 생기는 맞는 표기는 1개였고 AI에 보내는 글은 2배가 됐다 (요약의 「」 인용이 전사에서 옮긴 글이라 전사에도 같은 오인식이 있다). 다른 회의로 다시 잰 뒤 정한다
- 통과한 쌍 중 맞는 표기가 요청 안에 있던 것은 콜백 `corrections`(5.11)로도 돌려준다 (SCRUM-474). 짐작한 쌍은 초안 글에만 반영하고 목록에는 넣지 않는다. 교정이 꺼져 있거나(`MINUTES_CORRECTION=0`) AI 호출이 실패했거나 다시 배치(8장)이면 빈 목록이다. 로그에는 보낸 쌍 수(`correction_sent`)만 남긴다. AI 호출과 검사는 그대로이고 결과를 목록으로 한 번 더 담을 뿐이다. `heard`는 요약 글에서 찾은 말이라 전사 원문과 띄어쓰기가 다를 수 있다

### 7.8 문장 다듬기 (SCRUM-218)

요약 글은 회의 중 화면에서 보도록 쓴 글이라 회의록 문서로 읽기에 불편하다. 말끝이 섞이고("~하자는 말이 나옴", "~했어요"), 숫자가 한글로 적히고 읽은 값이 따로 붙고(「십이월 사일」(12월 4일로 읽힘)), STT 불확실 표시가 「」, (STT 불확실), (…로 읽힘)으로 제각각이다. 처음 초안에서 필드 고르기(7.2) 뒤, 표 채우기(7.6) 전에 **글·표 필드에 놓인 줄**의 글을 회의록 문체로 맞춘다. 표 필드는 다듬은 글을 그 항목의 내용 글(요약·의견 문장, 할 일, 결정·미결 내용, 결정 후보)에도 넣어 칸 값이 그 글에서 뽑히게 한다. 담당자·기한·안건 제목·결정할 사항 문구는 다듬지 않는다. 전에는 글 필드만 다듬어 표 칸에 요약 원문("~해요", "~해 둬야 해")이 그대로 들어가 발언을 나열한 것처럼 보였다(디자인 QA 138) **[변경 12-03]**.

1. **정리 (코드)**: `「X」(Y로 읽힘)`은 Y로 바꾼다. X의 글이 Y와 수 낱말·단위로 모두 설명될 때만 바꾼다 (예: 「아침 아홉시 이 호선 지옥 같고」(아침 9시, 2호선으로 읽힘)은 "지옥 같고"가 Y에 없어 두고 AI에 맡긴다). 교정 표시만 든 인용 `「[테라폼]」`은 `[테라폼]`
2. **다듬기 (AI)**: 줄마다 다시 쓴다. 할 일은 할 일 글만, 결정 확인 필요는 결정 후보 글만 보내고 담당자·기한, 사항 문구와 "(결정 확인 필요: …)" 틀은 코드가 다시 붙인다
   - 말끝은 개조식 "~함", "~음", "~됨"이다. 지난 일은 "나왔음"처럼 써도 되지만 "했었음"처럼 과거를 겹치지 않는다. 할 일은 "~하기"
   - "~라는 말이 나옴" 같은 겉말도, "~다고 함", "~다고 우려함", "~자고 제안함" 같은 남의 말을 옮기는 꼴도 쓰지 않고 말한 내용을 사실이나 결과로 바로 쓴다 (얼마나 걸릴지 모른다고 우려함 → 얼마나 걸릴지 모름, 주겠다고 함 → 주기로 함). 옮기는 꼴은 제3자에게 들은 글처럼 읽힌다. 제안과 질문은 아직 정해지지 않은 일이라 "~하는 것을 제안함", "~는지 물음"으로 남긴다 (사실 꼴로 쓰면 결정처럼 읽힌다)
   - 숫자는 아라비아 숫자 (12월 4일, 3건, 300만 원)
   - 「」 안 글은 두 경우만 「」를 지운다: 숫자·날짜만 든 말은 숫자로, 말끝까지 있고 뜻이 그대로 통하는 사람 말은 뜻을 풀어 쓴다 (「좋은데요」라고 답함 → 좋음). 그 밖(낱말 하나, 뜻이 통하지 않는 말, 애매한 것)은 모두 `[원래 말?]`이다 (예: `[헬륨 셔츠?]`, `[헬름 상태도?] 하기`). 「」를 그냥 지우면 읽는 사람이 확실한 말로 받아들이기 때문이다. 대괄호 안은 원래 글자 그대로다 (수만 숫자로 바꿀 수 있다)
   - 원문에 없는 내용을 더하지 않고 내용을 빼지 않는다. 낱말의 표기(한글로 적힌 영어 소리, 맞춤법)는 바꾸지 않는다
3. **검사 (코드)**: 줄마다 검사한다. 걸린 줄만 걸린 이유를 붙여 AI에 한 번 더 보내고 (예: "[요구사항 문서]는 바로잡은 말이라 글자 그대로 둘 것", "맡기기 어렵고 → 맡기 어렵고 처럼 낱말의 글자를 빼지 말 것"), 또 걸리면 그 줄만 1의 글을 쓴다. 처음 만든 판에서는 걸린 줄이 1의 글로 남아 「」와 "말이 나옴"이 다듬은 줄 사이에 섞였다 (실제 회의 33줄 중 4줄)

| 검사 | 걸리는 경우 |
|---|---|
| 숫자 | 1의 글에 있던 아라비아 숫자가 빠짐 (만·억 단위로 바꿔 쓴 것, 불확실 표시 안에 한글 수로 남은 것은 남은 것으로 본다). 1의 글의 숫자나 한글 수 낱말로 읽을 수 없는 숫자가 생김 |
| 표시 | 교정 표시 `[맞는 표기]`가 빠지거나 바뀜 ("[요구사항 문서]는 STT 불확실함"처럼 불확실 설명 안에 든 표시는 설명과 같이 지워도 된다). 새 대괄호가 `[X?]` 모양이 아니거나 X가 원문 「」 안 글이 아님. 대괄호 안에 대괄호가 있음 (`[… [Helm 차트화]?]`) |
| 남은 표시 | 「」, "(…로 읽힘)", "(STT"가 남음 |
| 영어 | 원문에 없던 영어 낱말이 생김 (실제 회의에서 아이에이 → AI처럼 표시 없이 뜻을 바꾼 일이 있었다) |
| 인용 | 「」를 지우고 `[X?]`로 묶지 않은 채 안의 글을 그대로 씀 (「태로폰」 → 태로폰). 교정 표시가 섞인 인용은 표시 밖 글을 본다 (「[AWS] 클린」 → [AWS] 클린 은 걸리고 [AWS] [클린?] 은 통과). 숫자로 바꾼 수·날짜 인용과 날짜 낱말(「금요일」)은 뺀다. 사람 말을 풀어 쓰면 글이 달라져 걸리지 않는다 |
| 낱말 | 원문 낱말의 앞 두 글자 이상은 같은데 뒤가 말끝·조사가 아닌 글자로 바뀜 (일 더블유에스 → 일 더블유스). 원문의 "A B"가 "A의 앞부분 B"로 바뀜 (맡기기 어렵고 → 맡기 어렵고: 남에게 맡기는 것이 내가 맡는 것으로 바뀜) |
| 옮김 | "~다고 함", "~다고 우려함", "~자고 제안함", "~냐고 물음"처럼 남의 말을 옮기는 꼴이 남음. `[원래 말?]라고 물음`처럼 알아듣지 못한 말을 옮기는 것은 뺀다 |
| 길이 | 공백을 뺀 글자 수가 1의 글의 50% 미만 |
| 모양 | 빈 글, 줄바꿈, 답에 없는 줄 |

```
처음 출시일은 「십이월 사일」(12월 4일로 읽힘)이었으나 결제 연동 시험이 끝나지 않아 빠듯하다는 말이 나옴.
→ 처음 출시일은 12월 4일이었으나 결제 연동 시험이 끝나지 않아 빠듯함.
「헬륨 셔츠」도 누군가 해줘야 할 것 같다는 말이 나옴.  →  [헬륨 셔츠?]도 누군가 해줘야 할 것 같음.
「헬름 상태도」 하기  →  [헬름 상태도?] 하기
결제 연동 오류를 고쳐야 해요. (담당자 미정, 다음 주 수요일까지)  →  결제 연동 오류 고치기 (담당자 미정, 다음 주 수요일까지)
```

- 다듬지 않는 줄: 사람이 고친 항목(`edited: true`), `unplaced`. 표 필드에 놓인 재료도 다듬는다 **[변경 12-03]**
- AI 호출이 실패하거나 답을 읽을 수 없으면 모든 줄을 1의 글로 쓴다. 다시 묻다 실패하면 첫 답에서 통과한 줄은 다듬은 글을 쓴다. 다듬기 때문에 초안이 실패하지 않는다
- "[X?]로 불확실함"처럼 설명 말이 조금 남는 것은 거르지 않는다. 실제 회의에서 이것 때문에 원문으로 돌아간 줄이 다듬은 글보다 읽기 나빴다
- 다시 배치(8장)에서는 하지 않는다. 고치지 않은 줄도 이전 줄 글을 그대로 쓴다 (8.3)
- ai-service 배포 설정으로 끌 수 있다 (`MINUTES_POLISH=0`). 끄면 2·3을 하지 않고 1만 한다
- 요청·응답 형식은 그대로다
- 측정 (2026-11-11, gpt-5.6-luna, 지시문 polish-v1): 합성 사례 5개 × 10번에서 다듬을 줄 830줄이 모두 통과했고 필드 배치가 바뀐 판은 없었다 (걸린 줄을 다시 물은 판은 긴 회의 10판 중 3판). 실제 회의(19분, 33줄)로 초안을 처음부터 3번 만들었을 때 33줄 중 31·33·33줄이 통과했다. 판마다 1~4줄을 다시 물었고, 끝내 원문을 쓴 2줄은 모두 교정 단계가 「」 안에 교정 표시를 넣은 줄이다 (「[저 없는 동안] 뭐 이것저것 좀 올라왔는데」). 다시 묻기 전에는 같은 회의에서 4줄이 원문으로 남았다. 검사가 잡지 못하는 것: 숫자 인용 안의 다른 낱말이 빠지는 것, 사람 말을 풀어 쓰며 뜻이 조금 바뀌는 것. 초안 시간은 다듬기를 켜면 82~105초, 끄면 31~44초다 (같은 회의, 각 1~3번). 다듬기 호출 2번이 들어가는 몫이다 (초안은 콜백으로 알리므로 사용자가 화면에서 바로 기다리지 않는다)

## 8. 동작 규칙 — 양식 변경 시 다시 배치 (API 1의 `previousLines`) [ai-service 제안, 화면 대기]

PRD AI-10의 예외 "초안 생성 후 양식을 바꾸면 정리본을 기준으로 초안을 다시 만든다. 기존 초안에서 이미 수정한 문장은 유지한다"를 위한 규칙이다. 화면에서 초안을 만든 뒤에도 양식을 바꿀 수 있는지가 정해지면 확정한다.

ai-service는 이 장의 규칙대로 구현했다 (SCRUM-98). 실제로 쓰려면 화면에서 양식 변경을 허용하고, 백엔드가 초안 줄을 저장해야 한다 (8.4).

### 8.1 왜 "다시 배치"인가

양식이 바뀌면 칸의 이름뿐 아니라 뜻이 바뀔 수 있다 (예: "결정 사항" → "확정 일정"과 "예산"으로 나눔). 이름이 같은 칸끼리 글을 옮기면 뜻이 바뀐 칸을 알아채지 못한다. 그래서 **기존 초안의 모든 줄을 새 양식의 칸 뜻에 맞게 다시 고른다.** 작성자가 고친 글은 그대로 두고 들어갈 칸만 새로 정한다.

참고: 지금 minutes-service는 양식을 바꾸면 제목이 같은 칸의 글을 남긴다 (REQ-140, 2026-10-28 프론트 기준). 8.4의 임시 처리와 같은 방식이라, 이름은 같고 뜻이 바뀐 칸이나 이름이 바뀐 칸은 다루지 못한다.

### 8.2 요청

API 1에 새 `requestId`, 새 `template.fields`, **처음과 같은 `summary`**를 보내고, 지금 초안의 줄 전부를 `previousLines`에 담는다.

```json
"previousLines": [
  {"title": "결정 사항", "sentence": "배포 일정: 1차 배포를 10월 30일(목) 오후로 정함", "transcriptSeqs": [40, 42], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "decision", "id": null, "decisionPointId": 7}], "draftEdited": true},
  {"title": "할 일", "sentence": "배포 일정: QA 일정표 공유 (김철수, 수요일까지)", "transcriptSeqs": [43], "edited": false, "needsCheck": false, "sources": [{"agendaId": 101, "kind": "todo", "id": "k3f9a1-10", "decisionPointId": null}], "draftEdited": false},
  {"title": "고객 요청", "sentence": "고객사 로고는 행사 전날까지 받기", "transcriptSeqs": [], "edited": false, "needsCheck": false, "sources": [], "draftEdited": true}
]
```

### 8.3 처리

| 줄 | 글 | 칸 |
|---|---|---|
| 작성자가 고친 줄 (`draftEdited: true`, `sources` 있음) | **그대로** | 그 줄의 재료 항목을 보고 새 양식에서 다시 고름 |
| 작성자가 새로 쓴 줄 (`draftEdited: true`, `sources` 없음) | **그대로** | 줄의 글을 보고 새 양식에서 다시 고름 |
| 고치지 않은 줄 (`draftEdited: false`) | 이전 줄 글 **그대로** (처음 초안에서 다듬은 글, 7.8). 요약 항목을 사람이 고쳤으면(`edited: true`) 그 요약 글로 다시 만든다. 그 글은 처음 초안에서도 다듬지 않으므로 모양이 같고, 초안 뒤 점검에서 고친 글이 반영된다 | 재료 항목을 보고 새 양식에서 다시 고름 |
| 어느 칸에도 맞지 않는 줄 | 그대로 | `unplacedLines`로 돌려줌 |
| `previousLines` 어디에도 없는 재료 항목 (처음에 넣지 못했거나 작성자가 지운 것) | — | 다시 넣지 않고 `unplaced`로 돌려줌. 작성자가 지운 것을 되살리지 않기 위해서다 |

- 줄의 근거, 표시, 출처와 고친 글은 AI가 쓰지 않고 코드가 그대로 옮긴다.
- 결정할 사항에서 나온 줄은 `agendaId`, `kind`, `decisionPointId`로 재료 항목을 찾는다. 사항 번호가 같아도 요약에서 상태가 바뀌었으면(예: `decisionCheck` → `decision`) 출처가 가리키는 항목이 없는 경우로 다룬다.
- v0.7 결과로 저장한 줄(`decisionPointId`가 없는 상태 줄)은 출처가 가리키는 항목이 없는 경우로 다룬다.
- 7.3의 검사에 더해, `previousLines`의 모든 줄이 한 칸이나 `unplacedLines` 중 정확히 한 곳에 있는지 검사한다.
- 결과의 줄에는 `draftEdited`가 더해진다 (들어온 값 그대로. 다시 배치가 값을 바꾸지 않는다).
- 고정한 글에 줄바꿈이 있으면 공백으로 바꾼다 (7.3 빈 줄 검사).
- 칸 안의 줄 순서는 이전 초안의 줄 순서를 따른다. 작성자가 바꾼 순서를 지키고, 작성자가 새로 쓴 줄은 안건이 없어 7.2의 순서에 끼울 자리가 없기 때문이다.
- 줄 묶기는 7.2와 같다 (AI가 새 양식의 필드마다 기준을 고른다). 안건으로 묶을 때 고정한 글은 앞에 `{안건 제목}: `이 있을 때만 뗀다. 고정한 글에는 담당자 조각이 없어 담당자로 묶을 때는 제목이 없는 줄이 된다.
- 이전 초안의 **표 행**(`Row`)을 `previousLines`로 보내는 모양은 아직 정하지 않았다 (`PreviousLine`은 줄 글 `sentence`만 받는다). 화면에서 표 행을 고칠 수 있는지가 정해지면 정한다 [화면 대기]. 이전 글 줄이 새 양식의 AI가 채우는 표 필드로 가는 경우는 7.6으로 행을 만든다.

명세대로 오지 않은 줄도 작성자가 보던 줄을 잃지 않게 처리한다. 요청 전체를 거절하지 않는다.

| 경우 | 처리 | 이유 |
|---|---|---|
| 출처가 가리키는 항목이 `summary`에 없음 (초안을 만든 뒤 요약 점검에서 항목을 지운 경우 등) | 작성자가 고친 줄처럼 다룬다: 글 그대로, 근거·출처 그대로, 칸만 다시 고름 | 다시 만들 재료가 없다. 줄을 버리면 화면에 있던 줄이 말없이 사라진다 |
| 같은 출처를 가리키는 줄이 둘 이상 (작성자가 줄을 복사한 경우) | 첫 줄만 출처대로 처리하고, 나머지는 작성자가 고친 줄처럼 다룬다. 고치지 않은 줄(`draftEdited: false`)이 있으면 그 줄이 첫 줄이고, 없으면 `previousLines` 순서로 정한다 | 줄마다 따로 칸을 고르므로 검사에 걸리지 않는다. 출처·근거를 유지해 "직접 작성한 내용"으로 잘못 보이지 않는다 |
| 같은 줄의 `sources`가 둘 이상 | 첫 출처만 쓴다 | 초안은 항목 하나로 줄 하나를 만든다 (7.2) |

### 8.4 백엔드가 줄 단위 저장을 하기 전까지

`previousLines`를 만들려면 백엔드가 초안 줄마다 근거·표시·출처·초안에서 고쳤는지를 저장해야 한다 (지금은 칸의 글만 저장). 그 전까지는 백엔드가 이름이 같은 칸의 글을 옮기고, 새 양식에 없는 칸의 글은 따로 보여 주는 방식으로 임시 처리하길 제안한다.

## 9. 동작 규칙 — 근거·맥락 연결 (AI-11)

ai-service API가 없다. API 2 결과의 줄(`Line`)에 붙은 정보를 백엔드가 따라가 보여 준다. 전사의 보관과 30일 뒤 삭제는 백엔드(meeting-service)가 한다. ai-service는 회의 중에만 전사를 메모리에 두고 저장하지 않는다.

| 화면 동작 | 쓰는 정보 |
|---|---|
| 근거 발언 원문, 발언 시간 | 줄의 `transcriptSeqs`로 저장된 전사 줄을 꺼낸다 |
| 앞뒤 대화 | 근거 줄의 앞뒤 줄을 `startMs` 순서로 꺼낸다 (`seq`는 시간 순서가 아님. 범위는 11장) |
| 근거 구간 강조 | `transcriptSeqs`에 든 줄만 강조한다 |
| "직접 작성한 내용" | `transcriptSeqs`가 비어 있으면 |
| "수정됨" | `edited`가 `true`이면 (요약 점검에서 고침) |
| "확인 필요" | `needsCheck`가 `true`이면 |
| "전사 수정됨" | `transcriptSeqs` 중 사람이 고친 전사 줄이 있으면. 백엔드가 자기 전사 수정 기록과 대조한다 (ai-service는 전사 수정 기록이 없음) |
| 30일 뒤 전사 삭제 | `sources`의 `kind`가 `decision`이면 저장된 요약에서 그 안건(`agendaId`)의 요약 문장(`summary[].text`)을 결정의 맥락으로 보여 준다. 화면에는 "이 안건의 논의 요약"처럼 안건 단위라는 것을 밝힌다 (안건에 결정할 사항이 여럿이면 그 사항만의 맥락이 아니다). 요약 문장이 없으면 맥락 없이 보관 기간이 지났다고만 알린다. v0.7의 판정 이유(`statusReason.text`)는 이제 사항 개수 문장이라 쓰지 않는다. 결정이 아닌 줄은 11장 |

## 10. 백엔드 원안과 다른 곳

| # | 원안 (4장·5.1·5.2) | 이 명세 | 이유 |
|---|---|---|---|
| 1 | 주소 `/drafts` | `/internal/minutes/drafts` | 내부 API 주소 규칙 |
| 2 | `transcripts` 필수, 관련 발언 고르기는 AI가 판단 | 선택. STT 오인식 교정의 표기 출처로만 씀 (7.7) | 초안의 내용은 점검을 마친 요약에서만 만든다. 전사에서 내용을 새로 고르지 않는다 |
| 3 | `summary` = 4장 형식 (`decisions`, `undecidedAgendaIds`, `uncertain`, `todos`) | 안건 보드 `todaySummary` (AI-08, 안건별 형식). 결정은 사항별 `decisionPoints[].decisionText` | 안건별 논의를 채울 재료, 항목 번호, 수정 표시. AI-08 명세에 반영됨 |
| 4 | `agendas[].status`, `agendas[].decisionPoint` (문자열 하나) | 상태는 `summary` 안의 사항별 상태를 씀. 결정할 사항은 `decisionPoints[]` (백엔드 안건 목록의 새 모양) | 같은 정보가 두 곳에 있지 않게. 사항이 여러 개인 안건 |
| 5 | 다시 만들기 입력 없음 | `previousLines` | 양식 변경 시 고친 줄 유지 |
| 6 | 접수 응답 `202`만 | `202` 본문(`ACCEPTED`/`DUPLICATE`), `400`, `503` | 잘못된 요청을 바로 알림 |
| 7 | 예시의 "안건별 논의"에 전사에서 뽑은 내용 | 요약 문장·의견으로 채움 | 요약에서만 만든다 |
| 8 | 예시에서 결정·미결·할 일의 `evidence`가 빔 | 모든 줄에 근거. 예외는 사람이 직접 넣은 항목뿐 | PRD: 모든 문장이 근거를 이어받음 |
| 9 | `content` 형식 규정 없음 | 기록 방식별 마크다운(목록·체크리스트·문단, 7.2), `evidence`는 줄마다 하나 | 줄과 근거를 정확히 잇기 위해 |
| 10 | 빈 칸 처리 없음 | `"해당 내용 없음"`, `evidence: []` | PRD 문구 |
| 11 | `evidence[]` = `sentence`, `transcriptSeqs` | `edited`, `needsCheck`, `sources` 추가 | 표시 유지, 다시 배치, 30일 뒤 결정 맥락 |
| 12 | 넣지 못한 내용 알림 없음 | `unplaced`, `unplacedLines` | 내용이 조용히 사라지지 않게 |
| 13 | 오류 코드 `TRANSCRIPT_TOO_LONG` | `INPUT_TOO_LONG`, `LLM_TIMEOUT`, `LLM_FAILED`, `CHECK_FAILED`, `INTERNAL_ERROR` | 전사를 안 쓰고, 실패 이유를 나눔 |
| 14 | 콜백 재전송 "몇 번" | 3회, 1·2·4초, `408`·`429`·`5xx`만 | RAG 콜백과 같은 규칙 |
| 15 | `template.items` 이름 목록 | `template.fields` (설명, 종류, 표 열 개수, AI 채움 설정, 사용자 글), `header`·`footer` | 기획: 필드마다 AI 채움 설정, 표 필드, 머리글·바닥글 (v0.7). 양식 편집 화면의 설명·열 개수 (v0.8). 기록 방식 4가지를 `type`으로 (v0.9) |

## 11. 확인할 것

**CN팀 (백엔드)**

| 항목 | 내용 |
|---|---|
| 체크박스 표시 (프론트) | 체크리스트형 필드의 `- [ ]`는 GFM 작업 목록 문법이다. 화면의 마크다운 표시 도구에서 켜져 있는지 (v0.9) |
| **초안 줄 저장** | API 2의 줄마다 근거·표시·출처·초안에서 고쳤는지를 저장할 곳. 지금 minutes-service의 칸은 이름과 글만 저장한다. 이것이 없으면 근거 보여 주기(9장)와 다시 배치(8장)를 할 수 없다 |
| 회의 끝 요약을 초안 요청에 다시 담기 | 회의가 끝나면 ai-service가 안건 보드로 보내는 `todaySummary`(`final: true`)를 백엔드가 저장하고, 사용자가 점검에서 고친 내용도 그 복사본에 반영한다. 초안을 요청할 때 그 값을 같은 모양 그대로 `summary`에 담는다 (`requestRev`·`final`을 빼거나 `meetingId`를 붙이지 않아도 됨, 5.2). 고친 항목은 `edited`를 켜고, 새로 넣은 항목은 근거 줄을 비우고 `u-` 같은 접두어로 `id`를 붙인다 (5.3). ai-service는 회의 상태를 메모리에만 두어 재시작하면 잃으므로, 회의가 끝난 뒤의 요약과 수정은 백엔드만 가지고 있다. 이렇게 할 수 있는지 |
| "전사 수정됨" 표시 | 백엔드의 전사 수정 기록으로 표시할 수 있는지 (9장) |
| 교정 목록 넘기기 | 콜백의 `corrections`(5.11)를 minutes-service가 받아 meeting-service `POST /internal/meetings/{id}/term-corrections`(REQ-227)로 넘긴다. 백엔드 병합됨, ai-service 구현함 (SCRUM-474). 남은 것: `reading`을 발음으로 쓰는지 (지금은 `heard`·`fixed`만 씀) |
| 원안과 다른 곳 | 10장의 표 |
| 양식 변경 처리 | 지금은 제목이 같은 칸의 글만 남긴다 (8.4 방식). 뜻이 바뀐 칸까지 다루려면 8장의 다시 배치와 초안 줄 저장이 필요하다. 바꿀 수 있는지 |
| 콜백 호스트 | 운영 환경에서 콜백을 받는 서버의 호스트와 포트 (3.3) |
| 작성 완료 뒤 넣기 | 작성 완료 때와 그 뒤 저장할 때마다 RAG 넣기를 부를 수 있는지. `docVersion`으로 회의록의 `version`을 쓸 수 있는지 (4.4) |
| 회의록 버전 | 낮은 버전을 무시하고 `"ignored"`로 답하는 규칙(4.3)을 넣어도 되는지 |
| 임시 형식 없애는 시점 | infra 통합 시험(`e2e.py` 6단계)과 데모 파일(`rag-demo/minutes_demo.json`)을 회의록 형식으로 바꿀 시점. 백엔드는 처음부터 회의록 형식으로 부르면 된다 (4.3) |
| 양식 필드 (v0.7, v0.8, v0.9) | 양식을 `template.fields`(5.8)로 보낼 수 있는지: 필드 설명, 기록 방식 → `type` (v0.9부터 `free`·`list`·`checklist`·`table`, 전에는 `text`로 보내도 됨), 표의 열 개수 → `columns`, 필드마다 AI 채움 설정. 표 필드의 저장 형식과 마크다운 표 변환. 머리글·바닥글 저장 (껐으면 `null`) |
| 결정할 사항 (v0.8) | 초안 요청의 `agendas`에 안건 목록의 `decisionPoints[]`를 그대로 담을 수 있는지 (5.1) |
| 원문 문서 | 코드 주석이 가리키는 `docs/services/minutes-service.md`의 위치. 이 명세는 전달받은 4장·5장·6장을 기준으로 썼다 |

**CN팀 (배포)**

| 항목 | 내용 |
|---|---|
| 대기열 DB | `MINUTES_DATABASE_URL`에 넣을 DB. RAG와 같은 PostgreSQL을 쓰는 것을 권한다 (2.4) |
| 마이그레이션 | 배포 전과 infra 통합 시험에서 `python -m minutes.migrate`를 `rag.migrate`와 함께 돌릴 수 있는지 |
| 콜백 허용 호스트 | `MINUTES_CALLBACK_ALLOWED_HOSTS`에 넣을 minutes-service의 호스트와 포트 (위 "콜백 호스트"와 같은 값) |

**ai-service (저희)**

| 항목 | 내용 |
|---|---|
| 상한 값 | 7.5의 측정값은 한 번씩 잰 것이다. 운영 지표가 쌓이면 다시 본다 |
