"""회의 중 챗봇. 명세: docs/api/rag-chat-contract.md

  ① 질문 고쳐 쓰기   history 가 있을 때만 AI 를 한 번 부른다. 실패하거나 답이 이상하면 원래 질문을 쓴다
  ② 근거 모으기      출처마다 따로, AI 없이. 출처마다 Evidence 로 바꾼다
                     진행 중 회의(안건 보드, 실시간 요약, 최근 전사 줄, live.py)와 지난 회의록·첨부 자료 검색.
                     실시간 요약이 넘치면 고친 질문과 가까운 항목을 고르므로 ① 뒤에 고른다 (SCRUM-249)
  ③ 합치기           진행 중 회의(안건 보드 → 실시간 요약 → 전사 줄) 먼저, 지난 자료 뒤로 [1]..[n] 번호를 붙인다
  ④ 답하기           AI 를 한 번 부른다. <대화>는 질문의 뜻을 알아내는 데만 쓰고, 근거는 <자료>만 쓴다.
                     근거가 없는 개념·용어·방법과 날짜(<지금> 칸, 서버 시각)는 일반 지식으로 답하고 [일반]을 붙인다 (SCRUM-225)
  ⑤ 판정             judge_chat. [n] 은 넘긴 번호 안이어야 하고, [n]·[일반] 이 있는지로 basis(sources/general/mixed)를 정한다

출처가 늘어도 AI 호출은 많아야 두 번이다 (고쳐 쓰기 1 + 답하기 1). 차례로 찾지 않고 한꺼번에 모으는 이유:
검색은 관련 없는 질문에도 상위 k 개를 돌려주므로 "없으면 다음 출처"를 AI 없이 정할 수 없고,
지난 회의록과 진행 중 회의가 엇갈릴 때 둘 다 봐야 최근 내용으로 답할 수 있다.

시간 (명세 v0.2 4.4): 요청 하나는 최대 60초. 고쳐 쓰기는 기본 모델만 최대 5초(폴백 없음, 넘으면 원래 질문),
답하기는 기본 모델 최대 25초, 실패하면 남은 시간이 10초 이상일 때만 폴백 모델을 남은 시간 안에서 부른다.
그래서 공용 FallbackLLM 을 그대로 부르지 않고 기본·폴백 모델을 꺼내 직접 부른다 (FallbackLLM 의 "실패한 기본 모델 건너뛰기"는
쓰지 않는다. 장애 중에는 질문마다 기본 모델을 25초까지 기다린 뒤 폴백으로 간다. 측정 뒤 넣을지 정한다).
문서는 (sourceType, docId) 짝으로 구분한다 (명세 v0.2 9장).

앞선 챗봇 답의 [n]·[일반] 표시는 지우고 넘긴다. 그때의 근거 번호라 이번 번호와 헷갈린다.
근거가 하나도 없어도 AI 를 부른다 (일반 지식으로 답할 수 있는 질문이 있으므로, SCRUM-225). 답변 API 는 그대로 부르지 않는다.
회의·회사에 관한 사실은 일반 지식으로 지어내지 않고 NO_ANSWER(→ no_result) 다 (지시문 규칙, 명세 4.3).
로그에는 질문·대화·답·근거 글을 남기지 않는다 (ID, 개수, 상태, 오류 코드, 걸린 시간, 토큰 수만).
"""
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, ContextManager

from shared.llm import FallbackLLM, LLMError, LLMTimeout, label
from . import live
from .answer import LLM_FAILED, LLM_TIMEOUT, NO_ANSWER, Prompt, PromptError, load_prompt, parse_refs
from .dates import KST, now_label, when_label
from .search import search

log = logging.getLogger("rag.chat")

CHAT_KIND = "chat"
REWRITE_KIND = "rewrite"
NOT_FOUND = "회의 자료에서 찾을 수 없어요"     # no_result 의 answer (명세 5장)
HISTORY_TURNS = 6                            # 고쳐 쓰기·답하기에 넘기는 최근 대화 수 (3번 주고받기, 정해 둔 값)
REWRITE_MAX = 300                            # 고친 질문이 이보다 길면 버린다
DOC_TOP_K = 5

ROLES = {"user": "사용자", "assistant": "챗봇"}
GENERAL_MARK = "[일반]"
_MARKS = re.compile(r"\s*\[(?:\d+(?:\s*,\s*\d+)*|일반)\]")


# ---------- 요청과 근거 ----------

@dataclass(frozen=True)
class Turn:
    role: str                    # user / assistant
    text: str


@dataclass(frozen=True)
class ChatRequest:
    workspace_id: int
    meeting_id: int
    user_id: int
    query: str
    docs: tuple[tuple[str, int], ...]   # (sourceType, docId) 짝
    history: tuple[Turn, ...] = ()
    user_name: str | None = None
    current_agenda_id: int | str | None = None
    live_agendas: tuple = ()     # 안건 보드의 안건 (dict, API 가 칸을 검사함)
    recent_lines: tuple = ()     # 최근 전사 줄 (dict)
    live_summary: tuple = ()     # 실시간 요약 항목 (dict, {text, topic, evidence})


@dataclass(frozen=True)
class Evidence:
    """근거 하나. 출처와 관계없이 같은 모양이라 ③~⑤는 출처를 모른다."""
    source_type: str             # minutes / upload / live
    doc_id: int | None
    title: str                   # 문서 제목 / "진행 중 회의"
    text: str                    # AI 에 넘기고 citations[].text 로 나가는 글
    location: dict = field(default_factory=dict)
    when: str = ""               # 조각 머리에 붙이는 날짜 글 ("회의 2026년 10월 29일 10:00", "올린 날 …", "지금 진행 중"). AI 에만 넘긴다
    tags: tuple[str, ...] = ()   # 조각 머리에 붙이는 표시 ("지금 안건", "질문한 사용자의 할 일"). AI 에만 넘긴다

    def citation(self, ref: int) -> dict:
        return {"ref": ref, "sourceType": self.source_type, "docId": self.doc_id, "title": self.title,
                "text": self.text, "location": self.location}


def doc_evidence(connection: Callable[[], ContextManager], embedder, workspace_id, docs, query,
                 top_k=DOC_TOP_K) -> list[Evidence]:
    """출처: 지난 회의록·첨부 자료. 답변 API 와 같은 검색 (workspaceId + docs 짝). docs 가 비면 DB 를 열지 않는다."""
    if not docs:
        return []
    with connection() as conn:
        hits = search(conn, embedder, workspace_id, docs, query, top_k)
    return [Evidence(h.source_type, h.doc_id, h.title, h.content, h.location,
                     when_label(h.source_type, h.meeting_started_at, h.received_at)) for h in hits]


def live_evidence(req: ChatRequest) -> tuple[list[Evidence], list[Evidence]]:
    """출처: 진행 중 회의. (안건 보드 근거, 전사 줄 근거). 상한을 넘으면 정해 둔 순서로 고른다 (live.py)."""
    def to_ev(item):
        return Evidence(live.LIVE, None, live.TITLE, item.text, item.location, live.WHEN, item.tags)
    board = live.pick_board(live.board_items(req.live_agendas, req.current_agenda_id, req.user_id))
    lines = live.pick_lines(live.line_bundles(req.recent_lines))
    return [to_ev(i) for i in board], [to_ev(i) for i in lines]


def summary_evidence(req: ChatRequest, embedder, query: str) -> list[Evidence]:
    """출처: 진행 중 회의의 실시간 요약. 상한(6,000자)을 넘으면 질문과 가까운 항목을 고른다 (live.pick_summary)."""
    items = live.pick_summary(live.summary_items(req.live_summary), query, embedder)
    return [Evidence(live.LIVE, None, live.TITLE, i.text, i.location, live.WHEN, i.tags) for i in items]


# ---------- AI 에 넘기는 글 ----------

def strip_marks(text: str) -> str:
    """챗봇 답의 [1]·[1, 2]·[일반] 표시를 지운다."""
    return _MARKS.sub("", text).strip()


def recent_turns(history, n=HISTORY_TURNS) -> list[Turn]:
    return [Turn(t.role, strip_marks(t.text)) for t in list(history)[-n:]]


def _quote(text) -> str:
    """칸을 닫는 꺾쇠를 글 안에서 바꿔 칸 밖으로 새지 않게 한다 (answer.build_prompt 와 같은 처리)."""
    return str(text).replace("<", "‹").replace(">", "›")


def conversation_block(turns) -> str:
    lines = [f"{ROLES.get(t.role, t.role)}: {_quote(t.text)}" for t in turns]
    return "<대화>\n" + "\n".join(lines) + "\n</대화>"


def rewrite_input(turns, query) -> str:
    return f"{conversation_block(turns)}\n\n<질문>\n{_quote(query)}\n</질문>"


def chat_input(query, turns, evidence, rewritten=None, user_name=None, now=None) -> str:
    """조각 머리는 답변 API 와 같은 "[n] (제목, 위치)" 다 (가짜 AI 가 이 모양으로 번호를 읽는다).
    rewritten: 고쳐 쓴 질문. 원래 질문과 다를 때만 <고친 질문> 칸으로 넘긴다 ("세 번째 거" 같은 말을 대화에서 다시
    풀다가 다른 항목을 고르지 않게. 평가 P14). 답은 원래 질문에 한다.
    user_name: 있으면 <질문한 사람> 칸으로 넘긴다. "내 할 일" 질문에서 지난 회의록의 담당자 이름과 맞추는 데 쓴다.
    now: 서버 시각 (datetime). 있으면 <지금> 칸으로 넘긴다. 근거가 없으면 <자료> 칸에 "(넘긴 자료 없음)"."""
    parts = [conversation_block(turns)] if turns else []
    parts.append("<자료>")
    for i, e in enumerate(evidence, 1):
        marks = "".join(f" · {_quote(m)}" for m in (e.when, *e.tags) if m)
        parts.append(f"[{i}] ({_quote(e.title)}{marks}, {_quote((e.location or {}).get('label', ''))})\n{_quote(e.text)}")
    if not evidence:
        parts.append("(넘긴 자료 없음)")
    parts.append("</자료>")
    if now is not None:
        parts.append(f"<지금>\n{now_label(now)}\n</지금>")
    if user_name and user_name.strip():
        parts.append(f"<질문한 사람>\n{_quote(user_name.strip())}\n</질문한 사람>")
    parts.append(f"<질문>\n{_quote(query)}\n</질문>")
    if rewritten and rewritten.strip() != query.strip():
        parts.append(f"<고친 질문>\n{_quote(rewritten)}\n</고친 질문>")
    return "\n\n".join(parts)


# ---------- ① 질문 고쳐 쓰기 ----------

@dataclass(frozen=True)
class Rewrite:
    query: str                   # 검색에 쓸 질문
    state: str                   # ok / skip / fallback_timeout / fallback_error / fallback_invalid
    ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None


def rewrite_query(llm, prompt: Prompt, turns, query, timeout_s) -> Rewrite:
    """대화가 없으면 부르지 않는다. 실패해도 예외를 내지 않고 원래 질문을 돌려준다."""
    if not turns:
        return Rewrite(query, "skip")
    t0 = time.monotonic()
    try:
        reply = llm.generate(prompt.text, rewrite_input(turns, query), timeout_s)
    except LLMTimeout:
        return Rewrite(query, "fallback_timeout", _ms(t0))
    except Exception:                                   # LLMError 와, 감싸지 못한 예외도 원래 질문으로
        return Rewrite(query, "fallback_error", _ms(t0))
    text = (reply.text or "").strip()
    usable = text and text != NO_ANSWER and "\n" not in text and len(text) <= REWRITE_MAX
    return Rewrite(text if usable else query, "ok" if usable else "fallback_invalid", _ms(t0),
                   reply.input_tokens, reply.output_tokens)


# ---------- 시간 ----------

@dataclass(frozen=True)
class Budget:
    """요청 하나의 시간 (명세 v0.2 4.4). 모두 정해 둔 값이며 측정 뒤 줄이는 쪽으로만 고친다."""
    deadline_s: float = 60.0         # 요청을 받은 때부터 응답까지
    rewrite_s: float = 5.0           # 고쳐 쓰기 (기본 모델만)
    primary_s: float = 25.0          # 답하기: 기본 모델
    fallback_min_s: float = 10.0     # 답하기: 남은 시간이 이보다 적으면 폴백을 부르지 않는다


def split_llm(llm):
    """(기본 모델, 폴백 모델 또는 None). 폴백은 서버 설정(RAG_LLM_FALLBACK_*)이 있을 때만 FallbackLLM 으로 감싸져 온다."""
    if isinstance(llm, FallbackLLM):
        return llm.primary, llm.fallback
    return llm, None


def generate_in_budget(llm, system, user, budget: Budget, left: Callable[[], float]):
    """기본 모델을 min(primary_s, 남은 시간) 동안 부르고, LLMError 면 남은 시간이 fallback_min_s 이상일 때만 폴백을 남은 시간 안에서.
    폴백이 없거나 시간이 모자라면 기본 모델의 예외를 그대로 낸다. 답한 모델은 Reply.model 에 담는다."""
    primary, fallback = split_llm(llm)
    timeout = min(budget.primary_s, left())
    if timeout <= 0:
        raise LLMTimeout("마감 시간이 지남")
    try:
        reply = primary.generate(system, user, timeout)
    except LLMError as e:
        remaining = left()
        if fallback is None or remaining < budget.fallback_min_s:
            raise
        log.warning("챗봇 기본 모델 실패, 폴백 모델로: primary=%s fallback=%s error=%s left_s=%.1f",
                    label(primary), label(fallback), e, remaining)
        return replace(fallback.generate(system, user, remaining), model=label(fallback), fallback=True)
    return replace(reply, model=label(primary)) if fallback else reply


# ---------- ⑤ 판정 ----------

def judge_chat(text, evidence_count) -> tuple[str, list[int], str | None, str]:
    """AI 답 글 → (상태, 근거 번호, basis, 이유). 서버와 평가 도구(eval_chat)가 같이 쓴다 (명세 4.5).
    이유는 로그용: no_answer(NO_ANSWER), no_marks([n]·[일반] 둘 다 없음), bad_refs(넘긴 번호 밖), 답이 되면 빈 글."""
    text = (text or "").strip()
    if text == NO_ANSWER:
        return "no_result", [], None, "no_answer"
    refs = parse_refs(text)
    general = GENERAL_MARK in text
    if not refs and not general:
        return "no_result", [], None, "no_marks"
    if any(not 1 <= n <= evidence_count for n in refs):
        return "failed", refs, None, "bad_refs"
    basis = "mixed" if refs and general else ("sources" if refs else "general")
    return "answered", refs, basis, ""


# ---------- 전체 ----------

def _ms(since):
    return round((time.monotonic() - since) * 1000)


def _result(status, answer=None, citations=None, error_code=None, basis=None):
    if status == "no_result":
        answer = NOT_FOUND
    return {"status": status, "basis": basis, "answer": answer, "citations": citations or [], "errorCode": error_code}


@dataclass(frozen=True)
class ChatPrompts:
    chat: Prompt
    rewrite: Prompt


def kst_now() -> datetime:
    return datetime.now(KST)


@dataclass
class Prepared:
    """①~③을 마치고 AI 를 부르기 직전의 상태. 한 번에 답하기(chat)와 흘려 보내기(chat_stream)가 같이 쓴다."""
    system: str                  # 답하기 지시문
    user: str                    # 답하기 입력 (대화·자료·질문)
    evidence: list               # [1]..[n] 근거
    tag: str                     # 로그 칸 (ID·개수·걸린 시간만)
    t0: float                    # 요청을 받은 시각 (clock 기준)
    clock: Callable[[], float]
    deadline_s: float

    def left(self) -> float:
        return self.deadline_s - (self.clock() - self.t0)


def prepare(req: ChatRequest, connection, embedder, llm, prompts: ChatPrompts, budget: Budget = Budget(),
            request_id=None, clock=time.monotonic, now: Callable[[], datetime] = kst_now) -> Prepared:
    """① 고쳐 쓰기, ② 근거 모으기, ③ 합치기와 답하기 입력 만들기. DB 오류는 그대로 올린다 (API 가 503 으로 바꾼다).
    DB 연결은 이 안에서 열고 닫는다 (흘려 보내는 동안 붙잡지 않는다)."""
    t0 = clock()

    def left():
        return budget.deadline_s - (clock() - t0)

    tag = (f"request_id={request_id} workspace={req.workspace_id} meeting={req.meeting_id} user={req.user_id} "
           f"history={len(req.history)} docs={len(req.docs)} live_agendas={len(req.live_agendas)} "
           f"recent_lines={len(req.recent_lines)} live_summary={len(req.live_summary)}")
    board, lines = live_evidence(req)
    tag += f" live_board={len(board)} live_lines={len(lines)}"

    turns = recent_turns(req.history)
    primary, _ = split_llm(llm)
    rw = rewrite_query(primary, prompts.rewrite, turns, req.query, min(budget.rewrite_s, left()))
    tag += f" rewrite={rw.state}"
    if rw.state != "skip":
        tag += f" rewrite_ms={rw.ms} rewrite_tokens_in={rw.input_tokens} rewrite_tokens_out={rw.output_tokens}"

    t1 = time.monotonic()
    summary = summary_evidence(req, embedder, rw.query) if req.live_summary else []
    tag += f" live_summary_picked={len(summary)} summary_ms={_ms(t1)}"
    t1 = time.monotonic()
    found = doc_evidence(connection, embedder, req.workspace_id, req.docs, rw.query) if req.docs else []
    evidence = board + summary + lines + found
    tag += f" docs_found={len(found)} evidence={len(evidence)} search_ms={_ms(t1)}"

    tag += f" llm={llm.name}/{getattr(llm, 'model', '-')} prompt={prompts.chat.version}/{prompts.rewrite.version}"
    user = chat_input(req.query, turns, evidence, rw.query, req.user_name, now())
    return Prepared(prompts.chat.text, user, evidence, tag, t0, clock, budget.deadline_s)


def llm_failure(p: Prepared, tag: str, e: Exception, llm_ms: int) -> dict:
    """AI 호출 실패 → failed (llm_timeout / llm_failed). 로그에는 예외 이름만 (LLMError 메시지도 이름뿐이다)."""
    code = LLM_TIMEOUT if isinstance(e, LLMTimeout) else LLM_FAILED
    detail = e if isinstance(e, LLMError) else type(e).__name__
    log.warning("챗봇 failed %s llm_ms=%d code=%s error=%s left_ms=%d", tag, llm_ms, code, detail, p.left() * 1000)
    return _result("failed", error_code=code)


def finish(p: Prepared, text: str, tag: str) -> dict:
    """⑤ 판정과 결과 dict. tag 는 AI 호출까지 붙인 로그 칸."""
    text = (text or "").strip()
    status, refs, basis, why = judge_chat(text, len(p.evidence))
    total_ms = round((p.clock() - p.t0) * 1000)
    if why in ("no_answer", "no_marks"):
        log.info("챗봇 no_result(%s) %s total_ms=%d", why, tag, total_ms)
        return _result("no_result")
    if why == "bad_refs":
        bad = [n for n in refs if not 1 <= n <= len(p.evidence)]
        log.warning("챗봇 failed(범위 밖 번호 %d개) %s code=%s", len(bad), tag, LLM_FAILED)
        return _result("failed", error_code=LLM_FAILED)

    citations = [p.evidence[n - 1].citation(n) for n in sorted(refs)]
    log.info("챗봇 answered %s basis=%s citations=%d total_ms=%d", tag, basis, len(citations), total_ms)
    return _result("answered", answer=text, citations=citations, basis=basis)


def chat(req: ChatRequest, connection, embedder, llm, prompts: ChatPrompts, budget: Budget = Budget(),
         request_id=None, clock=time.monotonic, now: Callable[[], datetime] = kst_now) -> dict:
    """명세의 응답 dict. DB 오류는 그대로 올린다 (API 가 503 으로 바꾼다). 마감을 넘겨도 200 (failed + llm_timeout).
    now: <지금> 칸에 넣을 서버 시각 (시험에서 고정한다)."""
    p = prepare(req, connection, embedder, llm, prompts, budget, request_id, clock, now)
    t2 = time.monotonic()
    try:
        reply = generate_in_budget(llm, p.system, p.user, budget, p.left)
    except Exception as e:
        return llm_failure(p, p.tag, e, _ms(t2))
    tag = p.tag + f" llm_ms={_ms(t2)} tokens_in={reply.input_tokens} tokens_out={reply.output_tokens}"
    if reply.model:
        tag += f" answered_by={reply.model}" + (" fallback=1" if reply.fallback else "")
    tag += f" left_ms={p.left() * 1000:.0f}"
    return finish(p, reply.text, tag)


def chat_prompts(chat_version: str | None = None, rewrite_version: str | None = None) -> ChatPrompts:
    """버전은 "v1" 또는 "chat-v1" (없으면 가장 큰 번호)."""
    cv = (chat_version or "").strip().removeprefix(f"{CHAT_KIND}-") or None
    rv = (rewrite_version or "").strip().removeprefix(f"{REWRITE_KIND}-") or None
    return ChatPrompts(load_prompt(CHAT_KIND, cv, (NO_ANSWER,)), load_prompt(REWRITE_KIND, rv))


class Chatter:
    """API 가 쓰는 챗봇 묶음 (answer.Answerer 와 같은 모양). 임베딩 모델을 불러오기 전에는 준비 안 됨(503)이다.
    고쳐 쓰기와 답하기는 같은 AI 설정(RAG_LLM_*)을 쓰고, 시간은 Budget 을 따른다."""

    def __init__(self, get_embedder: Callable, llm=None, budget: Budget = Budget(), config_error: str | None = None,
                 prompts: ChatPrompts | None = None, chat_version: str | None = None,
                 rewrite_version: str | None = None):
        self.get_embedder = get_embedder
        self.llm = llm
        self.budget = budget
        self.config_error = config_error
        self.prompts = prompts
        if prompts is None and config_error is None:
            try:
                self.prompts = chat_prompts(chat_version, rewrite_version)
            except PromptError as e:
                self.config_error = str(e)

    def not_ready_reason(self) -> str | None:
        if self.config_error:
            return f"챗봇 설정 오류: {self.config_error}"
        if self.get_embedder() is None:
            return "임베딩 모델을 아직 불러오지 않음"
        return None

    def run(self, connection, req: ChatRequest, request_id=None) -> dict:
        return chat(req, connection, self.get_embedder(), self.llm, self.prompts, self.budget, request_id)

    def prepare(self, connection, req: ChatRequest, request_id=None) -> Prepared:
        """흘려 보내기(/chat/stream)의 ①~③. 이어서 chat_stream.sse_events(prepared, self.llm, self.budget)."""
        return prepare(req, connection, self.get_embedder(), self.llm, self.prompts, self.budget, request_id)
