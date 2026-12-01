"""챗봇 흘려 보내기 시험 (SCRUM-472, 명세 docs/api/rag-chat-stream-contract.md). AI 는 모두 가짜이고 DB 는 쓰지 않는다."""
import asyncio
import contextlib
import json
import logging
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rag import chat as chat_mod
from rag.answer import NO_ANSWER
from rag.api import make_router
from rag.chat import NOT_FOUND, Budget, Chatter, Evidence, Prepared, chat_prompts
from rag.chat_stream import PING, Control, NoAnswerHolder, run_answer, sse, sse_events
from shared.llm import FakeLLM, FallbackLLM, LLMError, LLMTimeout, Reply, TextStream

URL = "/internal/rag/chat/stream"
SECRET = "비밀스러운답글"                    # 로그에 남으면 안 되는 글


# ---- 도구 ----

class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Script(TextStream):
    """정해 둔 조각을 낸다. 조각 자리에 예외를 두면 거기서 실패한다. 조각마다 시계를 step 만큼 돌린다."""

    def __init__(self, pieces, clock=None, step=0.0, usage=(100, 20)):
        self.pieces, self.clock, self.step, self.closed = list(pieces), clock, step, False
        self.input_tokens, self.output_tokens = usage

    def __iter__(self):
        for p in self.pieces:
            if self.clock is not None:
                self.clock.now += self.step
            if isinstance(p, Exception):
                raise p
            yield p

    def close(self):
        self.closed = True


class StreamLLM:
    """stream 이 있는 가짜 AI (openai 흉내). 부를 때마다 정해 둔 Script(또는 예외)를 차례로 낸다."""

    def __init__(self, *scripts, name="stream"):
        self.scripts, self.calls, self.made = list(scripts), [], []
        self.name = self.model = name

    def stream(self, system, user, timeout_s):
        self.calls.append(timeout_s)
        s = self.scripts.pop(0)
        if isinstance(s, Exception):
            raise s
        self.made.append(s)
        return s


class GenLLM:
    """stream 이 없는 가짜 AI (gemini 폴백 흉내)."""

    def __init__(self, text, name="spare"):
        self.text, self.calls = text, []
        self.name = self.model = name

    def generate(self, system, user, timeout_s):
        self.calls.append(timeout_s)
        return Reply(self.text, 50, 10)


def ev(i):
    return Evidence("minutes", 100 + i, f"회의 {i}", f"근거 원문 {i}", {"type": "section", "label": "결정 사항"})


def prepared(clock=None, deadline_s=60.0, evidence=2):
    clock = clock or Clock()
    return Prepared("지시문", "입력", [ev(i) for i in range(1, evidence + 1)], "request_id=r1", clock(), clock,
                    deadline_s)


def run(llm, p=None, budget=Budget()):
    """run_answer 를 이 스레드에서 돌려 (delta 목록, done 목록) 을 돌려준다."""
    deltas, dones = [], []
    emit = lambda kind, data: (deltas if kind == "delta" else dones).append(data)   # noqa: E731
    run_answer(p or prepared(), llm, budget, emit, Control())
    return deltas, dones


# ---- NO_ANSWER 붙잡기 (명세 3.3) ----

@pytest.mark.parametrize("pieces, want_out, want_tail", [
    (["디자인 시안은 [1]."], ["디자인 시안은 [1]."], ""),
    (["NO", "_", "ANSWER"], ["", "", ""], ""),                              # 표시만 → 아무것도 안 나감
    (["\n NO_ANS", "WER"], ["", ""], ""),                                   # 앞 공백은 건너뛰고 비교
    (["NO_ANSWER", " 자료에 없어요"], ["", ""], ""),                         # 표시 뒤 글도 끝까지 안 나감
    (["NO", "TE: 메모 [일반]"], ["", "NOTE: 메모 [일반]"], ""),               # 갈리면 붙잡은 글까지 내보냄
    (["  ", "답 [1]"], ["", "  답 [1]"], ""),                                # 공백도 같이 붙잡았다가 내보냄
    (["NO_"], [""], "NO_"),                                                 # 앞부분에서 끝나면 남은 것을 내보냄
])
def test_NO_ANSWER_붙잡기(pieces, want_out, want_tail):
    h = NoAnswerHolder()
    assert [h.feed(p) for p in pieces] == want_out
    assert h.flush() == want_tail


# ---- 답하기·판정 (일꾼) ----

def test_answered면_delta를_이으면_done의_answer():
    deltas, [done] = run(StreamLLM(Script(["디자인 시안은 ", "다음 주까지예요 [1].", "\n"])))
    assert deltas == ["디자인 시안은 ", "다음 주까지예요 [1].", "\n"]
    assert "".join(deltas).strip() == done["answer"]
    assert done["status"] == "answered" and done["basis"] == "sources" and done["citations"][0]["ref"] == 1


def test_done은_한_번에_답하기와_같은_결과(monkeypatch):
    """같은 AI 답이면 /chat/stream 의 done 과 /chat 의 응답이 같다 (같은 판정 코드)."""
    text = "시안은 다음 주까지예요 [2]. 회고는 지난 일을 돌아보는 회의예요 [일반]."
    _, [done] = run(StreamLLM(Script([text[:7], text[7:]])))
    expected = chat_mod.finish(prepared(), text, "request_id=r1")
    assert done == expected


@pytest.mark.parametrize("pieces, sent", [
    ([NO_ANSWER], []),
    (["NO_ANS", "WER 자료에 없어요"], []),
    (["자료에 없어요."], ["자료에 없어요."]),                                # 표시 없는 거절: 흘러나간 뒤 done 으로 바뀜
])
def test_no_result(pieces, sent):
    deltas, [done] = run(StreamLLM(Script(pieces)))
    assert deltas == sent
    assert done["status"] == "no_result" and done["answer"] == NOT_FOUND


def test_범위_밖_번호면_흘려_보낸_뒤_llm_failed():
    deltas, [done] = run(StreamLLM(Script(["답 [9]."])))
    assert deltas == ["답 [9]."]
    assert done == {"status": "failed", "basis": None, "answer": None, "citations": [], "errorCode": "llm_failed"}


def test_기본_모델_시간_제한은_25초와_남은_시간_중_작은_것():
    clock = Clock()
    clock.now = 50                                                         # 남은 10초
    llm = StreamLLM(Script(["답 [1]."]))
    run(llm, prepared(clock=Clock()))
    p = Prepared("s", "u", [ev(1)], "t", 0.0, clock, 60.0)
    llm2 = StreamLLM(Script(["답 [1]."]))
    run(llm2, p)
    assert llm.calls == [25.0] and llm2.calls == [10.0]


def with_fallback(primary, fallback):
    return FallbackLLM(primary, fallback)


@pytest.mark.parametrize("failing", [
    LLMTimeout("첫 글자 늦음"),                                              # 요청 단계에서 실패
    Script(["NO_", LLMError("끊김")]),                                       # 붙잡는 중 실패 → 아직 나간 글 없음
])
def test_글이_나가기_전에_실패하면_폴백이_한_번에_답함(failing, caplog):
    caplog.set_level(logging.INFO, logger="rag")
    fallback = GenLLM("폴백 답 [1].")
    deltas, [done] = run(with_fallback(StreamLLM(failing, name="primary"), fallback))
    assert deltas == ["폴백 답 [1]."] and done["status"] == "answered" and done["answer"] == "폴백 답 [1]."
    assert fallback.calls == [60.0]
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "fallback=1" in logged and "answered_by=spare" in logged and "stream=1" in logged


def test_글이_나간_뒤_실패하면_폴백하지_않고_실패():
    fallback = GenLLM("폴백 답 [1].")
    deltas, [done] = run(with_fallback(StreamLLM(Script(["앞부분 ", LLMError("끊김")])), fallback))
    assert deltas == ["앞부분 "] and done["status"] == "failed" and done["errorCode"] == "llm_failed"
    assert fallback.calls == []


def test_글이_나간_뒤_시간_초과면_llm_timeout():
    _, [done] = run(StreamLLM(Script(["앞부분 ", LLMTimeout("느림")])))
    assert done["errorCode"] == "llm_timeout"


def test_남은_시간이_10초보다_적으면_폴백을_부르지_않음():
    clock = Clock()
    fallback = GenLLM("폴백 답 [1].")
    primary = StreamLLM(Script([LLMTimeout("느림")], clock=clock, step=51))   # 51초 쓰고 실패 → 남은 9초
    _, [done] = run(with_fallback(primary, fallback), prepared(clock=clock))
    assert done["errorCode"] == "llm_timeout" and fallback.calls == []


def test_폴백이_없는_서버도_그대로_실패():
    _, [done] = run(StreamLLM(LLMError("오류")))
    assert done["errorCode"] == "llm_failed"


def test_stream이_없는_AI는_조각_하나로():
    p = prepared(evidence=2)
    p.user = chat_mod.chat_input("질문", [], p.evidence)                    # 가짜 AI 는 조각 머리 "[n] (" 를 읽는다
    deltas, [done] = run(FakeLLM(), p)
    assert len(deltas) == 1 and deltas[0] == done["answer"] and done["status"] == "answered"


def test_멈추면_done_없이_끝나고_AI_스트림을_닫음(caplog):
    caplog.set_level(logging.INFO, logger="rag")
    control = Control()
    script = Script(["앞 ", "뒤 [1]."])
    deltas, dones = [], []

    def emit(kind, data):
        (deltas if kind == "delta" else dones).append(data)
        if kind == "delta":
            control.halt("client_closed")                                  # 첫 조각을 보낸 뒤 받는 쪽이 끊음

    run_answer(prepared(), StreamLLM(script), Budget(), emit, control)
    assert deltas == ["앞 "] and dones == [] and script.closed
    assert "end=client_closed" in "\n".join(r.getMessage() for r in caplog.records)


def test_로그에는_답_글이_없고_스트림_칸이_있음(caplog):
    caplog.set_level(logging.DEBUG)
    run(StreamLLM(Script([SECRET, " [1]."])))
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert SECRET not in logged
    assert "stream=1" in logged and "first_token_ms=" in logged and "deltas=2" in logged and "end=done" in logged
    assert "tokens_in=100" in logged


# ---- SSE (생성기) ----

class Blocking(TextStream):
    """첫 조각 전에 release 가 될 때까지 (또는 close 될 때까지) 기다린다."""

    def __init__(self, pieces, wait_s=5.0):
        self.pieces, self.wait_s = pieces, wait_s
        self.release, self.closed = threading.Event(), threading.Event()

    def __iter__(self):
        self.release.wait(self.wait_s)
        if self.closed.is_set():
            raise LLMError("닫힘")
        yield from self.pieces

    def close(self):
        self.closed.set()
        self.release.set()


def real_prepared(deadline_s=60.0):
    return Prepared("지시문", "입력", [ev(1)], "request_id=r1", time.monotonic(), time.monotonic, deadline_s)


async def collect(gen, stop_after=None):
    out = []
    async for chunk in gen:
        out.append(chunk)
        if stop_after and stop_after(out):
            await gen.aclose()
            break
    return out


def events(chunks):
    """SSE 글 → [(이벤트, data)]. ping 은 ("ping", None)."""
    got = []
    for block in "".join(chunks).split("\n\n"):
        if not block:
            continue
        if block.startswith(":"):
            got.append(("ping", None))
            continue
        lines = dict(line.split(": ", 1) for line in block.split("\n"))
        got.append((lines["event"], json.loads(lines["data"])))
    return got


def test_SSE_형식():
    assert sse("delta", {"text": "줄\n바꿈"}) == 'event: delta\ndata: {"text": "줄\\n바꿈"}\n\n'
    assert PING == ": ping\n\n"


def test_SSE_delta와_done():
    chunks = asyncio.run(collect(sse_events(real_prepared(), StreamLLM(Script(["답 ", "[1]."])), Budget())))
    assert events(chunks) == [("delta", {"text": "답 "}), ("delta", {"text": "[1]."}),
                              ("done", chat_mod.finish(real_prepared(), "답 [1].", "t"))]


def test_첫_글자를_기다리는_동안_ping():
    blocking = Blocking(["답 [1]."])
    threading.Timer(0.35, blocking.release.set).start()
    chunks = asyncio.run(collect(sse_events(real_prepared(), StreamLLM(blocking), Budget(), ping_s=0.1)))
    got = events(chunks)
    assert got.count(("ping", None)) >= 2 and got[-1][0] == "done" and got[-1][1]["status"] == "answered"


def test_마감을_넘기면_done_llm_timeout을_보내고_AI_스트림을_닫음():
    blocking = Blocking(["답 [1]."])
    chunks = asyncio.run(collect(sse_events(real_prepared(deadline_s=0.3), StreamLLM(blocking), Budget(),
                                            ping_s=0.1)))
    got = events(chunks)
    assert got[-1] == ("done", {"status": "failed", "basis": None, "answer": None, "citations": [],
                                "errorCode": "llm_timeout"})
    assert blocking.closed.wait(1)


def test_받는_쪽이_끊으면_AI_스트림을_닫음():
    blocking = Blocking(["답 [1]."])
    chunks = asyncio.run(collect(sse_events(real_prepared(), StreamLLM(blocking), Budget(), ping_s=0.05),
                                 stop_after=lambda out: PING in out))
    assert chunks == [PING]
    assert blocking.closed.wait(1)


# ---- API ----

class NoConnection:
    def __init__(self, error=None):
        self.opened, self.error = 0, error

    def __call__(self):
        self.opened += 1
        if self.error:
            raise self.error
        return contextlib.nullcontext(None)


def body(**over):
    b = {"workspaceId": 10, "meetingId": 310, "userId": 42, "query": "시안은 언제까지야?",
         "docs": [{"sourceType": "minutes", "docId": 1}]}
    b.update(over)
    return b


def client_with(chatter, connection=None):
    pool = type("Pool", (), {"connection": connection or NoConnection()})()
    app = FastAPI()
    app.include_router(make_router(pool, chatter=chatter))
    return TestClient(app)


@pytest.fixture
def searched(monkeypatch):
    monkeypatch.setattr(chat_mod, "doc_evidence", lambda *a, **k: [ev(1), ev(2)])


def test_API_200은_SSE이고_헤더가_명세대로(searched):
    chatter = Chatter(lambda: object(), StreamLLM(Script(["시안은 ", "다음 주까지예요 [1]."])),
                      prompts=chat_prompts())
    r = client_with(chatter).post(URL, json=body(), headers={"X-Request-Id": "req-s1"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert r.headers["cache-control"] == "no-cache" and r.headers["x-accel-buffering"] == "no"
    got = events([r.text])
    assert [k for k, _ in got] == ["delta", "delta", "done"]
    assert got[-1][1]["answer"] == "시안은 다음 주까지예요 [1]." and got[-1][1]["citations"][0]["docId"] == 101


def test_API_입력_오류는_400_JSON():
    r = client_with(Chatter(lambda: object(), FakeLLM())).post(URL, json=body(userId=0))
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT"


@pytest.mark.parametrize("chatter", [None, Chatter(lambda: None, FakeLLM())])
def test_API_준비가_안_됐으면_503_JSON(chatter):
    r = client_with(chatter).post(URL, json=body())
    assert r.status_code == 503 and r.json()["error"] == "NOT_READY"


def test_API_DB_오류는_스트림을_열기_전에_503_JSON():
    from psycopg import OperationalError
    r = client_with(Chatter(lambda: object(), FakeLLM()), NoConnection(OperationalError("down"))).post(URL, json=body())
    assert r.status_code == 503 and r.json() == {"error": "NOT_READY", "detail": "DB 를 쓸 수 없음"}


def test_API_가짜_AI는_NO_ANSWER를_내보내지_않고_no_result(searched):
    r = client_with(Chatter(lambda: object(), FakeLLM())).post(URL, json=body(docs=[]))
    got = events([r.text])
    assert got == [("done", {"status": "no_result", "basis": None, "answer": NOT_FOUND, "citations": [],
                             "errorCode": None})]
