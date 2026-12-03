"""회의록 초안 만들기 전체 흐름. 명세 2·3·6·7장

  요청 dict → 재료 → (재료가 있으면) AI 배치·검사 → 줄과 칸 → 결과 콜백 본문 dict
  previousLines 가 있으면 다시 배치 (명세 8장): 재료는 이전 줄에서 만들고(relayout.py),
  이전 초안에 없던 요약 항목은 AI 에 보내지 않고 unplaced 로, AI 가 넣지 못한 이전 줄은 unplacedLines 로 돌려준다

  재료가 0개        AI 를 부르지 않고 AI 가 채우는 필드는 모두 "해당 내용 없음"
  AI 채움 필드 0개  AI 를 부르지 않고 모든 재료를 unplaced(이전 줄은 unplacedLines)로
양식 필드 (명세 v0.7): AI 에는 AI 가 채우는 필드만 칸 목록으로 넘기고, 돌아온 칸 번호를 양식 필드 위치로 되돌린다.
사용자가 채우는 필드·머리글·바닥글은 받은 그대로 돌려준다. v0.6 요청(template.items)은 결과도 v0.6 모양이다.
STT 오인식 교정 (명세 7.7): 처음 초안에서 재료를 만든 뒤 칸을 고르기 전에 AI 를 한 번 더 불러 "잘못 적힌 말 → 맞는 표기" 쌍만 받고,
  코드가 검사해 통과한 것만 재료 글에 반영한다 (correction.py). 교정이 실패해도 교정 없이 초안을 만든다. 다시 배치에서는 하지 않는다.
  correction=False 면 부르지 않는다 (배포 설정 MINUTES_CORRECTION=0)
  통과한 쌍 중 맞는 표기가 요청 안에 있던 것은 결과 corrections 로도 돌려준다 (명세 5.11, SCRUM-474. correction.to_send).
  교정을 끄거나, 실패하거나, 다시 배치거나, AI 를 부르지 않는 경우는 빈 목록
문장 다듬기 (명세 7.8, SCRUM-218): 처음 초안에서 배치 뒤·표 채우기 전에, 칸(글·표 필드)에 놓인 재료의 글을 회의록 문체로 맞춘다 (polish.py).
  표 칸은 다듬은 글에서 뽑는다 (SCRUM-487)
  읽은 값이 붙은 수 인용은 코드가 늘 바꾸고(①), polish=True 면 AI 가 다시 쓴 글을 코드가 검사해 통과한 줄만 쓴다(②③).
  다듬기가 실패해도 ① 의 글로 초안을 만든다. 다시 배치에서는 하지 않는다 (이전 줄 글 그대로). polish=False 면 ② 를 하지 않는다
AI 가 채우는 표 필드 (명세 7.6): 배치 뒤 재료가 놓인 표 필드마다 AI 를 한 번 더 불러 열과 칸을 정한다 (table.py).
  표 하나라도 실패하면 초안 전체가 실패한다 (그 표만 비워 보내면 사용자가 모르고 빈 표를 받으므로)
  재료가 상한 초과  AI 를 부르지 않고 FAILED / INPUT_TOO_LONG (AI 에 넘길 재료 수. 다시 배치는 이전 줄 수)
  AI 실패           FAILED / LLM_TIMEOUT · LLM_FAILED · CHECK_FAILED

요청 검사(형식 오류 → 400)는 이 함수를 부르기 전에 한다 (request.validate_request). 여기서는 다시 하지 않는다.
로그에는 요청 번호, 회의록 번호, 개수(묶는 기준을 받은 글 필드 수 grouped, 교정 쌍·반영 수 포함), 시도 횟수, 상태, 오류 코드, 토큰, 걸린 시간만 남긴다. 요약·칸 이름·초안 글은 남기지 않는다.
"""
import logging
import time

from .correction import CORRECTION_KIND, Correction, correct, to_send
from .lines import build_sections, group, unplaced_lines
from .materials import build_materials
from .models import NO_GROUPING, TABLE, Placement
from .placement import RELAYOUT_KIND, Prompt, load_prompt, place
from .polish import POLISH_KIND, Polish, polish as polish_lines
from .relayout import build_relayout
from .request import template_fields
from .table import TABLE_KIND, fill

log = logging.getLogger("minutes.draft")

MAX_MATERIALS = 300
INPUT_TOO_LONG = "INPUT_TOO_LONG"
INTERNAL_ERROR = "INTERNAL_ERROR"               # 작업자가 쓴다: 예상하지 못한 오류로 다시 시도해도 끝내 못 만듦
SUCCEEDED, FAILED = "SUCCEEDED", "FAILED"
MESSAGES = {                                    # 실패 설명. 요약·초안 내용은 넣지 않는다
    INPUT_TOO_LONG: "요약 항목이나 이전 줄이 너무 많음",
    INTERNAL_ERROR: "초안을 만드는 중 알 수 없는 오류",
    "LLM_TIMEOUT": "AI 응답 시간 초과",
    "LLM_FAILED": "AI 호출 실패",
    "CHECK_FAILED": "AI 결과가 검사를 통과하지 못함",
}


def make_draft(body: dict, llm, timeout_s: float = 60.0, max_retries: int = 2, prompt: Prompt | None = None,
               call_retries: int = 1, relayout_prompt: Prompt | None = None, table_prompt: Prompt | None = None,
               correction_prompt: Prompt | None = None, correction: bool = True,
               polish_prompt: Prompt | None = None, polish: bool = True, polish_chunk: int = 0) -> dict:
    """결과 콜백 본문(명세 3.1·3.2)을 돌려준다. 다시 배치에는 relayout_prompt, 표 채우기에는 table_prompt,
    오인식 교정에는 correction_prompt, 문장 다듬기에는 polish_prompt 를 쓴다 (없으면 각 종류의 가장 큰 번호)."""
    t0 = time.monotonic()
    request_id, template = body["requestId"], body["template"]
    fields, v07 = template_fields(template)
    ai_fields = [i for i, f in enumerate(fields) if f.ai_fill]        # AI 가 보는 칸 번호 → 양식 필드 위치
    items = [fields[i] for i in ai_fields]                             # 이름과 설명을 AI 에 넘긴다
    extra = {"header": template.get("header"), "footer": template.get("footer")} if v07 else None
    previous = body.get("previousLines") or []
    if previous:
        materials, unreferenced = build_relayout(body["agendas"], body["summary"], previous)
    else:
        materials, unreferenced = build_materials(body["agendas"], body["summary"]), []
    tag = (f"request_id={request_id} minutes={body.get('minutesId')} fields={len(fields)} ai_fields={len(items)}"
           f" materials={len(materials)}"
           f" previous={len(previous)}")
    not_sent = [m.source() for m in unreferenced]      # 이전 초안에 없던 요약 항목 (다시 배치)
    corrections: list[dict] = []                         # 결과 corrections (명세 5.11)

    if len(materials) > MAX_MATERIALS:
        log.warning("초안 실패 %s error=%s", tag, INPUT_TOO_LONG)
        return failed(request_id, INPUT_TOO_LONG, f"{MESSAGES[INPUT_TOO_LONG]} ({len(materials)}개, 상한 {MAX_MATERIALS}개)")

    if not materials or not items:
        # 재료가 없거나 AI 가 채울 필드가 없으면 AI 를 부르지 않는다. 재료는 모두 넣지 못한 것으로 돌려준다
        nothing = Placement(sections={}, unplaced=tuple(m.ref for m in materials))
        sections, unplaced = build_sections(fields, materials, nothing, v07)
        log.info("초안 완료 %s attempts=0 ms=%d", tag, _ms(t0))
        return succeeded(request_id, sections, not_sent + unplaced, unplaced_lines(materials, nothing, previous), extra)

    if previous:
        prompt = relayout_prompt or load_prompt(kind=RELAYOUT_KIND)
    else:
        prompt = prompt or load_prompt()
        if correction:
            correction_prompt = correction_prompt or load_prompt(kind=CORRECTION_KIND)
            fixed = correct(materials, body["agendas"], body["summary"], llm, timeout_s, correction_prompt, call_retries)
            materials, corrections = fixed.materials, to_send(fixed)
            tag += _correction_tag(correction_prompt, fixed) + f" correction_sent={len(corrections)}"
        else:
            tag += " correction=off"
    outcome = place(items, materials, llm, timeout_s, max_retries, prompt, call_retries)
    tag += (f" prompt={prompt.version} attempts={outcome.attempts}"
            f" in_tokens={outcome.input_tokens} out_tokens={outcome.output_tokens}")
    if outcome.fallback_calls:                              # 폴백 모델이 답한 횟수. 폴백이 없으면 남기지 않는다
        tag += f" fallback_calls={outcome.fallback_calls}"
    if outcome.placement is None:
        log.warning("초안 실패 %s error=%s ms=%d", tag, outcome.error_code, _ms(t0))
        return failed(request_id, outcome.error_code, MESSAGES[outcome.error_code])

    placement = outcome.placement
    placement = Placement(sections={ref: ai_fields[i] for ref, i in placement.sections.items()},
                          unplaced=placement.unplaced,
                          grouping={ai_fields[i]: by for i, by in placement.grouping.items()})
    if not previous:
        # 표 칸도 다듬은 글에서 뽑도록 표 채우기보다 먼저 한다 (SCRUM-487. 전에는 글 필드만, 표 채우기 뒤에 했다)
        polish_prompt = polish_prompt or load_prompt(kind=POLISH_KIND)
        polished = polish_lines(materials, set(placement.sections), llm, timeout_s, polish_prompt, call_retries,
                                enabled=polish, chunk=polish_chunk)
        materials = polished.materials
        tag += _polish_tag(polish_prompt, polished, polish) + (f" polish_chunk={polish_chunk}" if polish and polish_chunk else "")
    table_prompt = table_prompt or load_prompt(kind=TABLE_KIND)
    tables, calls, tokens_in, tokens_out, fallbacks = {}, 0, 0, 0, 0
    for i, ms in enumerate(group(len(fields), materials, placement)):
        if not (ms and fields[i].type == TABLE):            # 놓인 재료가 없는 표는 AI 를 부르지 않는다
            continue
        filled = fill(fields[i], ms, llm, timeout_s, max_retries, table_prompt, call_retries)
        calls, tokens_in, tokens_out = (calls + filled.attempts, tokens_in + filled.input_tokens,
                                        tokens_out + filled.output_tokens)
        fallbacks += filled.fallback_calls
        if filled.placement is None:
            tag += f" table_prompt={table_prompt.version} table_attempts={calls}" + _fallback_tag(fallbacks)
            log.warning("초안 실패 %s error=%s at=table ms=%d", tag, filled.error_code, _ms(t0))
            return failed(request_id, filled.error_code, MESSAGES[filled.error_code])
        tables[i] = filled.placement
    if tables:
        tag += (f" tables={len(tables)} table_prompt={table_prompt.version} table_attempts={calls}"
                f" table_in_tokens={tokens_in} table_out_tokens={tokens_out}" + _fallback_tag(fallbacks))
    sections, unplaced = build_sections(fields, materials, placement, v07, tables)
    unplaced = not_sent + unplaced
    lost_lines = unplaced_lines(materials, placement, previous)
    lines = sum(len(s["evidence"]) for s in sections)
    grouped = sum(by != NO_GROUPING for i, by in placement.grouping.items() if fields[i].type != TABLE)
    log.info("초안 완료 %s lines=%d unplaced=%d unplaced_lines=%d grouped=%d ms=%d",
             tag, lines, len(unplaced), len(lost_lines), grouped, _ms(t0))
    return succeeded(request_id, sections, unplaced, lost_lines, extra, corrections)


def _correction_tag(prompt: Prompt, c: Correction) -> str:
    """교정 단계의 개수·토큰. 실패면 오류 코드를 붙인다 (초안은 교정 없이 계속 만든다)."""
    tag = (f" correction_prompt={prompt.version} correction_attempts={c.attempts} fixes={c.fixes} applied={c.applied} guessed={c.guessed} respelled={c.respelled}"
           f" corrected={c.changed} correction_in_tokens={c.input_tokens} correction_out_tokens={c.output_tokens}")
    if c.fallback_calls:
        tag += f" correction_fallback_calls={c.fallback_calls}"
    return tag + (f" correction_error={c.error_code}" if c.error_code else "")


def _polish_tag(prompt: Prompt, p: Polish, enabled: bool) -> str:
    """다듬기 단계의 개수·토큰. sent 는 다듬을 줄 수, polished 는 다듬은 글을 쓴 줄 수, failed 는 검사별 걸린 줄 수."""
    if not enabled:
        return " polish=off"
    tag = (f" polish_prompt={prompt.version} polish_attempts={p.attempts} polish_sent={p.sent} polish_done={p.polished}"
           f" polish_in_tokens={p.input_tokens} polish_out_tokens={p.output_tokens}")
    if p.retried:
        tag += f" polish_retried={p.retried}"
    if p.failed:
        tag += " polish_failed=" + ",".join(f"{k}:{v}" for k, v in sorted(p.failed.items()))
    if p.fallback_calls:
        tag += f" polish_fallback_calls={p.fallback_calls}"
    return tag + (f" polish_error={p.error_code}" if p.error_code else "")


def _fallback_tag(count) -> str:
    """표 채우기에서 폴백 모델이 답한 횟수. 없으면 남기지 않는다."""
    return f" table_fallback_calls={count}" if count else ""


def succeeded(request_id, sections, unplaced, unplaced_lines_=(), extra=None, corrections=()) -> dict:
    """extra 는 v0.7 요청의 머리글·바닥글. v0.6 요청이면 None 이고 결과에 그 칸이 없다.
    corrections 는 교정 목록 (명세 5.11). 교정하지 않았으면 빈 목록이고 칸은 늘 있다."""
    head = {"requestId": request_id, "status": SUCCEEDED, **(extra or {})}
    return {**head, "sections": sections, "unplaced": unplaced, "unplacedLines": list(unplaced_lines_),
            "corrections": list(corrections)}


def failed(request_id, code, message) -> dict:
    return {"requestId": request_id, "status": FAILED, "error": {"code": code, "message": message}}


def _ms(since):
    return round((time.monotonic() - since) * 1000)
