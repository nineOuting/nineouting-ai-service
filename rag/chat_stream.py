"""회의 중 챗봇 흘려 보내기. 명세: docs/api/rag-chat-stream-contract.md (챗봇 명세에서 달라지는 것만)

  ①~③ (chat.prepare)  API 가 스트림을 열기 전에 끝낸다. 그래서 입력 오류 400, DB 오류 503 은 지금처럼 JSON 이다.
  ④ 답하기 (run_answer, 일꾼 스레드)
       AI 답을 흘려 받아 NO_ANSWER 붙잡기(NoAnswerHolder)를 거쳐 delta 를 낸다. 개인정보 대체 표시는
       MaskingLLM.stream 이 이미 되돌려서 준다 (잘린 표시는 거기서 붙잡는다).
  ⑤ 판정 (chat.finish) 답이 다 오면 /chat 과 같은 코드로 판정해 done 을 낸다.
  보내기 (sse_events)  일꾼이 낸 것을 SSE 글로 바꾼다. PING_S 동안 보낼 것이 없으면 ": ping" 을 보낸다.

AI 를 일꾼 스레드에서 읽는 이유: OpenAI 스트림은 다음 조각이 올 때까지 막혀 기다리므로, 같은 자리에서 읽으면 그동안
ping 을 보내거나 마감을 지킬 수 없다. 일꾼은 FastAPI 의 스레드 풀이 아닌 따로 만든 스레드다 (스트림 하나가 최대 60초를 쓰므로
풀을 쓰면 다른 요청이 밀린다).

시간 (명세 4장). 기본 모델은 min(25초, 남은 시간)을 SDK 읽기 시간 제한으로 건다. SDK 시간 제한은 조각 사이 간격에 걸리므로
첫 조각까지 25초이고, 그 뒤에도 조각 사이가 25초를 넘으면 실패한다 (실제로는 멈춘 것이다). 전체 60초는 sse_events 가 시계로 지킨다.
폴백은 화면에 글이 나가기 전(delta 를 하나도 보내지 않았을 때)에 기본 모델이 실패한 경우에만, 남은 시간이 10초 이상이면 부른다.
NO_ANSWER 를 붙잡는 중에 실패했으면 아직 나간 글이 없으므로 폴백할 수 있다.

멈춤. 받는 쪽이 끊으면 생성기가 닫히며 Control.halt 로 AI 스트림을 닫는다 (요금이 더 나가지 않게). Starlette 는 보내기가
실패해야 끊김을 알아채므로, 늦어도 다음 ping(10초) 때 멈춘다. 마감을 넘기면 생성기가 done(failed, llm_timeout)을 보내고 같은 방법으로 멈춘다.
로그에는 /chat 의 칸에 stream=1, first_token_ms, deltas, end 만 더한다. 답 글과 조각은 남기지 않는다.
"""
import asyncio
import json
import logging
import threading
from typing import Callable

from shared.llm import LLMError, LLMTimeout, label, stream_text
from .answer import LLM_FAILED, LLM_TIMEOUT, NO_ANSWER
from .chat import Budget, Prepared, _result, finish, llm_failure, split_llm

log = logging.getLogger("rag.chat")

PING_S = 10.0
PING = ": ping\n\n"
HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
MEDIA_TYPE = "text/event-stream; charset=utf-8"


def sse(event: str, data) -> str:
    """SSE 이벤트 하나. data 는 한 줄짜리 JSON 이다 (json.dumps 는 줄바꿈을 \\n 으로 쓴다)."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class NoAnswerHolder:
    """답이 NO_ANSWER 로 시작할 수 있는 동안 글을 붙잡는다 (명세 3.3).
    앞의 공백·줄바꿈은 건너뛰고 비교한다 (판정도 앞뒤 공백을 지우고 하므로). 건너뛴 공백도 같이 붙잡는다.
    다르다는 것이 확인되면 그때까지의 글을 내보내고, 그 뒤로는 받는 대로 내보낸다.
    앞 9자가 NO_ANSWER 와 모두 같으면 그 뒤 글은 끝까지 내보내지 않는다 (결과는 done 으로만)."""

    def __init__(self):
        self.state = "checking"          # checking / passing / swallowed
        self._held = ""

    def feed(self, piece: str) -> str:
        if self.state == "passing":
            return piece
        if self.state == "swallowed":
            return ""
        self._held += piece
        head = self._held.lstrip()
        if head.startswith(NO_ANSWER):
            self.state, self._held = "swallowed", ""
            return ""
        if NO_ANSWER.startswith(head):  # 아직 같거나 공백뿐
            return ""
        self.state = "passing"
        out, self._held = self._held, ""
        return out

    def flush(self) -> str:
        """AI 답이 끝났을 때 남은 글 (NO_ANSWER 의 앞부분까지만 오고 끝난 경우)."""
        out, self._held = self._held, ""
        return out if self.state == "checking" else ""


class Stopped(Exception):
    """받는 쪽이 끊었거나 마감을 넘겨 멈춤"""


class Control:
    """일꾼과 생성기가 같이 보는 것: 멈춤 신호와 지금 읽는 AI 스트림. halt 는 어느 스레드에서 불러도 된다."""

    def __init__(self):
        self.stop = threading.Event()
        self.reason = None               # client_closed / deadline
        self._stream = None
        self._lock = threading.Lock()

    def attach(self, stream):
        with self._lock:
            self._stream = stream
            stopped = self.stop.is_set()
        if stopped:
            stream.close()
            raise Stopped

    def halt(self, reason: str):
        with self._lock:
            if self.stop.is_set():
                return
            self.reason = reason
            self.stop.set()
            stream = self._stream
        if stream is not None:
            stream.close()


def run_answer(p: Prepared, llm, budget: Budget, emit: Callable[[str, object], None], control: Control) -> None:
    """④ 답하기와 ⑤ 판정. emit("delta", 글) 을 0번 이상, emit("done", 결과 dict) 를 1번 부른다.
    멈췄으면(control.halt) done 없이 끝난다. 예외를 밖으로 내지 않는다."""
    primary, fallback = split_llm(llm)
    t_llm = p.clock()
    st = {"sent": 0, "first": None}

    def ms():
        return round((p.clock() - t_llm) * 1000)

    def pump(model, timeout):
        holder, got = NoAnswerHolder(), []
        stream = stream_text(model, p.system, p.user, timeout)
        control.attach(stream)
        for piece in stream:
            if control.stop.is_set():
                raise Stopped
            if st["first"] is None:
                st["first"] = ms()
            got.append(piece)
            out = holder.feed(piece)
            if out:
                st["sent"] += 1
                emit("delta", out)
        if control.stop.is_set():
            raise Stopped
        tail = holder.flush()
        if tail:
            st["sent"] += 1
            emit("delta", tail)
        return "".join(got), stream

    def stream_tag(end):
        return f" stream=1 first_token_ms={st['first']} deltas={st['sent']} end={end}"

    used, used_fallback = primary, False
    try:
        try:
            timeout = min(budget.primary_s, p.left())
            if timeout <= 0:
                raise LLMTimeout("마감 시간이 지남")
            text, stream = pump(primary, timeout)
        except LLMError as e:
            if control.stop.is_set():
                raise Stopped from None
            remaining = p.left()
            if st["sent"] or fallback is None or remaining < budget.fallback_min_s:
                raise
            log.warning("챗봇 기본 모델 실패, 폴백 모델로: primary=%s fallback=%s error=%s left_s=%.1f stream=1",
                        label(primary), label(fallback), e, remaining)
            st["first"] = None
            used, used_fallback = fallback, True
            text, stream = pump(fallback, remaining)
    except Stopped:
        if control.reason == "deadline":
            log.warning("챗봇 failed %s llm_ms=%d code=%s%s", p.tag, ms(), LLM_TIMEOUT, stream_tag("deadline"))
        else:
            log.info("챗봇 스트림 끊김 %s llm_ms=%d%s", p.tag, ms(), stream_tag("client_closed"))
        return
    except Exception as e:
        if control.stop.is_set():                     # 닫느라 난 읽기 오류
            log.info("챗봇 스트림 끊김 %s llm_ms=%d%s", p.tag, ms(), stream_tag(control.reason))
            return
        emit("done", llm_failure(p, p.tag + stream_tag("done"), e, ms()))
        return

    tag = p.tag + f" llm_ms={ms()} tokens_in={stream.input_tokens} tokens_out={stream.output_tokens}"
    if fallback is not None:
        tag += f" answered_by={label(used)}" + (" fallback=1" if used_fallback else "")
    tag += f" left_ms={p.left() * 1000:.0f}" + stream_tag("done")
    emit("done", finish(p, text, tag))


async def sse_events(p: Prepared, llm, budget: Budget, ping_s: float = PING_S):
    """SSE 글을 차례로 내는 비동기 생성기. 마지막은 늘 done 이다 (받는 쪽이 먼저 끊은 경우만 빼고)."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    control = Control()

    def emit(kind, data):
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (kind, data))
        except RuntimeError:                          # 이벤트 루프가 이미 닫힘 (서버 종료 중)
            pass

    def work():
        try:
            run_answer(p, llm, budget, emit, control)
        except BaseException as e:                    # run_answer 는 예외를 내지 않지만, 혹시 나도 done 은 보낸다
            log.error("챗봇 스트림 일꾼 오류 %s error=%s", p.tag, type(e).__name__)
            emit("done", _result("failed", error_code=LLM_FAILED))

    threading.Thread(target=work, name="rag-chat-stream", daemon=True).start()
    finished = False
    try:
        while True:
            left = p.left()
            if left <= 0:
                finished = True
                control.halt("deadline")
                yield sse("done", _result("failed", error_code=LLM_TIMEOUT))
                return
            try:
                kind, data = await asyncio.wait_for(queue.get(), min(ping_s, left))
            except TimeoutError:
                if p.left() > 0:
                    yield PING
                continue
            if kind == "delta":
                yield sse("delta", {"text": data})
            elif kind == "done":
                finished = True
                yield sse("done", data)
                return
    finally:
        if not finished:
            control.halt("client_closed")
