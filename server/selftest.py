#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""수신 서버 자체 시험 (저장소 루트에서: python3 -m server.selftest). 모델 호출 없음, 비용 0."""
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .service import Registry, ConfigError, AdapterError, BatchOutOfOrder, NotReady, cfg_from_env, HERE
from .publisher import Publisher

EX = os.path.join(HERE, "..", "examples", "api")
load = lambda n: json.load(open(os.path.join(EX, n), encoding="utf-8"))
TEXTS = ["배포는 다음 주 목요일", "벡터디비로 가죠", "일정부터 정할까요", "테스트 문장"]   # 로그에 나오면 안 되는 전사 내용


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.rows = []

    def emit(self, record):
        self.rows.append(record.getMessage())


def empty_batch(mid, n):
    return {"meetingId": mid, "batch": n, "lines": [], "edits": []}


def feed_empty(reg, mid, upto):
    for n in range(1, upto + 1):
        assert reg.receive_batch(mid, empty_batch(mid, n))["result"] == "accepted"


def synthetic_batches(mid, minutes=10):
    """10초마다 한 묶음, 4초마다 한 줄. 요약이 여러 번 바뀌는 회의."""
    out, n, i = [], 0, 0
    for sec in range(0, minutes * 60, 10):
        n += 1
        lines = []
        while i * 4000 < (sec + 10) * 1000:
            lines.append({"seq": i + 1, "startMs": i * 4000, "endMs": i * 4000 + 3500, "text": f"테스트 문장 {i}번 이야기",
                          "kind": None, "lowConfidence": False, "recovered": False, "manual": False})
            i += 1
        out.append({"meetingId": mid, "batch": n, "lines": lines, "edits": []})
    return out


def test_config():
    assert cfg_from_env({}).provider == "echo"
    c = cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "WINDOW_SEC": "90"})
    assert (c.provider, c.model, c.window_sec) == ("gemini", "m", 90)
    for bad in ({"LLM_PROVIDER": "nope"}, {"WINDOW_SEC": "abc"}, {"LLM_FALLBACK_PROVIDER": "nope"}, {"LLM_FALLBACK_PROVIDER": "echo"}):
        try:
            cfg_from_env(bad)
            raise SystemExit(f"잘못된 설정을 못 잡음: {bad}")
        except ConfigError:
            pass


def test_flow(cap):
    """예시 JSON 6개 흐름 + 묶음 번호 규칙 (A1, A2)"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append(p) or (True, False, 200)))
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_1234"
    assert reg.receive_event(mid, load("meeting-event-start.json"))["result"] == "accepted"
    # 재시작 직후처럼 모르는 회의의 7번이 오면 1번부터 다시 보내 달라고 한다
    try:
        reg.receive_batch(mid, load("lines-batch-basic.json"))
        raise SystemExit("모르는 회의의 7번 묶음을 받아 버림")
    except BatchOutOfOrder as e:
        assert e.expected == 1
    feed_empty(reg, mid, 6)
    r = reg.receive_batch(mid, load("lines-batch-basic.json"))
    assert r["accepted"] is True and r["result"] == "accepted" and r["batch"] == 7, r
    assert reg.receive_batch(mid, load("lines-batch-basic.json"))["result"] == "duplicate"
    try:                                                                    # 8번을 건너뛰고 9번
        reg.receive_batch(mid, dict(load("lines-batch-with-edits.json"), batch=9))
        raise SystemExit("건너뛴 번호를 받아 버림")
    except BatchOutOfOrder as e:
        assert e.expected == 8
    assert reg.receive_batch(mid, load("lines-batch-with-edits.json"))["result"] == "accepted"
    for name in ("pause", "resume", "end"):
        assert reg.receive_event(mid, load(f"meeting-event-{name}.json"))["result"] == "accepted"
    assert reg.receive_event(mid, load("meeting-event-pause.json"))["result"] == "duplicate"
    assert reg.wait_idle(mid) and pub.wait_idle()
    s = reg.status(mid)
    assert s["status"] == "ended" and s["lastBatch"] == 8 and s["errors"] == 0 and s["queued"] == 0, s
    assert s["received"] == {"batches": 8, "lines": 5, "edits": 2} and s["outOfOrder"] == 2 and s["warnings"] == 0, s
    assert "end" in reg.meetings[mid].summarizer.snapshots
    assert sent and sent[-1]["final"] is True and sent[-1]["meetingId"] == mid, "종료 요약이 전송되지 않음"
    late = dict(load("lines-batch-basic.json"), batch=9)                    # 종료 뒤 묶음은 무시
    assert reg.receive_batch(mid, late) == {"accepted": False, "result": "ignored", "reason": "ended", "batch": 9}
    blob = json.dumps(s, ensure_ascii=False) + "\n".join(cap.rows)
    assert not any(t in blob for t in TEXTS), "상태나 로그에 전사 내용이 새어 나감"


def test_call_limit():
    """모델 호출 전체 동시 수 상한: 설정 읽기, 상한을 넘지 않음, 기다리다 풀림, 시간 초과, 실패해도 자리 반납, 폴백으로 넘기지 않음, 지표"""
    import meeting_summary as ms
    from call_limit import CallLimiter, CallQueueTimeout
    from .service import ConfigError, call_limit_from_env

    # 설정: 기본은 상한 없음 (예전 동작)
    assert call_limit_from_env({}) == (0, 0.0, 10.0)
    assert call_limit_from_env({"LLM_MAX_CONCURRENT": " 8 ", "LLM_QUEUE_TIMEOUT_SEC": "30", "LLM_QUEUE_WARN_SEC": "2.5"}) == (8, 30.0, 2.5)
    for key, bad in (("LLM_MAX_CONCURRENT", "-1"), ("LLM_MAX_CONCURRENT", "abc"), ("LLM_MAX_CONCURRENT", "1.5"), ("LLM_MAX_CONCURRENT", "5000"),
                     ("LLM_QUEUE_TIMEOUT_SEC", "-3"), ("LLM_QUEUE_TIMEOUT_SEC", "x"), ("LLM_QUEUE_WARN_SEC", "-1")):
        try:
            call_limit_from_env({key: bad})
        except ConfigError as e:
            assert key in str(e), (key, bad)
        else:
            raise AssertionError(f"잘못된 값 {key}={bad} 은 설정 오류여야 함")

    def run_many(lim, n, hold_s=0.05):
        """n 개 호출을 동시에 시작해 동시에 나가 있던 최대 수를 돌려준다"""
        lock, state = threading.Lock(), {"now": 0, "max": 0}

        def one():
            with lim.slot("t"):
                with lock:
                    state["now"] += 1
                    state["max"] = max(state["max"], state["now"])
                time.sleep(hold_s)
                with lock:
                    state["now"] -= 1
        ts = [threading.Thread(target=one, daemon=True) for _ in range(n)]
        [t.start() for t in ts]
        [t.join(2) for t in ts]
        return state["max"]

    off = CallLimiter()
    assert run_many(off, 8) == 8 and off.snapshot()["peak"] == 8 and off.snapshot()["inFlight"] == 0       # 상한 없음: 막지 않고 세기만 한다
    on = CallLimiter()
    on.configure(limit=3)
    assert run_many(on, 12) == 3, "상한을 넘어서 동시에 나감"
    snap = on.snapshot()
    assert snap == {"limit": 3, "inFlight": 0, "waiting": 0, "peak": 3}, snap                      # 다 끝나면 자리와 대기가 모두 돌아옴

    # 기다리는 호출은 자리가 나면 풀린다 (대기 수가 세어진다)
    one = CallLimiter()
    one.configure(limit=1)
    gate, started = threading.Event(), threading.Event()

    def holder():
        with one.slot("a"):
            started.set()
            gate.wait(5)
    t1 = threading.Thread(target=holder, daemon=True)
    t1.start()
    assert started.wait(5)
    waiter_ok = []

    def waiter():
        with one.slot("b"):
            waiter_ok.append(True)
    t2 = threading.Thread(target=waiter, daemon=True)
    t2.start()
    deadline = time.monotonic() + 5
    while one.snapshot()["waiting"] != 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert one.snapshot() == {"limit": 1, "inFlight": 1, "waiting": 1, "peak": 1} and not waiter_ok
    gate.set()
    t1.join(5)
    t2.join(5)
    assert waiter_ok == [True] and one.snapshot()["inFlight"] == 0 and one.snapshot()["waiting"] == 0

    # 기다리는 시간 제한: 넘으면 CallQueueTimeout, 대기 수와 자리는 새지 않는다
    tq = CallLimiter()
    tq.configure(limit=1, queue_timeout_s=0.1)
    with tq.slot("a"):
        try:
            with tq.slot("b"):
                raise AssertionError("자리가 없는데 들어옴")
        except CallQueueTimeout:
            pass
        assert tq.snapshot()["waiting"] == 0 and tq.snapshot()["inFlight"] == 1
    with tq.slot("c"):                                                                         # 자리가 돌아와 있다
        pass

    # 호출이 예외로 끝나도 자리를 돌려준다
    try:
        with tq.slot("x"):
            raise ValueError("호출 실패")
    except ValueError:
        pass
    assert tq.snapshot()["inFlight"] == 0
    with tq.slot("y"):
        pass

    # 서버 호출 길(_invoke_llm): 상한을 지키고, 걸린 시간 지표에 기다린 시간을 넣지 않는다
    ops, real_hook, real_cfg = [], ms.OPERATION_HOOK, ms.CALL_LIMITER.snapshot()
    ms.OPERATION_HOOK = lambda *a: ops.append(a)
    try:
        ms.CALL_LIMITER.configure(limit=1)
        gate2, in_call = threading.Event(), threading.Event()
        results = []

        def slow():
            in_call.set()
            gate2.wait(5)
            return "slow"
        a = threading.Thread(target=lambda: results.append(ms._invoke_llm("openai", "m", "t1", slow)), daemon=True)
        a.start()
        assert in_call.wait(5)
        b = threading.Thread(target=lambda: results.append(ms._invoke_llm("openai", "m", "t2", lambda: "fast")), daemon=True)
        b.start()
        time.sleep(0.2)
        assert results == [] and ms.CALL_LIMITER.snapshot()["waiting"] == 1, "상한이 1인데 두 번째 호출이 나감"
        gate2.set()
        a.join(5)
        b.join(5)
        assert sorted(results) == ["fast", "slow"] and ms.CALL_LIMITER.snapshot()["inFlight"] == 0
        fast = next(o for o in ops if o[2] == "t2")
        assert fast[3] < 0.15, f"기다린 시간이 호출 시간에 섞임: {fast[3]}"

        # 자리가 안 난 것은 모델 실패가 아니다: 폴백으로 넘기지 않고 기본 모델을 쉬게 하지도 않는다
        ms.CALL_LIMITER.configure(limit=1, queue_timeout_s=0.1)
        saved = {k: os.environ.get(k) for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_FALLBACK_MODEL")}
        real_enabled, real_once = ms.FALLBACK_ENABLED, ms._call_once
        calls = []

        def fake_once(provider, model, system, user, mock_file=None, task=None):
            calls.append(model)
            return ms._invoke_llm(provider, model, task, lambda: "ok")
        try:
            os.environ.update({"LLM_PROVIDER": "openai", "LLM_MODEL": "primary", "LLM_FALLBACK_MODEL": "fallback"})
            ms.FALLBACK_ENABLED = True
            ms._call_once = fake_once
            ms._primary_down_until.clear()
            with ms.CALL_LIMITER.slot("holder"):
                try:
                    ms.call_llm("openai", "primary", "s", "u", task="t")
                except CallQueueTimeout:
                    pass
                else:
                    raise AssertionError("자리가 없는데 호출이 나감")
            assert calls == ["primary"], f"폴백으로 넘어감: {calls}"
            assert not ms._primary_down_until, "자리가 안 난 것을 기본 모델 실패로 셈"
        finally:
            ms._call_once, ms.FALLBACK_ENABLED = real_once, real_enabled
            ms._primary_down_until.clear()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        assert any(o[4] == "CallQueueTimeout" for o in ops)                                    # 지표에는 실패로 남는다
    finally:
        ms.OPERATION_HOOK = real_hook
        ms.CALL_LIMITER.configure(limit=real_cfg["limit"])

    # Registry 는 시작할 때 설정을 읽어 적용하고, 틀린 값이면 뜨지 않는다
    try:
        Registry(cfg_from_env({}), env={"LLM_MAX_CONCURRENT": "-2"})
    except ConfigError:
        pass
    else:
        raise AssertionError("잘못된 LLM_MAX_CONCURRENT 로 Registry 가 만들어짐")
    Registry(cfg_from_env({}), env={"LLM_MAX_CONCURRENT": "7", "LLM_QUEUE_TIMEOUT_SEC": "20"})
    assert ms.CALL_LIMITER.snapshot()["limit"] == 7 and ms.CALL_LIMITER.queue_timeout_s == 20.0
    Registry(cfg_from_env({}), env={})
    assert ms.CALL_LIMITER.snapshot()["limit"] == 0                                           # 설정이 없으면 상한 없음

    # 지표: 나가 있는 수, 기다리는 수, 최대, 상한이 내보내진다
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from .metrics import Metrics
    lim = CallLimiter()
    lim.configure(limit=5)
    reader = InMemoryMetricReader()
    m = Metrics([reader])
    m.watch_call_limiter(lim)
    with lim.slot("a"), lim.slot("b"):
        vals = {}
        for rm in reader.get_metrics_data().resource_metrics:
            for sm in rm.scope_metrics:
                for met in sm.metrics:
                    if met.name.startswith("ai.llm.calls."):
                        vals[met.name] = met.data.data_points[0].value
    assert vals == {"ai.llm.calls.in_flight": 2, "ai.llm.calls.waiting": 0, "ai.llm.calls.in_flight_peak": 2, "ai.llm.calls.limit": 5}, vals
    m.shutdown()


def test_meeting_cleanup():
    """끝난 회의는 retain_sec 이 지나면 정리한다: 일꾼 스레드가 쉬고, 상태가 사라지고, 같은 회의로 뭐가 와도 되살아나지 않는다"""
    from .service import ConfigError, retain_from_env
    assert retain_from_env({}) == 3600 and retain_from_env({"MEETING_RETAIN_SEC": ""}) == 3600
    assert retain_from_env({"MEETING_RETAIN_SEC": " 120 "}) == 120 and retain_from_env({"MEETING_RETAIN_SEC": "0"}) == 0
    for bad in ("-1", "abc", "1.5"):
        try:
            retain_from_env({"MEETING_RETAIN_SEC": bad})
        except ConfigError as e:
            assert "MEETING_RETAIN_SEC" in str(e)
        else:
            raise AssertionError(f"잘못된 값 {bad} 은 설정 오류여야 함")

    def ev(mid, name):
        return dict(load(f"meeting-event-{name}.json"), meetingId=mid)

    def wait_worker_rest(m):
        for _ in range(100):
            if m.worker is None:
                return True
            time.sleep(0.03)
        return False

    now = [1000.0]
    pub = Publisher("http://backend", sender=lambda url, p: (True, False, 200))
    reg = Registry(cfg_from_env({}), publisher=pub, retain_sec=100, clock=lambda: now[0])
    mid, other = "m_end", "m_live"
    assert reg.receive_event(mid, ev(mid, "start"))["result"] == "accepted"
    assert reg.receive_event(other, ev(other, "start"))["result"] == "accepted"
    feed_empty(reg, mid, 2)
    assert reg.receive_event(mid, ev(mid, "end"))["result"] == "accepted"
    assert reg.wait_idle(mid) and pub.wait_idle()
    m = reg.meetings[mid]
    assert wait_worker_rest(m), "종료 처리를 마친 회의의 일꾼 스레드가 쉬지 않음"
    assert m.ended_at == 1000.0 and reg.status(mid)["status"] == "ended"
    now[0] = 1099.0
    reg.receive_batch(other, empty_batch(other, 1))                   # 다른 회의가 와도 정리 시간을 훑는다
    assert mid in reg.meetings, "retain_sec 전에는 남아 있다"
    now[0] = 1101.0
    assert reg.receive_batch(other, empty_batch(other, 2))["result"] == "accepted"
    assert mid not in reg.meetings and reg.status(mid) is None, "retain_sec 이 지나면 정리"
    assert other in reg.meetings, "진행 중인 회의는 정리하지 않는다"
    # 정리한 회의로 뭐가 와도 되살아나지 않는다
    late = reg.receive_batch(mid, empty_batch(mid, 3))
    assert late["accepted"] is False and late["result"] == "ignored" and late["reason"] == "ended", late
    assert reg.receive_event(mid, ev(mid, "start"))["result"] == "ignored"
    assert reg.receive_event(mid, ev(mid, "end"))["result"] == "ignored"
    assert reg.receive_agendas(mid, dict(load("agendas-put.json"), meetingId=mid))["result"] == "ignored"
    assert reg.receive_end_request(mid, dict(load("end-request-post.json"), meetingId=mid))["result"] == "ignored"
    assert mid not in reg.meetings, "정리한 회의가 되살아남"
    # retain_sec=0 이면 정리하지 않는다 (예전 동작)
    now2 = [0.0]
    reg0 = Registry(cfg_from_env({}), publisher=pub, retain_sec=0, clock=lambda: now2[0])
    reg0.receive_event(mid, ev(mid, "start"))
    feed_empty(reg0, mid, 1)
    reg0.receive_event(mid, ev(mid, "end"))
    assert reg0.wait_idle(mid)
    now2[0] = 10 ** 9
    reg0.receive_event(other, ev(other, "start"))
    assert mid in reg0.meetings and reg0.status(mid)["status"] == "ended"
    # 정리한 회의 번호는 상한(EVICTED_MAX)까지만 기억한다
    import server.service as svc
    keep = svc.EVICTED_MAX
    svc.EVICTED_MAX = 3
    try:
        r3 = Registry(cfg_from_env({}), publisher=pub, retain_sec=1, clock=lambda: now2[0])
        for i in range(6):
            mm = f"e{i}"
            r3.receive_event(mm, ev(mm, "start"))
            r3.receive_event(mm, ev(mm, "end"))
            assert r3.wait_idle(mm)
            for _ in range(100):
                if r3.meetings[mm].ended_at is not None:
                    break
                time.sleep(0.03)
            now2[0] += 5
            r3.receive_event("x", ev("x", "start"))
        assert len(r3.evicted) <= 3, r3.evicted
    finally:
        svc.EVICTED_MAX = keep


def test_duplicate_seq(cap):
    """같은 줄 번호로 다른 내용의 줄이 다시 오면 이미 받은 줄을 지키고, 세어 두었다가 상태로 알린다 (내용은 로그에 남기지 않는다)"""
    pub = Publisher("http://backend", sender=lambda url, p: (True, False, 200))
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_dup"
    reg.receive_event(mid, dict(load("meeting-event-start.json"), meetingId=mid))

    def ln(seq, start, text):
        return {"seq": seq, "startMs": start, "endMs": start + 3000, "text": text, "lowConfidence": False}

    def batch(n, lines):
        return {"meetingId": mid, "batch": n, "lines": lines, "edits": []}
    assert reg.receive_batch(mid, batch(1, [ln(1, 0, "처음 한 말"), ln(2, 4000, "두 번째 말")]))["result"] == "accepted"
    assert reg.wait_idle(mid)
    assert reg.status(mid)["duplicateSeq"] == 0
    # 재전송(같은 내용)은 세지 않는다
    assert reg.receive_batch(mid, batch(2, [ln(2, 4000, "두 번째 말")]))["result"] == "accepted"
    assert reg.wait_idle(mid) and reg.status(mid)["duplicateSeq"] == 0
    # 줄 번호를 1부터 다시 센 새 말: 이미 받은 줄을 지키고 센다
    assert reg.receive_batch(mid, batch(3, [ln(1, 90000, "새로 시작한 말"), ln(3, 94000, "번호가 새로운 줄")]))["result"] == "accepted"
    assert reg.wait_idle(mid)
    s = reg.status(mid)
    assert s["duplicateSeq"] == 1 and s["errors"] == 0, s
    store = reg.meetings[mid].classifier.store
    assert store.lines[1]["text"] == "처음 한 말" and store.lines[3]["text"] == "번호가 새로운 줄", "이미 받은 줄은 그대로, 새 번호의 줄은 들어감"
    blob = json.dumps(s, ensure_ascii=False) + "\n".join(cap.rows)
    assert "새로 시작한 말" not in blob and "처음 한 말" not in blob, "전사 내용이 상태나 로그에 남음"
    assert any("줄 번호로 다른 내용" in r for r in cap.rows), "경고 로그가 없음"


def test_live_publish(cap):
    """회의 중 요약이 바뀔 때마다 보내고, version은 늘어나며, 종료에서 final (A7)"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)))
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_live"
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    for b in synthetic_batches(mid):
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
        pub.wait_idle()
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 600000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    sent = [(u, p) for u, p in sent if u.endswith("/live-summary")]       # 안건 분류 결과는 test_agenda_* 에서 본다
    ps = [p for _, p in sent]
    assert len(ps) >= 3, f"요약이 바뀔 때마다 보내야 함: {len(ps)}번"
    assert all(u == "http://backend/internal/meetings/m_live/live-summary" for u, _ in sent)
    vs = [p["version"] for p in ps]
    assert vs == sorted(set(vs)) and vs[0] > 10 ** 12, vs                   # 늘어나기만 하고, 시각(밀리초) 이상
    assert [p["final"] for p in ps] == [False] * (len(ps) - 1) + [True]
    assert ps[0]["summary"] and set(ps[0]["summary"][0]) == {"text", "topic", "evidence"}, ps[0]
    assert ps[-1]["schemaVersion"] == "0.1" and ps[-1]["atMs"] >= 590000
    assert not any(t in "\n".join(cap.rows) for t in TEXTS), "로그에 전사 내용이 있음"
    # 끈 상태(BACKEND_BASE_URL 없음)에서는 보내지 않고 상태에도 그렇게 나온다
    off = Registry(cfg_from_env({}), publisher=Publisher(None))
    off.receive_batch("x", empty_batch("x", 1))
    off.wait_idle("x")
    assert off.status("x")["publisher"]["enabled"] is False


def test_publisher_retry():
    # 1) 5xx 는 3번까지 다시 보낸다 (1초·2초·4초 간격), 성공하면 멈춘다
    calls, sleeps = [], []
    results = iter([(False, True, 503), (False, True, 503), (True, False, 200)])
    pub = Publisher("http://b", sender=lambda u, p: (calls.append(p["version"]) or next(results)), sleep=sleeps.append)
    pub.submit("m", {"version": 1})
    assert pub.wait_idle()
    assert calls == [1, 1, 1] and sleeps == [1.0, 2.0] and pub.info()["sent"] == 1 and pub.info()["retries"] == 2
    # 2) 계속 실패하면 재시도 3회 뒤 포기
    calls.clear(); sleeps.clear()
    pub = Publisher("http://b", sender=lambda u, p: (calls.append(1) or (False, True, 503)), sleep=sleeps.append)
    pub.submit("m", {"version": 1})
    assert pub.wait_idle()
    assert len(calls) == 4 and sleeps == [1.0, 2.0, 4.0] and pub.info()["failed"] == 1
    # 3) 4xx(400 등)는 다시 보내도 소용없으니 바로 포기
    calls.clear()
    pub = Publisher("http://b", sender=lambda u, p: (calls.append(1) or (False, False, 400)), sleep=sleeps.append)
    pub.submit("m", {"version": 1})
    assert pub.wait_idle() and len(calls) == 1 and pub.info()["failed"] == 1
    # 4) 재시도하는 사이에 더 새 요약이 생기면 옛것은 버리고 새것을 보낸다
    seen = []

    def sender(u, p):
        seen.append(p["version"])
        if p["version"] == 1:
            pub4.submit("m", {"version": 2})
            return False, True, 503
        return True, False, 200
    pub4 = Publisher("http://b", sender=sender, sleep=lambda s: None)
    pub4.submit("m", {"version": 1})
    assert pub4.wait_idle() and seen == [1, 2] and pub4.info()["sent"] == 1, seen


def test_publisher_http():
    """진짜 HTTP로 PUT: 경로, 본문(한글), 503 뒤 재시도"""
    got, codes = [], [503, 200]

    class H(BaseHTTPRequestHandler):
        def do_PUT(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, self.headers["Content-Type"], json.loads(body.decode("utf-8"))))
            self.send_response(codes.pop(0) if codes else 200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        pub = Publisher(f"http://127.0.0.1:{srv.server_address[1]}", backoffs=(0.01, 0.01, 0.01))
        pub.submit("m_9", {"version": 5, "summary": [{"text": "한글 요약"}]})
        assert pub.wait_idle()
    finally:
        srv.shutdown()
    assert len(got) == 2 and got[0][0] == "/internal/meetings/m_9/live-summary", got
    assert got[1][1] == "application/json" and got[1][2]["summary"][0]["text"] == "한글 요약"
    assert pub.info()["sent"] == 1 and pub.info()["retries"] == 1


def agenda_batches(mid, minutes=6):
    """10초마다 한 묶음, 4초마다 한 줄. 앞 절반은 배포 일정 이야기, 뒤 절반은 예산 이야기."""
    out, n, i = [], 0, 0
    for sec in range(0, minutes * 60, 10):
        n += 1
        lines = []
        while i * 4000 < (sec + 10) * 1000:
            topic = "배포 일정" if i * 4000 < minutes * 30 * 1000 else "예산 한도"
            lines.append({"seq": i + 1, "startMs": i * 4000, "endMs": i * 4000 + 3500, "text": f"{topic} 이야기 {i}번",
                          "kind": None, "lowConfidence": False, "recovered": False, "manual": False})
            i += 1
        out.append({"meetingId": mid, "batch": n, "lines": lines, "edits": []})
    return out, i


def test_agenda_flow(cap):
    """안건 목록 받기 -> 줄 분류 -> 바뀐 줄만 PUT, 고친 분류는 고정, 종료에서 final (AI-02)"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)))
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_ag"
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    ag = dict(load("agendas-put.json"), meetingId=mid)
    assert reg.receive_agendas(mid, ag) == {"accepted": True, "result": "accepted", "version": 3}
    assert reg.receive_agendas(mid, ag) == {"accepted": True, "result": "stale"}
    assert reg.receive_agendas(mid, dict(ag, version=2)) == {"accepted": True, "result": "stale"}
    batches, total = agenda_batches(mid)
    for k, b in enumerate(batches, 1):
        if k == 10:                                         # 아직 오지 않은 60번 줄(240초)을 미리 고친다 (줄보다 고침이 먼저)
            r = reg.receive_corrections(mid, {"meetingId": mid, "corrections": [{"seq": 60, "agendaId": "a_103", "rev": 1}]})
            assert r == {"accepted": True, "result": "accepted", "applied": 1}, r
            assert reg.receive_corrections(mid, {"meetingId": mid, "corrections": [{"seq": 60, "agendaId": "a_101", "rev": 1}]})["result"] == "stale"
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
        pub.wait_idle()
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 360000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    cs = [p for u, p in sent if u == f"http://backend/internal/meetings/{mid}/agenda-classification"]
    assert len(cs) >= 3, f"분류 결과를 여러 번 나눠 보내야 함: {len(cs)}번"
    vs = [p["version"] for p in cs]
    assert vs == sorted(set(vs)) and vs[0] > 10 ** 12, vs
    assert [p["final"] for p in cs] == [False] * (len(cs) - 1) + [True]
    assert all(p["schemaVersion"] == "0.1" and p["meetingId"] == mid for p in cs)
    seqs = [x["seq"] for p in cs for x in p["lines"]]
    assert 60 not in seqs, "사람이 고쳐서 고정한 줄을 결과에 담음"
    assert sorted(seqs) == [s for s in range(1, total + 1) if s != 60] and len(seqs) == len(set(seqs)), "바뀐 줄만 한 번씩 담아야 함"
    by = {x["seq"]: x["agendaId"] for p in cs for x in p["lines"]}
    assert by[1] == "a_101" and by[2] == "a_101" and by[total] == "a_102", (by[1], by[total])
    assert cs[0]["currentAgendaId"] == "a_101" and cs[-1]["currentAgendaId"] == "a_102"
    st = reg.status(mid)
    assert st["agendaClassification"]["agendas"] == 3 and st["agendaClassification"]["locked"] == 1
    assert st["agendaClassification"]["pending"] == 0 and st["agendaClassification"]["halted"] is None
    dump = json.dumps(st, ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("배포 일정 이야기", "예산 한도 이야기", "QA 담당 정하기", "예산 배분", "1차 배포 날짜"):
        assert secret not in dump, f"로그나 상태에 전사·안건 내용이 있음: {secret}"
    # 끝난 회의에는 더 받지 않는다
    assert reg.receive_agendas(mid, dict(ag, version=9))["result"] == "ignored"
    assert reg.receive_corrections(mid, {"meetingId": mid, "corrections": []})["result"] == "ignored"
    # 끈 상태(BACKEND_BASE_URL 없음)에서는 분류해도 보내지 않는다
    off = Registry(cfg_from_env({}), publisher=Publisher(None))
    off.receive_agendas("x", dict(ag, meetingId="x"))
    off.receive_batch("x", empty_batch("x", 1))
    off.wait_idle("x")
    assert off.status("x")["publisher"]["enabled"] is False


def test_agenda_rejects_and_not_ready():
    reg = Registry(cfg_from_env({}))
    ok = {"agendaId": "a", "position": 1, "title": "t", "decisionPoint": "d"}
    for fn, bad, path_id in (
            (reg.receive_agendas, {"meetingId": "m", "version": 1, "agendas": [ok, dict(ok)]}, "m"),         # agendaId 겹침
            (reg.receive_agendas, {"meetingId": "m", "version": 1, "agendas": [dict(ok, title="")]}, "m"),
            (reg.receive_agendas, {"meetingId": "m", "version": 1, "agendas": []}, "다른회의"),             # 주소와 불일치
            (reg.receive_corrections, {"meetingId": "m", "corrections": [{"seq": 1, "rev": 1}]}, "m"),        # agendaId 키 없음
            (reg.receive_corrections, {"meetingId": "m", "corrections": [{"seq": 1, "agendaId": "a", "rev": 1}]}, "다른회의")):
        try:
            fn(path_id, bad)
            raise SystemExit(f"잘못된 요청을 받아들임: {bad}")
        except AdapterError:
            pass
    assert reg.receive_agendas("m", {"meetingId": "m", "version": 1, "agendas": []})["result"] == "accepted"   # 빈 목록은 받는다
    reg.shutting_down = True
    for call in (lambda: reg.receive_agendas("m", {"meetingId": "m", "version": 2, "agendas": []}),
                 lambda: reg.receive_corrections("m", {"meetingId": "m", "corrections": []})):
        try:
            call()
            raise SystemExit("종료 중인데 받음")
        except NotReady:
            pass


def test_agenda_worker_isolated():
    """분류가 실패해도 요약은 계속되고, 요약이 실패해도 분류는 계속된다"""
    reg = Registry(cfg_from_env({}), classify_llm=lambda u: 1 / 0)
    mid = "iso"
    reg.receive_agendas(mid, dict(load("agendas-put.json"), meetingId=mid))
    batches, _ = agenda_batches(mid, minutes=3)
    for b in batches:
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
    st = reg.status(mid)
    assert st["errors"] == 0 and st["agendaClassification"]["halted"] == "연속 실패" and st["agendaClassification"]["errors"] == 3, st
    assert st["lastBatch"] == len(batches) and st["llmCalls"] >= 1, "분류가 실패해도 요약은 돌아야 함"
    # 분류 단계에서 예외가 나도(분류기 안에서 잡지 못한 오류) 요약 단계는 계속 돌고, 일꾼도 살아 있다
    reg = Registry(cfg_from_env({}))
    mid = "iso2"
    reg.receive_batch(mid, empty_batch(mid, 1))
    assert reg.wait_idle(mid)

    def boom(batch):
        raise RuntimeError("분류 실패")
    reg.meetings[mid].classifier.receive = boom
    batches, total = agenda_batches(mid, minutes=1)
    for k, b in enumerate(batches, 2):
        reg.receive_batch(mid, dict(b, batch=k))
        assert reg.wait_idle(mid)
    st = reg.status(mid)
    assert st["errors"] == len(batches) and st["lastBatch"] == len(batches) + 1 and st["queued"] == 0, st
    assert len(reg.meetings[mid].summarizer.store.snapshot()) == total, "분류가 실패해도 요약은 줄을 받아야 함"


def test_publisher_classification():
    """분류 결과는 바뀐 줄만 담으므로 버리지 않고 합친다 (옛것을 버리는 요약과 다르다)"""
    def pl(version, *rows, final=False):
        return {"schemaVersion": "0.1", "meetingId": "m", "version": version, "atMs": version, "final": final,
                "currentAgendaId": "a", "lines": [{"seq": s, "agendaId": a} for s, a in rows]}
    # 1) 경로는 종류마다 다르다
    urls = []
    pub = Publisher("http://b/", sender=lambda u, p: (urls.append(u) or (True, False, 200)))
    pub.submit("m", pl(1, (1, "a")), kind="agenda_classification")
    pub.submit("m", {"version": 1})
    assert pub.wait_idle() and urls == ["http://b/internal/meetings/m/agenda-classification",
                                        "http://b/internal/meetings/m/live-summary"], urls
    # 2) 재시도하는 사이에 더 새 결과가 생기면 둘을 합쳐서 보낸다 (같은 줄은 새 값, version 은 큰 값)
    seen = []

    def sender(u, p):
        seen.append(p)
        if len(seen) == 1:
            pub2.submit("m", pl(2, (2, "b"), (1, None)), kind="agenda_classification")
            return False, True, 503
        return True, False, 200
    pub2 = Publisher("http://b", sender=sender, sleep=lambda s: None)
    pub2.submit("m", pl(1, (1, "a")), kind="agenda_classification")
    assert pub2.wait_idle() and len(seen) == 2, seen
    assert seen[1]["lines"] == [{"seq": 1, "agendaId": None}, {"seq": 2, "agendaId": "b"}] and seen[1]["version"] == 2
    # 3) 재시도를 다 써도 실패하면 보관했다가 다음 결과에 합친다
    seen.clear()
    codes = iter([(False, True, 503)] * 4 + [(True, False, 200)])
    pub3 = Publisher("http://b", sender=lambda u, p: (seen.append(p) or next(codes)), sleep=lambda s: None)
    pub3.submit("m", pl(1, (1, "a")), kind="agenda_classification")
    assert pub3.wait_idle() and len(seen) == 4 and pub3.info()["failed"] == 1 and pub3.info()["carriedLines"] == 1
    pub3.submit("m", pl(2, (2, "b")), kind="agenda_classification")
    assert pub3.wait_idle() and seen[4]["lines"] == [{"seq": 1, "agendaId": "a"}, {"seq": 2, "agendaId": "b"}], seen[4]
    assert pub3.info()["carriedLines"] == 0
    # 4) 4xx 는 다시 보내도 소용없으니 보관하지 않는다
    seen.clear()
    codes = iter([(False, False, 400), (True, False, 200)])
    pub4 = Publisher("http://b", sender=lambda u, p: (seen.append(p) or next(codes)), sleep=lambda s: None)
    pub4.submit("m", pl(1, (1, "a")), kind="agenda_classification")
    assert pub4.wait_idle() and pub4.info()["carriedLines"] == 0
    pub4.submit("m", pl(2, (2, "b")), kind="agenda_classification")
    assert pub4.wait_idle() and seen[1]["lines"] == [{"seq": 2, "agendaId": "b"}]
    # 5) 회의 중 요약은 예전처럼 최신 하나만 남긴다
    seen.clear()
    codes = iter([(False, True, 503), (True, False, 200)])

    def sender5(u, p):
        seen.append(p["version"])
        if p["version"] == 1:
            pub5.submit("m", {"version": 2})
        return next(codes)
    pub5 = Publisher("http://b", sender=sender5, sleep=lambda s: None)
    pub5.submit("m", {"version": 1})
    assert pub5.wait_idle() and seen == [1, 2] and pub5.info()["carriedLines"] == 0


def test_not_ready():
    reg = Registry(cfg_from_env({}))
    reg.shutting_down = True
    for call in (lambda: reg.receive_batch("m", empty_batch("m", 1)),
                 lambda: reg.receive_event("m", {"meetingId": "m", "event": "start", "atMs": 0})):
        try:
            call()
            raise SystemExit("종료 중인데 받음")
        except NotReady as e:
            assert "종료" in str(e)
    g = Registry(cfg_from_env({"LLM_PROVIDER": "gemini"}), env={})            # 키가 없으면 준비 안 됨
    ok, why = g.ready()
    assert not ok and "GEMINI_API_KEY" in why
    try:
        g.receive_batch("m", empty_batch("m", 1))
        raise SystemExit("키가 없는데 받음")
    except NotReady:
        pass
    assert Registry(cfg_from_env({"LLM_PROVIDER": "gemini"}), env={"GEMINI_API_KEY": "x"}).ready()[0]
    assert Registry(cfg_from_env({"LLM_PROVIDER": "echo"}), env={}).ready()[0]


def test_rejects_and_warnings():
    reg = Registry(cfg_from_env({}))
    for fn, bad in ((reg.receive_batch, {"meetingId": "m", "batch": "1", "lines": []}),
                    (reg.receive_event, {"meetingId": "m", "event": "stop", "atMs": 0}),
                    (reg.receive_batch, load("lines-batch-basic.json"))):          # 주소와 meetingId 불일치
        try:
            fn("m" if bad.get("meetingId") == "m" else "다른회의", bad)
            raise SystemExit(f"잘못된 요청을 받아들임: {bad}")
        except AdapterError:
            pass
    assert reg.status("없는회의") is None
    r = reg.receive_event("w", {"meetingId": "w", "event": "resume", "atMs": 5})   # 멈춘 적 없는데 resume
    assert r["result"] == "accepted" and "warning" in r and reg.status("w")["warnings"] == 1


def test_failure_does_not_stop_worker():
    reg = Registry(cfg_from_env({}))
    mid = "f"
    reg.receive_batch(mid, empty_batch(mid, 1))
    assert reg.wait_idle(mid)

    def boom(batch):
        raise RuntimeError("처리 실패")
    reg.meetings[mid].summarizer.receive = boom
    reg.receive_batch(mid, empty_batch(mid, 2))
    assert reg.wait_idle(mid) and reg.status(mid)["errors"] == 1
    reg.receive_batch(mid, empty_batch(mid, 3))                                  # 일꾼이 살아 있다
    assert reg.wait_idle(mid) and reg.status(mid)["queued"] == 0 and reg.status(mid)["lastBatch"] == 3


def test_classify_config():
    from .service import classify_cfg_from_env
    c = classify_cfg_from_env({})
    assert (c.provider, c.refresh_sec, c.max_calls) == ("echo", 30, 200)
    c = classify_cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "CLASSIFY_REFRESH_SEC": "20",
                               "MAX_CLASSIFY_CALLS_PER_MEETING": "50"})
    assert (c.provider, c.model, c.refresh_sec, c.max_calls) == ("gemini", "m", 20, 50)
    try:
        classify_cfg_from_env({"CLASSIFY_REFRESH_SEC": "abc"})
        raise SystemExit("잘못된 설정을 못 잡음")
    except ConfigError:
        pass


def test_cache_usage():
    """프롬프트 캐시 사용량: 공급자별 응답에서 읽기·쓰기 토큰을 꺼내고, 지표 훅으로 내보내며, 알 수 없으면 센 척하지 않는다"""
    from types import SimpleNamespace as NS
    import meeting_summary as ms
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from .metrics import Metrics

    openai_r = lambda **d: NS(usage=NS(prompt_tokens=1500, completion_tokens=200, prompt_tokens_details=NS(**d) if d is not None else None))
    # 공급자별로 꺼내는 값
    assert ms.cache_usage_of("openai", openai_r(cached_tokens=1024, cache_write_tokens=0)) == (1024, 0)
    assert ms.cache_usage_of("openai", openai_r(cached_tokens=0)) == (0, None)                 # 쓰기 칸이 없으면 모름(None)
    assert ms.cache_usage_of("openai", openai_r(cached_tokens=None, cache_write_tokens=300)) == (0, 300)
    assert ms.cache_usage_of("openai", NS(usage=NS(prompt_tokens=10, completion_tokens=1))) is None     # 캐시 칸이 없는 응답
    assert ms.cache_usage_of("openai", NS(usage=NS(prompt_tokens=10, prompt_tokens_details=None))) is None
    assert ms.cache_usage_of("gemini", NS(usage_metadata=NS(cached_content_token_count=700))) == (700, None)
    assert ms.cache_usage_of("gemini", NS(usage_metadata=NS())) == (0, None)
    assert ms.cache_usage_of("anthropic", NS(usage=NS(cache_read_input_tokens=50, cache_creation_input_tokens=400))) == (50, 400)
    assert ms.cache_usage_of("openai", NS()) is None and ms.cache_usage_of("nope", NS(usage=NS())) is None   # 모양이 다르면 모름

    # report_usage: 두 훅은 서로 영향을 주지 않는다. 지표 오류가 호출을 막지 않는다
    real_usage, real_cache = ms.USAGE_HOOK, ms.CACHE_HOOK
    usage_calls, cache_calls = [], []
    try:
        ms.USAGE_HOOK, ms.CACHE_HOOK = None, lambda *a: cache_calls.append(a)
        ms.report_usage("openai", "m", "t", openai_r(cached_tokens=900))
        assert cache_calls == [("openai", "m", "t", 900, None)], cache_calls                      # 사용량 훅이 없어도 캐시는 센다
        ms.USAGE_HOOK, ms.CACHE_HOOK = lambda *a: usage_calls.append(a), None
        ms.report_usage("openai", "m", "t", openai_r(cached_tokens=900))
        assert usage_calls == [("openai", "m", "t", 1500, 200)] and len(cache_calls) == 1          # 캐시 훅이 없어도 사용량은 센다
        ms.USAGE_HOOK, ms.CACHE_HOOK = lambda *a: 1 / 0, lambda *a: 1 / 0
        ms.report_usage("openai", "m", "t", openai_r(cached_tokens=900))                         # 훅이 예외를 내도 조용히 넘어간다
        cache_calls.clear()
        ms.USAGE_HOOK, ms.CACHE_HOOK = None, lambda *a: cache_calls.append(a)
        ms.report_usage("openai", "m", "t", NS(usage=NS(prompt_tokens=10, completion_tokens=1)))
        assert cache_calls == [], "캐시 칸이 없는 응답을 0으로 셈"
        ms.report_usage("openai", "m", "t", openai_r(cached_tokens=0))
        assert cache_calls == [("openai", "m", "t", 0, None)], "0 도 센다 (적중률 계산에 필요)"
    finally:
        ms.USAGE_HOOK, ms.CACHE_HOOK = real_usage, real_cache

    # 지표: 카운터에 더해지고, 모르는 값은 더하지 않는다. 속성은 토큰 사용량 지표와 같다
    reader = InMemoryMetricReader()
    m = Metrics([reader])
    m.record_cache_usage("openai", "gpt-x", "agenda_summary", 1024, None)
    m.record_cache_usage("openai", "gpt-x", "agenda_summary", 0, 300)
    m.record_cache_usage("openai", "gpt-x", "agenda_status", 512, 0)
    m.record_cache_usage("openai", "gpt-x", "agenda_todos", 10, None)
    pts = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for met in sm.metrics:
                assert met.unit == "{token}", met.name
                for dp in met.data.data_points:
                    a = dict(dp.attributes)
                    pts[(met.name, a["ai.task"])] = (dp.value, a["gen_ai.provider.name"], a["gen_ai.request.model"], a["gen_ai.operation.name"])
    assert pts[("ai.llm.input_tokens.cache_read", "agenda_summary")] == (1024, "openai", "gpt-x", "chat"), pts
    assert pts[("ai.llm.input_tokens.cache_write", "agenda_summary")][0] == 300, pts               # 쓰기를 모르는 호출(None)은 더하지 않음
    assert pts[("ai.llm.input_tokens.cache_read", "agenda_status")][0] == 512, pts
    assert pts[("ai.llm.input_tokens.cache_write", "agenda_status")][0] == 0, pts
    assert pts[("ai.llm.input_tokens.cache_read", "agenda_todos")][0] == 10 and ("ai.llm.input_tokens.cache_write", "agenda_todos") not in pts, pts   # 쓰기를 모르는 호출은 점도 만들지 않음
    m.shutdown()


def test_metrics():
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from .metrics import Metrics
    reader = InMemoryMetricReader()
    m = Metrics([reader])
    m.record_token_usage("gemini", "gemini-x", "live_summary", 1200, 80)
    m.record_token_usage("gemini", "gemini-x", "live_summary", 800, 40)
    m.record_operation("gemini", "gemini-x", "live_summary", 0.25)
    m.record_operation("openai", "gpt-x", "draft", 1.5, "TimeoutError")
    token_pts, duration_pts = {}, {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for met in sm.metrics:
                if met.name == "gen_ai.client.token.usage":
                    assert met.unit == "{token}"
                    for dp in met.data.data_points:
                        a = dict(dp.attributes)
                        token_pts[a["gen_ai.token.type"]] = (dp.sum, dp.count, a)
                elif met.name == "gen_ai.client.operation.duration":
                    assert met.unit == "s"
                    for dp in met.data.data_points:
                        a = dict(dp.attributes)
                        duration_pts[a.get("error.type")] = (dp.sum, dp.count, a)
                else:
                    raise AssertionError(f"예상하지 못한 지표: {met.name}")
    assert token_pts["input"][:2] == (2000, 2) and token_pts["output"][:2] == (120, 2), token_pts
    a = token_pts["input"][2]
    assert a["gen_ai.provider.name"] == "gcp.gemini" and a["gen_ai.request.model"] == "gemini-x"
    assert a["ai.task"] == "live_summary" and a["gen_ai.operation.name"] == "chat"
    assert duration_pts[None][:2] == (0.25, 1), duration_pts
    assert duration_pts["TimeoutError"][:2] == (1.5, 1), duration_pts
    failed = duration_pts["TimeoutError"][2]
    assert failed["gen_ai.provider.name"] == "openai" and failed["ai.task"] == "draft"
    m.shutdown()


def test_duration_buckets():
    """호출 시간 구간: 예전 경계를 남기고, 호출이 몰리는 구간을 나누고, 재시도까지 걸린 호출도 담는다."""
    from bisect import bisect_left
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from .metrics import Metrics
    reader = InMemoryMetricReader()
    m = Metrics([reader])
    for sec in (3.2, 4.8, 12.1, 16.9, 22.1, 28.4, 200.0):
        m.record_operation("openai", "gpt-x", "agenda_opinions", sec)
    dp = [dp for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics for met in sm.metrics
          if met.name == "gen_ai.client.operation.duration" for dp in met.data.data_points][0]
    bounds = list(dp.explicit_bounds)                                            # 실제로 쓰이는 구간 (설정값이 아니라 지표에서 읽음)
    assert bounds == sorted(set(bounds)), bounds
    assert {0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120} <= set(bounds), "예전 경계가 빠짐"
    assert dp.bucket_counts[-1] == 0 and bounds[-1] >= 240, "재시도까지 걸린 호출이 마지막 구간을 넘침"
    assert len({bisect_left(bounds, s) for s in (3.2, 4.8, 12.1, 16.9, 22.1, 28.4)}) == 6, bounds    # 서로 다른 구간에 들어감
    m.shutdown()


def test_llm_operation_hook():
    from summary import meeting_summary
    old_operation, old_usage = meeting_summary.OPERATION_HOOK, meeting_summary.USAGE_HOOK
    calls = []
    meeting_summary.OPERATION_HOOK = lambda *args: calls.append(args)
    meeting_summary.USAGE_HOOK = None
    try:
        assert meeting_summary._invoke_llm("gemini", "gemini-x", "live_summary", lambda: "ok") == "ok"

        def fail():
            raise TimeoutError("시험용 실패")

        try:
            meeting_summary._invoke_llm("openai", "gpt-x", "draft", fail)
            raise AssertionError("LLM 호출 예외를 숨김")
        except TimeoutError:
            pass
    finally:
        meeting_summary.OPERATION_HOOK, meeting_summary.USAGE_HOOK = old_operation, old_usage
    assert len(calls) == 2, calls
    assert calls[0][:3] == ("gemini", "gemini-x", "live_summary") and calls[0][3] >= 0 and calls[0][4] is None
    assert calls[1][:3] == ("openai", "gpt-x", "draft") and calls[1][3] >= 0 and calls[1][4] == "TimeoutError"


def test_api():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        print("  (fastapi 가 없어 HTTP 시험은 건너뜀: pip install -r requirements.txt)")
        return
    from . import main
    c = TestClient(main.app)
    assert c.get("/health").json() == {"status": "ok"}
    mid = "m_api"
    ev, bt = f"/internal/meetings/{mid}/events", f"/internal/meetings/{mid}/batches"
    assert c.post(ev, json={"meetingId": mid, "event": "start", "atMs": 0}).status_code == 200
    r = c.post(bt, json=dict(load("lines-batch-basic.json"), meetingId=mid))    # 1번이 아니라 7번이 먼저 옴
    assert r.status_code == 409 and r.json() == {"expectedBatch": 1}, r.text
    r = c.post(bt, json=empty_batch(mid, 1))
    assert r.status_code == 200 and r.json()["accepted"] is True and r.json()["batch"] == 1, r.text
    assert c.post(bt, json=empty_batch(mid, 1)).json()["result"] == "duplicate"
    r = c.post(bt, json={"meetingId": mid, "batch": "x", "lines": []})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "batch" in r.json()["detail"], r.text
    assert c.post(bt.replace(mid, "other"), json=empty_batch(mid, 2)).status_code == 400
    assert c.post(bt, content="not json", headers={"content-type": "application/json"}).json()["error"] == "INVALID_INPUT"
    assert c.get(f"/internal/meetings/{mid}/status").json()["lastBatch"] == 1
    assert c.get("/internal/meetings/none/status").status_code == 404
    main.registry.shutting_down = True                                           # 준비 안 됨 -> 503
    try:
        r = c.post(bt, json=empty_batch(mid, 2))
        assert r.status_code == 503 and r.json()["error"] == "NOT_READY", r.text
        assert c.get("/health").status_code == 200
    finally:
        main.registry.shutting_down = False
    main.metrics.record_token_usage("gemini", "gemini-x", "live_summary", 10, 2)
    main.metrics.record_operation("gemini", "gemini-x", "live_summary", 0.25, "TimeoutError")
    r = c.get("/metrics")
    assert r.status_code == 200 and "gen_ai_client_token_usage" in r.text, r.text[:300]
    assert "gen_ai_client_operation_duration" in r.text and 'ai_task="live_summary"' in r.text, r.text[:500]
    assert 'error_type="TimeoutError"' in r.text, r.text[:500]


def test_api_agenda():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "m_api_ag"
    ag, co = f"/internal/meetings/{mid}/agendas", f"/internal/meetings/{mid}/agenda-corrections"
    body = dict(load("agendas-put.json"), meetingId=mid)
    r = c.put(ag, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "version": 3}, r.text
    assert c.put(ag, json=body).json() == {"accepted": True, "result": "stale"}
    assert c.post(ag, json=body).status_code == 405                                       # 안건 목록은 PUT 만
    r = c.put(ag, json=dict(body, version=4, agendas=[body["agendas"][0], body["agendas"][0]]))
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "agendaId" in r.json()["detail"], r.text
    assert c.put(ag.replace(mid, "other"), json=body).status_code == 400                 # 주소와 본문의 meetingId 불일치
    assert c.put(ag, content="x", headers={"content-type": "application/json"}).json()["error"] == "INVALID_INPUT"
    r = c.post(co, json=dict(load("agenda-corrections-post.json"), meetingId=mid))
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": 2}, r.text
    assert c.post(co, json=dict(load("agenda-corrections-post.json"), meetingId=mid)).json()["result"] == "stale"
    r = c.post(co, json={"meetingId": mid, "corrections": [{"seq": 1, "rev": 1}]})
    assert r.status_code == 400 and "agendaId" in r.json()["detail"], r.text
    s = c.get(f"/internal/meetings/{mid}/status").json()["agendaClassification"]
    assert s["agendaVersion"] == 3 and s["agendas"] == 3 and s["locked"] == 2, s
    main.registry.shutting_down = True
    try:
        assert c.put(ag, json=dict(body, version=9)).status_code == 503
        assert c.post(co, json={"meetingId": mid, "corrections": []}).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


def test_agenda_summary_flow(cap):
    """안건 보드: 안건별 요약이 전체 상태로 가고, 고친 문장은 고정되며, 종료에서 마지막 상태를 보낸다 (AI-03)"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_sum"
    board_url = f"http://backend/internal/meetings/{mid}/agenda-board"
    boards = lambda: [p for u, p in sent if u == board_url]
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    ag = dict(load("agendas-put.json"), meetingId=mid)
    reg.receive_agendas(mid, ag)
    assert reg.wait_idle(mid) and pub.wait_idle()
    assert len(boards()) == 1 and all(a["summary"] == [] for a in boards()[0]["agendas"]), "목록을 받으면 빈 요약으로 한 번 보냄"
    assert [a["agendaId"] for a in boards()[0]["agendas"]] == ["a_101", "a_102", "a_103"]
    batches, total = agenda_batches(mid)
    edited = False
    for k, b in enumerate(batches, 1):
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
        pub.wait_idle()
        if k == 12 and not edited:                          # 요약이 하나 나온 뒤에 사람이 고친다
            first = boards()[-1]["agendas"][0]["summary"]
            assert first, "12번째 묶음까지 첫 안건의 요약이 나와야 함"
            r = reg.receive_summary_edits(mid, {"meetingId": mid, "edits": [
                {"agendaId": "a_101", "itemId": first[0]["id"], "action": "edit", "text": "사람이 쓴 요약 문장",
                 "evidenceSeqs": first[0]["evidenceSeqs"], "rev": 1}]})
            assert r == {"accepted": True, "result": "accepted", "applied": 1, "ignored": []}, r
            r = reg.receive_summary_edits(mid, {"meetingId": mid, "edits": [
                {"agendaId": "a_101", "itemId": first[0]["id"], "action": "edit", "text": "낡은 글", "evidenceSeqs": [1], "rev": 1},
                {"agendaId": "a_101", "itemId": "nope", "action": "confirm", "rev": 1}]})
            assert r == {"accepted": True, "result": "stale", "applied": 0,
                         "ignored": [{"itemId": first[0]["id"], "reason": "stale"}, {"itemId": "nope", "reason": "not_edited"}]}, r
            edited, edited_id = True, first[0]["id"]
            assert reg.wait_idle(mid) and pub.wait_idle()
            shown = boards()[-1]["agendas"][0]["summary"]            # 다음 묶음을 기다리지 않고 바로 반영된다
            assert any(x["id"] == edited_id and x["edited"] and x["text"] == "사람이 쓴 요약 문장" for x in shown), shown
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 360000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    bs = boards()
    assert len(bs) >= 3, f"안건 보드를 여러 번 보내야 함: {len(bs)}번"
    vs = [p["version"] for p in bs]
    assert vs == sorted(set(vs)) and vs[0] > 10 ** 12, vs
    assert all("meetingId" not in p and "final" not in p and p["offTopic"] is None for p in bs), "연동 API 초안 3.2에 없는 필드"
    from agenda_status import STATUSES
    assert all(len(p["agendas"]) == 3 and all(a["status"] in STATUSES and a["opinions"] == [] for a in p["agendas"]) for p in bs)
    assert all(set(a["statusReason"]) == {"text", "evidenceSeqs"} for p in bs for a in p["agendas"] if a["statusReason"])
    last = bs[-1]
    a1, a2, a3 = last["agendas"]
    assert a3["status"] == "NOT_STARTED" and a3["statusReason"] is None, a3        # 줄이 없는 안건
    assert a1["status"] in ("DECIDED", "DECISION_CHECK", "UNDECIDED") and a1["statusReason"]["evidenceSeqs"], a1   # 끝난 뒤에는 논의 중이 없다
    assert all(a["status"] != "DISCUSSING" for a in last["agendas"]), last
    assert a1["summary"] and a2["summary"] and a3["summary"] == [], last
    assert last["currentAgendaId"] == "a_102"
    mine = [x for x in a1["summary"] if x["id"] == edited_id]
    assert mine == [{"id": edited_id, "text": "사람이 쓴 요약 문장", "evidenceSeqs": mine[0]["evidenceSeqs"], "edited": True,
                     "needsCheck": False}], a1["summary"]
    assert all(x["evidenceSeqs"] and all(1 <= s <= total for s in x["evidenceSeqs"]) for a in last["agendas"] for x in a["summary"])
    assert all(max(x["evidenceSeqs"]) <= 60 for x in a1["summary"]), "앞 절반(배포 일정) 이야기에 뒷부분 줄이 근거로 들어감"
    assert min(x["evidenceSeqs"][0] for x in a2["summary"]) >= 46, "예산 이야기 안건에 앞부분 줄이 근거로 들어감"
    ids = [x["id"] for a in last["agendas"] for x in a["summary"]]
    assert len(ids) == len(set(ids))
    assert last["basedOnSeq"] >= total - 6, last["basedOnSeq"]
    st = reg.status(mid)["agendaSummary"]
    assert st["sentences"] == len(ids) and st["edited"] == 1 and st["halted"] is None and st["errors"] == 0, st
    dump = json.dumps(reg.status(mid), ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("배포 일정 이야기", "예산 한도 이야기", "사람이 쓴 요약 문장", "낡은 글", "QA 담당 정하기", "1차 배포 날짜"):
        assert secret not in dump, f"로그나 상태에 내용이 있음: {secret}"
    # 끝난 회의에는 더 받지 않는다. 형식이 틀리면 거절
    assert reg.receive_summary_edits(mid, {"meetingId": mid, "edits": []})["result"] == "ignored"
    for bad in ({"meetingId": mid}, {"meetingId": "other", "edits": []},
                {"meetingId": mid, "edits": [{"agendaId": "a_101", "itemId": "x", "action": "edit", "rev": 1}]}):
        try:
            reg.receive_summary_edits(mid, bad)
            raise SystemExit(f"잘못된 요청을 못 잡음: {bad}")
        except AdapterError:
            pass
    # 끈 상태(BACKEND_BASE_URL 없음): 요약은 하되 보내지 않는다
    off = Registry(cfg_from_env({}), publisher=Publisher(None))
    off.receive_agendas("y", dict(ag, meetingId="y"))
    off.receive_batch("y", empty_batch("y", 1))
    off.wait_idle("y")
    assert off.status("y")["publisher"]["enabled"] is False and off.status("y")["agendaSummary"]["errors"] == 0


def test_status_recheck_config():
    from .service import ConfigError, status_cfg_from_env
    assert status_cfg_from_env({}).recheck_decided is True and status_cfg_from_env({"AGENDA_STATUS_RECHECK_DECIDED": ""}).recheck_decided is True
    assert status_cfg_from_env({"AGENDA_STATUS_RECHECK_DECIDED": "1"}).recheck_decided is True
    assert status_cfg_from_env({"AGENDA_STATUS_RECHECK_DECIDED": " 0 "}).recheck_decided is False
    for bad in ("2", "true", "off"):
        try:
            status_cfg_from_env({"AGENDA_STATUS_RECHECK_DECIDED": bad})
        except ConfigError as e:
            assert "AGENDA_STATUS_RECHECK_DECIDED" in str(e)
        else:
            raise AssertionError(f"잘못된 값 {bad} 은 설정 오류여야 함")


def test_summary_config():
    from .service import summarize_cfg_from_env, opinion_cfg_from_env, todo_cfg_from_env
    d = summarize_cfg_from_env({})
    assert (d.provider, d.refresh_sec, d.max_calls, d.min_new_lines, d.max_sentences) == ("echo", 60, 300, 2, 3)
    c = summarize_cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "AGENDA_SUMMARY_REFRESH_SEC": "45",
                                "MAX_AGENDA_SUMMARY_CALLS_PER_MEETING": "99"})
    assert (c.provider, c.model, c.refresh_sec, c.max_calls) == ("gemini", "m", 45, 99)
    # 전체 묶음 구간 (SCRUM-508): 기본 300초, 0 은 나누지 않음, 정수가 아니거나 음수면 설정 오류
    assert d.unassigned_segment_sec == 300 and summarize_cfg_from_env({"AGENDA_UNASSIGNED_SEGMENT_SEC": "0"}).unassigned_segment_sec == 0
    assert summarize_cfg_from_env({"AGENDA_UNASSIGNED_SEGMENT_SEC": " 180 "}).unassigned_segment_sec == 180
    for bad in ("x", "-1", "1.5"):
        try:
            summarize_cfg_from_env({"AGENDA_UNASSIGNED_SEGMENT_SEC": bad})
            raise SystemExit(f"잘못된 구간 설정을 못 잡음: {bad}")
        except ConfigError:
            pass
    # 구간마다 문장 수: 기본 1, 0 이하나 정수가 아니면 설정 오류
    assert d.unassigned_segment_sentences == 1
    assert summarize_cfg_from_env({"AGENDA_UNASSIGNED_SEGMENT_SENTENCES": " 2 "}).unassigned_segment_sentences == 2
    for bad in ("x", "0", "-1", "1.5"):
        try:
            summarize_cfg_from_env({"AGENDA_UNASSIGNED_SEGMENT_SENTENCES": bad})
            raise SystemExit(f"잘못된 구간 문장 수 설정을 못 잡음: {bad}")
        except ConfigError:
            pass
    # 프롬프트 버전: 기본 v1(안 넣거나 비워도), v1~v8 허용, 앞뒤 공백 무시, 그 밖의 값은 시작할 때 설정 오류
    assert d.prompt_version == "v1" and summarize_cfg_from_env({"AGENDA_SUMMARY_PROMPT": ""}).prompt_version == "v1"
    assert summarize_cfg_from_env({"AGENDA_SUMMARY_PROMPT": "  "}).prompt_version == "v1"
    for v in ("v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8"):
        assert summarize_cfg_from_env({"AGENDA_SUMMARY_PROMPT": v}).prompt_version == v
    assert summarize_cfg_from_env({"AGENDA_SUMMARY_PROMPT": " v7 "}).prompt_version == "v7"
    # 의견·할 일 프롬프트 버전: 기본 v1(안 넣거나 비워도), v1~v3 허용, 앞뒤 공백 무시, 그 밖의 값은 시작할 때 설정 오류
    for fn, key in ((opinion_cfg_from_env, "AGENDA_OPINION_PROMPT"), (todo_cfg_from_env, "AGENDA_TODO_PROMPT")):
        assert fn({}).prompt_version == "v1" and fn({key: ""}).prompt_version == "v1" and fn({key: "  "}).prompt_version == "v1"
        assert fn({key: "v1"}).prompt_version == "v1" and fn({key: "v2"}).prompt_version == "v2" and fn({key: " v2 "}).prompt_version == "v2"
        assert fn({key: "v3"}).prompt_version == "v3"
        for bad in ("v0", "v4", "2", "V2", "latest"):
            try:
                fn({key: bad})
                raise SystemExit(f"잘못된 {key} 를 못 잡음: {bad}")
            except ConfigError:
                pass
    assert opinion_cfg_from_env({"AGENDA_TODO_PROMPT": "v2"}).prompt_version == "v1", "의견 설정은 할 일 변수를 읽지 않는다"
    assert todo_cfg_from_env({"AGENDA_OPINION_PROMPT": "v2"}).prompt_version == "v1", "할 일 설정은 의견 변수를 읽지 않는다"
    for bad in ("v0", "v9", "7", "V8", "latest"):
        try:
            summarize_cfg_from_env({"AGENDA_SUMMARY_PROMPT": bad})
            raise SystemExit(f"잘못된 프롬프트 버전을 못 잡음: {bad}")
        except ConfigError:
            pass
    # 회의 중 주기 요약 프롬프트 버전: 기본 v1, v2 허용, 공백 무시, 그 밖의 값은 설정 오류
    assert cfg_from_env({}).prompt_version == "v1" and cfg_from_env({"LIVE_SUMMARY_PROMPT": " "}).prompt_version == "v1"
    assert cfg_from_env({"LIVE_SUMMARY_PROMPT": " v2 "}).prompt_version == "v2" and cfg_from_env({"LIVE_SUMMARY_PROMPT": "v1"}).prompt_version == "v1"
    for bad in ("v0", "v3", "2", "V2", "latest"):
        try:
            cfg_from_env({"LIVE_SUMMARY_PROMPT": bad})
            raise SystemExit(f"잘못된 주기 요약 프롬프트 버전을 못 잡음: {bad}")
        except ConfigError:
            pass
    for key in ("AGENDA_SUMMARY_REFRESH_SEC", "MAX_AGENDA_SUMMARY_CALLS_PER_MEETING"):
        try:
            summarize_cfg_from_env({key: "x"})
            raise SystemExit(f"잘못된 설정을 못 잡음: {key}")
        except ConfigError:
            pass


def test_agenda_summary_end():
    """회의가 끝나면 기다리던 마지막 줄까지 요약해 마지막 상태를 보낸다"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = "m_end"
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(mid, dict(load("agendas-put.json"), meetingId=mid))
    line = {"seq": 1, "startMs": 0, "endMs": 3500, "text": "배포 일정 이야기 0번", "kind": None, "lowConfidence": False,
            "recovered": False, "manual": False}
    reg.receive_batch(mid, {"meetingId": mid, "batch": 1, "lines": [line], "edits": []})
    assert reg.wait_idle(mid) and pub.wait_idle()
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    assert all(a["summary"] == [] for a in boards()[-1]["agendas"]), "줄이 1개이고 30초가 안 지났으면 아직 요약하지 않음"
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 5000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    first = boards()[-1]["agendas"][0]["summary"]
    assert len(first) == 1 and first[0]["evidenceSeqs"] == [1], boards()[-1]


def test_agenda_summary_isolated():
    """요약 단계가 실패해도 분류는 계속되고, 분류가 실패해도 요약 단계는 돈다"""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)

    def boom(user):
        raise RuntimeError("summary down")
    reg = Registry(cfg_from_env({}), publisher=pub, summarize_llm=boom)
    mid = "m_iso"
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(mid, dict(load("agendas-put.json"), meetingId=mid))
    batches, total = agenda_batches(mid, minutes=3)
    for b in batches:
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 180000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    cls = [p for u, p in sent if u.endswith("/agenda-classification")]
    assert sorted(x["seq"] for p in cls for x in p["lines"]) == list(range(1, total + 1)), "요약이 막혀도 분류는 끝까지 가야 함"
    st = reg.status(mid)
    assert st["agendaSummary"]["halted"] == "연속 실패" and st["agendaSummary"]["errors"] == 3 and st["errors"] == 0, st
    assert all(a["summary"] == [] for u, p in sent if u.endswith("/agenda-board") for a in p["agendas"])
    # 분류 단계가 예외를 내도 요약 단계는 돈다 (분류는 마쳤지만 그 뒤에서 예외가 난 경우)
    reg3 = Registry(cfg_from_env({}), publisher=pub)
    m3 = reg3._get("w")
    real = m3.classifier.process

    def label_then_fail(final=False):
        real(final=final)
        raise RuntimeError("classify tail failed")
    m3.classifier.process = label_then_fail
    reg3.receive_agendas("w", dict(load("agendas-put.json"), meetingId="w"))
    for b in agenda_batches("w", minutes=2)[0]:
        reg3.receive_batch("w", b)
    assert reg3.wait_idle("w") and pub.wait_idle()
    wb = [p for u, p in sent if u.endswith("/meetings/w/agenda-board")]
    assert wb and any(a["summary"] for a in wb[-1]["agendas"]), "분류 단계 예외 때문에 요약 단계가 멈춤"
    # 요약 쪽이 예외를 내도 일꾼은 계속 돈다
    reg2 = Registry(cfg_from_env({}), publisher=pub)
    m = reg2._get("z")
    m.agenda_summarizer.process = lambda final=False: 1 / 0
    reg2.receive_agendas("z", dict(load("agendas-put.json"), meetingId="z"))
    for b in agenda_batches("z", minutes=1)[0]:
        reg2.receive_batch("z", b)
    assert reg2.wait_idle("z") and reg2.status("z")["errors"] >= 1 and reg2.status("z")["agendaClassification"]["classified"] > 0


def test_publisher_board():
    """안건 보드: 가장 큰 version 하나만 남기고, 실패하면 보관했다가 다음에 최신으로 보내고, 1초 간격을 지킨다"""
    sent, fail = [], [True]

    def sender(u, p):
        sent.append((u, p["version"]))
        return (False, True, 503) if fail[0] else (True, False, 204)
    pub = Publisher("http://backend", sender=sender, sleep=lambda s: None, board_interval=0)
    pub.submit("m", {"version": 5, "agendas": []}, kind="agenda_board")
    assert pub.wait_idle()
    assert [v for _, v in sent] == [5, 5, 5, 5] and sent[0][0] == "http://backend/internal/meetings/m/agenda-board"
    assert pub.stats["failed"] == 1 and ("m", "agenda_board") in pub.carry
    fail[0] = False
    sent.clear()
    pub.submit("m", {"version": 4, "agendas": []}, kind="agenda_board")        # 보관한 것보다 작은 version 은 이기지 못한다
    assert pub.wait_idle() and [v for _, v in sent] == [5], sent
    sent.clear()
    pub.submit("m", {"version": 9, "agendas": []}, kind="agenda_board")
    assert pub.wait_idle() and [v for _, v in sent] == [9]
    # 간격: 같은 회의의 보드는 interval 보다 가깝게 보내지 않는다 (가짜 시계)
    now, sent2 = [100.0], []
    pub2 = Publisher("http://backend", sender=lambda u, p: (sent2.append((now[0], p["version"])) or (True, False, 204)),
                     board_interval=1.0, clock=lambda: now[0])
    pub2.submit("m", {"version": 1, "agendas": []}, kind="agenda_board")
    assert pub2.wait_idle() and sent2 == [(100.0, 1)]
    pub2.submit("m", {"version": 2, "agendas": []}, kind="agenda_board")
    pub2.submit("m", {"version": 3, "agendas": []}, kind="agenda_board")
    assert not pub2.wait_idle(0.3), "간격이 지나기 전에 보냄"
    assert pub2.info()["sent"] == 1
    now[0] = 101.5
    assert pub2.wait_idle(3.0) and sent2[-1] == (101.5, 3) and len(sent2) == 2, sent2          # 기다리는 사이 쌓인 것은 최신 하나만
    pub2.submit("other", {"version": 1, "agendas": []}, kind="agenda_board")          # 다른 회의는 기다리지 않는다
    assert pub2.wait_idle(3.0) and sent2[-1] == (101.5, 1)


def test_numeric_meeting_id():
    """meetingId 가 숫자로 와도 받는다 (연동 API 초안의 공통 규칙). 주소는 문자열이므로 같은 값인지 비교하고,
    백엔드로 돌려보내는 본문에는 받은 타입 그대로 쓴다."""
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)))
    reg = Registry(cfg_from_env({}), publisher=pub)
    mid = 31
    path = str(mid)                                                          # 주소의 {meetingId}
    assert reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})["result"] == "accepted"
    ag = dict(load("agendas-put.json"), meetingId=mid)
    assert reg.receive_agendas(path, ag)["result"] == "accepted"
    batches, _ = agenda_batches(mid, minutes=2)
    for b in batches:
        assert reg.receive_batch(path, b)["result"] == "accepted"
        assert reg.wait_idle(path)
    assert reg.receive_corrections(path, {"meetingId": mid, "corrections": [{"seq": 5, "agendaId": "a_102", "rev": 1}]})["result"] == "accepted"
    assert reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 120000})["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    assert path in reg.meetings and len(reg.meetings) == 1, "숫자와 문자열이 다른 회의로 갈라짐"
    kinds = {u.rsplit("/", 1)[1] for u, _ in sent}
    assert kinds == {"live-summary", "agenda-classification", "agenda-board"}, kinds
    assert all("/internal/meetings/31/" in u for u, _ in sent), [u for u, _ in sent]
    assert all(p["meetingId"] == 31 and isinstance(p["meetingId"], int) for u, p in sent if not u.endswith("/agenda-board")), \
        "받은 타입 그대로 돌려주지 않음"
    assert reg.status(path)["meetingId"] in (31, "31")
    # 같은 회의를 문자열로 보내도 같은 회의로 본다. 주소와 값이 다르면 거절한다
    assert reg.receive_event(path, {"meetingId": "31", "event": "start", "atMs": 0})["result"] == "duplicate"
    for bad_path, bad_body in (("32", {"meetingId": 31, "event": "pause", "atMs": 5}),
                               ("31", {"meetingId": 32, "event": "pause", "atMs": 5}),
                               ("31", {"meetingId": True, "event": "pause", "atMs": 5}),
                               ("31", {"meetingId": 31.0, "event": "pause", "atMs": 5})):
        try:
            reg.receive_event(bad_path, bad_body)
            raise SystemExit(f"잘못된 meetingId 를 받아 버림: {bad_path} {bad_body}")
        except AdapterError:
            pass
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    r = c.post("/internal/meetings/77/events", json={"meetingId": 77, "event": "start", "atMs": 0})
    assert r.status_code == 200 and r.json()["accepted"] is True, r.text
    assert c.post("/internal/meetings/77/events", json={"meetingId": 78, "event": "pause", "atMs": 1}).status_code == 400
    assert c.put("/internal/meetings/77/agendas", json={"meetingId": 77, "version": 1, "agendas": []}).status_code == 200


def test_api_summary_edits():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "31"
    url = f"/internal/meetings/{mid}/agenda-summary-edits"
    body = load("agenda-summary-edits-post.json")
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": 2, "ignored": []}, r.text   # edit 뒤에 confirm
    r = c.post(url, json=body)
    assert r.json() == {"accepted": True, "result": "stale", "applied": 0,
                        "ignored": [{"itemId": "k3f9a1-2", "reason": "stale"}, {"itemId": "k3f9a1-2", "reason": "stale"}]}, r.text
    assert c.put(url, json=body).status_code == 405                                      # 고친 요약은 POST 만
    r = c.post(url, json={"meetingId": 31, "edits": [{"agendaId": 101, "itemId": "x", "action": "edit", "rev": 1}]})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "text" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "32"), json=body).status_code == 400                  # 주소와 본문의 meetingId 불일치
    s = c.get(f"/internal/meetings/{mid}/status").json()["agendaSummary"]
    assert s["edited"] == 1 and s["halted"] is None, s
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


ITEM_LINES = ["배포는 목요일로 하죠", "배포 테스트 일정 때문에 어려워요", "배포 목요일은 부담이에요", "배포 금요일은 어때요",
              "배포 철수가 점검표 수요일까지 공유할게요", "배포 체크리스트는 제가 할게요", "배포 영수가 사용량 확인하겠습니다"]


def item_batches(mid, extra=0):
    """의견 4종류와 할 일 3개가 나오는 7줄을 3개 묶음으로 보내고, 뒤에 2줄짜리 묶음을 extra 개 더 붙인다. 모두 첫 안건(배포) 이야기."""
    def line(seq, text):
        return {"seq": seq, "startMs": (seq - 1) * 4000, "endMs": (seq - 1) * 4000 + 3500, "text": text,
                "kind": None, "lowConfidence": False, "recovered": False, "manual": False}
    rows = [line(i + 1, t) for i, t in enumerate(ITEM_LINES)]
    groups = [rows[0:3], rows[3:5], rows[5:7]]
    seq = len(rows)
    for k in range(extra):
        groups.append([line(seq + 1, f"배포 계속 이야기 {k}번"), line(seq + 2, f"배포 계속 이야기 {k}번 더")])
        seq += 2
    return [{"meetingId": mid, "batch": n, "lines": g, "edits": []} for n, g in enumerate(groups, 1)]


def test_item_cfg():
    from .service import opinion_cfg_from_env, todo_cfg_from_env
    d = opinion_cfg_from_env({})
    assert (d.provider, d.refresh_sec, d.min_lines, d.max_calls, d.min_new_lines, d.max_items) == ("echo", 60, 4, 300, 4, 8)
    c = opinion_cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "AGENDA_OPINION_REFRESH_SEC": "45",
                              "AGENDA_OPINION_MIN_LINES": "6", "MAX_AGENDA_OPINION_CALLS_PER_MEETING": "99"})
    assert (c.provider, c.model, c.refresh_sec, c.min_lines, c.max_calls) == ("gemini", "m", 45, 6, 99)
    for key in ("AGENDA_OPINION_REFRESH_SEC", "AGENDA_OPINION_MIN_LINES", "MAX_AGENDA_OPINION_CALLS_PER_MEETING"):
        try:
            opinion_cfg_from_env({key: "x"})
            raise SystemExit(f"잘못된 설정을 못 잡음: {key}")
        except ConfigError:
            pass
    d = todo_cfg_from_env({})
    assert (d.provider, d.refresh_sec, d.min_lines, d.max_calls, d.min_new_lines, d.max_items) == ("echo", 60, 1, 300, 4, 20)
    c = todo_cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "AGENDA_TODO_REFRESH_SEC": "45",
                           "MAX_AGENDA_TODO_CALLS_PER_MEETING": "99"})
    assert (c.provider, c.model, c.refresh_sec, c.max_calls) == ("gemini", "m", 45, 99)
    for key in ("AGENDA_TODO_REFRESH_SEC", "MAX_AGENDA_TODO_CALLS_PER_MEETING"):
        try:
            todo_cfg_from_env({key: "x"})
            raise SystemExit(f"잘못된 설정을 못 잡음: {key}")
        except ConfigError:
            pass


def test_agenda_items_flow(cap):
    """안건 보드에 의견과 할 일이 담기고, 고친 항목은 고정되며, 참석자 명단이 바뀌면 모델 없이 이름을 다시 맞춘다 (AI-05)"""
    from agenda_classifier import ClassifyCfg
    from agenda_opinions import OpinionCfg
    from agenda_todos import TodoCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0),
                   opinion_cfg=OpinionCfg(min_new_lines=2), todo_cfg=TodoCfg(min_new_lines=2))   # 묶음마다 바로 분류하고 새 줄 2개면 바로 처리한다
    mid, path = 31, "31"
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    ag = dict(load("agendas-with-attendees-put.json"), meetingId=mid)
    assert reg.receive_agendas(path, ag) == {"accepted": True, "result": "accepted", "version": 4}
    assert reg.wait_idle(path) and pub.wait_idle()
    assert all(a["opinions"] == [] and a["todos"] == [] for a in boards()[0]["agendas"]), "목록만 받았을 때는 빈 배열"
    assert reg.status(path)["agendaTodos"]["roster"] == 2
    for b in item_batches(mid):
        reg.receive_batch(path, b)
        assert reg.wait_idle(path) and pub.wait_idle()
    last = boards()[-1]
    a1 = last["agendas"][0]
    assert a1["agendaId"] == 101 and all(a["todos"] == [] and a["opinions"] == [] for a in last["agendas"][1:])
    assert [x["kind"] for x in a1["opinions"]] == ["OPINION", "EVIDENCE", "CONCERN", "QUESTION"], a1["opinions"]
    assert [x["evidenceSeqs"] for x in a1["opinions"]] == [[1], [2], [3], [4]]
    todos = a1["todos"]
    assert [(t["assigneeName"], t["assigneeStatus"], t["assigneeUserId"], t["dueText"], t["unclear"]) for t in todos] == [
        ("철수", "MATCHED", 7, "수요일까지", False), (None, "UNASSIGNED", None, None, False),
        ("영수", "NOT_IN_ROSTER", None, None, False)], todos
    assert [t["evidenceSeqs"] for t in todos] == [[5], [6], [7]]
    assert all(set(t) == {"id", "task", "assigneeName", "assigneeStatus", "assigneeUserId", "dueText", "evidenceSeqs", "edited",
                          "needsCheck", "unclear"} for t in todos)
    assert last["basedOnSeq"] >= 7
    ids = [x["id"] for x in a1["opinions"]] + [t["id"] for t in todos]
    assert len(ids) == len(set(ids))
    json.dumps(last)

    # 사람이 고친 의견과 할 일: 바로 반영되고 고친 항목이 맨 앞에 온다
    op_id, td_id = a1["opinions"][1]["id"], todos[1]["id"]
    r = reg.receive_item_edits(path, {"meetingId": mid, "edits": [
        {"agendaId": 101, "target": "opinion", "itemId": op_id, "action": "edit", "text": "사람이 쓴 근거", "kind": "EVIDENCE",
         "evidenceSeqs": [2], "rev": 1},
        {"agendaId": 101, "target": "todo", "itemId": td_id, "action": "edit", "task": "체크리스트 작성", "assigneeName": "영희",
         "dueText": "금요일까지", "evidenceSeqs": [6], "rev": 1}]})
    assert r == {"accepted": True, "result": "accepted", "applied": 2, "ignored": []}, r
    r = reg.receive_item_edits(path, {"meetingId": mid, "edits": [
        {"agendaId": 101, "target": "todo", "itemId": td_id, "action": "edit", "task": "낡은 글", "evidenceSeqs": [6], "rev": 1},
        {"agendaId": 101, "target": "opinion", "itemId": "nope", "action": "confirm", "rev": 1}]})
    assert r == {"accepted": True, "result": "stale", "applied": 0,
                 "ignored": [{"itemId": "nope", "reason": "not_edited"}, {"itemId": td_id, "reason": "stale"}]}, r
    assert reg.wait_idle(path) and pub.wait_idle()
    a1 = boards()[-1]["agendas"][0]
    assert a1["opinions"][0] == {"id": op_id, "text": "사람이 쓴 근거", "kind": "EVIDENCE", "evidenceSeqs": [2], "edited": True,
                                 "needsCheck": False}, a1["opinions"]
    t0 = a1["todos"][0]
    assert t0["id"] == td_id and t0["edited"] is True and (t0["assigneeName"], t0["assigneeStatus"], t0["assigneeUserId"], t0["dueText"]) == \
        ("영희", "MATCHED", 8, "금요일까지"), t0
    assert any(t["assigneeName"] == "철수" and t["assigneeStatus"] == "MATCHED" and not t["edited"] for t in a1["todos"])

    # 참석자 명단이 바뀌면 모델을 부르지 않고 이름을 다시 맞춘다. 같은 version 이면 명단도 무시한다
    calls = reg.status(path)["agendaTodos"]["calls"]
    assert reg.receive_agendas(path, dict(ag, version=4, attendees=[]))["result"] == "stale"
    assert reg.status(path)["agendaTodos"]["roster"] == 2, "낡은 version 의 명단을 받아 버림"
    roster2 = ag["attendees"] + [{"userId": 9, "name": "박영수"}]
    assert reg.receive_agendas(path, dict(ag, version=5, attendees=roster2))["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    a1 = boards()[-1]["agendas"][0]
    assert any(t["assigneeName"] == "영수" and t["assigneeStatus"] == "MATCHED" and t["assigneeUserId"] == 9 for t in a1["todos"]), a1["todos"]
    assert reg.status(path)["agendaTodos"]["calls"] == calls, "명단이 바뀌었다고 모델을 부름"
    assert reg.receive_agendas(path, dict(ag, version=6, attendees=None))["result"] == "accepted"      # 필드가 비어 있으면 이전 명단을 둔다
    assert reg.status(path)["agendaTodos"]["roster"] == 3
    assert reg.receive_agendas(path, dict(ag, version=7, attendees=[]))["result"] == "accepted"        # 빈 배열은 명단이 비었다는 뜻
    assert reg.wait_idle(path) and pub.wait_idle()
    a1 = boards()[-1]["agendas"][0]
    assert reg.status(path)["agendaTodos"]["roster"] == 0
    assert all(t["assigneeStatus"] in (None, "UNASSIGNED") for t in a1["todos"]), "명단이 비면 이름을 맞추지 않는다"
    reg.receive_agendas(path, dict(ag, version=8))
    # 끝나면 마지막 상태를 보내고, 끝난 회의에는 더 받지 않는다
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 60000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards()[-1]["agendas"][0]["opinions"][0]["edited"] is True
    assert reg.receive_item_edits(path, {"meetingId": mid, "edits": []})["result"] == "ignored"
    st = reg.status(path)
    assert st["agendaOpinions"]["items"] >= 5 and st["agendaOpinions"]["edited"] == 1 and st["agendaOpinions"]["halted"] is None, st
    assert st["agendaTodos"]["edited"] == 1 and st["agendaTodos"]["halted"] is None and st["errors"] == 0, st
    dump = json.dumps(st, ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("철수", "영희", "영수", "점검표", "체크리스트", "사용량", "사람이 쓴 근거", "목요일로 하죠", "배포 일정"):
        assert secret not in dump, f"로그나 상태에 내용이 있음: {secret}"
    # 잘못된 요청은 거절
    reg2 = Registry(cfg_from_env({}))
    bad_edit = {"agendaId": 101, "target": "opinion", "itemId": "x", "action": "edit", "text": "글", "kind": "OPINION", "evidenceSeqs": [1], "rev": 1}
    for bad in ({"meetingId": "m"}, {"meetingId": "other", "edits": []},
                {"meetingId": "m", "edits": [dict(bad_edit, target="summary")]},
                {"meetingId": "m", "edits": [dict(bad_edit, kind="MAYBE")]},
                {"meetingId": "m", "edits": [{k: v for k, v in bad_edit.items() if k != "text"}]}):
        try:
            reg2.receive_item_edits("m", bad)
            raise SystemExit(f"잘못된 요청을 못 잡음: {bad}")
        except AdapterError:
            pass
    try:
        reg2.receive_agendas("m", {"meetingId": "m", "version": 1, "agendas": [], "attendees": [{"userId": 1}]})
        raise SystemExit("잘못된 참석자 명단을 못 잡음")
    except AdapterError:
        pass


def test_agenda_items_isolated():
    """의견이 멈춰도 할 일과 보드 전송은 계속되고, 할 일이 멈춰도 의견은 계속된다. 한 단계가 예외를 내도 다른 단계는 돈다"""
    from agenda_classifier import ClassifyCfg
    from agenda_opinions import OpinionCfg
    from agenda_todos import TodoCfg
    fast = ClassifyCfg(refresh_sec=0)                       # 묶음마다 바로 분류한다

    def run(mid, **kw):
        sent = []
        pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
        reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=fast, opinion_cfg=OpinionCfg(min_new_lines=2), todo_cfg=TodoCfg(min_new_lines=2), **kw)
        reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
        reg.receive_agendas(mid, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
        for b in item_batches(mid, extra=3):
            reg.receive_batch(mid, b)
            reg.wait_idle(mid)
        reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 90000})
        assert reg.wait_idle(mid) and pub.wait_idle()
        return reg, [p for u, p in sent if u.endswith("/agenda-board")]

    def boom(user):
        raise RuntimeError("model down")
    reg, bs = run("m_i1", opinion_llm=boom)
    st = reg.status("m_i1")
    assert st["agendaOpinions"]["halted"] == "연속 실패" and st["agendaOpinions"]["calls"] == 3 and st["agendaOpinions"]["errors"] == 3, st
    assert st["agendaTodos"]["halted"] is None and st["errors"] == 0, st
    a1 = bs[-1]["agendas"][0]
    assert a1["opinions"] == [] and len(a1["todos"]) == 3, a1
    reg, bs = run("m_i2", todo_llm=boom)
    st = reg.status("m_i2")
    assert st["agendaTodos"]["halted"] == "연속 실패" and st["agendaOpinions"]["halted"] is None and st["errors"] == 0, st
    a1 = bs[-1]["agendas"][0]
    assert a1["todos"] == [] and [x["kind"] for x in a1["opinions"]] == ["OPINION", "EVIDENCE", "CONCERN", "QUESTION"], a1
    assert reg.status("m_i2")["agendaClassification"]["classified"] > 0, "분류와 요약은 계속된다"
    # 단계 하나가 예외를 내도 일꾼은 계속 돌고, 다른 단계와 보드 전송은 계속된다
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=fast, opinion_cfg=OpinionCfg(min_new_lines=2), todo_cfg=TodoCfg(min_new_lines=2))
    m = reg._get("m_i3")
    m.opinions.process = lambda final=False: 1 / 0
    reg.receive_agendas("m_i3", dict(load("agendas-with-attendees-put.json"), meetingId="m_i3"))
    for b in item_batches("m_i3"):
        reg.receive_batch("m_i3", b)
        reg.wait_idle("m_i3")
    assert reg.wait_idle("m_i3") and pub.wait_idle()
    assert reg.status("m_i3")["errors"] >= 1
    last = [p for u, p in sent if u.endswith("/agenda-board")][-1]["agendas"][0]
    assert len(last["todos"]) == 3 and last["opinions"] == [], "의견 단계 예외 때문에 할 일이나 보드 전송이 멈춤"
    # 보드에 담을 값을 읽다가 예외가 나도 보드는 전송한다 (그 칸만 빈 배열)
    m.opinions.board_items = lambda: 1 / 0
    n = len([1 for u, p in sent if u.endswith("/agenda-board")])
    reg.receive_batch("m_i3", {"meetingId": "m_i3", "batch": 4, "lines": [
        {"seq": 50, "startMs": 400000, "endMs": 403500, "text": "배포 지민이 내일까지 확인하겠습니다", "kind": None, "lowConfidence": False,
         "recovered": False, "manual": False},
        {"seq": 51, "startMs": 404000, "endMs": 407500, "text": "배포 계속 이야기", "kind": None, "lowConfidence": False,
         "recovered": False, "manual": False}], "edits": []})
    assert reg.wait_idle("m_i3") and pub.wait_idle()
    after = [p for u, p in sent if u.endswith("/agenda-board")]
    assert len(after) > n and len(after[-1]["agendas"][0]["todos"]) == 4 and after[-1]["agendas"][0]["opinions"] == []


def test_api_item_edits():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "41"
    url = f"/internal/meetings/{mid}/agenda-item-edits"
    body = dict(load("agenda-item-edits-post.json"), meetingId=41)
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": 3, "ignored": []}, r.text
    r = c.post(url, json=body)
    assert r.json() == {"accepted": True, "result": "stale", "applied": 0,
                        "ignored": [{"itemId": "k3f9a1-8", "reason": "stale"}, {"itemId": "k3f9a1-8", "reason": "stale"},
                                    {"itemId": "k3f9a1-11", "reason": "stale"}]}, r.text
    assert c.put(url, json=body).status_code == 405                                      # 고친 항목은 POST 만
    r = c.post(url, json={"meetingId": 41, "edits": [{"agendaId": 101, "target": "opinion", "itemId": "x", "action": "edit", "rev": 1}]})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "evidenceSeqs" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "42"), json=body).status_code == 400                  # 주소와 본문의 meetingId 불일치
    s = c.get(f"/internal/meetings/{mid}/status").json()
    assert s["agendaOpinions"]["edited"] == 1 and s["agendaTodos"]["edited"] == 1 and s["agendaOpinions"]["halted"] is None, s
    # 안건 목록에 참석자 명단을 실어 보낸다
    agendas = dict(load("agendas-with-attendees-put.json"), meetingId=41)
    r = c.put(f"/internal/meetings/{mid}/agendas", json=agendas)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "version": 4}, r.text
    assert c.get(f"/internal/meetings/{mid}/status").json()["agendaTodos"]["roster"] == 2
    r = c.put(f"/internal/meetings/{mid}/agendas", json=dict(agendas, version=5, attendees=[{"userId": 1, "name": ""}]))
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "name" in r.json()["detail"], r.text
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False

def offtopic_batches(mid, first_seq, count):
    """10초짜리 잡담 줄 count 개를 3줄씩 묶음으로 만든다. 등록된 안건과 겹치는 단어가 없다. 반환: (묶음 목록, 다음 seq)."""
    rows = [{"seq": first_seq + k, "startMs": (first_seq + k - 1) * 10000, "endMs": (first_seq + k) * 10000, "text": f"점심 뭐 먹을까요 {first_seq + k}번",
             "kind": None, "lowConfidence": False, "recovered": False, "manual": False} for k in range(count)]
    return [rows[i:i + 3] for i in range(0, len(rows), 3)], first_seq + count


def test_offtopic_cfg():
    from .service import offtopic_cfg_from_env
    d = offtopic_cfg_from_env({})
    assert (d.provider, d.threshold_sec, d.long_sec, d.max_calls) == ("echo", 60, 180, 20)
    c = offtopic_cfg_from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "m", "AGENDA_OFFTOPIC_SEC": "120", "AGENDA_OFFTOPIC_LONG_SEC": "60",
                               "MAX_AGENDA_OFFTOPIC_CALLS_PER_MEETING": "5"})
    assert (c.provider, c.model, c.threshold_sec, c.long_sec, c.max_calls) == ("gemini", "m", 120, 60, 5)
    for key in ("AGENDA_OFFTOPIC_SEC", "AGENDA_OFFTOPIC_LONG_SEC", "MAX_AGENDA_OFFTOPIC_CALLS_PER_MEETING"):
        for bad in ("x", "0", "-5"):
            try:
                offtopic_cfg_from_env({key: bad})
                raise SystemExit(f"잘못된 설정을 못 잡음: {key}={bad}")
            except ConfigError:
                pass


def test_agenda_offtopic_flow(cap):
    """해당 없음이 1분 이어지면 새 안건 제안이 보드에 담기고, 무시하면 거두었다가 무시한 뒤 3분 지나 다시 알리고, 회의가 끝나면 거둔다 (AI-06)"""
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0))
    mid, path = 51, "51"
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards()[0]["offTopic"] is None
    state = {"seq": 1, "batch": 0}

    def feed(count):
        groups, state["seq"] = offtopic_batches(mid, state["seq"], count)
        for g in groups:
            state["batch"] += 1
            reg.receive_batch(path, {"meetingId": mid, "batch": state["batch"], "lines": g, "edits": []})
            assert reg.wait_idle(path) and pub.wait_idle()

    feed(5)                                                               # 50초: 아직 제안하지 않는다
    assert all(b["offTopic"] is None for b in boards())
    feed(1)                                                               # 60초
    b = boards()[-1]
    ot = b["offTopic"]
    assert ot and ot["stage"] == "SUGGEST" and ot["suggestedTitle"] == "기타 논의" and ot["evidenceSeqs"] == [1], b
    assert set(ot) == {"stage", "detectedAt", "detectedAtMs", "suggestedTitle", "evidenceSeqs"}
    assert reg.status(path)["agendaOffTopic"]["calls"] == 1
    n_boards = len(boards())
    feed(3)                                                               # 구간이 길어져도 제목을 다시 만들지 않고 보드도 다시 보내지 않는다
    assert len(boards()) == n_boards and reg.status(path)["agendaOffTopic"]["calls"] == 1
    assert all(a["status"] in ("NOT_STARTED", "DISCUSSING", "UNDECIDED") for a in boards()[-1]["agendas"])

    # 무시: 다음 주기에 offTopic 이 null 로 바뀐 보드가 나간다
    assert reg.receive_offtopic_action(path, {"meetingId": mid, "action": "dismiss", "rev": 1}) == {
        "accepted": True, "result": "accepted", "applied": True}
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards()[-1]["offTopic"] is None and len(boards()) == n_boards + 1
    assert reg.receive_offtopic_action(path, {"meetingId": mid, "action": "dismiss", "rev": 1})["result"] == "stale"
    feed(15)                                                              # 무시한 뒤 150초
    assert boards()[-1]["offTopic"] is None
    feed(3)                                                               # 180초: 지금 다른 이야기를 하고 있다
    ot = boards()[-1]["offTopic"]
    assert ot and ot["stage"] == "LONG" and ot["suggestedTitle"] == "기타 논의", ot
    assert reg.status(path)["agendaOffTopic"]["calls"] == 1 and reg.status(path)["agendaOffTopic"]["stage"] == "LONG"

    # 끝나면 거둔다. 끝난 회의에는 더 받지 않는다
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 600000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards()[-1]["offTopic"] is None
    assert reg.receive_offtopic_action(path, {"meetingId": mid, "action": "dismiss", "rev": 9})["result"] == "ignored"
    st = reg.status(path)
    assert st["errors"] == 0 and st["agendaOffTopic"]["halted"] is None and st["agendaOffTopic"]["suggested"] == 1, st
    dump = json.dumps(st, ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("점심", "기타 논의", "배포 일정"):
        assert secret not in dump, f"로그나 상태에 내용이 있음: {secret}"
    # 잘못된 요청은 거절
    reg2 = Registry(cfg_from_env({}))
    for bad in ({"meetingId": "m"}, {"meetingId": "other", "action": "dismiss", "rev": 1}, {"meetingId": "m", "action": "register", "rev": 1},
                {"meetingId": "m", "action": "dismiss"}, {"meetingId": "m", "action": "dismiss", "rev": 1, "atMs": -3}):
        try:
            reg2.receive_offtopic_action("m", bad)
            raise SystemExit(f"잘못된 요청을 못 잡음: {bad}")
        except AdapterError:
            pass
    assert reg2.receive_offtopic_action("m", {"meetingId": "m", "action": "dismiss", "rev": 1})["result"] == "not_active"


def test_agenda_offtopic_isolated():
    """제목 호출이 실패해도 제안은 제목 없이 나가고, 주제 변경 단계가 예외를 내도 요약·보드 전송은 계속된다"""
    from agenda_classifier import ClassifyCfg

    def run(mid, **kw):
        sent = []
        pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
        reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0), **kw)
        path = str(mid)
        reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
        reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
        groups, _ = offtopic_batches(mid, 1, 21)
        for n, g in enumerate(groups, 1):
            reg.receive_batch(path, {"meetingId": mid, "batch": n, "lines": g, "edits": []})
            assert reg.wait_idle(path) and pub.wait_idle()
        return reg, path, [p for u, p in sent if u.endswith("/agenda-board")]

    def boom(user):
        raise RuntimeError("키 오류")
    reg, path, boards = run(52, offtopic_llm=boom)
    ot = boards[-1]["offTopic"]
    assert ot and ot["stage"] == "SUGGEST" and ot["suggestedTitle"] is None and ot["evidenceSeqs"] == [], boards[-1]
    st = reg.status(path)
    assert st["agendaOffTopic"]["errors"] == 1 and st["errors"] == 0, st

    from agenda_offtopic import AgendaOffTopic
    real = AgendaOffTopic.process

    def explode(self, final=False):
        raise RuntimeError("터짐")
    AgendaOffTopic.process = explode
    try:
        reg, path, boards = run(53)
    finally:
        AgendaOffTopic.process = real
    assert boards and all(b["offTopic"] is None for b in boards), "터진 단계가 보드에 영향을 줌"
    st = reg.status(path)
    assert st["errors"] > 0 and st["agendaClassification"]["classified"] == 21 and st["publisher"]["enabled"], st
    assert boards[-1]["agendas"][0]["agendaId"] == 101


def test_api_offtopic_action():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "61"
    url = f"/internal/meetings/{mid}/off-topic-actions"
    body = dict(load("off-topic-action-post.json"), meetingId=61)
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "not_active", "applied": False}, r.text    # 떠 있는 제안이 없다
    replay = dict(load("off-topic-action-replay-post.json"), meetingId=61)
    r = c.post(url, json=replay)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": True}, r.text       # 재시작 복구 때 무시한 시각
    assert c.post(url, json=replay).json()["result"] == "stale"
    assert c.put(url, json=body).status_code == 405
    r = c.post(url, json={"meetingId": 61, "action": "register", "rev": 3})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "dismiss" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "62"), json=body).status_code == 400
    s = c.get(f"/internal/meetings/{mid}/status").json()
    assert s["agendaOffTopic"]["dismissals"] == 1 and s["agendaOffTopic"]["halted"] is None, s
    r = c.post("/internal/meetings/63/events", json={"meetingId": 63, "event": "end", "atMs": 1200000, "wall": "2026-10-15T14:25:00.000+09:00"})
    assert r.status_code == 200, r.text
    assert main.registry.wait_idle("63")
    r = c.post("/internal/meetings/63/off-topic-actions", json=dict(body, meetingId=63))
    assert r.status_code == 200 and r.json() == {"accepted": False, "result": "ignored", "reason": "ended"}, r.text     # 끝난 회의
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


def lo_line(seq, text):
    return {"seq": seq, "startMs": (seq - 1) * 4000, "endMs": (seq - 1) * 4000 + 3500, "text": text,
            "kind": None, "lowConfidence": False, "recovered": False, "manual": False}


def leftover_meeting(mid, **kw):
    """안건 3개(배포 일정, 예산 배분, QA 담당 정하기)를 받아 둔 회의. 반환: (reg, path, 줄 묶음 보내기, 보드 목록, 안건 고르기, 보낸 목록)."""
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0), **kw)
    path = str(mid)
    n = {"batch": 0}

    def send(lines):
        n["batch"] += 1
        reg.receive_batch(path, {"meetingId": mid, "batch": n["batch"], "lines": lines, "edits": []})
        assert reg.wait_idle(path) and pub.wait_idle()
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    assert reg.wait_idle(path) and pub.wait_idle()
    return reg, path, send, boards, pub


def by_agenda(board, aid):
    return next(a for a in board["agendas"] if a["agendaId"] == aid)


def test_agenda_leftover_flow(cap):
    """종료 버튼을 누르면 미결 안건 목록이 보드의 leftover 칸에 담기고(방금 나온 결정은 flush로 반영), 이어서 논의하기로 거두고,
    회의가 끝나면 마지막 값이 된다 (AI-07)"""
    reg, path, send, boards, pub = leftover_meeting(71)
    mid = 71
    assert boards()[0]["leftover"] is None and "leftover" in boards()[0]
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정 이야기 3번")])
    send([lo_line(4, "예산 배분 이야기 4번"), lo_line(5, "예산 배분 이야기 5번")])
    send([lo_line(6, "배포 일정은 목요일로 하기로 확정")])           # 새 줄 1개: 평소에는 60초 기다린다
    b = boards()[-1]
    assert [by_agenda(b, a)["status"] for a in (101, 102, 103)] == ["DISCUSSING", "UNDECIDED", "NOT_STARTED"], b
    assert b["leftover"] is None, "종료 버튼을 누르기 전에는 칸이 비어 있다"
    assert not any(6 in x["evidenceSeqs"] for x in by_agenda(b, 101)["summary"]), "새 줄 1개라 아직 요약에 반영되지 않았다"
    n0 = len(boards())

    # 종료 버튼: 기다리지 않고 한 번 더 판정해 방금 나온 결정이 목록에 남지 않는다
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1}) == {"accepted": True, "result": "accepted", "applied": True}
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    lf = b["leftover"]
    assert len(boards()) == n0 + 1 and set(lf) == {"requestRev", "final", "agendas"} and lf["requestRev"] == 1 and lf["final"] is False, lf
    assert by_agenda(b, 101)["status"] == "DECIDED", "flush 로 방금 나온 결정이 반영된다"
    assert any(6 in x["evidenceSeqs"] for x in by_agenda(b, 101)["summary"]), "flush 로 방금 나온 줄이 요약에도 반영된다"
    assert [x["agendaId"] for x in lf["agendas"]] == [102, 103] and [x["status"] for x in lf["agendas"]] == ["UNDECIDED", "NOT_STARTED"], lf
    assert all(set(x) == {"agendaId", "status", "statusReason", "decisionPoints", "summary"} for x in lf["agendas"])
    assert all(len(x["decisionPoints"]) == 1 and x["decisionPoints"][0]["decisionPointId"] is None for x in lf["agendas"]), "옛 모양의 안건은 번호 없는 사항 1개"
    assert lf["agendas"][0]["summary"] == by_agenda(b, 102)["summary"] and lf["agendas"][0]["summary"], "논의 요약은 보드의 AI-03 요약 문장 그대로"
    assert lf["agendas"][1]["summary"] == [] and lf["agendas"][1]["statusReason"] is None
    assert lf["agendas"][0]["statusReason"]["evidenceSeqs"], "근거 줄 번호가 있다"
    assert [by_agenda(b, a)["status"] for a in (102, 103)] == ["UNDECIDED", "NOT_STARTED"]
    json.dumps(b)
    # 같은 요청을 다시 받으면 무시하고 보드도 다시 보내지 않는다
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["result"] == "stale"
    assert reg.wait_idle(path) and pub.wait_idle() and len(boards()) == n0 + 1
    assert reg.status(path)["agendaLeftover"] == {"requestRev": 1, "active": True, "final": False, "requests": 1}

    # 이어서 논의하기: 칸이 null 로 돌아간다. 이미 내린 결정(DECIDED)은 그대로다
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "cancel", "rev": 2}) == {"accepted": True, "result": "accepted", "applied": True}
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert b["leftover"] is None and len(boards()) == n0 + 2 and by_agenda(b, 101)["status"] == "DECIDED"
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "cancel", "rev": 3}) == {"accepted": True, "result": "not_active", "applied": False}
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 3})["result"] == "stale", "취소(3)가 번호를 기록했다"

    # 논의를 이어 가다 다시 종료 버튼: 보드의 상태는 논의 중 그대로이고 목록에는 종료를 가정한 상태가 담긴다
    send([lo_line(7, "예산 배분 이야기 7번"), lo_line(8, "예산 배분 이야기 8번")])
    b = boards()[-1]
    assert by_agenda(b, 102)["status"] == "DISCUSSING" and b["leftover"] is None
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 4})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert by_agenda(b, 102)["status"] == "DISCUSSING", "미리보기는 보드의 상태를 확정하지 않는다"
    assert b["leftover"]["requestRev"] == 4 and [(x["agendaId"], x["status"]) for x in b["leftover"]["agendas"]] == [(102, "UNDECIDED"), (103, "NOT_STARTED")], b["leftover"]
    assert b["leftover"]["agendas"][0]["statusReason"]["text"].startswith("결정할 사항 1개 중 0개가 결정됐어요"), "상태 문구는 코드가 만든 사항 개수 문장"

    # 회의가 끝나면 마지막 값. 이때 상태가 확정되어 보드의 상태와 목록의 상태가 같다
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 40000})
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert b["leftover"]["final"] is True and b["leftover"]["requestRev"] == 4, b["leftover"]
    assert [(x["agendaId"], x["status"]) for x in b["leftover"]["agendas"]] == [(102, "UNDECIDED"), (103, "NOT_STARTED")]
    assert by_agenda(b, 102)["status"] == "UNDECIDED"
    assert b["leftover"]["agendas"][0]["statusReason"]["text"].startswith("결정할 사항 1개 중 0개가 결정됐어요"), "상태 문구는 코드가 만든 사항 개수 문장"
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 9}) == {"accepted": False, "result": "ignored", "reason": "ended"}
    st = reg.status(path)
    assert st["errors"] == 0 and st["agendaLeftover"] == {"requestRev": 4, "active": True, "final": True, "requests": 2}, st
    assert st["agendaStatus"]["halted"] is None and st["agendaSummary"]["halted"] is None
    dump = json.dumps(st, ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("배포 일정", "예산 배분", "QA 담당", "목요일로 하기로"):
        assert secret not in dump, f"로그나 상태에 내용이 있음: {secret}"

    # 잘못된 요청은 거절
    reg2 = Registry(cfg_from_env({}))
    for bad in ({"meetingId": "m"}, {"meetingId": "other", "action": "request", "rev": 1}, {"meetingId": "m", "action": "end", "rev": 1},
                {"meetingId": "m", "action": "request"}, {"meetingId": "m", "action": "request", "rev": "1"}, {"action": "request", "rev": 1}):
        try:
            reg2.receive_end_request("m", bad)
            raise SystemExit(f"잘못된 요청을 못 잡음: {bad}")
        except AdapterError:
            pass
    assert reg2.receive_end_request("m", {"meetingId": "m", "action": "cancel", "rev": 1})["result"] == "not_active"
    reg2.shutting_down = True                                           # 종료 중이면 받지 않는다 (HTTP 503)
    try:
        reg2.receive_end_request("m", {"meetingId": "m", "action": "request", "rev": 2})
        raise SystemExit("종료 중인데 종료 버튼 요청을 받음")
    except NotReady:
        pass


def test_agenda_leftover_flush_classification():
    """분류 간격(기본 30초) 안에 있어 아직 분류하지 못한 줄도, 종료 버튼을 누르면 분류와 판정까지 돌려 목록에 반영한다 (AI-07)"""
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg())          # 분류 간격은 기본값
    mid, path = 77, "77"
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    assert reg.wait_idle(path) and pub.wait_idle()
    for n, lines in enumerate([[lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정 이야기 3번")],
                               [lo_line(4, "예산 배분 이야기 4번"), lo_line(5, "예산 배분은 한도 정하기로 확정")]], 1):
        reg.receive_batch(path, {"meetingId": mid, "batch": n, "lines": lines, "edits": []})
        assert reg.wait_idle(path) and pub.wait_idle()
    assert reg.status(path)["agendaClassification"]["pending"] == 5, "분류 간격 안이라 아직 분류하지 않았다"
    assert all(a["status"] == "NOT_STARTED" for a in boards()[-1]["agendas"]) and boards()[-1]["leftover"] is None
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert reg.status(path)["agendaClassification"]["pending"] == 0
    assert [(a["agendaId"], a["status"]) for a in b["agendas"]] == [(101, "UNDECIDED"), (102, "DECIDED"), (103, "NOT_STARTED")], b["agendas"]
    assert [x["agendaId"] for x in b["leftover"]["agendas"]] == [101, 103], "방금 결정된 안건은 목록에 없다"
    assert reg.status(path)["errors"] == 0


def test_agenda_leftover_end_and_empty():
    """요청 없이 end 만 와도 마지막 보드에 목록이 들어가고, 남은 안건이 없으면 빈 목록이다. 요청이 오기 전에 순서가 바뀌어도 번호로 정리한다 (AI-07)"""
    # 1) 요청 없이 끝: requestRev null, 목록은 끝난 뒤 확정한 상태
    reg, path, send, boards, pub = leftover_meeting(72)
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번")])
    assert boards()[-1]["leftover"] is None
    reg.receive_event(path, {"meetingId": 72, "event": "end", "atMs": 9000})
    assert reg.wait_idle(path) and pub.wait_idle()
    lf = boards()[-1]["leftover"]
    assert lf["requestRev"] is None and lf["final"] is True
    assert [(x["agendaId"], x["status"]) for x in lf["agendas"]] == [(101, "UNDECIDED"), (102, "NOT_STARTED"), (103, "NOT_STARTED")], lf

    # 2) 남은 안건이 없으면 빈 목록 (null 이 아니다). 안건이 하나뿐이고 결정이 나온 회의
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0))
    mid, path = 73, "73"
    ag = dict(load("agendas-with-attendees-put.json"), meetingId=mid)
    ag["agendas"] = ag["agendas"][:1]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, ag)
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": [lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정은 목요일로 하기로 확정")], "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    boards = [p for u, p in sent if u.endswith("/agenda-board")]
    assert boards[-1]["agendas"][0]["status"] == "DECIDED" and boards[-1]["leftover"] is None
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    lf = [p for u, p in sent if u.endswith("/agenda-board")][-1]["leftover"]
    assert lf == {"requestRev": 1, "final": False, "agendas": []}, lf

    # 3) 안건 목록보다 요청이 먼저 와도 받는다 (보드는 안건 목록을 받은 뒤에 나간다). 취소한 뒤 끝나도 칸은 생긴다
    reg = Registry(cfg_from_env({}))
    assert reg.receive_end_request("74", {"meetingId": 74, "action": "request", "rev": 5})["applied"] is True
    assert reg.receive_end_request("74", {"meetingId": 74, "action": "cancel", "rev": 6})["applied"] is True
    assert reg.wait_idle("74")
    reg.receive_event("74", {"meetingId": 74, "event": "end", "atMs": 1000})
    assert reg.wait_idle("74")
    assert reg.status("74")["agendaLeftover"] == {"requestRev": 5, "active": False, "final": True, "requests": 1}
    assert reg.status("74")["errors"] == 0


def test_agenda_leftover_isolated():
    """미결 안건 단계나 목록 재료 읽기가 예외를 내도 다른 단계와 보드 전송은 계속된다 (AI-07)"""
    from agenda_leftover import AgendaLeftover

    real_process = AgendaLeftover.process

    def explode(self, final=False):
        raise RuntimeError("터짐")
    AgendaLeftover.process = explode
    try:
        reg, path, send, boards, pub = leftover_meeting(75)
        send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번")])
        reg.receive_event(path, {"meetingId": 75, "event": "end", "atMs": 9000})
        assert reg.wait_idle(path) and pub.wait_idle()
    finally:
        AgendaLeftover.process = real_process
    st = reg.status(path)
    assert st["errors"] > 0 and boards() and by_agenda(boards()[-1], 101)["status"] == "UNDECIDED", st
    assert st["agendaClassification"]["classified"] == 2 and st["publisher"]["enabled"]

    real_meta = Registry.__dict__["_leftover_meta"]                     # staticmethod 객체 그대로 보관해야 되돌릴 때 모양이 바뀌지 않는다

    def broken(m):
        raise RuntimeError("읽기 실패")
    Registry._leftover_meta = staticmethod(broken)
    try:
        reg, path, send, boards, pub = leftover_meeting(76)
        send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번")])
        reg.receive_end_request(path, {"meetingId": 76, "action": "request", "rev": 1})
        assert reg.wait_idle(path) and pub.wait_idle()
    finally:
        Registry._leftover_meta = real_meta
    b = boards()[-1]
    assert b["leftover"] is None and by_agenda(b, 101)["agendaId"] == 101, "읽기 실패는 칸만 비우고 보드는 보낸다"
    assert reg.status(path)["errors"] > 0
    assert isinstance(Registry.__dict__["_leftover_meta"], staticmethod), "시험이 끝난 뒤 원래대로 돌아와야 한다"


def test_agenda_today_summary_flow():
    """종료 버튼을 누르면 보드의 todaySummary 칸에 오늘 회의 요약 정리본이 담기고(미결 안건 목록과 같은 시점, 같은 재료),
    이어서 논의하기로 거두고, 회의가 끝나면 마지막 값이 된다 (AI-08)"""
    reg, path, send, boards, pub = leftover_meeting(91)
    mid = 91
    assert boards()[0]["todaySummary"] is None and "todaySummary" in boards()[0]
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정 이야기 3번")])
    send([lo_line(4, "예산 배분 이야기 4번"), lo_line(5, "예산 배분 이야기 5번")])
    send([lo_line(6, "배포 일정은 목요일로 하기로 확정")])
    assert boards()[-1]["todaySummary"] is None, "종료 버튼을 누르기 전에는 칸이 비어 있다"
    assert reg.status(path)["agendaTodaySummary"] == {"built": False, "agendas": 0, "decided": 0, "todos": 0, "failures": 0}
    n0 = len(boards())

    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    ts = b["todaySummary"]
    assert len(boards()) == n0 + 1 and set(ts) == {"requestRev", "final", "agendas", "unassigned"} and ts["unassigned"] is None, ts
    assert ts["requestRev"] == 1 and ts["final"] is False
    assert [x["agendaId"] for x in ts["agendas"]] == [x["agendaId"] for x in b["agendas"]] == [101, 102, 103], "안건 순서 그대로, 안건마다 한 칸"
    assert [x["status"] for x in ts["agendas"]] == ["DECIDED", "UNDECIDED", "NOT_STARTED"], "flush 로 방금 나온 결정이 정리본에 들어간다"
    for x in ts["agendas"]:
        assert set(x) == {"agendaId", "status", "statusReason", "decisionPoints", "summary", "opinions", "todos"} and "decision" not in x, x
        bx = by_agenda(b, x["agendaId"])
        assert x["summary"] == bx["summary"] and x["opinions"] == bx["opinions"] and x["todos"] == bx["todos"], "보드의 AI-03·05 결과 그대로"
        assert x["summary"] is not bx["summary"], "복사해 담는다"
    assert ts["agendas"][0]["summary"] and ts["agendas"][0]["statusReason"]["evidenceSeqs"], "결정 안건: 요약 문장과 판정 근거 줄 번호가 있다"
    assert ts["agendas"][2]["statusReason"] is None and ts["agendas"][2]["summary"] == [], "아직 안 다룬 안건은 비어 있다"
    assert [(x["agendaId"], x["status"]) for x in ts["agendas"] if x["status"] != "DECIDED"] == \
        [(x["agendaId"], x["status"]) for x in b["leftover"]["agendas"]], "결정이 아닌 안건의 상태는 미결 안건 목록과 같다"
    expect_todos = [t["id"] for a in b["agendas"] for t in a["todos"]]
    assert [t["id"] for x in ts["agendas"] for t in x["todos"]] == expect_todos, "할 일은 보드의 것을 보드 순서대로"
    for x in ts["agendas"]:
        for t in x["todos"]:
            assert "assigneeUndecided" not in t and "dueUndecided" not in t and "agendaId" not in t, "표시용 칸을 더하지 않는다"
    json.dumps(b)
    assert reg.status(path)["agendaTodaySummary"] == {"built": True, "agendas": 3, "decided": 1, "todos": len(expect_todos), "failures": 0}
    # 같은 요청을 다시 받으면 무시하고 보드도 다시 보내지 않는다
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["result"] == "stale"
    assert reg.wait_idle(path) and pub.wait_idle() and len(boards()) == n0 + 1

    # 이어서 논의하기: 정리본도 거둔다
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "cancel", "rev": 2})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert b["todaySummary"] is None and b["leftover"] is None and by_agenda(b, 101)["status"] == "DECIDED"
    assert reg.status(path)["agendaTodaySummary"]["built"] is False

    # 논의를 이어 가다 다시 종료 버튼: 새로 만든다 (보드의 상태는 논의 중 그대로, 정리본은 종료를 가정한 상태)
    send([lo_line(7, "예산 배분 이야기 7번"), lo_line(8, "예산 배분 이야기 8번")])
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 3})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert by_agenda(b, 102)["status"] == "DISCUSSING" and b["todaySummary"]["requestRev"] == 3
    assert [(x["agendaId"], x["status"]) for x in b["todaySummary"]["agendas"]] == [(101, "DECIDED"), (102, "UNDECIDED"), (103, "NOT_STARTED")]

    # 회의가 끝나면 마지막 값
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 40000})
    assert reg.wait_idle(path) and pub.wait_idle()
    ts = boards()[-1]["todaySummary"]
    assert ts["final"] is True and ts["requestRev"] == 3 and [(x["agendaId"], x["status"]) for x in ts["agendas"]] == [(101, "DECIDED"), (102, "UNDECIDED"), (103, "NOT_STARTED")]
    assert [x["status"] for x in ts["agendas"]] == [by_agenda(boards()[-1], x["agendaId"])["status"] for x in ts["agendas"]], "끝난 뒤에는 보드의 상태와 같다"
    st = reg.status(path)
    assert st["errors"] == 0 and st["agendaTodaySummary"]["failures"] == 0 and st["agendaTodaySummary"]["built"] is True, st
    dump = json.dumps(st, ensure_ascii=False)
    for secret in ("배포 일정", "예산 배분", "QA 담당", "목요일로 하기로"):
        assert secret not in dump, f"상태에 내용이 있음: {secret}"

    # 요청 없이 end 만 와도 마지막 보드에 정리본이 들어간다 (requestRev 는 null)
    reg, path, send, boards, pub = leftover_meeting(92)
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정은 목요일로 하기로 확정")])
    assert boards()[-1]["todaySummary"] is None
    reg.receive_event(path, {"meetingId": 92, "event": "end", "atMs": 9000})
    assert reg.wait_idle(path) and pub.wait_idle()
    ts = boards()[-1]["todaySummary"]
    assert ts["requestRev"] is None and ts["final"] is True and [(x["agendaId"], x["status"]) for x in ts["agendas"]] == [(101, "DECIDED"), (102, "NOT_STARTED"), (103, "NOT_STARTED")], ts


def test_agenda_today_summary_isolated():
    """정리본 만들기가 예외를 내도 보드(미결 안건 목록 포함)는 나가고, 정리본 칸만 null 이다 (AI-08)"""
    import agenda_summarizer as asm
    real_build = asm.build_today_summary

    def explode(meta, ents):
        raise RuntimeError("기밀단어 터짐")
    asm.build_today_summary = explode
    try:
        reg, path, send, boards, pub = leftover_meeting(93)
        send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번")])
        assert reg.receive_end_request(path, {"meetingId": 93, "action": "request", "rev": 1})["applied"] is True
        assert reg.wait_idle(path) and pub.wait_idle()
    finally:
        asm.build_today_summary = real_build
    assert asm.build_today_summary is real_build, "시험이 끝난 뒤 원래대로 돌아와야 한다"
    b = boards()[-1]
    assert b["todaySummary"] is None and b["leftover"] and b["leftover"]["requestRev"] == 1, "정리본만 비우고 보드와 미결 안건 목록은 보낸다"
    st = reg.status(path)
    assert st["agendaTodaySummary"]["failures"] >= 1 and st["agendaTodaySummary"]["built"] is False
    assert st["agendaClassification"]["classified"] == 2 and st["publisher"]["enabled"]
    reg.receive_event(path, {"meetingId": 93, "event": "end", "atMs": 9000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards()[-1]["todaySummary"]["final"] is True, "고쳐진 뒤의 보드에서는 다시 만든다"


def test_no_agenda_flow():
    """안건 없이 시작한 회의 (no-agenda-contract.md): 빈 안건 목록이면 회의 전체를 전체 묶음(unassigned)으로 정리해 보드에 담고,
    회의 중에 안건이 추가되면 앞 발언까지 새 안건으로 나누며, 전체 묶음의 고침은 agendaId null 로 받는다. 종료 때 정리본에도 담는다"""
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0))
    mid, path = 93, "93"
    boards = lambda: [p for u, p in sent if u.endswith("/agenda-board")]
    cls = lambda: [p for u, p in sent if u.endswith("/agenda-classification")]
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    assert reg.receive_agendas(path, {"meetingId": mid, "version": 1, "agendas": []})["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert b["agendas"] == [] and b["unassigned"] == {"summary": [], "opinions": [], "todos": []}, "안건이 없어도 보드를 보낸다"
    n = {"batch": 0}

    def send(lines):
        n["batch"] += 1
        reg.receive_batch(path, {"meetingId": mid, "batch": n["batch"], "lines": lines, "edits": []})
        assert reg.wait_idle(path) and pub.wait_idle()
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "점심 메뉴 이야기 2번"), lo_line(3, "주말 계획 이야기 3번"),
          lo_line(4, "배포 일정 이야기 4번"), lo_line(5, "회의실 예약 이야기 5번")])
    b = boards()[-1]
    un = b["unassigned"]
    assert b["agendas"] == [] and b["currentAgendaId"] is None and un["summary"], b
    assert {q for x in un["summary"] for q in x["evidenceSeqs"]} <= {1, 2, 3, 4, 5}
    assert cls() == [] or all(r["lines"] == [] for r in cls()), "안건이 없으면 분류하지 않는다"
    assert reg.status(path)["agendaClassification"]["noAgendaStart"] is True

    # 전체 묶음의 고침은 agendaId null 로 받는다
    iid = un["summary"][0]["id"]
    r = reg.receive_summary_edits(path, {"meetingId": mid, "edits": [{"agendaId": None, "itemId": iid, "action": "edit",
                                                                       "text": "사람이 고친 전체 요약", "evidenceSeqs": [2], "rev": 1}]})
    assert r["result"] == "accepted" and r["applied"] == 1, r
    r = reg.receive_item_edits(path, {"meetingId": mid, "edits": [{"agendaId": None, "target": "opinion", "itemId": "hand-1", "action": "edit",
                                                                    "text": "사람이 쓴 전체 의견", "kind": "OPINION", "evidenceSeqs": [3], "rev": 1}]})
    assert r["result"] == "accepted" and r["applied"] == 1, r
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert [x["text"] for x in b["unassigned"]["summary"] if x["id"] == iid] == ["사람이 고친 전체 요약"]
    assert [x["id"] for x in b["unassigned"]["opinions"] if x["edited"]] == ["hand-1"]

    # 회의 중에 안건 추가: 앞 발언까지 새 안건으로 나누고, 같은 줄이 안건과 전체 묶음에 겹쳐 나오지 않는다
    agenda = {"agendaId": 101, "position": 1, "title": "배포 일정", "decisionPoints": [{"decisionPointId": 1, "position": 1, "text": "배포 날짜를 정한다"}],
              "addedDuringMeeting": True}
    assert reg.receive_agendas(path, {"meetingId": mid, "version": 2, "agendas": [agenda]})["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    moved = {x["seq"] for r in cls() for x in r["lines"] if x["agendaId"] == 101}
    assert moved == {1, 4}, cls()
    b = boards()[-1]
    a = by_agenda(b, 101)
    assert a["summary"] and {q for x in a["summary"] for q in x["evidenceSeqs"]} <= {1, 4} and a["status"] is not None
    for x in b["unassigned"]["summary"] + b["unassigned"]["opinions"] + b["unassigned"]["todos"]:
        if not x["edited"]:
            assert not set(x["evidenceSeqs"]) & {1, 4}, f"새 안건의 줄이 전체 묶음에도 남음: {x}"
    assert "statusReason" not in b["unassigned"] and "decisionPoints" not in b["unassigned"], "전체 묶음은 결정 여부를 판정하지 않는다"

    # 종료: 마지막 보드와 정리본에 전체 묶음이 담긴다. 전체 묶음은 미결 목록에 넣지 않는다
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 60000})
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    ts = b["todaySummary"]
    assert ts["final"] is True and ts["unassigned"] == b["unassigned"] and [x["agendaId"] for x in ts["agendas"]] == [101], ts
    assert all(x["agendaId"] == 101 for x in b["leftover"]["agendas"])
    json.dumps(b)
    # 예시 파일(agenda-board-unassigned-put.json)의 모양이 코드가 만드는 보드와 같다 (문서의 예시가 낡지 않게)
    ex = load("agenda-board-unassigned-put.json")
    assert set(ex) == set(b) and set(ex["unassigned"]) == set(b["unassigned"]) == {"summary", "opinions", "todos"}
    assert set(ex["agendas"][0]) == set(a), "안건 칸의 모양도 같다"
    row_keys = {"id", "text", "evidenceSeqs", "edited", "needsCheck"}
    assert all(set(x) == row_keys for x in ex["unassigned"]["summary"] + b["unassigned"]["summary"])
    assert all(set(x) == row_keys | {"kind"} for x in ex["unassigned"]["opinions"] + b["unassigned"]["opinions"])
    ids = [x["id"] for x in ex["agendas"][0]["summary"] + ex["agendas"][0]["opinions"]] + \
          [x["id"] for k in ("summary", "opinions", "todos") for x in ex["unassigned"][k]]
    assert len(ids) == len(set(ids)), "예시의 항목 id 는 안건과 전체 묶음을 통틀어 겹치지 않는다"


def test_today_summary_example():
    """예시 JSON(agenda-board-today-summary-put.json)이 실제 코드가 만드는 값과 같다 (문서의 예시가 낡지 않게) (AI-08)"""
    from agenda_today_summary import build_today_summary
    ex = load("agenda-board-today-summary-put.json")
    lf = {x["agendaId"]: x for x in ex["leftover"]["agendas"]}
    info = {}
    for a in ex["agendas"]:
        src = lf.get(a["agendaId"], a)                                   # 목록에 있으면 종료를 가정한 상태, 없으면 보드의 상태
        info[a["agendaId"]] = {"status": src["status"], "reason": src["statusReason"]}
    meta = {"requestRev": ex["leftover"]["requestRev"], "final": ex["leftover"]["final"], "status_info": info}
    assert build_today_summary(meta, [(a["agendaId"], a) for a in ex["agendas"]]) == ex["todaySummary"], "예시와 코드가 다르다"
    ts = ex["todaySummary"]
    assert set(ts) == {"requestRev", "final", "agendas", "unassigned"} and [x["agendaId"] for x in ts["agendas"]] == [a["agendaId"] for a in ex["agendas"]]
    assert [(x["agendaId"], x["status"]) for x in ts["agendas"] if x["status"] != "DECIDED"] == [(x["agendaId"], x["status"]) for x in ex["leftover"]["agendas"]]
    assert any(x["status"] == "DECIDED" for x in ts["agendas"]) and any(x["todos"] for x in ts["agendas"]), "예시에 결정 안건과 할 일이 있다"


def test_api_end_request():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "81"
    url = f"/internal/meetings/{mid}/end-requests"
    body = dict(load("end-request-post.json"), meetingId=81)
    cancel = dict(load("end-request-cancel-post.json"), meetingId=81)
    assert body["action"] == "request" and cancel["action"] == "cancel" and cancel["rev"] > body["rev"]
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": True}, r.text
    assert c.post(url, json=body).json() == {"accepted": True, "result": "stale", "applied": False}
    r = c.post(url, json=cancel)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": True}, r.text
    assert c.post(url, json=dict(cancel, rev=cancel["rev"] + 1)).json() == {"accepted": True, "result": "not_active", "applied": False}
    assert c.put(url, json=body).status_code == 405
    r = c.post(url, json={"meetingId": 81, "action": "end", "rev": 9})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "request" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "82"), json=body).status_code == 400
    s = c.get(f"/internal/meetings/{mid}/status").json()
    assert s["agendaLeftover"] == {"requestRev": body["rev"], "active": False, "final": False, "requests": 1}, s
    assert s["agendaTodaySummary"] == {"built": False, "agendas": 0, "decided": 0, "todos": 0, "failures": 0}, s
    r = c.post("/internal/meetings/83/events", json={"meetingId": 83, "event": "end", "atMs": 1200000, "wall": "2026-10-15T14:25:00.000+09:00"})
    assert r.status_code == 200, r.text
    assert main.registry.wait_idle("83")
    r = c.post("/internal/meetings/83/end-requests", json=dict(body, meetingId=83))
    assert r.status_code == 200 and r.json() == {"accepted": False, "result": "ignored", "reason": "ended"}, r.text
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


def test_decision_points_flow(cap):
    """결정할 사항 단위 판정 (AI-04 v0.2): 새 모양의 안건 목록을 받으면 보드의 안건마다 decisionPoints 가 담기고, 사람이 고친 결정 내용은
    고정되며 상태만 계속 판정한다. 같은 고침은 무시하고, 끝난 회의의 고침은 받지 않는다"""
    from input_adapter import AdapterError
    reg, path, send, boards, pub = leftover_meeting(91)
    mid = 91
    ag = dict(load("agendas-decision-points-put.json"), meetingId=mid, version=100)
    assert reg.receive_agendas(path, ag)["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    a = by_agenda(boards()[-1], 101)
    assert [(p["decisionPointId"], p["status"]) for p in a["decisionPoints"]] == [(7, "NOT_STARTED"), (8, "NOT_STARTED"), (9, "NOT_STARTED")], a
    assert all(p["decisionText"] == "아직 논의되지 않았어요" and p["evidenceSeqs"] == [] for p in a["decisionPoints"]), "줄이 없으면 논의 전 고정 문구"
    assert [len(by_agenda(boards()[-1], x)["decisionPoints"]) for x in (101, 102, 103)] == [3, 2, 1]

    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정은 목요일로 하기로 확정")])
    b = boards()[-1]
    a = by_agenda(b, 101)
    assert a["status"] == "DECIDED" and [p["status"] for p in a["decisionPoints"]] == ["DECIDED"] * 3, a      # 모의 판정기는 모든 사항에 같은 판정
    assert all(p["evidenceSeqs"] == [3] and not p["edited"] and not p["needsCheck"] for p in a["decisionPoints"])
    assert a["statusReason"] == {"text": "결정할 사항 3개가 모두 결정됐어요", "evidenceSeqs": [3]}, a["statusReason"]
    assert by_agenda(b, 102)["status"] == "NOT_STARTED" and by_agenda(b, 102)["statusReason"] is None
    json.dumps(b)

    # 사람이 고친 결정 내용: 고정하고 보드에 바로 반영한다 (주소는 cn 팀이 요청한 decision-edits)
    edit = {"agendaId": 101, "decisionPointId": 8, "decisionText": "배포 담당은 인프라 팀으로 확정", "evidenceSeqs": [3], "rev": 1}
    assert reg.receive_decision_edits(path, {"meetingId": mid, "edits": [edit]}) == {"accepted": True, "result": "accepted", "applied": 1, "ignored": []}
    assert reg.wait_idle(path) and pub.wait_idle()
    pts = by_agenda(boards()[-1], 101)["decisionPoints"]
    assert pts[1] == {"decisionPointId": 8, "status": "DECIDED", "decisionText": "배포 담당은 인프라 팀으로 확정",
                      "evidenceSeqs": [3], "edited": True, "needsCheck": False, "statusEdited": False}, pts[1]
    assert not pts[0]["edited"] and not pts[2]["edited"]
    n0 = len(boards())
    r = reg.receive_decision_edits(path, {"meetingId": mid, "edits": [edit]})
    assert r == {"accepted": True, "result": "stale", "applied": 0, "ignored": [{"decisionPointId": 8, "reason": "stale"}]}, r
    assert reg.wait_idle(path) and pub.wait_idle() and len(boards()) == n0, "같은 고침을 다시 받아도 보드를 다시 보내지 않는다"

    # 새 줄이 와서 다시 판정해도 고친 글과 근거는 그대로이고, AI가 낸 결정도 잠겨 있어 그대로다 (v0.3)
    send([lo_line(4, "배포 일정 이야기 4번"), lo_line(5, "배포 일정은 금요일로 하기로 결정")])
    pts = by_agenda(boards()[-1], 101)["decisionPoints"]
    assert pts[1]["decisionText"] == "배포 담당은 인프라 팀으로 확정" and pts[1]["evidenceSeqs"] == [3] and pts[1]["edited"], pts[1]
    assert pts[0]["evidenceSeqs"] == [3] and pts[0]["edited"] is False and pts[2]["evidenceSeqs"] == [3], "AI가 낸 결정은 잠겨 있다"
    assert reg.status(path)["agendaStatus"]["decided"] == 3, "상태 조회는 결정된 사항 수"

    # 사용자가 정한 사항 상태: 결정을 미결로 정하면 보드에 바로 반영되고 안건 상태가 바뀐다. AI가 새 줄로 다시 판정해도 바뀌지 않는다
    sedit = {"agendaId": 101, "decisionPointId": 9, "status": "UNDECIDED", "rev": 1}
    assert reg.receive_status_edits(path, {"meetingId": mid, "edits": [sedit]}) == {"accepted": True, "result": "accepted", "applied": 1, "ignored": []}
    assert reg.wait_idle(path) and pub.wait_idle()
    a = by_agenda(boards()[-1], 101)
    assert a["decisionPoints"][2]["status"] == "UNDECIDED" and a["decisionPoints"][2]["statusEdited"] is True, a["decisionPoints"][2]
    assert [p["statusEdited"] for p in a["decisionPoints"]] == [False, False, True] and a["status"] != "DECIDED", "사항 하나가 미결이면 안건은 결정이 아니다"
    n0 = len(boards())
    r = reg.receive_status_edits(path, {"meetingId": mid, "edits": [sedit]})
    assert r == {"accepted": True, "result": "stale", "applied": 0, "ignored": [{"decisionPointId": 9, "reason": "stale"}]}, r
    assert reg.wait_idle(path) and pub.wait_idle() and len(boards()) == n0, "같은 지정을 다시 받아도 보드를 다시 보내지 않는다"
    send([lo_line(6, "배포 일정 이야기 6번"), lo_line(7, "배포 일정은 다음 주로 하기로 결정")])
    assert by_agenda(boards()[-1], 101)["decisionPoints"][2]["status"] == "UNDECIDED", "사용자가 정한 상태는 AI가 바꾸지 않는다"
    # AUTO 로 풀면 AI 판정으로 돌아간다 (AI 결정 잠금도 풀려 새 판정이 반영된다)
    assert reg.receive_status_edits(path, {"meetingId": mid, "edits": [dict(sedit, status="AUTO", rev=2)]})["applied"] == 1
    assert reg.wait_idle(path) and pub.wait_idle()
    a = by_agenda(boards()[-1], 101)
    assert a["decisionPoints"][2]["status"] == "DECIDED" and a["decisionPoints"][2]["statusEdited"] is False and a["status"] == "DECIDED", a["decisionPoints"][2]

    # 잘못된 고침은 거절하고, 끝난 회의의 고침은 받지 않는다
    for bad in (dict(edit, decisionText="  ", rev=2), dict(edit, evidenceSeqs=["3"], rev=2), {k: v for k, v in edit.items() if k != "decisionPointId"}):
        try:
            reg.receive_decision_edits(path, {"meetingId": mid, "edits": [bad]})
            raise SystemExit("잘못된 고침을 못 잡음")
        except AdapterError:
            pass
    try:
        reg.receive_decision_edits("92", {"meetingId": mid, "edits": [dict(edit, rev=2)]})
        raise SystemExit("주소와 본문의 meetingId 불일치를 못 잡음")
    except AdapterError:
        pass
    for bad in (dict(sedit, status="DISCUSSING", rev=9), dict(sedit, status="NOT_STARTED", rev=9), {k: v for k, v in sedit.items() if k != "status"}):
        try:
            reg.receive_status_edits(path, {"meetingId": mid, "edits": [bad]})
            raise SystemExit("잘못된 상태 지정을 못 잡음")
        except AdapterError:
            pass
    try:
        reg.receive_status_edits("92", {"meetingId": mid, "edits": [dict(sedit, rev=9)]})
        raise SystemExit("주소와 본문의 meetingId 불일치를 못 잡음")
    except AdapterError:
        pass
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 100000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert reg.receive_decision_edits(path, {"meetingId": mid, "edits": [dict(edit, rev=3)]}) == {"accepted": False, "result": "ignored", "reason": "ended"}
    assert reg.receive_status_edits(path, {"meetingId": mid, "edits": [dict(sedit, rev=9)]}) == {"accepted": False, "result": "ignored", "reason": "ended"}
    fin = by_agenda(boards()[-1], 101)
    assert fin["status"] == "DECIDED" and fin["decisionPoints"][1]["edited"] is True


def test_no_decision_points_flow(cap):
    """결정할 사항이 0개인 안건: 안건 목록에서 받고, 보드에는 상태·판정 근거 null, decisionPoints 빈 목록으로 낸다.
    요약은 그대로 만들고, 미결 목록에는 들지 않고, 정리본에는 상태 null 로 담는다. 다른 안건은 그대로 판정한다"""
    reg, path, send, boards, pub = leftover_meeting(93)
    mid = 93
    ag = dict(load("agendas-decision-points-put.json"), meetingId=mid, version=100)
    ag["agendas"][0] = dict(ag["agendas"][0], decisionPoints=[])
    assert reg.receive_agendas(path, ag)["result"] == "accepted"
    assert reg.wait_idle(path) and pub.wait_idle()
    a = by_agenda(boards()[-1], 101)
    assert (a["status"], a["statusReason"], a["decisionPoints"]) == (None, None, []), a
    assert by_agenda(boards()[-1], 102)["status"] == "NOT_STARTED"
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정은 목요일로 하기로 확정")])
    send([lo_line(4, "예산 배분 이야기 4번"), lo_line(5, "예산 배분 이야기 5번")])
    b = boards()[-1]
    a = by_agenda(b, 101)
    assert (a["status"], a["statusReason"], a["decisionPoints"]) == (None, None, []) and a["summary"], "줄이 있어도 상태는 null, 요약은 만든다"
    assert by_agenda(b, 102)["status"] in ("DISCUSSING", "UNDECIDED"), by_agenda(b, 102)
    assert reg.receive_end_request(path, {"meetingId": mid, "action": "request", "rev": 1})["applied"] is True
    assert reg.wait_idle(path) and pub.wait_idle()
    b = boards()[-1]
    assert 101 not in [x["agendaId"] for x in b["leftover"]["agendas"]] and 102 in [x["agendaId"] for x in b["leftover"]["agendas"]], b["leftover"]
    t = next(x for x in b["todaySummary"]["agendas"] if x["agendaId"] == 101)
    assert (t["status"], t["statusReason"], t["decisionPoints"]) == (None, None, []) and t["summary"] == by_agenda(b, 101)["summary"], t
    json.dumps(b)


def test_decision_points_examples():
    """새 모양의 예시(결정할 사항)가 계약과 맞는다: 어댑터가 받고, 보드의 안건 상태와 문구가 사항 상태에서 정한 규칙과 같고, 사항 번호가
    안건 목록과 같고, 모든 보드 예시에 decisionPoints 가 있다 (문서의 예시가 낡지 않게)"""
    from input_adapter import adapt_agendas, adapt_decision_edits
    from agenda_status import derive_status, _reason_text, DECIDED, DECISION_CHECK, NOT_STARTED
    inp = adapt_agendas(load("agendas-decision-points-put.json"))
    assert [(a["id"], [p["id"] for p in a["points"]]) for a in inp["agendas"]] == [(101, [7, 8, 9]), (102, [10, 11]), (103, [12])]
    assert inp["agendas"][0]["decision_point"] == "1차 배포 날짜 확정 / 배포 담당 지정 / 배포 전 점검 항목 확정"
    old = adapt_agendas(load("agendas-put.json"))
    assert all("points" not in a for a in old["agendas"]), "옛 모양(decisionPoint 문자열)은 전환 기간에 그대로 받는다"
    ids = {a["id"]: [p["id"] for p in a["points"]] for a in inp["agendas"]}
    keys = {"decisionPointId", "status", "decisionText", "evidenceSeqs", "edited", "needsCheck", "statusEdited"}

    def check_board(ex, name, same_ids=False):
        for a in ex["agendas"]:
            pts = a["decisionPoints"]
            assert pts and all(set(p) == keys and p["decisionText"] for p in pts), (name, a["agendaId"])
            assert all(p["evidenceSeqs"] for p in pts if p["status"] in (DECIDED, DECISION_CHECK) and not p["statusEdited"]), "AI가 낸 결정, 결정 확인 필요는 근거가 있다 (사용자가 정한 결정은 비어도 된다)"
            sts = [p["status"] for p in pts]
            assert derive_status(sts, a["status"] != NOT_STARTED, a["agendaId"] == ex["currentAgendaId"]) == a["status"], (name, a["agendaId"])
            if a["status"] == NOT_STARTED:
                assert a["statusReason"] is None
            else:
                assert a["statusReason"]["text"] == _reason_text(sts) and a["statusReason"]["evidenceSeqs"], (name, a["agendaId"])
            if same_ids:
                assert [p["decisionPointId"] for p in pts] == ids[a["agendaId"]], "사항 번호는 안건 목록의 번호 그대로"
    check_board(load("agenda-board-decision-points-put.json"), "decision-points", same_ids=True)
    for n in ("agenda-board-put.json", "agenda-board-opinions-put.json", "agenda-board-offtopic-put.json",
              "agenda-board-leftover-put.json", "agenda-board-today-summary-put.json"):
        check_board(load(n), n)
    ex = load("agenda-board-decision-points-put.json")
    e = adapt_decision_edits(load("decision-edits-post.json"))["edits"]
    assert len(e) == 1 and e[0]["agenda_id"] == 102 and e[0]["point_id"] == 10 and e[0]["rev"] == 2
    p10 = next(p for a in ex["agendas"] if a["agendaId"] == 102 for p in a["decisionPoints"] if p["decisionPointId"] == 10)
    assert p10["edited"] is True and p10["decisionText"] == e[0]["text"] and p10["evidenceSeqs"] == e[0]["evidence_seqs"], "고친 결정 내용 예시와 보드 예시가 같다"
    from input_adapter import adapt_status_edits
    se = adapt_status_edits(load("status-edits-post.json"))["edits"]
    assert len(se) == 1 and (se[0]["agenda_id"], se[0]["point_id"], se[0]["status"], se[0]["rev"]) == (102, 11, "DECIDED", 1)
    p11 = next(p for a in ex["agendas"] if a["agendaId"] == 102 for p in a["decisionPoints"] if p["decisionPointId"] == 11)
    assert p11["statusEdited"] is True and p11["status"] == se[0]["status"] and p11["needsCheck"] is True and p11["evidenceSeqs"] == [], "상태 지정 예시와 보드 예시가 같다"


def test_api_decision_edits():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "93"
    url = f"/internal/meetings/{mid}/decision-edits"
    body = dict(load("decision-edits-post.json"), meetingId=mid)
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": 1, "ignored": []}, r.text
    r = c.post(url, json=body)
    assert r.json() == {"accepted": True, "result": "stale", "applied": 0, "ignored": [{"decisionPointId": 10, "reason": "stale"}]}, r.text
    assert c.put(url, json=body).status_code == 405                                      # 고친 결정 내용은 POST 만
    r = c.post(url, json={"meetingId": mid, "edits": [{"agendaId": 102, "decisionPointId": 10, "decisionText": " ", "evidenceSeqs": [], "rev": 1}]})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "decisionText" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "94"), json=body).status_code == 400                  # 주소와 본문의 meetingId 불일치
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


def test_api_status_edits():
    try:
        from fastapi.testclient import TestClient
    except ImportError:
        return
    from . import main
    c = TestClient(main.app)
    mid = "95"
    url = f"/internal/meetings/{mid}/status-edits"
    body = dict(load("status-edits-post.json"), meetingId=mid)
    r = c.post(url, json=body)
    assert r.status_code == 200 and r.json() == {"accepted": True, "result": "accepted", "applied": 1, "ignored": []}, r.text
    r = c.post(url, json=body)
    assert r.json() == {"accepted": True, "result": "stale", "applied": 0, "ignored": [{"decisionPointId": 11, "reason": "stale"}]}, r.text
    assert c.put(url, json=body).status_code == 405                                      # 사용자가 정한 상태는 POST 만
    r = c.post(url, json={"meetingId": mid, "edits": [{"agendaId": 102, "decisionPointId": 11, "status": "DISCUSSING", "rev": 5}]})
    assert r.status_code == 400 and r.json()["error"] == "INVALID_INPUT" and "status" in r.json()["detail"], r.text
    assert c.post(url.replace(mid, "96"), json=body).status_code == 400                  # 주소와 본문의 meetingId 불일치
    main.registry.shutting_down = True
    try:
        assert c.post(url, json=body).status_code == 503
        assert c.post(url, json=body).json()["error"] == "NOT_READY"
    finally:
        main.registry.shutting_down = False


def test_parallel_config():
    """AGENDA_PARALLEL: 기본은 차례로, 0/1만 받음, 인자가 환경변수보다 먼저"""
    from .service import parallel_from_env
    assert parallel_from_env({}) is False and parallel_from_env({"AGENDA_PARALLEL": "0"}) is False
    assert parallel_from_env({"AGENDA_PARALLEL": " 1 "}) is True and parallel_from_env({"AGENDA_PARALLEL": ""}) is False
    for bad in ("2", "true", "yes", "-1"):
        try:
            parallel_from_env({"AGENDA_PARALLEL": bad})
            raise SystemExit(f"잘못된 설정을 못 잡음: {bad}")
        except ConfigError:
            pass
    assert Registry(cfg_from_env({}), env={}).parallel is False
    assert Registry(cfg_from_env({}), env={"AGENDA_PARALLEL": "1"}).parallel is True
    assert Registry(cfg_from_env({}), env={"AGENDA_PARALLEL": "1"}, parallel=False).parallel is False
    assert Registry(cfg_from_env({}), env={}, parallel=True).parallel is True


def _normalize_board(x):
    """시각이나 무작위 값이 들어간 칸(항목 id, version, 감지 시각)을 빼서 두 번의 실행을 비교할 수 있게 한다"""
    if isinstance(x, dict):
        return {k: _normalize_board(v) for k, v in x.items() if k not in ("id", "version", "detectedAt")}
    if isinstance(x, list):
        return [_normalize_board(v) for v in x]
    return x


def _run_boards(parallel, scenario):
    """같은 입력을 차례로/동시에 처리했을 때 백엔드로 나간 보드를 모두 모은다 (모델 호출 없음)"""
    from agenda_classifier import ClassifyCfg
    from agenda_opinions import OpinionCfg
    from agenda_todos import TodoCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, parallel=parallel, classify_cfg=ClassifyCfg(refresh_sec=0),
                   opinion_cfg=OpinionCfg(min_new_lines=2), todo_cfg=TodoCfg(min_new_lines=2))
    mid = 41
    path = "41"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    if scenario == "items":
        reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
        batches, end_ms = item_batches(mid, extra=3), 90000
    else:
        reg.receive_agendas(path, dict(load("agendas-put.json"), meetingId=mid))
        batches, end_ms = agenda_batches(mid, minutes=4)[0], 240000
    assert reg.wait_idle(path) and pub.wait_idle()
    for b in batches:
        reg.receive_batch(path, b)
        assert reg.wait_idle(path) and pub.wait_idle()
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": end_ms})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert reg.status(path)["errors"] == 0
    out = {}
    for u, p in sent:                                    # 백엔드로 나간 모든 종류(회의 중 요약, 안건 분류, 안건 보드)를 종류별로 모은다
        out.setdefault(u.rsplit("/", 1)[1], []).append(_normalize_board(p))
    return out


def test_parallel_same_result():
    """동시에 처리해도 백엔드로 나가는 보드가 차례로 처리한 것과 모두 같다 (모델 호출 없음)"""
    for scenario in ("items", "summary"):
        seq_all, par_all = _run_boards(False, scenario), _run_boards(True, scenario)
        assert set(seq_all) == {"live-summary", "agenda-classification", "agenda-board"} or scenario == "items", set(seq_all)
        assert seq_all == par_all, f"{scenario}: 동시 처리 결과가 차례 처리와 다름"
        seq = seq_all["agenda-board"]
        assert len(seq) >= 4, f"{scenario}: 보드가 너무 적어서 비교가 의미 없음 ({len(seq)})"
        if scenario == "summary":
            assert len(seq_all["live-summary"]) >= 2, "회의 중 요약이 거의 없으면 비교가 약함"
        last = seq[-1]["agendas"]
        if scenario == "items":
            assert last[0]["opinions"] and last[0]["todos"], "의견과 할 일이 비어 있으면 비교가 약함"
        else:
            assert any(a["summary"] for a in last), "요약이 비어 있으면 비교가 약함"


STAGE_ATTRS = (("status_judge", "agenda_status"), ("agenda_summarizer", "agenda_summary"), ("opinions", "agenda_opinions"),
               ("todos", "agenda_todos"), ("offtopic", "agenda_offtopic"))


def _stub_stages(reg, m, log, hook=None, fail=()):
    """다섯 단계의 process 를 기록만 하는 것으로 바꾼다. 미결 안건 처리와 보드 만들기도 기록한다"""
    for attr, name in STAGE_ATTRS:
        def run(final=False, flush=False, _name=name):
            log.append(("start", _name))
            if hook:
                hook(_name)
            if _name in fail:
                raise RuntimeError(f"{_name} down")
            log.append(("end", _name))
            return 0
        getattr(m, attr).process = run
    real_leftover = m.leftover.process
    m.leftover.process = lambda final=False: (log.append(("start", "leftover")), real_leftover(final=final))[1]
    reg._publish_board = lambda mm: log.append(("start", "board"))


def test_parallel_runs_concurrently():
    """동시 모드에서는 다섯 단계가 같은 시각에 돌고(장벽이 열려야 통과), 미결 안건과 보드는 모두 끝난 뒤에 한 번"""
    reg = Registry(cfg_from_env({}), parallel=True)
    mid = "m_par"
    m = reg._get(mid)
    log = []
    barrier = threading.Barrier(5, timeout=5)
    threads = set()

    def hook(name):
        threads.add(threading.current_thread().name)
        barrier.wait()                                   # 다섯 단계가 모두 와야 열린다. 차례로 돌면 시간이 지나 BrokenBarrierError
        if name == "agenda_todos":
            time.sleep(0.3)                              # 한 단계를 일부러 늦게 끝낸다. 기다리지 않고 지나가면 미결 안건·보드가 먼저 시작한다
    _stub_stages(reg, m, log, hook=hook)
    reg.receive_batch(mid, empty_batch(mid, 1))
    assert reg.wait_idle(mid, timeout=20)
    assert reg.status(mid)["errors"] == 0, "다섯 단계가 동시에 돌지 않음"
    assert len(threads) == 5, threads
    kinds = [e for e in log]
    ends = [i for i, e in enumerate(kinds) if e[0] == "end"]
    assert len(ends) == 5
    assert kinds.index(("start", "leftover")) > max(ends), "미결 안건 처리가 단계가 끝나기 전에 시작함"
    assert kinds.index(("start", "board")) > kinds.index(("start", "leftover"))
    assert kinds.count(("start", "board")) == 1, "보드는 한 번만"


def test_idle_flush_config():
    from .service import idle_flush_from_env
    assert idle_flush_from_env({}) == 0 and idle_flush_from_env({"AGENDA_IDLE_FLUSH_SEC": " "}) == 0, "기본은 꺼짐"
    assert idle_flush_from_env({"AGENDA_IDLE_FLUSH_SEC": "0"}) == 0 and idle_flush_from_env({"AGENDA_IDLE_FLUSH_SEC": " 15 "}) == 15
    assert idle_flush_from_env({"AGENDA_IDLE_FLUSH_SEC": "600"}) == 600
    for bad in ("-1", "601", "1.5", "x"):
        try:
            idle_flush_from_env({"AGENDA_IDLE_FLUSH_SEC": bad})
            raise SystemExit(f"잘못된 AGENDA_IDLE_FLUSH_SEC 를 못 잡음: {bad}")
        except ConfigError:
            pass


def _idle_wait(cond, sec=5):
    deadline = time.time() + sec
    while time.time() < deadline and not cond():
        time.sleep(0.02)
    return cond()


def _idle_start(mid, **kw):
    """줄 5개를 처리해 두고, 마지막에 안건 1의 결정 줄 하나를 더 보낸 회의 (새 줄 1개라 평소에는 기다린다)."""
    reg, path, send, boards, pub = leftover_meeting(mid, **kw)
    send([lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번"), lo_line(3, "배포 일정 이야기 3번")])
    send([lo_line(4, "예산 배분 이야기 4번"), lo_line(5, "예산 배분 이야기 5번")])
    send([lo_line(6, "배포 일정은 목요일로 하기로 확정")])
    return reg, path, send, boards, pub


def test_idle_flush_off_by_default():
    """끄면(기본) 조용해도, 일시정지해도 아무것도 하지 않는다 (예전 동작). 대기 중인 결정 줄은 다음 줄이 올 때까지 그대로다."""
    reg, path, _send, boards, pub = _idle_start(181)
    assert by_agenda(boards()[-1], 101)["status"] == "DISCUSSING"
    n = len(boards())
    reg.receive_event(path, {"meetingId": 181, "event": "pause", "atMs": 30000})
    time.sleep(0.5)
    assert reg.wait_idle(path) and pub.wait_idle()
    assert len(boards()) == n and by_agenda(boards()[-1], 101)["status"] == "DISCUSSING" and reg.status(path)["idleFlushes"] == 0
    assert reg.idle_flush_sec == 0


def test_idle_flush_silence():
    """켜면 줄이 안 오는 동안 대기를 건너뛰고 한 번 처리한다. 같은 상태에서는 되풀이하지 않고, 새 줄이 오면 다시 한다."""
    reg, path, send, boards, pub = _idle_start(182, idle_flush_sec=0.2)
    assert _idle_wait(lambda: reg.status(path)["idleFlushes"] == 1), reg.status(path)
    assert reg.wait_idle(path) and pub.wait_idle()
    assert by_agenda(boards()[-1], 101)["status"] == "DECIDED", "조용한 동안 방금 나온 결정이 반영된다"
    assert any(6 in x["evidenceSeqs"] for x in by_agenda(boards()[-1], 101)["summary"]), "요약에도 반영된다"
    n, calls = len(boards()), reg.status(path)["agendaStatus"]["calls"]
    time.sleep(0.7)
    assert reg.wait_idle(path) and pub.wait_idle()
    st = reg.status(path)
    assert st["idleFlushes"] == 1 and len(boards()) == n and st["agendaStatus"]["calls"] == calls, "새 줄이 없으면 다시 하지 않는다"
    send([lo_line(7, "예산 배분 이야기 7번")])                       # 새 줄 1개: 다시 기다리는 상태가 된다
    assert _idle_wait(lambda: reg.status(path)["idleFlushes"] == 2)
    assert reg.wait_idle(path) and reg.status(path)["errors"] == 0
    reg.receive_event(path, {"meetingId": 182, "event": "end", "atMs": 60000})
    assert reg.wait_idle(path) and pub.wait_idle()
    k = reg.status(path)["idleFlushes"]
    time.sleep(0.5)
    assert reg.status(path)["idleFlushes"] == k, "끝난 회의에서는 하지 않는다"


def test_idle_flush_pause():
    """켜면 일시정지 알림을 받자마자 대기를 건너뛴다 (조용함을 기다리지 않는다). 기다리는 줄이 없으면 아무것도 부르지 않는다."""
    reg, path, send, boards, pub = _idle_start(183, idle_flush_sec=60)
    assert by_agenda(boards()[-1], 101)["status"] == "DISCUSSING"
    reg.receive_event(path, {"meetingId": 183, "event": "pause", "atMs": 30000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert by_agenda(boards()[-1], 101)["status"] == "DECIDED" and reg.status(path)["idleFlushes"] == 1
    calls = reg.status(path)["agendaStatus"]["calls"]
    reg.receive_event(path, {"meetingId": 183, "event": "resume", "atMs": 31000})
    reg.receive_event(path, {"meetingId": 183, "event": "pause", "atMs": 32000})
    assert reg.wait_idle(path)
    assert reg.status(path)["idleFlushes"] == 1 and reg.status(path)["agendaStatus"]["calls"] == calls, "기다리는 것이 없으면 건너뛴다"
    assert reg.status(path)["status"] == "paused" and reg.status(path)["errors"] == 0


def test_idle_flush_classify_wait():
    """분류기의 30초(음성 시간) 대기에 걸린 줄도 조용한 동안 분류한다."""
    from agenda_classifier import ClassifyCfg
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    for idle, want in ((0, 0), (0.2, 3)):
        reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=30), idle_flush_sec=idle)
        mid = 184 if not idle else 185
        path = str(mid)
        reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
        reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
        reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": [lo_line(1, "배포 일정 이야기 1번"), lo_line(2, "배포 일정 이야기 2번")], "edits": []})
        reg.receive_batch(path, {"meetingId": mid, "batch": 2, "lines": [lo_line(3, "배포 일정 이야기 3번")], "edits": []})
        if idle:
            assert _idle_wait(lambda: reg.status(path)["agendaClassification"]["classified"] == want), reg.status(path)
        else:
            time.sleep(0.5)
        assert reg.wait_idle(path) and reg.status(path)["agendaClassification"]["classified"] == want, (idle, reg.status(path))
        assert (reg.status(path)["idleFlushes"] >= 1) == bool(idle) and reg.status(path)["errors"] == 0


def test_idle_flush_failure():
    """조용한 동안 모델 호출이 실패해도 같은 상태에서 되풀이하지 않고, 다른 단계는 계속 돈다."""
    calls = []

    def boom(user):
        calls.append(user)
        raise RuntimeError("모델 실패")
    reg, path, _send, boards, pub = leftover_meeting(186, status_llm=boom, idle_flush_sec=0.2)
    _send([lo_line(1, "배포 일정 이야기 1번")])
    assert _idle_wait(lambda: reg.status(path)["idleFlushes"] == 1)
    n = len(calls)
    time.sleep(0.7)
    assert reg.wait_idle(path) and reg.status(path)["idleFlushes"] == 1 and len(calls) == n, "실패했다고 다시 부르지 않는다"
    assert by_agenda(boards()[-1], 101)["summary"], "다른 단계(요약)와 보드는 계속 나간다"


def _gone(fn, sec=5.0):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


def test_terms_worker_released():
    """전사 속 용어를 켠 회의도 끝나면 용어 일꾼이 쉬고, 정리한 뒤에는 상태가 메모리에서 사라진다 (설정과 상관없이)"""
    import gc
    import weakref
    from transcript_terms import TermsCfg
    now = [0.0]
    pub = Publisher("http://backend", sender=lambda url, p: (True, False, 200))
    reg = Registry(cfg_from_env({}), publisher=pub, retain_sec=10, clock=lambda: now[0], terms_cfg=TermsCfg(), env={})
    mid = "m_terms_end"
    reg.receive_event(mid, dict(load("meeting-event-start.json"), meetingId=mid))
    feed_empty(reg, mid, 1)
    assert reg.wait_idle(mid)
    m = reg.meetings[mid]
    t = m.terms_worker
    assert t is not None and t.is_alive(), "진행 중에는 용어 일꾼이 있다"
    reg.receive_event(mid, dict(load("meeting-event-end.json"), meetingId=mid))
    assert reg.wait_idle(mid) and pub.wait_idle()
    assert _gone(lambda: m.terms_worker is None and not t.is_alive()), "끝난 회의의 용어 일꾼이 쉬지 않음"
    assert _gone(lambda: m.ended_at is not None and m.worker is None)
    ref = weakref.ref(m)
    del m
    now[0] = 100.0
    reg.receive_event("other", dict(load("meeting-event-start.json"), meetingId="other"))

    def freed():
        gc.collect()
        return ref() is None
    assert mid not in reg.meetings and _gone(freed), "정리한 회의의 상태가 메모리에 남음"


def test_worker_rest_config():
    from .service import ConfigError, worker_rest_from_env
    assert worker_rest_from_env({}) == 0 and worker_rest_from_env({"MEETING_WORKER_REST_SEC": " "}) == 0
    assert worker_rest_from_env({"MEETING_WORKER_REST_SEC": " 1800 "}) == 1800 and worker_rest_from_env({"MEETING_WORKER_REST_SEC": "0"}) == 0
    for bad in ("-1", "86401", "abc", "1.5"):
        try:
            worker_rest_from_env({"MEETING_WORKER_REST_SEC": bad})
        except ConfigError as e:
            assert "MEETING_WORKER_REST_SEC" in str(e)
        else:
            raise AssertionError(f"잘못된 값 {bad} 은 설정 오류여야 함")


def test_worker_rest_off_by_default():
    """기본(꺼짐)이면 end 없이 조용한 회의의 일꾼이 그대로 남는다 (예전 동작)"""
    reg, path, send, boards, pub = leftover_meeting(191)
    send([lo_line(1, "배포 일정 이야기 1번")])
    m = reg.meetings[path]
    t = m.worker
    time.sleep(0.6)
    assert reg.worker_rest_sec == 0 and m.worker is t and t.is_alive() and reg.status(path)["workerRests"] == 0


def test_worker_rest_and_resume():
    """켜면 end 없이 조용한 회의의 일꾼(용어 일꾼 포함)이 쉬고 상태는 남는다. 다시 줄이 오면 409 없이 이어서 처리하고, end 도 온전한 값으로 끝난다"""
    from transcript_terms import TermsCfg
    reg, path, send, boards, pub = leftover_meeting(192, worker_rest_sec=0.2, terms_cfg=TermsCfg())
    plain, ppath, psend, pboards, ppub = leftover_meeting(192, terms_cfg=TermsCfg())     # 쉬지 않는 회의와 결과를 비교한다
    m = reg.meetings[path]

    def rested():
        return m.worker is None and m.terms_worker is None
    for s in (send, psend):
        s([lo_line(i, f"배포 일정 이야기 {i}번") for i in (1, 2, 3)])
    assert _gone(rested), "조용한 회의의 일꾼이 쉬지 않음"
    assert path in reg.meetings and reg.status(path)["status"] == "running" and reg.status(path)["workerRests"] >= 2
    for s in (send, psend):
        s([lo_line(i, f"배포 일정 이야기 {i}번") for i in (4, 5)])
    assert reg.status(path)["lastBatch"] == 2 and reg.status(path)["outOfOrder"] == 0
    assert _gone(rested)
    reg.receive_event(path, {"meetingId": 192, "event": "pause", "atMs": 30000})
    reg.receive_event(path, {"meetingId": 192, "event": "end", "atMs": 60000})          # 쉬던 중에 줄 없이 end 만 온다
    plain.receive_event(ppath, {"meetingId": 192, "event": "pause", "atMs": 30000})
    plain.receive_event(ppath, {"meetingId": 192, "event": "end", "atMs": 60000})
    assert reg.wait_idle(path) and pub.wait_idle() and plain.wait_idle(ppath) and ppub.wait_idle()
    a, b = boards()[-1], pboards()[-1]

    def no_id(board):                                                    # 항목 id 는 회의마다 새로 만드는 값이라 비교에서 뺀다
        return [{**g, **{k: [{x: y for x, y in it.items() if x != "id"} for it in g[k]] for k in ("summary", "opinions", "todos")}}
                for g in board["agendas"]]
    assert no_id(a) == no_id(b) and by_agenda(a, 101)["summary"], "쉬었다 이어도 마지막 보드가 같다"
    st = reg.status(path)
    assert st["errors"] == 0 and st["agendaClassification"]["classified"] == 5
    assert _gone(rested) and m.ended_at is not None


def test_worker_rest_after_idle_flush():
    """조용할 때 처리(AGENDA_IDLE_FLUSH_SEC)를 기다리는 줄이 있으면, 쉬는 시간이 더 짧아도 그 처리를 마친 뒤에 쉰다"""
    reg, path, send, boards, pub = _idle_start(193, idle_flush_sec=0.6, worker_rest_sec=0.1)
    m = reg.meetings[path]
    assert _idle_wait(lambda: reg.status(path)["idleFlushes"] == 1), reg.status(path)
    assert reg.wait_idle(path) and pub.wait_idle()
    assert by_agenda(boards()[-1], 101)["status"] == "DECIDED"
    assert _gone(lambda: m.worker is None), "처리를 마친 뒤에는 쉰다"


def test_worker_rest_race():
    """일꾼이 쉬러 가는 순간에 일감이 들어와도 잃지 않고, 같은 회의를 두 일꾼이 같이 처리하지 않는다"""
    reg = Registry(cfg_from_env({}), worker_rest_sec=0.001, env={})
    mid = "m_race"
    reg.receive_event(mid, dict(load("meeting-event-start.json"), meetingId=mid))
    m = reg.meetings[mid]
    # 쉬려는 순간 대기열에 일감이 있으면 쉬지 않는다
    stay = object()
    m.worker = stay
    m.queue.put(("tick", None))
    assert reg._rest(m, "worker", m.queue) is False and m.worker is stay and m.worker_rests == 0
    m.queue.get_nowait()
    m.queue.task_done()
    assert reg._rest(m, "worker", m.queue) is True and m.worker is None and m.worker_rests == 1
    busy, seen, over, lock = [0], [0], [0], threading.Lock()

    def steps(mm, final=False, flush=False):
        with lock:
            busy[0] += 1
            over[0] += busy[0] > 1
        time.sleep(0.0002)
        with lock:
            busy[0] -= 1
            seen[0] += 1
    reg._agenda_steps = steps
    n = 400

    def push(k):
        for i in range(n):
            reg._put(m, ("tick", None))
            time.sleep(0.0005 + (i + k) % 5 * 0.0005)
    threads = [threading.Thread(target=push, args=(k,)) for k in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert reg.wait_idle(mid, 20), f"처리되지 않은 일감이 남음 {m.queue.qsize()}"
    assert seen[0] == 3 * n and over[0] == 0 and m.worker_rests > 1, (seen, over, m.worker_rests)


def test_coalesce_config():
    from .service import coalesce_from_env
    assert coalesce_from_env({}) == 1 and coalesce_from_env({"BATCH_COALESCE_MAX": ""}) == 1
    assert coalesce_from_env({"BATCH_COALESCE_MAX": " 3 "}) == 3 and coalesce_from_env({"BATCH_COALESCE_MAX": "10"}) == 10
    for bad in ("0", "11", "-1", "abc", "1.5", "true"):
        try:
            coalesce_from_env({"BATCH_COALESCE_MAX": bad})
            raise SystemExit(f"잘못된 설정을 못 잡음: {bad}")
        except ConfigError:
            pass
    assert Registry(cfg_from_env({}), env={}).coalesce_max == 1
    assert Registry(cfg_from_env({}), env={"BATCH_COALESCE_MAX": "4"}).coalesce_max == 4
    assert Registry(cfg_from_env({}), env={"BATCH_COALESCE_MAX": "4"}, coalesce_max=2).coalesce_max == 2


def _backlog(coalesce_max, parallel=False, fail_first_live=False):
    """일꾼이 멈춘 사이 대기열에 묶음 1, 2, (틱), 3 이 쌓인 뒤 일꾼을 시작해 처리 기록을 돌려준다 (모델 호출 없음)"""
    reg = Registry(cfg_from_env({}), parallel=parallel, coalesce_max=coalesce_max)
    mid = "m_coal"
    m = reg._get(mid)
    log = []

    def live(b):
        if b["seq"] == 3:
            time.sleep(0.3)                                            # 마지막 묶음을 늦게 끝낸다. task_done 이 일찍 세어지면 wait_idle 이 먼저 돌아온다
        log.append(("live", b["seq"]))
        if fail_first_live and b["seq"] == 1:
            raise RuntimeError("live down")
    m.summarizer.receive = live
    real_in = m.classifier.receive
    m.classifier.receive = lambda b: (log.append(("cls_in", b["seq"])), real_in(b))[1]
    m.classifier.process = lambda final=False: log.append(("cls_process",))
    reg._agenda_steps = lambda mm, final=False, flush=False: log.append(("steps",))
    gate = threading.Event()
    m.worker = threading.Thread(target=gate.wait, daemon=True)         # 일꾼이 이미 있는 것처럼 두어 대기열에 쌓이게 한다
    m.worker.start()
    for n in (1, 2):
        assert reg.receive_batch(mid, empty_batch(mid, n))["result"] == "accepted"
    m.queue.put(("tick", None))
    assert reg.receive_batch(mid, empty_batch(mid, 3))["result"] == "accepted"
    gate.set()
    m.worker.join()
    m.worker = None
    reg._ensure_worker(m)
    assert reg.wait_idle(mid, timeout=20), "대기열이 비지 않음 (task_done 개수가 어긋남)"
    return reg, mid, log


def test_coalesce_backlog():
    # 하나씩 (기본): 묶음마다 분류와 안건 단계를 한 번씩
    reg, mid, log = _backlog(1)
    assert log == [("live", 1), ("cls_in", 1), ("cls_process",), ("steps",), ("live", 2), ("cls_in", 2), ("cls_process",), ("steps",),
                   ("cls_process",), ("steps",), ("live", 3), ("cls_in", 3), ("cls_process",), ("steps",)], log
    assert reg.status(mid)["errors"] == 0
    # 합치기: 묶음 1, 2 는 한 번에, 틱은 그 자리에서(순서 유지), 묶음 3 은 그 뒤에
    reg, mid, log = _backlog(5)
    assert log == [("live", 1), ("live", 2), ("cls_in", 1), ("cls_in", 2), ("cls_process",), ("steps",),
                   ("cls_process",), ("steps",),
                   ("live", 3), ("cls_in", 3), ("cls_process",), ("steps",)], log
    assert reg.status(mid)["errors"] == 0
    # 최대 개수: 2 면 묶음 1, 2 까지만 모은다 (같은 결과), 상한이 1 이면 합치지 않는다
    reg, mid, log = _backlog(2)
    assert log.count(("cls_process",)) == 3 and log[:2] == [("live", 1), ("live", 2)], log
    # 동시 모드에서도 같은 순서와 개수
    reg, mid, log = _backlog(5, parallel=True)
    assert sorted(log) == sorted([("live", 1), ("live", 2), ("live", 3), ("cls_in", 1), ("cls_in", 2), ("cls_in", 3)]
                                 + [("cls_process",)] * 3 + [("steps",)] * 3), log
    assert [e for e in log if e[0] == "cls_in"] == [("cls_in", 1), ("cls_in", 2), ("cls_in", 3)]
    assert reg.status(mid)["errors"] == 0


def test_coalesce_isolated():
    """합친 묶음 중 하나의 회의 중 요약이 실패해도 나머지 묶음은 들어가고 분류와 안건 단계는 그대로 간다"""
    reg, mid, log = _backlog(5, fail_first_live=True)
    assert ("live", 2) in log and ("cls_in", 1) in log and ("cls_in", 2) in log, log
    assert log.count(("cls_process",)) == 3 and log.count(("steps",)) == 3, log
    assert reg.status(mid)["errors"] == 1, reg.status(mid)["errors"]


def test_live_runs_with_classify():
    """동시 모드에서는 회의 중 요약과 분류가 같은 시각에 돌고, 둘 다 끝나야 다음으로 간다. 차례 모드에서는 요약이 먼저"""
    for parallel in (True, False):
        reg = Registry(cfg_from_env({}), parallel=parallel)
        mid = "m_live"
        m = reg._get(mid)
        log = []
        barrier = threading.Barrier(2, timeout=5)

        def meet(name):
            log.append(("start", name))
            if parallel:
                barrier.wait()                           # 요약과 분류가 모두 와야 열린다. 차례로 돌면 BrokenBarrierError
                if name == "live":
                    time.sleep(0.3)                      # 요약을 일부러 늦게 끝낸다. 기다리지 않고 지나가면 wait_idle 이 먼저 돌아온다
            log.append(("end", name))
        m.summarizer.receive = lambda payload: meet("live")
        m.summarizer.finish = lambda: meet("live")
        real_process = m.classifier.process
        m.classifier.process = lambda final=False: (meet("classify"), real_process(final=final))[1]
        reg._agenda_steps = lambda mm, final=False, flush=False: log.append(("start", "agenda_steps"))
        reg.receive_batch(mid, empty_batch(mid, 1))
        assert reg.wait_idle(mid, timeout=20)
        assert reg.status(mid)["errors"] == 0, f"parallel={parallel}: 요약과 분류가 동시에 돌지 않음"
        assert ("end", "live") in log, "wait_idle 이 돌아왔는데 회의 중 요약이 아직 안 끝남"
        if parallel:
            assert log.index(("start", "classify")) < log.index(("end", "live")) and log.index(("start", "live")) < log.index(("end", "classify"))
        else:
            assert log[:4] == [("start", "live"), ("end", "live"), ("start", "classify"), ("end", "classify")], log
        assert log.index(("start", "agenda_steps")) > log.index(("end", "classify"))
        # 끝날 때도 같다
        log.clear()
        barrier.reset()
        reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 1000})
        assert reg.wait_idle(mid, timeout=20)
        assert reg.status(mid)["errors"] == 0 and ("end", "live") in log and ("end", "classify") in log, log


def test_sequential_order_kept():
    """차례 모드(기본)에서는 지금처럼 상태 -> 요약 -> 의견 -> 할 일 -> 주제 변경 -> 미결 -> 보드 순서, 한 번에 하나씩"""
    reg = Registry(cfg_from_env({}))
    mid = "m_seq"
    m = reg._get(mid)
    log = []
    _stub_stages(reg, m, log)
    reg.receive_batch(mid, empty_batch(mid, 1))
    assert reg.wait_idle(mid, timeout=20)
    assert log == [("start", "agenda_status"), ("end", "agenda_status"), ("start", "agenda_summary"), ("end", "agenda_summary"),
                   ("start", "agenda_opinions"), ("end", "agenda_opinions"), ("start", "agenda_todos"), ("end", "agenda_todos"),
                   ("start", "agenda_offtopic"), ("end", "agenda_offtopic"), ("start", "leftover"), ("start", "board")], log


def test_parallel_isolated():
    """동시 모드에서 단계가 실패해도 나머지 단계와 보드 전송은 계속되고, 실패 횟수는 정확히 센다"""
    for fail in (("agenda_summary",), ("agenda_status", "agenda_opinions", "agenda_todos"), tuple(n for _, n in STAGE_ATTRS)):
        reg = Registry(cfg_from_env({}), parallel=True)
        mid = "m_pi"
        m = reg._get(mid)
        log = []
        _stub_stages(reg, m, log, fail=fail)
        for n in (1, 2, 3):
            reg.receive_batch(mid, empty_batch(mid, n))
        assert reg.wait_idle(mid, timeout=20)
        assert reg.status(mid)["errors"] == 3 * len(fail), (fail, reg.status(mid)["errors"])
        done = {name for kind, name in log if kind == "end"}
        assert done == {n for _, n in STAGE_ATTRS} - set(fail), done
        assert log.count(("start", "board")) == 3 and log.count(("start", "leftover")) == 3, "실패해도 미결 안건과 보드는 계속"
    # 실제 처리 흐름에서도: 요약 단계가 계속 실패해도 분류와 다른 단계는 끝까지 돈다
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, parallel=True, summarize_llm=lambda user: 1 / 0)
    mid = "m_pi2"
    reg.receive_event(mid, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(mid, dict(load("agendas-put.json"), meetingId=mid))
    batches, total = agenda_batches(mid, minutes=3)
    for b in batches:
        reg.receive_batch(mid, b)
        reg.wait_idle(mid)
    reg.receive_event(mid, {"meetingId": mid, "event": "end", "atMs": 180000})
    assert reg.wait_idle(mid) and pub.wait_idle()
    cls = [p for u, p in sent if u.endswith("/agenda-classification")]
    assert sorted(x["seq"] for p in cls for x in p["lines"]) == list(range(1, total + 1))
    assert reg.status(mid)["agendaSummary"]["halted"] == "연속 실패"


def test_terms_config():
    """TRANSCRIPT_TERMS 설정: 기본 꺼짐, 틀린 값·없는 용어집·깨진 용어집은 시작할 때 설정 오류. 보내는 주소는 TRANSCRIPT_TERMS_PATH 로 바꿀 수 있다"""
    import tempfile
    from .service import terms_from_env
    from .publisher import TRANSCRIPT_TERMS
    assert terms_from_env({}) == (None, None) and terms_from_env({"TRANSCRIPT_TERMS": "0"}) == (None, None)
    assert terms_from_env({"TRANSCRIPT_TERMS": " 0 ", "TRANSCRIPT_TERMS_GLOSSARY_PATH": "/없는/경로"}) == (None, None), "꺼져 있으면 용어집은 보지 않는다"
    cfg, g = terms_from_env({"TRANSCRIPT_TERMS": "1", "LLM_PROVIDER": "gemini", "LLM_MODEL": "m"})
    assert (cfg.provider, cfg.model, cfg.refresh_sec, cfg.max_calls, len(g)) == ("gemini", "m", 60, 400, 0)
    with tempfile.TemporaryDirectory() as d:
        ok = os.path.join(d, "g.json")
        json.dump({"terms": [{"term": "리텐션", "name": "리텐션 (Retention)", "aliases": ["retention"], "explain": "다시 찾는 비율이에요."}]},
                  open(ok, "w", encoding="utf-8"), ensure_ascii=False)
        cfg, g = terms_from_env({"TRANSCRIPT_TERMS": "1", "TRANSCRIPT_TERMS_GLOSSARY_PATH": ok, "TRANSCRIPT_TERMS_REFRESH_SEC": "30",
                                 "MAX_TRANSCRIPT_TERMS_CALLS_PER_MEETING": "5"})
        assert (cfg.refresh_sec, cfg.max_calls, len(g)) == (30, 5, 1)
        broken = os.path.join(d, "b.json")
        open(broken, "w", encoding="utf-8").write("{ 깨짐")
        bad_name = os.path.join(d, "n.json")
        json.dump({"terms": [{"term": "리텐션", "name": "가", "explain": "x 뜻이에요."}]}, open(bad_name, "w", encoding="utf-8"), ensure_ascii=False)
        for env in ({"TRANSCRIPT_TERMS": "2"}, {"TRANSCRIPT_TERMS": "on"}, {"TRANSCRIPT_TERMS": "1", "TRANSCRIPT_TERMS_REFRESH_SEC": "x"},
                    {"TRANSCRIPT_TERMS": "1", "MAX_TRANSCRIPT_TERMS_CALLS_PER_MEETING": "x"},
                    {"TRANSCRIPT_TERMS": "1", "TRANSCRIPT_TERMS_GLOSSARY_PATH": os.path.join(d, "없음.json")},
                    {"TRANSCRIPT_TERMS": "1", "TRANSCRIPT_TERMS_GLOSSARY_PATH": broken},
                    {"TRANSCRIPT_TERMS": "1", "TRANSCRIPT_TERMS_GLOSSARY_PATH": bad_name}):
            try:
                terms_from_env(env)
                raise SystemExit(f"잘못된 설정을 못 잡음: {env}")
            except ConfigError:
                pass
    assert Publisher.from_env({"BACKEND_BASE_URL": "http://b"}).paths[TRANSCRIPT_TERMS] == "/internal/meetings/{meeting_id}/transcript-terms"
    assert Publisher.from_env({"BACKEND_BASE_URL": "http://b", "TRANSCRIPT_TERMS_PATH": "/x/{meeting_id}"}).paths[TRANSCRIPT_TERMS] == "/x/{meeting_id}"


def test_transcript_terms_flow(cap):
    """전사 속 용어(TRANSCRIPT_TERMS=1): 용어집 길과 모델 길로 찾은 용어 목록을 안건과 상관없이 따로 보낸다.
    안건 보드에는 용어 칸이 없다. 목록이 같으면 다시 보내지 않고, 회의가 끝나면 final 로 한 번 보낸다.
    꺼져 있으면(기본) 아무것도 보내지 않는다. 모델 실패는 다른 결과와 용어집 길을 막지 않는다"""
    from agenda_classifier import ClassifyCfg
    from transcript_terms import Glossary, TermsCfg, term_id
    import re as _re

    def fake_llm(user):
        out = []
        for m in _re.finditer(r"^\[(\d+)\] \d\d:\d\d (.*)$", user.split("[전사]\n", 1)[-1], _re.M):
            if "코호트" in m.group(2):
                out.append({"term": "코호트", "meaning": "비슷한 조건의 사용자 묶음이에요.", "evidence": [[int(m.group(1)), int(m.group(1))]], "confident": True})
        return json.dumps({"terms": out}, ensure_ascii=False)

    glossary = Glossary([{"term": "리텐션", "name": "리텐션 (Retention)", "aliases": ["retention"], "explain": "다시 찾는 사용자 비율이에요."},
                         {"term": "KPI", "explain": "목표 달성 정도를 재는 핵심 지표예요."}])

    def line(seq, text):
        return {"seq": seq, "startMs": (seq - 1) * 4000, "endMs": (seq - 1) * 4000 + 3000, "text": text, "kind": None,
                "lowConfidence": False, "recovered": False, "manual": False}
    lines = [line(1, "리텐션이 제일 중요해요"), line(2, "코호트로 나눠서 볼까요"), line(3, "retention 지표도 같이 봐요")]

    def build(**kw):
        sent = []
        pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0, terms_interval=0)
        reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0), **kw)
        return (reg, pub, lambda: [p for u, p in sent if u.endswith("/agenda-board")],
                lambda: [(u, p) for u, p in sent if "/transcript-terms" in u])

    expect = [{"id": term_id("리텐션"), "term": "리텐션", "name": "리텐션 (Retention)", "aliases": ["retention"], "text": "다시 찾는 사용자 비율이에요.",
               "origin": "GLOSSARY", "firstSeq": 1},
              {"id": term_id("코호트"), "term": "코호트", "aliases": [], "text": "비슷한 조건의 사용자 묶음이에요.", "origin": "AI_EXPLAIN", "firstSeq": 2}]

    # 1) 안건이 없는 회의: 안건 보드는 나가지 않아도 용어 목록은 나간다
    reg, pub, boards, terms_sent = build(terms_cfg=TermsCfg(min_new_lines=1), terms_llm=fake_llm, terms_glossary=glossary)
    mid, path = 61, "61"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert terms_sent() == [], "찾은 용어가 없으면 보내지 않는다"
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": lines, "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards() == [], "안건이 없으면 안건 보드는 지금처럼 나가지 않는다"
    got = terms_sent()
    # 용어집 길을 보낸 뒤 모델 길을 보낸다. 모델이 빨라 앞의 것이 아직 안 나갔으면 새 목록 하나로 합쳐질 수 있다(명세 3장). 순서는 7번에서 본다
    n1 = len(got)
    assert n1 in (1, 2) and all(u == "http://backend/internal/meetings/61/transcript-terms" for u, _ in got), got
    assert n1 == 1 or [t["term"] for t in got[0][1]["terms"]] == ["리텐션"], got
    p = got[-1][1]
    assert p["meetingId"] == mid and isinstance(p["version"], int) and p["final"] is False and p["terms"] == expect, p
    st = reg.status(path)["transcriptTerms"]
    assert st["terms"] == 2 and st["fromGlossary"] == 1 and st["fromAi"] == 1 and st["calls"] == 1, st

    # 2) 목록이 같으면 다시 보내지 않고, 바뀌면 version 이 커진다
    reg.receive_batch(path, {"meetingId": mid, "batch": 2, "lines": [line(4, "리텐션 얘기를 또 해요")], "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert len(terms_sent()) == n1, "같은 목록을 다시 보냄"
    reg.receive_batch(path, {"meetingId": mid, "batch": 3, "lines": [line(5, "KPI 도 정해야죠")], "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    got = terms_sent()
    assert len(got) == n1 + 1 and got[-1][1]["version"] > got[-2][1]["version"] and [t["term"] for t in got[-1][1]["terms"]] == ["리텐션", "코호트", "KPI"]

    # 3) 회의가 끝나면 바뀐 것이 없어도 final 로 한 번 보낸다. 로그와 상태에 용어·뜻이 남지 않는다
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 30000})
    assert reg.wait_idle(path) and pub.wait_idle()
    got = terms_sent()
    assert len(got) == n1 + 2 and got[-1][1]["final"] is True and got[-1][1]["terms"] == got[-2][1]["terms"] and got[-1][1]["version"] > got[-2][1]["version"]
    st = reg.status(path)
    assert st["errors"] == 0 and st["transcriptTerms"]["halted"] is None, st
    dump = json.dumps(st, ensure_ascii=False) + "\n".join(cap.rows)
    for secret in ("리텐션", "코호트", "다시 찾는 사용자", "묶음이에요"):
        assert secret not in dump, f"로그나 상태에 내용이 남음: {secret}"

    # 4) 안건이 있는 회의: 안건 보드에는 용어 칸이 없고, 용어 목록은 따로 나간다
    reg, pub, boards, terms_sent = build(terms_cfg=TermsCfg(min_new_lines=1), terms_llm=fake_llm, terms_glossary=glossary)
    mid, path = 62, "62"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": lines, "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards() and all("hints" not in b and "terms" not in b for b in boards())
    assert terms_sent()[-1][1]["terms"] == expect

    # 5) 꺼진 서버(기본): 용어 목록을 보내지 않고 상태도 null
    reg, pub, boards, terms_sent = build()
    mid, path = 63, "63"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": lines, "edits": []})
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 30000})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards() and terms_sent() == [] and reg.status(path)["transcriptTerms"] is None

    # 6) 모델이 계속 실패해도 안건 보드와 용어집 길의 용어는 나간다
    def boom(user):
        raise RuntimeError("모델 오류")
    reg, pub, boards, terms_sent = build(terms_cfg=TermsCfg(min_new_lines=1), terms_llm=boom, terms_glossary=glossary)
    mid, path = 64, "64"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": lines, "edits": []})
    assert reg.wait_idle(path) and pub.wait_idle()
    assert boards() and [t["term"] for t in terms_sent()[-1][1]["terms"]] == ["리텐션"]
    st = reg.status(path)["transcriptTerms"]
    assert st["errors"] >= 1 and st["fromGlossary"] == 1 and reg.status(path)["agendaClassification"]["errors"] == 0, st


    # 7) 용어는 분류 모델 호출을 기다리지 않는다. 분류 모델이 멈춰 있어도 용어집 용어가 먼저, 이어서 모델 길 용어도 나간다
    #    (용어는 안건 쪽과 따로 줄 저장소·대기열·일꾼을 쓴다. 안건 제목을 읽을 때 분류기 락에 막히지 않아야 한다)
    from agenda_classifier import make_llm as classify_make_llm
    echo_classify = classify_make_llm(ClassifyCfg())
    gate = threading.Event()

    def slow_classify(user):
        assert gate.wait(10), "시험이 분류 모델을 풀어 주지 않음"
        return echo_classify(user)

    def wait_for(cond, sec=5):
        deadline = time.time() + sec
        while time.time() < deadline and not cond():
            time.sleep(0.02)
        return cond()
    terms_gate = threading.Event()

    def slow_terms(user):
        assert terms_gate.wait(10), "시험이 용어 모델을 풀어 주지 않음"
        return fake_llm(user)
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0, terms_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0), classify_llm=slow_classify,
                   terms_cfg=TermsCfg(min_new_lines=1), terms_llm=slow_terms, terms_glossary=glossary)
    mid, path = 65, "65"
    term_puts = lambda: [p for u, p in sent if "/transcript-terms" in u]   # noqa: E731
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": lines, "edits": []})
    assert wait_for(lambda: term_puts()), ("분류·용어 모델이 멈춰 있어도 용어집 용어는 먼저 나가야 함", sent)
    assert [t["term"] for t in term_puts()[0]["terms"]] == ["리텐션"], term_puts()
    terms_gate.set()                                             # 용어 모델만 푼다. 분류 모델은 아직 멈춰 있다
    assert wait_for(lambda: [t["term"] for t in term_puts()[-1]["terms"]] == ["리텐션", "코호트"]), \
        ("분류 모델을 기다리지 않고 모델 길 용어도 나가야 함", term_puts())
    assert not any(u.endswith("/agenda-classification") for u, _ in sent), "분류가 끝나기 전이어야 함"
    gate.set()
    assert reg.wait_idle(path) and pub.wait_idle()
    assert any(u.endswith("/agenda-classification") for u, _ in sent)
    assert reg.status(path)["errors"] == 0

    # 8) 안건 쪽(분류 모델)이 멈춰 줄 묶음이 안건 대기열에 밀려도 용어는 계속 나가고,
    #    회의가 끝나면 안건 쪽을 기다리지 않고 용어 final 이 나간다
    gate2 = threading.Event()
    classify_hits = []

    def stuck_classify(user):
        classify_hits.append(1)
        assert gate2.wait(10), "시험이 분류 모델을 풀어 주지 않음"
        return echo_classify(user)
    sent = []
    pub = Publisher("http://backend", sender=lambda url, p: (sent.append((url, p)) or (True, False, 200)), board_interval=0, terms_interval=0)
    reg = Registry(cfg_from_env({}), publisher=pub, classify_cfg=ClassifyCfg(refresh_sec=0), classify_llm=stuck_classify,
                   terms_cfg=TermsCfg(min_new_lines=1), terms_llm=fake_llm, terms_glossary=glossary)
    mid, path = 66, "66"
    reg.receive_event(path, {"meetingId": mid, "event": "start", "atMs": 0})
    reg.receive_agendas(path, dict(load("agendas-with-attendees-put.json"), meetingId=mid))
    reg.receive_batch(path, {"meetingId": mid, "batch": 1, "lines": [line(1, "첫 안건부터 볼게요")], "edits": []})
    reg.receive_batch(path, {"meetingId": mid, "batch": 2, "lines": [line(2, "코호트로 나눠서 볼까요")], "edits": []})
    reg.receive_batch(path, {"meetingId": mid, "batch": 3, "lines": [line(3, "KPI 도 정해야죠")], "edits": []})
    # 밀린 묶음은 한꺼번에 넣고 용어집 길부터 돌므로 목록 순서는 찾은 순서다(KPI 가 먼저일 수 있다)
    assert wait_for(lambda: term_puts() and sorted(t["term"] for t in term_puts()[-1]["terms"]) == ["KPI", "코호트"]), \
        ("안건 쪽이 멈춰 묶음이 밀려도 용어는 나가야 함", term_puts())
    reg.receive_event(path, {"meetingId": mid, "event": "end", "atMs": 30000})
    assert wait_for(lambda: term_puts() and term_puts()[-1]["final"] is True), "안건 쪽을 기다리지 않고 용어 final 이 나가야 함"
    assert classify_hits and reg.meetings[path].queue.unfinished_tasks >= 3, \
        ("시험 조건: 분류 모델이 멈춰 있고 안건 대기열에 묶음·종료가 남아 있어야 함", len(classify_hits), reg.meetings[path].queue.unfinished_tasks)
    assert not any(u.endswith("/agenda-classification") for u, _ in sent), "안건 쪽은 아직 끝나지 않았어야 함"
    gate2.set()
    assert reg.wait_idle(path) and pub.wait_idle()
    assert any(u.endswith("/agenda-classification") for u, _ in sent)
    finals = [p for p in term_puts() if p["final"]]
    assert len(finals) == 1 and term_puts()[-1]["final"] is True, "용어 final 은 한 번, 마지막에"
    assert reg.status(path)["errors"] == 0 and reg.status(path)["transcriptTerms"]["calls"] >= 1

def main():
    cap = Capture()
    logging.getLogger("ai-service").addHandler(cap)
    logging.getLogger("ai-service").setLevel(logging.DEBUG)
    logging.getLogger("ai-service.publisher").setLevel(logging.DEBUG)
    test_config()
    test_flow(cap)
    test_meeting_cleanup()
    test_terms_worker_released()
    test_duplicate_seq(cap)
    test_live_publish(cap)
    test_agenda_flow(cap)
    test_agenda_rejects_and_not_ready()
    test_agenda_worker_isolated()
    test_status_recheck_config()
    test_summary_config()
    test_agenda_summary_flow(cap)
    test_agenda_summary_end()
    test_agenda_summary_isolated()
    test_parallel_config()
    test_parallel_same_result()
    test_parallel_runs_concurrently()
    test_live_runs_with_classify()
    test_sequential_order_kept()
    test_parallel_isolated()
    test_idle_flush_config()
    test_idle_flush_off_by_default()
    test_idle_flush_silence()
    test_idle_flush_pause()
    test_idle_flush_classify_wait()
    test_idle_flush_failure()
    test_worker_rest_config()
    test_worker_rest_off_by_default()
    test_worker_rest_and_resume()
    test_worker_rest_after_idle_flush()
    test_worker_rest_race()
    test_coalesce_config()
    test_coalesce_backlog()
    test_coalesce_isolated()
    test_publisher_board()
    test_classify_config()
    test_publisher_classification()
    test_publisher_retry()
    test_publisher_http()
    test_not_ready()
    test_rejects_and_warnings()
    test_failure_does_not_stop_worker()
    test_metrics()
    test_duration_buckets()
    test_cache_usage()
    test_llm_operation_hook()
    test_api()
    test_api_agenda()
    test_api_summary_edits()
    test_item_cfg()
    test_agenda_items_flow(cap)
    test_agenda_items_isolated()
    test_api_item_edits()
    test_api_decision_edits()
    test_api_status_edits()
    test_offtopic_cfg()
    test_agenda_offtopic_flow(cap)
    test_terms_config()
    test_transcript_terms_flow(cap)
    test_agenda_offtopic_isolated()
    test_api_offtopic_action()
    test_agenda_leftover_flow(cap)
    test_agenda_leftover_flush_classification()
    test_agenda_leftover_end_and_empty()
    test_agenda_leftover_isolated()
    test_agenda_today_summary_flow()
    test_agenda_today_summary_isolated()
    test_today_summary_example()
    test_no_agenda_flow()
    test_decision_points_flow(cap)
    test_no_decision_points_flow(cap)
    test_decision_points_examples()
    test_api_end_request()
    test_numeric_meeting_id()
    test_call_limit()
    print("수신 서버 자체 시험 통과 (설정, 묶음 번호 409, 요약 전송·재시도, 503, 잘못된 요청, 처리 실패, 토큰 지표, 로그에 전사 내용 없음, HTTP, "
          "안건 분류: 안건 목록·고친 분류 받기, 바뀐 줄만 전송, 고정, 종료 final, 실패 격리, 합쳐 보내기, 숫자 meetingId, "
          "안건 요약: 안건 보드 전송, 고친 요약 받기, 실패 격리, 1초 간격, "
          "의견·할 일: 참석자 명단 받기, 고친 항목 받기, 이름 다시 맞추기, 실패 격리, "
          "주제 변경: 새 안건 제안 보드 전송, 무시와 재알림, 종료 시 거둠, 제목 실패 격리, 무시 요청 HTTP, "
          "미결 안건: 종료 버튼 목록, flush, 이어서 논의하기, 종료 시 마지막 값, 빈 목록, 실패 격리, 요청 HTTP, "
          "오늘 회의 요약: 정리본 칸, 이월 후보 일치, 이어서 논의하기로 거둠, 종료 시 마지막 값, 실패 격리, 모델 호출 동시 수 상한, "
          "안건 없이 시작한 회의: 전체 묶음 보드, null 고침, 중간 추가 재분류, 종료 정리본, "
          "조용한 회의와 끝난 회의의 일꾼 정리)")


if __name__ == "__main__":
    main()
