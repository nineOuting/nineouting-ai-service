#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
안건별 요약 ragas 자동 평가 (AI-03)

eval_agenda_summary.py --items-out 으로 저장한 요약 결과(안건별 문장, 근거 줄)를 ragas 지표로 다시 채점한다.
요약을 새로 만들지 않으므로 유료 호출은 채점 모델에만 든다. 같은 회의로 만든 여러 버전의 결과를 한 번에 비교할 수 있다.

재는 것 (둘 다 ragas Faithfulness: 응답을 짧은 진술로 나눈 뒤 각 진술이 근거로 뒷받침되는지 판정한 비율)
  인용 충실도 (citation) : 요약 문장 하나 = 샘플 하나. 응답 = 문장, 근거 = 그 문장이 붙인 근거 전사 줄.
                           문장이 자기가 인용한 줄에 없는 내용을 말하면 내려간다 (지어냄, 뜻 변화).
  핵심 포함 (coverage)   : 안건 하나 = 샘플 하나. 응답 = 사람이 확정한 핵심 내용 목록, 근거 = 그 안건의 요약 문장 전체.
                           핵심 내용이 요약에 담겼으면 올라간다. 근거 줄 겹침으로 세던 근사(eval_agenda_summary)를 모델 판정으로 바꾼 것이다.
  ragas FactualCorrectness(recall)은 요약 쪽 주장 수까지 섞어 계산해서 핵심 포함 비율로 읽기 어려워 쓰지 않는다.

통과 기준은 두지 않는다 (보고 전용). 버전 사이의 비교와 사람 채점과의 일치를 본다.
결과 JSON 에는 전사와 요약 문장을 넣지 않는다 (문장 id, 안건 id, 점수, 개수, 토큰만).
--show-low 는 점수가 낮은 문장을 근거 줄과 함께 화면에만 보여 준다 (사람이 원인을 볼 때).

사용 (저장소 루트에서. ragas 는 requirements-eval.txt 로 따로 설치한다)
  # 모델 호출 없이 호출 수와 비용 어림만 (비용 0)
  python summary/eval_ragas_summary.py --items v8=data/.../v8.items.json --items v12=data/.../v12.items.json --dry-run
  # 유료 채점 (한 번만. 결과 파일이 이미 있으면 거부) -- 키는 환경변수 또는 저장소 루트 .env 로만
  python summary/eval_ragas_summary.py --items ... --paid-ok --out data/eval_ragas/R.json
  python summary/eval_ragas_summary.py --selftest      # 샘플 만들기와 집계 자체 시험 (비용 0, ragas 없이 돈다)
"""
import argparse
import asyncio
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from meeting_summary import load_jsonl_as_protocol_lines  # noqa: E402

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from shared.masking import mask  # noqa: E402

DEFAULTS = {
    "transcript": "data/meeting1_full_transcript.jsonl",
    "agendas": "data/eval_agenda/agendas.json",
    "keypoints": "data/eval_agenda_summary/keypoints.json",
}
# 100만 토큰당 달러. OpenAI 공식 모델·가격 페이지 (2026-11-19 확인). 캐시 할인은 넣지 않는다
PRICES = {"gpt-6-luna": {"in": 0.10, "out": 0.50}}
KRW_PER_USD = 1400
OUT_TOK_PER_CALL_EST = 500          # 어림용: 호출 한 번의 출력(진술 목록이나 판정 JSON + 생각 토큰). 실측으로 고친다
CALLS_PER_SAMPLE = 2                # Faithfulness: 진술 나누기 1번 + 판정 1번


# --------------------------------------------------------------------------------------
# 입력
# --------------------------------------------------------------------------------------
def load_items(path, mode):
    """요약 결과 파일 -> (프롬프트 버전, {안건 id: [문장 항목]})."""
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if mode not in d.get("modes", {}):
        sys.exit(f"{path}: 모드 '{mode}' 결과가 없습니다 (있는 모드: {', '.join(d.get('modes', {}))})")
    return d.get("promptVersion"), d["modes"][mode]["agendas"]


def parse_items_arg(spec):
    """'이름=경로' 또는 '경로'. 이름이 없으면 파일의 promptVersion 을 쓴다."""
    if "=" in spec and not os.path.exists(spec):
        name, path = spec.split("=", 1)
        return name.strip(), path.strip()
    return None, spec


def line_text(ln):
    return f"[{ln['id']}] {ln['text']}"


def build_samples(items_by_agenda, lines_by_id, agendas, keypoints):
    """채점할 샘플과, 모델 없이 정해지는 결과(근거 없음, 요약 없음)를 만든다."""
    by_id = {a["agendaId"]: a for a in agendas}
    samples, fixed = [], []
    for aid in sorted(set(items_by_agenda) | set(keypoints), key=lambda x: (len(x), x)):
        items = items_by_agenda.get(aid, [])
        a = by_id.get(aid, {})
        question = f"회의 안건 '{a.get('title', aid)}'에서 나온 이야기를 요약해 줘."
        # 요약기는 안건 제목과 결정할 사항을 보고 쓴다. 근거에도 넣지 않으면 ragas 가 질문의 안건 제목으로 진술을 풀어 쓴 뒤
        # (예: "끄는 식으로 했다" -> "클라우드 자원을 껐다") 근거 줄에 그 말이 없다고 틀렸다고 본다 (2026-12-01 시험 채점에서 확인)
        header = f"[안건] {a.get('title', aid)}" + (f" (결정할 사항: {a['decisionPoint']})" if a.get("decisionPoint") else "")
        for it in items:
            ctx = [line_text(lines_by_id[s]) for s in it.get("evidenceSeqs", []) if s in lines_by_id]
            base = {"kind": "citation", "agendaId": aid, "itemId": it["id"]}
            if not ctx:
                fixed.append({**base, "score": None, "note": "noEvidence"})
                continue
            samples.append({**base, "user_input": question, "response": it["text"], "contexts": [header] + ctx})
        kps = keypoints.get(aid, [])
        if not kps:
            continue
        base = {"kind": "coverage", "agendaId": aid, "keypoints": len(kps)}
        if not items:
            fixed.append({**base, "score": 0.0, "note": "noSummary"})
            continue
        samples.append({**base, "user_input": question,
                        "response": "\n".join(k["text"] for k in kps),
                        "contexts": [header] + [it["text"] for it in items]})
    return samples, fixed


_SEP = "\n\n<<<RAGAS_FIELD>>>\n\n"


def mask_sample(s):
    """ragas 는 OpenAI 를 직접 부르므로 call_llm 의 가리기를 거치지 않는다. 보내기 전에 같은 규칙(shared/masking.py)으로 가린다.
    질문, 응답, 근거를 한 번에 가려서 같은 값은 모든 칸에서 같은 대체 표시가 된다. 점수만 받으므로 되돌리지 않는다."""
    fields = [s["user_input"], s["response"]] + list(s["contexts"])
    masked, _table = mask(_SEP.join(fields))
    parts = masked.split(_SEP)
    if len(parts) != len(fields):           # 구분자가 깨졌으면 원문을 보내지 않고 멈춘다
        raise ValueError("가리기 뒤 칸 수가 달라짐")
    return {**s, "user_input": parts[0], "response": parts[1], "contexts": parts[2:]}


# --------------------------------------------------------------------------------------
# 집계
# --------------------------------------------------------------------------------------
def _mean(xs):
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return round(sum(xs) / len(xs), 4) if xs else None


def aggregate(rows):
    """rows: 샘플별 결과 {"kind", "agendaId", "score", ...}. 버전 하나의 요약."""
    cit = [r for r in rows if r["kind"] == "citation"]
    cov = [r for r in rows if r["kind"] == "coverage"]
    cit_scores = [r["score"] for r in cit if r.get("score") is not None and not math.isnan(r["score"])]
    kp_total = sum(r["keypoints"] for r in cov)
    kp_covered = sum(r["score"] * r["keypoints"] for r in cov if r.get("score") is not None and not math.isnan(r["score"]))
    return {
        "citation": {
            "sentences": len(cit),
            "scored": len(cit_scores),
            "mean": _mean(cit_scores),
            "min": min(cit_scores) if cit_scores else None,
            "fullySupported": sum(1 for x in cit_scores if x >= 0.999),
            "below0_8": sum(1 for x in cit_scores if x < 0.8),
            "below0_5": sum(1 for x in cit_scores if x < 0.5),
            "noEvidence": sum(1 for r in cit if r.get("note") == "noEvidence"),
            "errors": sum(1 for r in cit if r.get("error")),
        },
        "coverage": {
            "agendas": len(cov),
            "keypoints": kp_total,
            "weighted": round(kp_covered / kp_total, 4) if kp_total else None,     # 핵심 내용 수로 가중한 평균
            "perAgenda": {r["agendaId"]: r.get("score") for r in cov},
            "errors": sum(1 for r in cov if r.get("error")),
        },
    }


def cost_of(tin, tout, model):
    p = PRICES.get(model)
    if not p:
        return {"inTokens": tin, "outTokens": tout, "usd": None, "krw": None, "note": f"{model} 단가 미등록"}
    usd = tin / 1e6 * p["in"] + tout / 1e6 * p["out"]
    return {"inTokens": tin, "outTokens": tout, "usd": round(usd, 4), "krw": round(usd * KRW_PER_USD, 1)}


# --------------------------------------------------------------------------------------
# ragas (유료 실행과 어림에서만 불러온다)
# --------------------------------------------------------------------------------------
def estimate_tokens(samples):
    """ragas 지시문을 실제로 만들어 입력 토큰을 센다. 판정 단계의 진술은 응답 문장을 그대로 넣어 근사한다."""
    import tiktoken
    from ragas.metrics.collections.faithfulness.util import (NLIStatementInput, NLIStatementPrompt,
                                                             StatementGeneratorInput, StatementGeneratorPrompt)
    enc = tiktoken.get_encoding("o200k_base")
    gen, nli = StatementGeneratorPrompt(), NLIStatementPrompt()
    tin = 0
    for s in samples:
        tin += len(enc.encode(gen.to_string(StatementGeneratorInput(question=s["user_input"], answer=s["response"]))))
        stmts = [x for x in s["response"].replace("\n", ". ").split(". ") if x.strip()]
        tin += len(enc.encode(nli.to_string(NLIStatementInput(context="\n".join(s["contexts"]), statements=stmts))))
    return tin


class UsageCounter:
    def __init__(self):
        self.calls, self.tin, self.tout, self.errors = 0, 0, 0, 0


def make_metric(model, effort, usage):
    from openai import AsyncOpenAI
    from ragas.llms.base import llm_factory
    from ragas.metrics.collections import Faithfulness

    client = AsyncOpenAI()
    orig = client.chat.completions.create

    async def counted(*a, **k):                     # 실제 사용 토큰을 센다 (생각 토큰은 completion_tokens 에 들어 있다)
        usage.calls += 1
        r = await orig(*a, **k)
        u = getattr(r, "usage", None)
        if u is not None:
            usage.tin += u.prompt_tokens or 0
            usage.tout += u.completion_tokens or 0
        return r

    client.chat.completions.create = counted
    kw = {"max_tokens": 4096}
    if effort:
        kw["reasoning_effort"] = effort
    return Faithfulness(llm=llm_factory(model, client=client, **kw))


async def score_samples(samples, metric, concurrency):
    sem = asyncio.Semaphore(concurrency)

    async def one(s):
        async with sem:
            out = {k: v for k, v in s.items() if k not in ("user_input", "response", "contexts")}
            try:
                m = mask_sample(s)
                r = await metric.ascore(user_input=m["user_input"], response=m["response"], retrieved_contexts=m["contexts"])
                out["score"] = float(r.value) if r.value is not None else None
            except Exception as e:                  # 샘플 하나가 실패해도 나머지는 계속한다. 내용은 남기지 않고 종류만 적는다
                out["score"], out["error"] = None, type(e).__name__
            return out

    return await asyncio.gather(*(one(s) for s in samples))


# --------------------------------------------------------------------------------------
def selftest():
    lines = {i: {"id": i, "text": f"줄{i}"} for i in range(1, 11)}
    agendas = [{"agendaId": "a1", "title": "가", "decisionPoint": "가를 정한다"}, {"agendaId": "a2", "title": "나"}, {"agendaId": "a3", "title": "다"}]
    items = {"a1": [{"id": "e-1", "text": "문장1", "evidenceSeqs": [1, 2]}, {"id": "e-2", "text": "문장2", "evidenceSeqs": [99]}],
             "a2": [{"id": "e-3", "text": "문장3", "evidenceSeqs": [5]}]}
    kps = {"a1": [{"id": "k1", "text": "핵심1"}, {"id": "k2", "text": "핵심2"}], "a3": [{"id": "k3", "text": "핵심3"}]}
    samples, fixed = build_samples(items, lines, agendas, kps)
    kinds = [(s["kind"], s["agendaId"], s.get("itemId")) for s in samples]
    assert kinds == [("citation", "a1", "e-1"), ("coverage", "a1", None), ("citation", "a2", "e-3")], kinds
    assert samples[0]["contexts"] == ["[안건] 가 (결정할 사항: 가를 정한다)", "[1] 줄1", "[2] 줄2"], samples[0]["contexts"]
    assert samples[0]["user_input"] == "회의 안건 '가'에서 나온 이야기를 요약해 줘." and samples[2]["contexts"][0] == "[안건] 나"
    assert samples[1]["response"] == "핵심1\n핵심2" and samples[1]["contexts"] == ["[안건] 가 (결정할 사항: 가를 정한다)", "문장1", "문장2"]
    assert samples[1]["keypoints"] == 2
    assert {(f["kind"], f["agendaId"], f["note"]) for f in fixed} == {("citation", "a1", "noEvidence"), ("coverage", "a3", "noSummary")}
    # 집계: 문장 점수 1.0, 0.5, NaN(진술 없음), 근거 없음 1개 / 핵심: a1 2개 중 0.5, a3 1개 0
    rows = [{"kind": "citation", "agendaId": "a1", "itemId": "e-1", "score": 1.0},
            {"kind": "citation", "agendaId": "a2", "itemId": "e-3", "score": 0.5},
            {"kind": "citation", "agendaId": "a2", "itemId": "e-4", "score": float("nan")},
            {"kind": "citation", "agendaId": "a1", "itemId": "e-2", "score": None, "note": "noEvidence"},
            {"kind": "coverage", "agendaId": "a1", "keypoints": 2, "score": 0.5},
            {"kind": "coverage", "agendaId": "a3", "keypoints": 1, "score": 0.0, "note": "noSummary"}]
    g = aggregate(rows)
    c = g["citation"]
    assert (c["sentences"], c["scored"], c["mean"], c["min"], c["fullySupported"], c["below0_8"], c["below0_5"], c["noEvidence"]) == \
        (4, 2, 0.75, 0.5, 1, 1, 0, 1), c
    assert g["coverage"]["weighted"] == round(1 / 3, 4) and g["coverage"]["perAgenda"] == {"a1": 0.5, "a3": 0.0}, g["coverage"]
    # 실패한 샘플은 점수 없이 세고, 평균에서 빠진다
    g = aggregate(rows + [{"kind": "citation", "agendaId": "a1", "itemId": "e-9", "score": None, "error": "APIError"}])
    assert g["citation"]["errors"] == 1 and g["citation"]["mean"] == 0.75
    # 비용: gpt-6-luna 100만 입력 + 100만 출력 = 0.60달러
    assert cost_of(1_000_000, 1_000_000, "gpt-6-luna")["usd"] == 0.6 and cost_of(1, 1, "x")["usd"] is None
    # 이름=경로 형식
    assert parse_items_arg("v8=/no/such/file.json") == ("v8", "/no/such/file.json")
    # 가짜 지표로 비동기 채점 경로 (실패 한 건 포함)
    class R:
        def __init__(self, v):
            self.value = v

    class Fake:
        async def ascore(self, user_input, response, retrieved_contexts):
            if response == "문장3":
                raise RuntimeError("x")
            return R(1.0)

    out = asyncio.run(score_samples(samples, Fake(), 2))
    assert [o["score"] for o in out] == [1.0, 1.0, None] and out[2]["error"] == "RuntimeError"
    assert not any("response" in o or "contexts" in o for o in out)        # 결과에 문장·전사가 남지 않는다
    # 가리기: 응답과 근거에 같은 번호가 있으면 같은 대체 표시가 되고, 원래 번호는 모델로 가지 않는다
    seen = []

    class Spy:
        async def ascore(self, user_input, response, retrieved_contexts):
            seen.append((user_input, response, list(retrieved_contexts)))
            return R(1.0)

    phone = {"kind": "citation", "agendaId": "a1", "itemId": "e-1", "user_input": "질문",
             "response": "연락처는 010-1234-5678이라고 했어요", "contexts": ["[1] 제 번호 010-1234-5678이에요", "[2] 네"]}
    asyncio.run(score_samples([phone], Spy(), 1))
    q, resp, ctx = seen[0]
    assert "010-1234-5678" not in resp + "".join(ctx) and "<PHONE_1>" in resp and "<PHONE_1>" in ctx[0] and ctx[1] == "[2] 네", seen
    assert q == "질문" and len(ctx) == 2
    print("eval_ragas_summary selftest OK")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", action="append", help="요약 결과 파일. '이름=경로' 또는 경로 (여러 번)")
    ap.add_argument("--mode", default="gold", help="요약 결과 파일 안의 모드 (gold: 사람이 확정한 분류로 만든 요약)")
    ap.add_argument("--transcript", default=DEFAULTS["transcript"])
    ap.add_argument("--agendas", default=DEFAULTS["agendas"])
    ap.add_argument("--keypoints", default=DEFAULTS["keypoints"])
    ap.add_argument("--model", default="gpt-6-luna", help="채점 모델 (OpenAI)")
    ap.add_argument("--effort", default="low", help="채점 모델의 추론 강도 (빈 값이면 모델 기본)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true", help="모델을 부르지 않고 샘플 수, 호출 수, 비용 어림만")
    ap.add_argument("--paid-ok", action="store_true", help="유료 호출 허용 (호출 수와 비용을 확인한 뒤에만)")
    ap.add_argument("--out", help="결과 JSON 경로 (유료 실행은 이미 있으면 거부)")
    ap.add_argument("--show-low", type=float, help="이 점수 미만인 문장을 근거 줄과 함께 화면에만 보여 준다")
    ap.add_argument("--resume", help="앞선 결과 JSON. 실패(error)한 샘플만 다시 채점하고 나머지 점수는 옮긴다 (--out 은 새 파일)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return
    if not a.items:
        sys.exit("--items 가 필요합니다")
    paid = not a.dry_run
    if paid and not a.paid_ok:
        sys.exit("유료 호출입니다. --dry-run 으로 호출 수와 비용을 확인한 뒤 --paid-ok 를 붙이세요")
    if paid and (not a.out or os.path.exists(a.out)):
        sys.exit("유료 실행은 --out 이 필요하고, 그 파일이 이미 있으면 다시 돌리지 않습니다 (한 번만)")

    lines = load_jsonl_as_protocol_lines(a.transcript)
    lines_by_id = {ln["id"]: ln for ln in lines}
    with open(a.agendas, encoding="utf-8") as f:
        agendas = json.load(f)["agendas"]
    with open(a.keypoints, encoding="utf-8") as f:
        kp = json.load(f)
    if not kp.get("confirmed"):
        sys.exit("핵심 내용 파일이 확정되지 않았습니다 (confirmed 가 true 가 아님)")
    keypoints = kp["agendas"]

    runs = []
    for spec in a.items:
        name, path = parse_items_arg(spec)
        version, items = load_items(path, a.mode)
        samples, fixed = build_samples(items, lines_by_id, agendas, keypoints)
        runs.append({"name": name or version or os.path.basename(path), "file": os.path.relpath(path, ROOT) if os.path.isabs(path) else path,
                     "promptVersion": version, "samples": samples, "fixed": fixed})

    n_samples = sum(len(r["samples"]) for r in runs)
    result = {"metric": "ragas Faithfulness (citation: 문장 vs 근거 줄, coverage: 핵심 내용 vs 안건 요약)",
              "ragasVersion": None, "model": a.model, "effort": a.effort or None, "mode": a.mode,
              "transcript": a.transcript, "keypoints": a.keypoints, "dryRun": a.dry_run, "runs": {}}
    try:
        import ragas
        result["ragasVersion"] = ragas.__version__
    except ImportError:
        sys.exit("ragas 가 없습니다. pip install -r requirements-eval.txt")

    if a.dry_run:
        tin = estimate_tokens([s for r in runs for s in r["samples"]])
        calls = n_samples * CALLS_PER_SAMPLE
        for r in runs:
            result["runs"][r["name"]] = {"file": r["file"], "promptVersion": r["promptVersion"],
                                         "citationSamples": sum(1 for s in r["samples"] if s["kind"] == "citation"),
                                         "coverageSamples": sum(1 for s in r["samples"] if s["kind"] == "coverage"),
                                         "fixed": len(r["fixed"])}
        result["estimate"] = {"samples": n_samples, "calls": calls, **cost_of(tin, calls * OUT_TOK_PER_CALL_EST, a.model),
                              "note": f"입력은 ragas 지시문을 tiktoken o200k_base 로 센 값, 출력은 호출당 {OUT_TOK_PER_CALL_EST}토큰 가정"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    import eval_agenda_status as eas
    eas.load_dotenv(os.path.join(ROOT, ".env"))
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY 를 찾지 못했습니다 (환경변수와 저장소 루트 .env 모두 비어 있음). 호출하지 않고 끝냅니다")
    prev = None
    if a.resume:                                    # 앞선 결과에서 실패한 샘플만 다시 채점하고, 나머지 점수는 그대로 옮긴다
        with open(a.resume, encoding="utf-8") as f:
            prev = json.load(f)
        result["resumedFrom"] = {"file": a.resume, "usage": prev.get("usage")}
    usage = UsageCounter()
    metric = make_metric(a.model, a.effort, usage)
    t0 = time.time()

    async def score_runs():                         # 이벤트 루프 하나에서 모두 돈다. 비동기 클라이언트는 만든 루프에 묶인다
        out = []
        for r in runs:
            todo, kept = r["samples"], []
            if prev is not None:
                old = {key_of(x): x for x in prev["runs"].get(r["name"], {}).get("rows", [])}
                kept = [old[key_of(s)] for s in r["samples"] if key_of(s) in old and not old[key_of(s)].get("error")]
                todo = [s for s in r["samples"] if key_of(s) not in old or old[key_of(s)].get("error")]
            out.append(kept + await score_samples(todo, metric, a.concurrency) + r["fixed"])
        return out

    for r, rows in zip(runs, asyncio.run(score_runs())):
        result["runs"][r["name"]] = {"file": r["file"], "promptVersion": r["promptVersion"], "summary": aggregate(rows),
                                     "rows": sorted(rows, key=lambda x: (x["kind"], len(x["agendaId"]), x["agendaId"], x.get("itemId") or ""))}
        if a.show_low is not None:
            show_low(r, rows, lines_by_id, a.show_low)
    result["usage"] = {"calls": usage.calls, **cost_of(usage.tin, usage.tout, a.model), "seconds": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "runs"}, ensure_ascii=False, indent=2))
    for name, r in result["runs"].items():
        print(name, json.dumps(r["summary"], ensure_ascii=False))


def key_of(x):
    return (x["kind"], x["agendaId"], x.get("itemId"))


def show_low(run, rows, lines_by_id, threshold):
    """점수가 낮은 문장을 화면에만 보여 준다 (결과 파일에는 저장하지 않는다)."""
    text = {s["itemId"]: s for s in run["samples"] if s["kind"] == "citation"}
    low = [x for x in rows if x["kind"] == "citation" and x.get("score") is not None and x["score"] < threshold]
    if not low:
        return
    print(f"\n[화면에만 표시 - 결과 파일에는 저장하지 않음] {run['name']}: 인용 충실도 {threshold} 미만 문장 {len(low)}개", file=sys.stderr)
    for x in low:
        s = text[x["itemId"]]
        print(f"  {x['agendaId']} {x['itemId']} 점수 {x['score']:.2f}\n    문장: {s['response']}", file=sys.stderr)
        for c in s["contexts"]:
            print(f"      {c}", file=sys.stderr)


if __name__ == "__main__":
    main()
