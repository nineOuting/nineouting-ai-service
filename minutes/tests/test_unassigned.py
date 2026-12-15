"""안건에 속하지 않은 내용(summary.unassigned) 시험 (SCRUM-503, docs/api/no-agenda-contract.md).

안건 없이 진행한 회의는 agendas 가 비고 unassigned 만 있다. 안건 없이 시작해 중간에 안건을 더하면 둘 다 있다.
안건을 두고 시작한 회의는 unassigned 가 null 이고 초안이 지금까지와 같아야 한다. 글은 모두 합성이다."""
import copy

import pytest

from minutes.correction import dropped_opinions, source_text
from minutes.draft import SUCCEEDED, make_draft
from minutes.lines import EMPTY_SECTION, content_of
from minutes.materials import build_materials
from minutes.models import BY_AGENDA
from minutes.relayout import build_relayout
from minutes.request import InvalidInput, validate_request
from minutes_fakes import GOOD, ScriptLLM, load_request, previous_lines_of

FLAGS = {"edited": False, "needsCheck": False}
UNASSIGNED = {
    "summary": [{"id": "n-1", "text": "서버 비용이 늘어 다음 달 예산을 다시 보기로 함", "evidenceSeqs": [201, 202], **FLAGS}],
    "opinions": [
        {"id": "n-2", "text": "로그 보관 기간을 줄이자는 의견", "kind": "OPINION", "evidenceSeqs": [205], **FLAGS},
        {"id": "n-3", "text": "요약이 이미 담은 의견", "kind": "OPINION", "evidenceSeqs": [201], **FLAGS},
    ],
    "todos": [{"id": "n-4", "task": "비용 내역 정리", "assigneeName": "김철수", "dueText": None, "evidenceSeqs": [207],
               "unclear": False, **FLAGS}],
}


def no_agenda():
    """안건 없이 진행한 회의"""
    body = load_request()
    body["agendas"], body["summary"]["agendas"] = [], []
    body["summary"]["unassigned"] = copy.deepcopy(UNASSIGNED)
    return body


def mixed():
    """안건별 내용(재료 m1~m10)과 안건에 속하지 않은 내용(m11~m13)이 함께 있는 회의"""
    body = load_request()
    body["summary"]["unassigned"] = copy.deepcopy(UNASSIGNED)
    return body


NO_AGENDA_GOOD = {"placements": [{"m": "m1", "section": 1}, {"m": "m2", "section": 1}, {"m": "m3", "section": 4}],
                  "unplaced": []}
MIXED_GOOD = {"placements": GOOD["placements"] + [{"m": "m11", "section": 1}, {"m": "m12", "section": 1},
                                                  {"m": "m13", "section": 4}], "unplaced": ["m9"]}


def materials_of(body):
    return build_materials(body["agendas"], body["summary"])


def contents(result):
    return {s["title"]: s["content"] for s in result["sections"]}


def test_안건_없는_회의의_요약_의견_할_일이_칸에_들어간다():
    body = no_agenda()
    validate_request(body)
    llm = ScriptLLM(NO_AGENDA_GOOD)
    result = make_draft(body, llm)
    assert result["status"] == SUCCEEDED and len(llm.calls) == 1
    assert contents(result) == {
        "안건별 논의": "- 서버 비용이 늘어 다음 달 예산을 다시 보기로 함\n- 로그 보관 기간을 줄이자는 의견",
        "결정 사항": EMPTY_SECTION,
        "미결 안건": EMPTY_SECTION,
        "할 일": "- 비용 내역 정리 (김철수, 기한 미정)",
    }
    line = result["sections"][0]["evidence"][0]
    assert line["sentence"] == "서버 비용이 늘어 다음 달 예산을 다시 보기로 함" and line["transcriptSeqs"] == [201, 202]
    assert line["sources"] == [{"agendaId": None, "kind": "summary", "id": "n-1", "decisionPointId": None}]


def test_안건_내용과_함께_오면_그_뒤에_두고_안건_재료는_그대로다():
    before, after = materials_of(load_request()), materials_of(mixed())
    assert after[:len(before)] == before
    assert [(m.ref, m.agenda_id, m.kind, m.item_id) for m in after[len(before):]] == [
        ("m11", None, "summary", "n-1"), ("m12", None, "opinion", "n-2"), ("m13", None, "todo", "n-4")]
    assert all("안건" not in dict(m.parts) for m in after[len(before):])


def test_함께_온_초안에_빠지거나_겹치는_항목이_없다():
    body = mixed()
    validate_request(body)
    result = make_draft(body, ScriptLLM(MIXED_GOOD))
    assert result["status"] == SUCCEEDED
    key = lambda s: (s["agendaId"], s["kind"], s["id"], s["decisionPointId"])
    used = [key(s) for sec in result["sections"] for line in sec["evidence"] for s in line["sources"]]
    used += [key(s) for s in result["unplaced"]]
    assert len(used) == len(set(used)) and set(used) == {key(m.source()) for m in materials_of(body)}
    assert contents(result)["할 일"].endswith("- 비용 내역 정리 (김철수, 기한 미정)")


def test_안건으로_묶으면_안건에_속하지_않은_줄은_묶음_뒤에_둔다():
    ms = [m for m in materials_of(mixed()) if m.kind == "summary"]
    assert content_of(ms, BY_AGENDA) == (
        "1. 배포 일정\n   - 1차 배포 날짜를 다음 주 목요일로 하자는 제안이 나옴\n"
        "2. 예산\n   - 광고 예산은 월 사용량을 확인한 뒤 정하기로 함\n"
        "- 서버 비용이 늘어 다음 달 예산을 다시 보기로 함")


def test_항목에_결정할_사항이_섞여_와도_결정_줄을_만들지_않는다():
    body = no_agenda()
    body["summary"]["unassigned"]["decisionPoints"] = [{"decisionPointId": 7, "status": "DECIDED", "decisionText": "x"}]
    validate_request(body)
    assert {m.kind for m in materials_of(body)} == {"summary", "opinion", "todo"}


@pytest.mark.parametrize("make, good", [(no_agenda, NO_AGENDA_GOOD), (mixed, MIXED_GOOD)])
def test_양식을_바꿔_다시_배치해도_줄이_유지된다(make, good):
    body = make()
    lines = previous_lines_of(make_draft(body, ScriptLLM(good)))
    again = dict(make(), previousLines=lines, template={"items": ["회의 내용"]})
    validate_request(again)
    reply = {"placements": [{"m": f"m{i}", "section": 1} for i in range(1, len(lines) + 1)], "unplaced": []}
    result = make_draft(again, ScriptLLM(reply))
    assert result["status"] == SUCCEEDED and result["unplacedLines"] == []
    assert [l["sentence"] for l in result["sections"][0]["evidence"]] == [l["sentence"] for l in lines]
    assert [l["sources"] for l in result["sections"][0]["evidence"]] == [l["sources"] for l in lines]


def test_다시_배치에서_고친_줄과_요약에서_없어진_항목의_줄도_남는다():
    """항목이 없어지는 경우: 초안을 만든 뒤 점검에서 지움"""
    body = no_agenda()
    lines = previous_lines_of(make_draft(body, ScriptLLM(NO_AGENDA_GOOD)))
    lines[0].update(sentence="서버 비용을 다음 달에 다시 봄", draftEdited=True)
    body["summary"]["unassigned"]["todos"] = []
    materials, unreferenced = build_relayout(body["agendas"], body["summary"], lines)
    assert [m.text for m in materials] == [l["sentence"] for l in lines] and unreferenced == []
    assert [m.source()["agendaId"] for m in materials] == [None] * 3


def test_표는_안건_열을_비워도_만들어진다():
    body = no_agenda()
    body["template"] = {"fields": [{"title": "할 일 표", "type": "table", "aiFill": True, "columns": 3}]}
    validate_request(body)
    place = {"placements": [{"m": "m3", "section": 1}], "unplaced": ["m1", "m2"]}
    table = {"columns": ["안건", "할 일", "담당자"], "rows": [{"m": "m3", "cells": ["", "비용 내역 정리", "김철수"]}]}
    llm = ScriptLLM(place, table)
    result = make_draft(body, llm)
    assert result["status"] == SUCCEEDED and len(llm.calls) == 2
    assert result["sections"][0]["evidence"][0]["cells"] == ["", "비용 내역 정리", "김철수"]


def test_교정이_안건에_속하지_않은_글도_참고한다():
    body = no_agenda()
    body["summary"]["unassigned"]["summary"][0]["text"] = "테라폼 비용을 다시 보기로 함"
    sources = source_text(body["summary"], body["agendas"])
    assert all(t in sources for t in ("테라폼", "로그 보관 기간", "비용 내역 정리"))
    assert dropped_opinions(body["summary"]) == ["요약이 이미 담은 의견"]


@pytest.mark.parametrize("value", [None, {}, {"summary": [], "opinions": [], "todos": []}])
def test_비어_있으면_초안이_지금까지와_같다(value):
    body = load_request()
    before = make_draft(body, ScriptLLM(GOOD))
    body["summary"]["unassigned"] = value
    validate_request(body)
    assert make_draft(body, ScriptLLM(GOOD)) == before


@pytest.mark.parametrize("value, message", [
    ([], "summary.unassigned가 객체나 null이 아님"),
    ({"summary": {}, "opinions": [{}]}, "summary.unassigned.opinions"),
    ({"todos": "x"}, "summary.unassigned.todos가 목록이 아님"),
    ({"summary": [{"id": "k3f9a1-1", "text": "x", "evidenceSeqs": []}]}, "앞의 항목과 겹침"),
])
def test_모양이_틀리거나_안건_항목과_id가_겹치면_거절한다(value, message):
    body = load_request()
    body["summary"]["unassigned"] = value
    with pytest.raises(InvalidInput, match=message):
        validate_request(body)


def test_이전_줄_출처의_agendaId는_null이어도_되지만_빠지면_안_된다():
    body = no_agenda()
    source = {"agendaId": None, "kind": "summary", "id": "n-1", "decisionPointId": None}
    line = {"title": "할 일", "sentence": "x", "transcriptSeqs": [], "sources": [source], "draftEdited": False}
    body["previousLines"] = [line]
    validate_request(body)
    del source["agendaId"]
    with pytest.raises(InvalidInput, match="agendaId"):
        validate_request(body)
