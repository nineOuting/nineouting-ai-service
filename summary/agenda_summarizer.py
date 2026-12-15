#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
안건별 요약 (AI-03 현재 안건 요약)

안건마다 그 안건에 연결된 줄만 모아 2~3줄로 요약한다. 형식은 docs/api/agenda-summary-contract.md, 예시는 examples/api/.

동작
  - 요약 대상은 분류 결과가 그 안건인 줄이다 (해당 없음, 맞장구, 간투사, 낮은 확신도 줄은 뺀다. 사람이 고친 분류는 그대로 믿는다).
  - 갱신 때마다 그 안건의 원문 줄에서 새로 만든다. 앞서 만든 문장은 맥락으로만 보여 주고 근거로 쓰지 않게 한다.
  - 모든 문장은 근거 줄(evidenceSeqs)이 있어야 하고, 인용·숫자·STT 불확실 표시는 meeting_summary.validate_items 로 확인한다.
  - 사람이 고친 문장은 잠근다: 다시 만들지 않고, 검증기도 거치지 않는다.
    근거 줄의 글이 바뀌거나 사라졌을 때, 근거 줄이 다른 안건으로 옮겨 갔을 때만 needsCheck 를 켠다 (계약 6장 6번).
  - 갱신 시점: 새 줄이 min_new_lines 개 이상이면 바로, 1개면 refresh_sec(음성 시간) 뒤. 줄이 옮겨 갔거나 글이 바뀌었거나
    사람이 요약을 고친 안건은 기다리지 않는다. 회의가 끝나면(final) 바뀐 안건을 모두 한 번 더 요약한다.
  - 호출이 연속 3번 실패하거나 호출 상한에 닿으면 이 회의의 요약만 멈춘다 (분류는 영향받지 않는다).
  - 결과는 안건 보드의 전체 상태다 (take_board). 바뀐 것이 없으면 None.

스레드: 일꾼 스레드(process, take_board)와 요청 스레드(apply_edits)가 함께 쓴다. 상태 변경은 락 안에서 하고 모델 호출은 락 밖에서 한다.
        분류기의 락은 읽을 때만 잠깐 잡고(_view), 요약기의 락과 겹쳐 잡지 않는다.

로그 규칙: 전사 내용, 안건 제목, 요약 문장을 남기지 않는다. 개수와 예외 이름만 남긴다.
모델 호출은 task="agenda_summary" 로 토큰 지표에 남긴다. LLM_PROVIDER=echo 이면 모델을 부르지 않는다 (비용 0).
"""
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from meeting_summary import (SYSTEM_PROMPT, build_input, validate_items, call_llm, parse_llm_json, mmss, squash, PLAIN_RULE_3, PLAIN_RULE_6, ensure_period)  # noqa: E402
from meeting_live_summary_v2 import echo_llm, window_range  # noqa: E402
from agenda_classifier import _clean, agenda_key, UNASSIGNED  # noqa: E402
from agenda_leftover import build_leftover  # noqa: E402
from agenda_today_summary import build_today_summary, counts as today_counts  # noqa: E402

log = logging.getLogger("ai-service.agenda-summary")

TASK = "agenda_summary"               # 토큰 사용량 지표의 ai.task 값
MAX_STREAK = 3                        # 연속 실패가 이만큼이면 이 회의의 요약을 멈춘다

AGENDA_ADDENDUM = """
18. 지금 주는 전사는 회의 전체가 아니라 하나의 안건에 연결된 발언만 모은 거야. 근거 줄 번호는 이 전사의 번호만 써.
19. [안건]의 제목과 결정할 사항은 이야기가 무엇에 관한 것인지 이해하는 데만 써. 전사에 없는 내용을 제목에서 가져와 쓰지 마.
20. [이전 요약]은 "그 역할", "아까 말한 것" 같은 말이 무엇을 가리키는지 이해하는 데만 써. 거기 있는 문장을 베끼거나 근거로 쓰지 마. 전사에 없는 내용은 쓰지 마.
21. [사람이 확정한 항목]이 있으면 그 항목이 다룬 내용은 다시 쓰지 말고, 나머지 내용만 항목으로 만들어.
22. 요약할 내용이 없으면 summary를 빈 목록으로 줘.
23. 전사의 ⟨ ⟩ 기호는 STT 불확실 글자를 표시한 것일 뿐이야. 「」 인용 안에는 ⟨ ⟩를 넣지 말고, 기호만 빼고 글자를 원문 그대로 옮겨.
24. STT 불확실 글자가 든 말을 「」로 인용하면 본문에 "STT 불확실"이라고 꼭 적어. 숫자는 뒤에 이어지는 글자까지 빼지 말고 끝까지 인용해.
25. 전사에 없는 명사나 해석(예: "제품", "유튜브")을 덧붙이지 마. 말한 내용만 옮겨."""

AGENDA_SYSTEM_PROMPT = SYSTEM_PROMPT.replace("\n\n출력은 JSON만.", AGENDA_ADDENDUM + "\n\n출력은 JSON만.")
assert AGENDA_SYSTEM_PROMPT != SYSTEM_PROMPT, "시스템 프롬프트에 추가 규칙을 끼워 넣지 못함 (meeting_summary.py 버전 확인)"

# ---- 프롬프트 v2: 맥락 교정 (설계: claude/summary-text-quality-design-v1.md) ----
# v1 = 현행(받아쓰기 오류를 고쳐 쓰지 않는다), v2 = 앞뒤 줄의 맥락으로 고쳐 쓰고 정정 목록(corrections)을 함께 낸다.
# 평가를 통과하기 전에는 SummarizeCfg 기본값이 v1이다. 공유 원문(SYSTEM_PROMPT)은 바꾸지 않고 안건 요약용 문자열에서만 바꾼다.
PROMPT_VERSIONS = ("v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8")
CORRECTING_VERSIONS = ("v2", "v3", "v4", "v5", "v6", "v7", "v8")       # 정정 목록(corrections)을 받는 버전
STRICT_VERSIONS = ("v3", "v4", "v5", "v6", "v7", "v8")                 # 고친 말의 원문이 「」 안에도 남으면 탈락시키는 버전

_V2_RULES = {
    4: '''4. 전사는 STT 원본이라 받아쓰기 오류가 있어. ⟨ ⟩로 묶인 글자는 STT가 확신하지 못한 부분이야. 앞뒤 줄의 맥락으로 뜻이 분명한 오류는 맞는 말로 고쳐 쓰고, 고친 말은 모두 corrections에 적어(규칙 14). 맥락으로도 뜻을 정할 수 없는 말은 짐작하지 말고 text에 쓰지 마.''',
    5: '''5. 숫자(규칙 6)가 아니면 「」 인용을 쓰지 말고 자연스러운 문장으로 풀어 써. 인용을 쓸 때는 입력 원문과 똑같이 쓰고(⟨ ⟩ 기호는 빼) 인용 안에서는 단어를 고치지 마.''',
    14: '''14. 받아쓰기 오류(영문 약어를 한글 발음대로 받아쓴 것, 잘못 들은 단어 등)가 앞뒤 줄의 맥락으로 분명하면 맞는 말로 고쳐 써. 고칠 때마다 corrections에 {"from": 받아쓴 말, "to": 고친 말, "line": 그 말이 있는 줄 번호}를 적고, from은 그 줄에 있는 글자 그대로 써. corrections에 적지 않고 몰래 고치지 마. 숫자, 금액, 날짜, 사람 이름은 절대 고치지 마. 일번, 이번, 삼번 같은 말은 숫자로 바꿔 쓰지 말고 「」로 원문 그대로 인용해. 맥락으로도 하나로 정할 수 없는 말은 고치지 말고 text에 쓰지 마. 그 말을 빼도 문장이 성립하면 빼고, 성립하지 않으면 그 내용은 문장으로 만들지 마(근거 줄에는 달아도 돼). 이미 맞는 단어는 고치지 마.''',
    17: '''17. text에는 근거 줄에 없는 단어를 쓰지 마. 줄에 없는 사실, 자격증 이름, 직무명, 기술 용어를 덧붙이지 마. 단, corrections의 to에 적은 고친 말은 써도 돼.''',
    24: '''24. 숫자 인용에 STT 불확실 글자가 들어 있으면 본문에 "STT 불확실"이라고 꼭 적어. 숫자는 뒤에 이어지는 글자까지 빼지 말고 끝까지 인용해.''',
}
_V2_RULE_26 = '''26. corrections는 고친 말이 없으면 빈 목록으로 줘. line은 이 전사의 줄 번호이고 그 항목의 근거 구간 안에 있어야 해.'''
_V2_FORMAT_OLD = '"evidence": [[첫, 끝], [첫, 끝]]}]}'
_V2_FORMAT_NEW = '"evidence": [[첫, 끝], [첫, 끝]], "corrections": [{"from": "받아쓴 말", "to": "고친 말", "line": 줄번호}]}]}'


def _swap_rule(prompt, num, new):
    pat = re.compile(r"(?m)^%d\. .*$" % num)
    assert len(pat.findall(prompt)) == 1, f"규칙 {num}을 찾지 못함 (meeting_summary.py 버전 확인)"
    return pat.sub(lambda m: new, prompt)


_RULE14_COMMON = ('''14. 받아쓰기 오류(영문 약어를 한글 발음대로 받아쓴 것, 잘못 들은 단어 등)가 앞뒤 줄의 맥락으로 분명하면 맞는 말로 고쳐 써. 고칠 때마다 corrections에 {"from": 받아쓴 말, "to": 고친 말, "line": 그 말이 있는 줄 번호}를 적고, from은 그 줄에 있는 글자 그대로 써. corrections에 적지 않고 몰래 고치지 마. 고친 뒤에는 받아쓴 원문을 text 어디에도 쓰지 마(「」 인용 안이나 괄호 안에도 쓰지 마). 숫자, 금액, 날짜, 사람 이름은 절대 고치지 마. 일번, 이번, 삼번 같은 말은 숫자로 바꿔 쓰지 말고 「」로 원문 그대로 인용해. 이미 맞는 단어는 고치지 마. ''')
# v3: 맥락으로 정할 수 없는 말은 text에서 뺀다. v4: 뺄 수 없으면 종류만 말하는 일반어로 바꿔 쓴다.
_V3_RULE_14 = _RULE14_COMMON + '''맥락으로도 하나로 정할 수 없는 말(제품·회사·사람처럼 보이는 낯선 말 포함)은 고치지 말고 text에 한 글자도 쓰지 마. 그 말을 빼도 문장이 성립하면 빼고, 성립하지 않으면 그 내용은 문장으로 만들지 마(근거 줄에는 달아도 돼).'''
_V4_RULE_14 = _RULE14_COMMON + '''맥락으로도 하나로 정할 수 없는 말(제품·회사·사람처럼 보이는 낯선 말 포함)은 고치지 말고 text에 그대로 옮기지도 마. 그 내용이 중요하면 "한 방식", "한 모델", "한 곳", "어떤 자료"처럼 종류만 말하는 일반어로 바꿔 써서 내용의 흐름은 남겨. 이름을 짐작해서 만들어 쓰지 마. 이렇게 바꾼 것은 corrections에 적지 않아도 돼.'''


UNSURE_MARK = "(받아쓰기 불확실)"      # v5: 풀리지 않는 말 옆에 붙이는 표시. validate_items 의 불확실 표시(HEDGE)에도 걸린다
# v5: 고칠 수 있는 말은 고치고, 맥락으로도 정할 수 없는 말은 빼지 않고 「」 로 원문 그대로 인용한 뒤 표시를 붙여 남긴다.
_V5_RULES = {
    4: '''4. 전사는 STT 원본이라 받아쓰기 오류가 있어. ⟨ ⟩로 묶인 글자는 STT가 확신하지 못한 부분이야. 앞뒤 줄의 맥락으로 뜻이 분명한 오류는 맞는 말로 고쳐 쓰고, 고친 말은 모두 corrections에 적어(규칙 14). 맥락으로도 뜻을 정할 수 없는 말은 짐작하지 말고 규칙 14대로 표시해서 남겨.''',
    5: '''5. 숫자(규칙 6)와 규칙 14의 풀리지 않는 말이 아니면 「」 인용을 쓰지 말고 자연스러운 문장으로 풀어 써. 인용을 쓸 때는 입력 원문과 똑같이 쓰고(⟨ ⟩ 기호는 빼) 인용 안에서는 단어를 고치지 마.''',
}
_V5_RULE_14 = _RULE14_COMMON + ('''맥락으로도 하나로 정할 수 없는 말(제품·회사·사람 이름처럼 보이는 낯선 말 포함)은 고치지도, 빼지도, 다른 말로 바꾸지도 마. 입력 원문과 똑같이 「」로 인용하고 바로 뒤에 ''' + UNSURE_MARK + '''을 붙여서 남겨. 예: 「○○○」''' + UNSURE_MARK + '''. 표시는 그 말 바로 옆에만 짧게 붙이고, 같은 문장에 같은 말이 또 나오면 한 번만 붙여. 'STT 불확실' 같은 말을 따로 반복해서 쓰지 마.''')


# v6: v5 + 해요체 어미 + 뜻을 모르는 약어는 철자만 복원하지 않고 표시. 어미 규칙은 안건 요약 프롬프트에만 쓰며 공용 프롬프트(주기 요약)는 그대로다.
_V6_STYLE_RULES = {
    3: '''3. 항목 text는 한 줄로, 자연스러운 해요체로 끝내. "~했어요", "~있었어요", "~예요"처럼 쓰고 "~함", "~임", "~나옴" 같은 명사형으로 끝내지 마.''',
    6: '''6. 숫자(금액, 날짜, 시간)는 말한 한글 표기를 「」로 그대로 인용하고, 숫자로 바꾼 값은 "(250,000원)"처럼 괄호 안에 따로 적어.''',
    9: '''9. 결정 사항과 할 일은 따로 뽑지 마. 논의 요약만 해. 항목은 시간 순서로 써. "~하기로 했어요", "~로 정했어요"처럼 결정으로 쓰지 말고, 제안이면 "~하자는 제안이 있었어요", 의견이면 "~라는 의견이 있었어요", 질문이면 "~냐는 질문이 있었어요"처럼 써.''',
    13: '''13. text에는 누가 아니라 "무슨 말이 나왔는지"를 담아. 이유, 수량, 날짜, 질문과 그 답이 나오면 같이 써. "~에 대해 이야기를 나눴어요", "~에 대해 논의했어요"처럼 주제만 적지 마. 한 항목은 1~2문장이야.''',
}
_V6_RULE_14 = _V5_RULE_14 + ''' 한글로 받아쓴 알파벳 철자(예: 디에이치)는 앞뒤 맥락에서 그 말이 무엇인지 분명할 때만 영문 약어로 고쳐. 무엇의 약어인지 알 수 없는 이름(팀·제품·회사 이름 등)은 철자만 영문으로 복원하지 말고 위처럼 표시해서 남겨.'''


# v7: v6 + 이미 맞게 쓴 한글 외래어는 영문으로 바꾸지 않기 + 어미를 말의 성격에 맞게 섞어 쓰기
_V7_RULE_14 = _V6_RULE_14 + ''' 이미 올바르게 쓴 한글 외래어와 기술 용어는 영문 철자로 바꾸지 마. 받아쓰기 오류가 아니면 고치지 않는 게 원칙이야.'''
_V7_STYLE_RULES = {**_V6_STYLE_RULES,
    3: '''3. 항목 text는 한 줄로, 자연스러운 해요체로 끝내. "~했어요", "~있었어요", "~예요"처럼 쓰고 "~함", "~임", "~나옴" 같은 명사형으로 끝내지 마. 모든 문장을 "~는 말이 있었어요"로 끝내지 말고 말의 성격에 맞게 "~라고 했어요", "~을 제안했어요", "~이 걱정된다고 했어요", "~을 물었어요"처럼 섞어 써.'''}


# v8: v7 + 마침표까지 해요체 + 숫자·날짜·요일은 「」·환산 없이 전사 표기 그대로(값이 바뀌지 않았는지는 코드가 본다)
#     + 규칙 24 의 "STT 불확실" 문구가 규칙 14 의 "(받아쓰기 불확실)" 표시와 어긋나던 것을 맞춤
PLAIN_VERSIONS = ("v8",)
_V8_RULES = {**_V5_RULES, **_V7_STYLE_RULES,
    3: PLAIN_RULE_3,
    5: '''5. 규칙 14의 풀리지 않는 말이 아니면 「」 인용을 쓰지 말고 자연스러운 문장으로 풀어 써. 인용을 쓸 때는 입력 원문과 똑같이 쓰고(⟨ ⟩ 기호는 빼) 인용 안에서는 단어를 고치지 마. 숫자, 날짜, 요일, 금액, 수량은 인용하지 마(규칙 6).''',
    6: PLAIN_RULE_6,
    24: '''24. 규칙 14로 표시한 말에는 "(받아쓰기 불확실)"만 붙이고, 'STT 불확실' 같은 말을 따로 쓰지 마.'''}


def _build_v2_prompt(rule14=None, rules=None):
    p = AGENDA_SYSTEM_PROMPT
    for n, t in {**_V2_RULES, **(rules or {}), **({14: rule14} if rule14 else {})}.items():
        p = _swap_rule(p, n, t)
    assert p.count("\n\n출력은 JSON만.") == 1 and p.count(_V2_FORMAT_OLD) == 1, "프롬프트 끝 모양이 달라짐 (meeting_summary.py 버전 확인)"
    p = p.replace("\n\n출력은 JSON만.", "\n" + _V2_RULE_26 + "\n\n출력은 JSON만.")
    return p.replace(_V2_FORMAT_OLD, _V2_FORMAT_NEW)


AGENDA_SYSTEM_PROMPT_V2 = _build_v2_prompt()
AGENDA_SYSTEM_PROMPT_V3 = _build_v2_prompt(_V3_RULE_14)
AGENDA_SYSTEM_PROMPT_V4 = _build_v2_prompt(_V4_RULE_14)
AGENDA_SYSTEM_PROMPT_V5 = _build_v2_prompt(_V5_RULE_14, _V5_RULES)
AGENDA_SYSTEM_PROMPT_V6 = _build_v2_prompt(_V6_RULE_14, {**_V5_RULES, **_V6_STYLE_RULES})
AGENDA_SYSTEM_PROMPT_V7 = _build_v2_prompt(_V7_RULE_14, {**_V5_RULES, **_V7_STYLE_RULES})
AGENDA_SYSTEM_PROMPT_V8 = _build_v2_prompt(_V7_RULE_14, _V8_RULES)


def system_prompt(version):
    if version == "v1":
        return AGENDA_SYSTEM_PROMPT
    if version == "v2":
        return AGENDA_SYSTEM_PROMPT_V2
    if version == "v3":
        return AGENDA_SYSTEM_PROMPT_V3
    if version == "v4":
        return AGENDA_SYSTEM_PROMPT_V4
    if version == "v5":
        return AGENDA_SYSTEM_PROMPT_V5
    if version == "v6":
        return AGENDA_SYSTEM_PROMPT_V6
    if version == "v7":
        return AGENDA_SYSTEM_PROMPT_V7
    if version == "v8":
        return AGENDA_SYSTEM_PROMPT_V8
    raise ValueError(f"알 수 없는 프롬프트 버전: {version}")


# ---- 정정 목록 검사 (v2 전용, validate_items 는 주기 요약도 쓰므로 고치지 않고 따로 둔다) ----
_NUMBER_LIKE = re.compile(r"[영일이삼사오육칠팔구십백천만\d,.\s]+(원|번|명|개|시|분|초|월|일|주|년|차|회)?")
_WARN_WORD_HEADS = ("근거 줄에 없는 단어 후보", "전사 전체에도 없는 단어 후보")


def _number_like(s):
    """숫자·금액·날짜처럼 보이는 말인가(고치면 안 되는 말). 아라비아 숫자가 있거나, 한글 숫자 낱말로만 이루어진 말(이번, 이십오만 원 등).
    '사이', '오이'처럼 숫자 글자로만 된 보통 낱말도 막히지만, 안전한 쪽으로 틀리는 것이라 그대로 둔다."""
    s = s.strip()
    return bool(re.search(r"\d", s)) or bool(_NUMBER_LIKE.fullmatch(s))


def _drop_corrected_warns(warns, tos):
    """'전사에 없는 단어' 경고에서 정정 목록의 고친 말을 뺀다. 고친 말은 전사에 없는 것이 당연하다."""
    out = []
    for w in warns:
        if w.startswith(_WARN_WORD_HEADS) and ": " in w:
            head, words = w.split(": ", 1)
            rest = [x for x in words.split(", ") if not any(t and (x.lower() in t or t in x.lower()) for t in tos)]
            if not rest:
                continue
            w = head + ": " + ", ".join(rest)
        out.append(w)
    return out


def check_corrections(results, kept, strict=False):
    """v2: validate_items 의 결과 [(item, errs, warns, spans)]를 받아 정정 목록(corrections)을 검사하고 같은 모양으로 돌려준다.
    - 어긋난 정정이 있으면 그 항목은 오류(errs)로 탈락한다(기존 탈락·재요청 경로를 그대로 쓴다).
    - 통과한 정정은 item["_corr"] 에 [{"from", "to", "seq"}]로 담는다(seq 는 전사 줄 id).
    - 정정 목록에 있는 고친 말은 '전사에 없는 단어' 경고에서 빼고, 근거 줄의 STT 불확실 글자가 문장에 그대로 남았으면 경고를 더한다.
    strict(v3, v4): 정정했다는 받아쓴 말이 「」 인용 안이나 괄호 안에 남아 있어도 탈락한다.
    한계: 원문 단어의 존재와 숫자·금액 표현만 본다. 날짜·이름을 바꾼 것, 그럴듯하게 틀린 교정, 정정 목록에 안 적은 교정은 못 잡는다(평가에서 사람이 본다)."""
    out = []
    for it, errs, warns, spans in results:
        errs, warns = list(errs), list(warns)
        text = it.get("text") if isinstance(it.get("text"), str) else ""
        sq_text = squash(text)
        sq_outside = squash(re.sub(r"「.*?」", " ", text))
        raw = it.get("corrections")
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            errs.append("corrections가 목록이 아님")
            raw = []
        clean, tos = [], []
        for c in raw:
            ok = (isinstance(c, dict) and all(isinstance(c.get(k), str) and c.get(k).strip() for k in ("from", "to"))
                  and isinstance(c.get("line"), int) and not isinstance(c.get("line"), bool))
            if not ok:
                errs.append("정정 목록의 형식이 올바르지 않음(from, to는 글자, line은 정수)")
                continue
            f, t, n = squash(c["from"]), squash(c["to"]), c["line"]
            if f == t:
                errs.append(f"정정 목록의 from과 to가 같음: {c['from']}")
            elif _number_like(c["from"]) or _number_like(c["to"]):
                errs.append(f"숫자·금액·날짜 표현은 고칠 수 없음: {c['from']} -> {c['to']}")
            elif not any(a <= n <= b for a, b in spans):
                errs.append(f"정정의 줄 번호 {n}이 항목의 근거 구간 밖임")
            elif f not in squash(kept[n - 1]["text_marked"].replace("⟨", "").replace("⟩", "")):
                errs.append(f"정정 전 단어가 {n}번 줄에 없음: {c['from']}")
            elif t not in sq_text:
                errs.append(f"고친 말이 문장에 없음: {c['to']}")
            elif len(f) >= 2 and f in (sq_text if strict else sq_outside):
                errs.append(f"정정했다는 받아쓴 말이 문장에 그대로 남아 있음: {c['from']}")
            else:
                clean.append({"from": c["from"], "to": c["to"], "seq": kept[n - 1]["id"]})
                tos.append(t.lower())
        it["_corr"] = clean
        warns = _drop_corrected_warns(warns, tos)
        if spans:
            left = []
            for a, b in spans:
                for k in range(a, b + 1):
                    for seg in re.findall(r"⟨(.*?)⟩", kept[k - 1]["text_marked"]):
                        seg = squash(seg)
                        if len(seg) >= 2 and seg in sq_outside and seg not in left:
                            left.append(seg)
            if left:
                warns.append("근거 줄의 STT 불확실 글자가 문장에 그대로 있음(고치지 못한 말을 쓴 것인지 확인): " + ", ".join(left))
        out.append((it, errs, warns, spans))
    return out



class SummarizeCfg:
    """안건 요약 설정. 값은 모두 제안이며 평가 뒤에 다시 정한다."""

    def __init__(self, **kw):
        self.provider = "echo"
        self.model = None
        self.refresh_sec = 60         # 새 줄이 1개뿐일 때 기다리는 시간 (음성 시간 기준)
        self.min_new_lines = 2        # 새 줄이 이만큼이면 기다리지 않고 바로 요약
        self.max_sentences = 3        # 안건당 문장 수 (사람이 고친 문장이 먼저 자리를 차지)
        self.max_calls = 300          # 회의당 모델 호출 상한 (비용을 추정한 뒤 정한다)
        self.max_lines = 200          # 한 번에 모델에 주는 줄 수 (넘으면 가장 최근 줄)
        self.prompt_version = "v1"     # v1: 현행(받아쓰기 오류를 고쳐 쓰지 않음), v2: 맥락 교정 + 정정 목록. 평가를 통과하기 전에는 v1
        self.unassigned_segment_sec = 300   # 전체 묶음 요약을 나누는 회의 시간 구간(음성 시간 초). 0 이면 나누지 않고 max_sentences 를 쓴다
        self.unassigned_segment_sentences = 1   # 전체 묶음 구간마다 문장 수. 구간이 쌓여 문장이 나열되지 않게 안건(max_sentences)보다 적게 둔다
        for k, v in kw.items():
            if not hasattr(self, k):
                raise TypeError(f"알 수 없는 설정: {k}")
            setattr(self, k, v)
        if self.prompt_version not in PROMPT_VERSIONS:
            raise ValueError(f"알 수 없는 프롬프트 버전: {self.prompt_version}")


def make_llm(cfg):
    if cfg.provider == "echo":
        return echo_llm
    system = system_prompt(cfg.prompt_version)
    return lambda user: call_llm(cfg.provider, cfg.model, system, user, task=TASK)


def _h(s):
    return hashlib.sha1(str(s).encode("utf-8")).hexdigest()[:10]


def _new_state():
    return {"items": [], "reflected": {}, "wait_since": None, "dirty": False}


class AgendaSummarizer:
    def __init__(self, classifier, cfg=None, llm=None, id_prefix=None, now=time.time):
        self.c = classifier
        self.cfg = cfg or SummarizeCfg()
        self.llm = llm or make_llm(self.cfg)
        self.now = now
        self.lock = threading.RLock()
        # 문장 번호: 재시작해도 겹치지 않도록 시작 시각과 무작위 값을 섞는다
        self.prefix = id_prefix or (_b36(int(now() * 1000)) + secrets.token_hex(1))
        self.serial = 0
        self.ag = {}                  # 안건 key -> 상태 {"items", "reflected", "wait_since", "dirty"}
        self.known = set()            # 안건 목록에 한 번이라도 있었던 key (사라졌는지 가리는 데 쓴다)
        self.assign = {}              # seq -> 지난번에 본 안건 key ("" 이면 해당 없음). 줄이 옮겨 갔는지 알아내는 데 쓴다
        self.item_rev = {}            # 문장 번호 -> 마지막으로 반영한 rev
        self.version = 0
        self.sent_sig = None
        self.calls = 0
        self.errors = 0
        self.err_streak = 0
        self.halted = None            # 멈춘 이유 (None이면 정상)
        self.today_built = False      # 마지막으로 낸 보드에 정리본(todaySummary)이 있었나 (상태 조회용)
        self.today_counts = today_counts(None)
        self.today_failures = 0       # 정리본을 만들다 실패한 횟수. 실패하면 그 보드의 정리본만 null 로 낸다
        self.seg_n = 0                # 전체 묶음 구간의 가장 큰 번호 (줄어들지 않는다. 구간이 사라져 고친 문장이 지워지지 않게)

    # ---------------- 분류기에서 읽기 ----------------
    def _view(self):
        """분류기의 지금 상태를 복사해 온다 (분류기 락은 여기서만 잠깐 잡는다)."""
        c = self.c
        with c.lock:
            snap = c.store.snapshot()
            kept, _dropped, _text = build_input(snap)
            view = {
                "agendas": c.board_agendas(),                     # 안건 없이 시작한 회의면 끝에 전체 묶음이 붙는다
                "keys": c.board_keys(),
                "kept": [dict(ln) for ln in kept],
                "by_id": {ln["id"]: {"text": ln["text"], "start_ms": ln["start_ms"]} for ln in snap},
                "eff": c.board_eff([ln["id"] for ln in snap]),    # 담을 곳이 정해진 줄 -> 안건 key(전체 묶음 포함) 또는 None
                "deleted": set(c.store.deleted),
                "now_ms": c.now_ms,
                "current": c._current_key(),
                "ids": {a["key"]: c._id(a["key"]) for a in c.agendas},
            }
        return self._split_bundle(view)

    def _split_bundle(self, view):
        """전체 묶음을 회의 시간 구간(unassigned_segment_sec)마다 안건 하나처럼 나눈다 (SCRUM-508).
        구간 key 는 UNASSIGNED#번호, 줄은 시작 시각으로 구간이 정해진다. 새 줄이 들어온 구간만 다시 요약하고, 줄이 다른 안건으로
        옮겨 가도 다른 구간은 그대로다. 보드에서는 모든 구간의 문장을 합쳐 unassigned.summary 로 낸다."""
        seg_ms = self.cfg.unassigned_segment_sec * 1000
        if seg_ms <= 0 or UNASSIGNED not in view["keys"]:
            return view
        by_id = view["by_id"]
        last = max((v["start_ms"] for v in by_id.values()), default=0)
        self.seg_n = max(self.seg_n, int(last // seg_ms))
        base = next(a for a in view["agendas"] if a["key"] == UNASSIGNED)
        segs = [dict(base, key=_seg_key(i), position=base["position"] + i,
                     title=f"{base['title']}, {mmss(i * seg_ms)}~{mmss((i + 1) * seg_ms)} 구간") for i in range(self.seg_n + 1)]
        view["agendas"] = [a for a in view["agendas"] if a["key"] != UNASSIGNED] + segs
        view["keys"] = (view["keys"] - {UNASSIGNED}) | {a["key"] for a in segs}
        view["eff"] = {i: (_seg_key(int(by_id[i]["start_ms"] // seg_ms)) if k == UNASSIGNED else k) for i, k in view["eff"].items()}
        return view

    def _cap(self, key):
        """이 안건(또는 전체 묶음 구간)의 문장 수 상한. 나눈 구간은 unassigned_segment_sentences, 그 밖은 max_sentences."""
        return self.cfg.unassigned_segment_sentences if _is_bundle(key) and key != UNASSIGNED else self.cfg.max_sentences

    def _bundle_key(self, item_id, evidence, view):
        """agendaId 가 null 인 고침을 둘 구간. 이미 있는 문장이면 그 구간, 아니면 근거 줄 중 가장 이른 줄의 구간(줄이 아직 없으면 첫 구간)."""
        seg_ms = self.cfg.unassigned_segment_sec * 1000
        if seg_ms <= 0:
            return UNASSIGNED
        for k, st in self.ag.items():
            if _is_bundle(k) and any(it["id"] == item_id for it in st["items"]):
                return k
        starts = [view["by_id"][x]["start_ms"] for x in evidence or () if x in view["by_id"]]
        return _seg_key(int(min(starts) // seg_ms)) if starts else _seg_key(0)

    # ---------------- 사람이 고친 요약 ----------------
    def apply_edits(self, edits):
        """edits: [{"agenda_id", "item_id", "action": "edit"|"confirm", "text", "evidence_seqs", "rev"}] (어댑터를 거친 것).
        반환: {"applied": 새로 반영한 수, "ignored": [{"itemId", "reason"}]}  reason 은 "stale" 또는 "not_edited"."""
        with self.c.lock:
            for e in edits:
                if e["agenda_id"] is not None:
                    self.c.orig.setdefault(str(e["agenda_id"]), e["agenda_id"])   # 안건 목록보다 먼저 와도 같은 타입으로 돌려주기 위해
        view = self._view()
        applied, ignored = 0, []
        with self.lock:
            for e in edits:
                key, iid, rev = agenda_key(e["agenda_id"]), e["item_id"], e["rev"]
                if key == UNASSIGNED:
                    key = self._bundle_key(iid, e.get("evidence_seqs"), view)
                st = self.ag.setdefault(key, _new_state())
                item = next((it for it in st["items"] if it["id"] == iid), None)
                if e["action"] == "confirm":
                    if item is None or not item["edited"]:
                        ignored.append({"itemId": iid, "reason": "not_edited"})
                        continue
                    if rev <= self.item_rev.get(iid, rev - 1):
                        ignored.append({"itemId": iid, "reason": "stale"})
                        continue
                    item["needs_check"] = False
                    item["sig"] = None                       # 지금 글을 기준으로 다시 잡는다
                    item["ack"] = self._ack(item, key, view)
                else:
                    if rev <= self.item_rev.get(iid, rev - 1):
                        ignored.append({"itemId": iid, "reason": "stale"})
                        continue
                    if item is None:
                        item = {"id": iid}
                        st["items"].append(item)
                    item.update({"text": e["text"], "evidence": sorted(set(e["evidence_seqs"])), "edited": True,
                                 "needs_check": False, "sig": None})
                    item["ack"] = self._ack(item, key, view)
                self.item_rev[iid] = rev
                st["dirty"] = True                           # 다음 주기에 기다리지 않고 다시 요약
                applied += 1
        log.info("고친 요약 반영 meeting=%s edits=%s applied=%s", self.c.meeting_id, len(edits), applied)
        return {"applied": applied, "ignored": ignored}

    @staticmethod
    def _moved(item, key, view):
        """근거 줄 중 분류가 정해졌고 이 안건이 아닌 줄."""
        eff = view["eff"]
        return {s for s in item["evidence"] if s in eff and eff[s] != key}

    def _ack(self, item, key, view):
        """사용자가 이미 알고 있는 변화: 지금 옮겨 갔거나 사라진 근거 줄. 이 줄들 때문에 다시 확인 필요를 켜지 않는다."""
        return frozenset(self._moved(item, key, view) | {s for s in item["evidence"] if s in view["deleted"]})

    # ---------------- 요약 ----------------
    def process(self, final=False):
        """요약할 때가 된 안건을 요약한다. 반환: 모델을 부른 횟수."""
        view = self._view()
        with self.lock:
            if self.halted:
                return 0
            jobs = self._plan(view, final)
        calls = 0
        for job in jobs:
            calls += self._run_job(job)
            if self.halted:
                break
        return calls

    def _plan(self, view, final):
        """락 안에서 부른다. 상태를 정리하고, 모델을 불러야 할 안건의 일감을 만든다."""
        cfg = self.cfg
        keys, now = view["keys"], view["now_ms"]
        for k in [k for k in self.ag if k in self.known and k not in keys]:
            del self.ag[k]                                   # 목록에서 사라진 안건: 고친 문장까지 지운다 (계약 8장)
        self.known |= keys
        for a in view["agendas"]:
            self.ag.setdefault(a["key"], _new_state())

        lines_by_key, moved_in = {}, {}
        for ln in view["kept"]:
            s = ln["id"]
            k = view["eff"].get(s)
            if k is not None and k in keys:
                lines_by_key.setdefault(k, []).append(ln)
            prev = self.assign.get(s)
            if k is not None and k in keys and prev is not None and prev != k:
                moved_in.setdefault(k, set()).add(s)         # 다른 안건(또는 해당 없음)에서 옮겨 왔다
        for ln in view["kept"]:
            if ln["id"] in view["eff"]:
                self.assign[ln["id"]] = view["eff"][ln["id"]] or ""

        self._refresh_flags(view)

        jobs = []
        for a in view["agendas"]:
            key = a["key"]
            st = self.ag[key]
            lines = lines_by_key.get(key, [])
            cur = {ln["id"]: _h(ln["text"]) for ln in lines}
            refl = st["reflected"]
            lost = [i for i in refl if i not in cur]
            changed = [i for i in cur if i in refl and refl[i] != cur[i]]
            if lost or changed or moved_in.get(key):
                st["dirty"] = True                           # 줄이 옮겨 갔거나 글이 바뀜: 기다리지 않는다
            new_ids = [i for i in cur if i not in refl]
            trigger = False
            if st["dirty"]:
                trigger = True
            elif new_ids:
                if final or len(new_ids) >= cfg.min_new_lines:
                    trigger = True
                else:
                    if st["wait_since"] is None:
                        st["wait_since"] = now
                    trigger = now - st["wait_since"] >= cfg.refresh_sec * 1000
            else:
                st["wait_since"] = None
            if not trigger:
                continue
            locked = [it for it in st["items"] if it["edited"]]
            if not lines:                                    # 요약할 줄이 없다: 모델 없이 AI 문장만 비운다
                st["items"], st["reflected"], st["dirty"], st["wait_since"] = locked, {}, False, None
                continue
            lo, hi = window_range(min(len(lines), cfg.max_lines), self._cap(key))
            need_hi = hi - len(locked)
            if need_hi <= 0:                                 # 고친 문장이 자리를 다 차지했다
                st["items"], st["reflected"], st["dirty"], st["wait_since"] = locked, cur, False, None
                continue
            jobs.append(self._make_job(a, st, lines, cur, locked, lo, need_hi))
            st["dirty"] = False
        return jobs

    def _make_job(self, agenda, st, lines, cur, locked, lo, need_hi):
        K = lines[-self.cfg.max_lines:]
        line_no = {ln["id"]: k for k, ln in enumerate(K, 1)}
        lo_eff = min(max(0 if locked else 1, lo - len(locked)), need_hi)
        parts = [f"다음은 하나의 안건에 연결된 회의 발언이야 (줄 {len(K)}개). 항목은 {lo_eff}~{need_hi}개 범위로 만들어줘.",
                 f"[안건]\n제목: {_clean(agenda['title'])}\n결정할 사항: {_clean(agenda['decision_point'])}"]
        prior = [it["text"] for it in st["items"] if not it["edited"]]
        if prior:
            parts.append("[이전 요약 - 앞뒤 맥락 이해용, 근거로 쓰거나 베끼지 마]\n" + "\n".join(f"- {t}" for t in prior))
        if locked:
            rows = []
            for it in locked:
                nums = sorted(line_no[s] for s in it["evidence"] if s in line_no)
                where = f"근거 줄 {nums[0]}~{nums[-1]}" if nums else "근거 줄이 이 전사에 없음"
                rows.append(f"- ({where}) {it['text']}")
            parts.append("[사람이 확정한 항목 - 이 내용은 다시 쓰지 마]\n" + "\n".join(rows))
        parts.append("[전사]\n" + "\n".join(f"[{k}] {mmss(ln['start_ms'])} {ln['text_marked']}" for k, ln in enumerate(K, 1)))
        return {"key": agenda["key"], "lines": K, "reflected": cur, "user": "\n\n".join(parts)}

    def _run_job(self, job):
        """모델을 부르고 결과를 반영한다. 모델 호출은 락 밖에서 한다. 반환: 부른 횟수."""
        user, cur_user = job["user"], job["user"]
        results, calls = None, 0
        for attempt in (1, 2):
            with self.lock:
                if self.calls >= self.cfg.max_calls:
                    self.halted = "호출 상한"
                    log.warning("요약 호출 상한에 도달해 멈춤 meeting=%s calls=%s", self.c.meeting_id, self.calls)
                    break
                self.calls += 1
            calls += 1
            try:
                raw = self.llm(cur_user)
            except Exception as e:                           # 키 오류, 네트워크 오류, 사용량 제한 등
                with self.lock:
                    self._fail(type(e).__name__)
                break
            try:
                items = parse_llm_json(raw)["summary"]
                if not isinstance(items, list):
                    raise ValueError("summary가 목록이 아님")
            except Exception as e:
                if attempt == 2:
                    with self.lock:
                        self._fail("ParseError")
                    break
                cur_user = user + f"\n\n[이전 출력]\n{raw}\n\n[오류]\nJSON 해석 실패({type(e).__name__}). 형식에 맞게 JSON만 다시 출력해."
                continue
            plain = self.cfg.prompt_version in PLAIN_VERSIONS
            if plain:
                for _it in items:
                    if isinstance(_it, dict) and isinstance(_it.get("text"), str):
                        _it["text"] = ensure_period(_it["text"])
            res = validate_items(items, job["lines"], plain_numbers=plain)
            if self.cfg.prompt_version in CORRECTING_VERSIONS:
                res = check_corrections(res, job["lines"], strict=self.cfg.prompt_version in STRICT_VERSIONS)      # 정정 목록 검사: 어긋나면 그 항목은 탈락
            bad = [(i, r) for i, r in enumerate(res, 1) if r[1]]
            if items and len(bad) == len(res) and attempt == 1:       # 쓸 수 있는 항목이 0개: 오류를 알려 주고 1회 더 요청
                msg = "\n".join(f"- 항목 {i}: " + " / ".join(r[1]) for i, r in bad)
                cur_user = user + f"\n\n[이전 출력]\n{raw}\n\n[검증 오류]\n{msg}\n오류가 있는 항목을 고쳐서 전체 JSON을 다시 출력해."
                continue
            results = res
            break
        with self.lock:
            st = self.ag.get(job["key"])
            if results is None:                              # 실패: 반영하지 않고 다음 주기에 다시 한다
                if st is not None:
                    st["dirty"] = True
                return calls
            self.err_streak = 0
            if st is not None:
                self._commit(job, st, results)
        return calls

    def _fail(self, name):
        self.errors += 1
        self.err_streak += 1
        log.warning("요약 호출 실패 meeting=%s error=%s 연속=%s", self.c.meeting_id, name, self.err_streak)
        if self.err_streak >= MAX_STREAK:
            self.halted = "연속 실패"
            log.error("요약을 멈춤 meeting=%s 연속 실패 %s번", self.c.meeting_id, self.err_streak)

    def _commit(self, job, st, results):
        K = job["lines"]
        locked = [it for it in st["items"] if it["edited"]]           # 호출하는 사이 사람이 고친 것까지 반영
        new_items, rejected = [], 0
        for it, errs, warns, spans in results:
            ids = sorted({K[k - 1]["id"] for a, b in spans for k in range(a, b + 1)}) if not errs else []
            if errs or not ids:
                rejected += 1
                continue
            self.serial += 1
            new_items.append({"id": f"{self.prefix}-{self.serial}", "text": it["text"], "evidence": ids,
                              "edited": False, "needs_check": False, "sig": None, "ack": frozenset(),
                              "warns": len(warns), "corrections": list(it.get("_corr", []))})            # 검증기의 경고(근거에 없는 단어 후보 등). 거르지는 않고 개수만 센다
        old_ai = [it for it in st["items"] if not it["edited"]]
        if rejected and len(new_items) < len(old_ai):
            # 이번 결과가 검증에서 탈락해 이전보다 줄었으면, 근거 줄이 아직 있는 이전 문장을 지우지 않고 둔다
            alive = set(job["reflected"])
            keep = [it for it in old_ai if all(s in alive for s in it["evidence"])]
            if len(keep) > len(new_items):
                new_items = keep
                log.info("탈락으로 줄어 이전 문장 유지 meeting=%s kept=%s", self.c.meeting_id, len(keep))
        st["items"] = locked + new_items[: max(0, self._cap(job["key"]) - len(locked))]
        st["reflected"], st["wait_since"] = job["reflected"], None
        log.info("안건 요약 meeting=%s sentences=%s rejected=%s calls=%s", self.c.meeting_id, len(st["items"]), rejected, self.calls)

    # ---------------- 확인 필요 표시 ----------------
    def _refresh_flags(self, view):
        """고친 문장의 needsCheck 를 켠다 (계약 6장 6번). 한 번 켜지면 confirm 이나 다시 고칠 때까지 유지한다."""
        eff, by_id, deleted = view["eff"], view["by_id"], view["deleted"]
        for key, st in self.ag.items():
            for it in st["items"]:
                if not it["edited"] or it["needs_check"]:
                    continue
                ev = it["evidence"]
                if any(s in deleted and s not in it["ack"] for s in ev):
                    it["needs_check"] = True
                    continue
                if all(s in by_id for s in ev):               # 아직 오지 않은 줄이 있으면 비교하지 않는다 (재시작 직후)
                    sig = tuple((s, _h(by_id[s]["text"])) for s in ev)
                    if it["sig"] is None:
                        it["sig"] = sig
                    elif sig != it["sig"]:
                        it["needs_check"] = True
                        continue
                if self._moved(it, key, view) - it["ack"]:
                    it["needs_check"] = True

    # ---------------- 출력 ----------------
    def take_board(self, status_info=None, opinions=None, todos=None, based_extra=0, off_topic=None, leftover=None):
        """안건 보드의 전체 상태. 안건 목록을 아직 못 받았거나 마지막으로 낸 것과 같으면 None.
        돌려준 내용은 보낸 것으로 기록한다.
        status_info: 안건 key -> {"status", "reason"} (AgendaStatusJudge.board_status). 없으면 status 는 None으로 낸다.
        opinions, todos: 안건 key -> 보드에 담을 항목 목록 (AgendaOpinions, AgendaTodos 의 board_items). 없으면 빈 배열로 낸다.
        based_extra: 의견·할 일이 반영한 가장 큰 seq (basedOnSeq 계산에 합친다).
        off_topic: 주제 변경 제안 (AgendaOffTopic.board). 없으면 null 로 낸다. 바뀌면 보드도 바뀐 것으로 본다.
        안건 없이 시작한 회의면 전체 묶음의 요약·의견·할 일을 unassigned 칸에 담는다(안건 목록이 비어 있어도 보드를 낸다). 아니면 null 이다.
        leftover: 미결 안건 목록의 재료 {"requestRev", "final", "status_info"} (AgendaLeftover.state + board_status(preview_final=True)).
                  없으면 leftover 칸은 null 이다. 넘길 후보를 거르고 요약 문장을 복사해 담는다(agenda_leftover.build_leftover).
                  같은 재료로 오늘 회의 요약 정리본(todaySummary, AI-08)도 만든다. 만들다 실패하면 그 칸만 null 이다."""
        view = self._view()
        with self.lock:
            if not view["agendas"]:
                return None
            self._refresh_flags(view)
            by_id = view["by_id"]
            agendas, ents, unassigned, bundle = [], [], None, None
            first = lambda it: min((by_id[s]["start_ms"] for s in it["evidence"] if s in by_id), default=float("inf"))
            for a in view["agendas"]:
                st = self.ag.get(a["key"]) or _new_state()
                rows = [it for it in st["items"] if it["evidence"]]
                rows.sort(key=first)
                if _is_bundle(a["key"]):                     # 전체 묶음(구간들): 안건이 아니라 unassigned 칸으로 낸다. 상태·결정할 사항은 없다
                    bundle = (bundle or []) + rows
                    continue
                si = (status_info or {}).get(a["key"])
                ent = {"agendaId": view["ids"][a["key"]], "status": si["status"] if si else None,
                       "summary": [self._board_row(it) for it in rows],
                       "opinions": list((opinions or {}).get(a["key"], [])), "todos": list((todos or {}).get(a["key"], []))}
                if status_info is not None:
                    r = si["reason"] if si else None
                    ent["statusReason"] = {"text": r["text"], "evidenceSeqs": list(r["evidenceSeqs"])} if r else None
                    ent["decisionPoints"] = [{**p, "evidenceSeqs": list(p["evidenceSeqs"])} for p in (si or {}).get("points", [])]
                agendas.append(ent)
                ents.append((a["key"], ent))
            if bundle is not None:
                bundle.sort(key=first)
                unassigned = {"summary": [self._board_row(it) for it in bundle],
                              "opinions": list((opinions or {}).get(UNASSIGNED, [])), "todos": list((todos or {}).get(UNASSIGNED, []))}
            lf = build_leftover(leftover, ents) if leftover else None
            ts = None
            if leftover:
                try:
                    ts = build_today_summary(leftover, ents, unassigned)
                except Exception as e:                    # 정리본 하나가 보드 전송을 막지 않는다. 로그에는 오류 종류만 남긴다
                    self.today_failures += 1
                    log.error("오늘 회의 요약 정리본 만들기 실패 error=%s", type(e).__name__)
            self.today_built, self.today_counts = ts is not None, today_counts(ts)
            cur_id = view["ids"].get(view["current"]) if view["current"] is not None else None
            sig = _h(json.dumps([cur_id, agendas, off_topic, lf, ts] + ([unassigned] if unassigned is not None else []),
                                ensure_ascii=False, sort_keys=True))
            if sig == self.sent_sig:
                return None
            self.sent_sig = sig
            self.version = max(int(self.now() * 1000), self.version + 1)
            based = max(max((s for st in self.ag.values() for s in st["reflected"]), default=0), based_extra)
            return {"version": self.version, "basedOnSeq": based, "currentAgendaId": cur_id,
                    "agendas": agendas, "unassigned": unassigned,
                    "offTopic": dict(off_topic) if off_topic else None, "leftover": lf, "todaySummary": ts}

    @staticmethod
    def _board_row(it):
        return {"id": it["id"], "text": it["text"], "evidenceSeqs": list(it["evidence"]),
                "edited": bool(it["edited"]), "needsCheck": bool(it["needs_check"])}

    def today_info(self):
        """상태 조회용. 정리본의 개수만 담는다. 내용, 안건 제목, 문장은 넣지 않는다."""
        with self.lock:
            return {"built": self.today_built, **self.today_counts, "failures": self.today_failures}

    def info(self):
        """상태 조회용. 전사 내용, 안건 제목, 요약 문장은 넣지 않는다."""
        with self.lock:
            items = [it for st in self.ag.values() for it in st["items"]]
            n_ag = sum(1 for k in self.ag if not _is_bundle(k)) + (1 if any(_is_bundle(k) for k in self.ag) else 0)   # 구간들은 묶음 하나로 센다
            return {"agendas": n_ag, "sentences": len(items), "edited": sum(1 for it in items if it["edited"]),
                    "needsCheck": sum(1 for it in items if it["needs_check"]),
                    "warned": sum(1 for it in items if it.get("warns")),
                    "calls": self.calls, "errors": self.errors, "halted": self.halted}


def _seg_key(i):
    return f"{UNASSIGNED}#{i}"


def _is_bundle(key):
    """전체 묶음의 key 인가 (나누지 않은 UNASSIGNED 또는 구간 UNASSIGNED#번호)."""
    return key == UNASSIGNED or (isinstance(key, str) and key.startswith(UNASSIGNED + "#"))


def _b36(n):
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


# --------------------------------------------------------------------------------------
def selftest():
    from agenda_classifier import AgendaClassifier, ClassifyCfg

    def ln(i, start, text, kind=None, low=False):
        return {"id": i, "start_ms": start, "end_ms": start + 1000, "arrival_ms": start + 1000, "type": "final",
                "kind": kind, "low_confidence": low, "text": text, "text_marked": text, "manual": False}

    def ag(i, title, decision, pos):
        return {"id": i, "key": str(i), "position": pos, "title": title, "decision_point": decision, "added": False}

    A1 = ag("a1", "배포 일정", "배포 날짜를 확정한다", 1)
    A2 = ag("a2", "예산 배분", "비용 한도를 정한다", 2)

    def fresh(agendas=(A1, A2), sum_kw=None, llm=None, **cls_kw):
        c = AgendaClassifier("t", ClassifyCfg(refresh_sec=0, **cls_kw))
        if agendas:
            c.set_agendas(1, list(agendas))
        s = AgendaSummarizer(c, SummarizeCfg(**dict(refresh_sec=60, **(sum_kw or {}))), llm=llm, id_prefix="p")
        return c, s

    def feed(c, lines, sent_ms, edits=()):
        c.receive({"lines": lines, "edits": list(edits), "sent_ms": sent_ms})
        c.process()

    def board_of(b, aid):
        return next(a for a in b["agendas"] if a["agendaId"] == aid)

    # 로그에 전사·제목·문장이 남지 않는지 보려고 모든 로그를 모은다
    records = []

    class Grab(logging.Handler):
        def emit(self, r):
            records.append(r.getMessage())
    h = Grab()
    logging.getLogger("ai-service").addHandler(h)
    logging.getLogger("ai-service").setLevel(logging.DEBUG)

    # 1) 안건 목록이 없으면 보내지 않는다. 목록이 오면 빈 요약으로 한 번 낸다
    c, s = fresh(agendas=())
    assert s.take_board() is None
    c.set_agendas(1, [A1, A2])
    b = s.take_board()
    assert b["agendas"][0]["summary"] == [] and b["currentAgendaId"] is None and b["offTopic"] is None and b["basedOnSeq"] == 0, b
    assert [a["status"] for a in b["agendas"]] == [None, None] and all(a["opinions"] == [] for a in b["agendas"])
    assert s.take_board() is None, "같은 상태를 다시 냄"
    ot = {"stage": "SUGGEST", "detectedAt": "2026-10-20T05:21:00Z", "detectedAtMs": 1, "suggestedTitle": "채용 계획", "evidenceSeqs": [1]}
    b = s.take_board(off_topic=ot)
    assert b is not None and b["offTopic"] == ot and b["offTopic"] is not ot, "주제 변경 제안이 바뀌면 보드도 바뀐 것으로 보내야 함"
    assert s.take_board(off_topic=dict(ot)) is None, "같은 제안을 다시 냄"
    b = s.take_board(off_topic=None)
    assert b is not None and b["offTopic"] is None, "제안을 거둔 보드를 내야 함"

    # 2) 새 줄 2개 이상이면 바로 요약. 그 안건만 부른다. 근거는 그 안건의 줄 번호
    c, s = fresh()
    feed(c, [ln(1, 0, "기밀단어 배포는 다음 주 목요일로 하죠"), ln(2, 4000, "배포 날짜는 목요일이 좋아요"),
             ln(3, 8000, "비용 한도는 얼마로 할까요")], 9000)
    assert s.process() == 1, "새 줄이 2개인 안건 하나만 요약해야 함"
    b = s.take_board()
    s1, s2 = board_of(b, "a1")["summary"], board_of(b, "a2")["summary"]
    assert s1 and set(sum((x["evidenceSeqs"] for x in s1), [])) <= {1, 2}, s1
    assert s2 == [], "줄이 1개뿐인 안건은 아직 기다림"
    assert all(x["edited"] is False and x["needsCheck"] is False for x in s1)
    assert len({x["id"] for x in s1}) == len(s1) and all(x["id"].startswith("p-") for x in s1)
    assert b["currentAgendaId"] == "a2" and b["basedOnSeq"] == 2 and b["version"] >= int(time.time() * 1000) - 5000, b
    assert len(s1) <= 3
    assert s.take_board() is None
    ai_id = s1[0]["id"]                                     # 고치지 않은(AI가 만든) 문장에 대한 confirm 은 무시
    assert s.apply_edits([{"agenda_id": "a1", "item_id": ai_id, "action": "confirm", "rev": 1}]) == \
        {"applied": 0, "ignored": [{"itemId": ai_id, "reason": "not_edited"}]}
    assert s.take_board() is None and not s.ag["a1"]["dirty"]

    # 3) 1줄은 refresh_sec(음성 시간) 동안 기다렸다가 요약한다. 그 전에는 모델을 부르지 않는다
    assert s.process() == 0
    feed(c, [ln(4, 20000, "배포 서버를 정해야 해요")], 21000)
    assert s.process() == 0, "새 줄 1개: 기다림"
    c.advance(70000)
    assert s.process() == 1, "60초가 지나면 요약"
    assert s.take_board() is not None
    n_calls = s.calls
    assert s.process() == 0 and s.calls == n_calls
    feed(c, [ln(5, 24000, "배포 서버 확인 필요"), ln(6, 28000, "배포 점검 일정"), ln(7, 32000, "배포 후 공유")], 33000)
    assert s.process() == 1, "새 줄 3개: 바로 요약"
    assert max(sum((x["evidenceSeqs"] for x in board_of(s.take_board(), "a1")["summary"]), [])) >= 5

    # 4) 줄이 다른 안건으로 옮겨 가면 기다리지 않고 두 안건을 모두 원문 줄에서 다시 요약한다
    c.apply_corrections([{"seq": 1, "agenda_id": "a2", "rev": 1}])
    assert s.process() == 2, "옮겨 간 안건과 받은 안건 모두 다시 요약"
    b = s.take_board()
    assert 1 not in sum((x["evidenceSeqs"] for x in board_of(b, "a1")["summary"]), []), "옮겨 간 줄이 이전 안건 근거에 남음"
    assert board_of(b, "a2")["summary"], b

    # 5) 사람이 고친 요약: 새 고정 문장, 낡은 rev·고치지 않은 문장의 confirm 은 무시
    r = s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "edit", "text": "배포일은 목요일로 정함",
                        "evidence_seqs": [2, 4], "rev": 5}])
    assert r == {"applied": 1, "ignored": []}, r
    r = s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "edit", "text": "다른 글", "evidence_seqs": [2], "rev": 5},
                       {"agenda_id": "a1", "item_id": "nope", "action": "confirm", "rev": 1}])
    assert r == {"applied": 0, "ignored": [{"itemId": "old-9", "reason": "stale"}, {"itemId": "nope", "reason": "not_edited"}]}, r
    assert s.process() == 1, "고친 안건은 기다리지 않고 다시 요약"
    b = s.take_board()
    its = board_of(b, "a1")["summary"]
    mine = [x for x in its if x["id"] == "old-9"]
    assert mine == [{"id": "old-9", "text": "배포일은 목요일로 정함", "evidenceSeqs": [2, 4], "edited": True, "needsCheck": False}], its
    ai = [x for x in its if not x["edited"]]
    assert len(its) <= 3 and len(ai) == 1 and all(x["id"].startswith("p-") for x in ai), its

    # 6) needsCheck (가) 근거 줄의 글이 바뀌면 켜진다. confirm 으로 꺼지고 다시 켜지지 않는다
    feed(c, [], 80000, edits=[{"id": 4, "rev": 1, "text": "배포 서버는 나중에 정해요", "text_marked": "배포 서버는 나중에 정해요"}])
    b = s.take_board()
    assert [x["needsCheck"] for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"] == [True], b
    r = s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "confirm", "rev": 6}])
    assert r["applied"] == 1
    assert s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "confirm", "rev": 6}])["ignored"][0]["reason"] == "stale"
    s.process()
    b = s.take_board()
    assert [x["needsCheck"] for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"] == [False], "confirm 뒤 다시 켜짐"

    # 7) needsCheck (나) 근거 줄이 다른 안건으로 옮겨 가면 켜진다. 문장은 그대로 두고, 확인한 뒤에는 다시 켜지지 않는다
    c.apply_corrections([{"seq": 2, "agenda_id": "a2", "rev": 1}])
    s.process()
    b = s.take_board()
    m = [x for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"][0]
    assert m["needsCheck"] is True and m["text"] == "배포일은 목요일로 정함" and m["edited"] is True, m
    s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "confirm", "rev": 7}])
    s.process()
    b = s.take_board()
    assert [x["needsCheck"] for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"] == [False]

    # 8) 근거 줄이 사라져도 켜진다. 확인하면 꺼지고, 사라진 줄 때문에 다시 켜지지 않는다
    feed(c, [], 85000, edits=[{"id": 4, "rev": 2, "deleted": True}])
    s.process()
    b = s.take_board()
    assert [x["needsCheck"] for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"] == [True]
    s.apply_edits([{"agenda_id": "a1", "item_id": "old-9", "action": "confirm", "rev": 8}])
    s.process()
    b = s.take_board()
    assert [x["needsCheck"] for x in board_of(b, "a1")["summary"] if x["id"] == "old-9"] == [False]

    # 9) 안건이 삭제되면 그 안건의 요약 상태(고친 문장 포함)를 지운다. 목록에 없던 안건의 고침은 보관했다가 목록이 오면 쓴다
    s.apply_edits([{"agenda_id": "zz", "item_id": "z-1", "action": "edit", "text": "늦게 온 안건의 문장", "evidence_seqs": [3], "rev": 1}])
    assert "zz" in s.ag
    s.process()
    assert "zz" in s.ag, "목록에 없던 안건의 고침을 버림"
    c.set_agendas(2, [A2, ag("zz", "새 안건", "아무거나", 2)])
    s.process()
    b = s.take_board()
    assert [a["agendaId"] for a in b["agendas"]] == ["a2", "zz"] and "a1" not in s.ag, b
    assert board_of(b, "zz")["summary"][0]["id"] == "z-1"
    c.set_agendas(3, [A2])
    s.process()
    assert "zz" not in s.ag and [a["agendaId"] for a in s.take_board()["agendas"]] == ["a2"]

    # 10) 호출 실패: 반영하지 않고 분류는 계속된다. 연속 3번이면 멈추고, 성공하면 연속 횟수가 0으로 돌아간다
    state = {"fail": True}

    def flaky(user):
        if state["fail"]:
            raise RuntimeError("boom")
        return echo_llm(user)
    c, s = fresh(llm=flaky)
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    assert s.process() == 1 and s.info()["errors"] == 1 and s.take_board()["agendas"][0]["summary"] == []
    state["fail"] = False
    assert s.process() == 1 and s.err_streak == 0 and board_of(s.take_board(), "a1")["summary"], "실패 뒤 다시 시도해야 함"
    state["fail"] = True
    c.apply_corrections([{"seq": 1, "agenda_id": "a2", "rev": 1}])
    for _ in range(3):
        s.process()
        c.apply_corrections([{"seq": 1, "agenda_id": "a1", "rev": 10 + _}])
        s.process()
    assert s.halted == "연속 실패" and s.process() == 0
    feed(c, [ln(9, 9000, "배포 점검 일정"), ln(10, 9500, "배포 점검 날짜")], 10000)   # 요약이 멈춰도 분류는 계속된다
    assert c.labels.get(9) == "a1"

    # 11) 호출 상한
    c, s = fresh(sum_kw={"max_calls": 1})
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일"), ln(3, 5000, "비용 한도 정하죠"), ln(4, 6000, "비용 한도는 얼마")], 7000)
    assert s.process() == 1 and s.halted == "호출 상한" and s.info()["calls"] == 1

    # 12) 검증에서 탈락해 결과가 줄면 이전 문장을 지우지 않는다
    good = {"on": True}

    def partial(user):
        if good["on"]:
            return echo_llm(user)
        return json.dumps({"summary": [{"text": "근거 없는 문장", "topic": None, "evidence": []}]}, ensure_ascii=False)
    c, s = fresh(llm=partial)
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일"), ln(3, 5000, "배포 서버 확인"), ln(4, 6000, "배포 점검")], 7000)
    s.process()
    before = board_of(s.take_board(), "a1")["summary"]
    assert before
    good["on"] = False
    feed(c, [ln(5, 8000, "배포 후 확인"), ln(6, 9000, "배포 결과 공유")], 10000)
    s.process()
    after = board_of(s.take_board() or {"agendas": [{"agendaId": "a1", "summary": before}]}, "a1")["summary"]
    assert [x["text"] for x in after] == [x["text"] for x in before], "탈락으로 줄었는데 이전 문장을 지움"

    # 12-2) 검증기: 전사에 없는 숫자가 든 문장은 통과하지 못하고, 한 번 더 요청한 뒤에도 같으면 비워 둔다
    def fabricate(user):
        return json.dumps({"summary": [{"text": "예산을 10000원으로 정함", "topic": None, "evidence": [[1, 1]]}]}, ensure_ascii=False)
    c, s = fresh(llm=fabricate)
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    assert s.process() == 2, "쓸 수 있는 항목이 0개면 오류를 알려 주고 1회 더 요청"
    assert board_of(s.take_board(), "a1")["summary"] == [], "전사에 없는 숫자가 든 문장이 통과함"

    # 12-3) 모델이 고른 근거 줄만 evidenceSeqs 가 된다 (안건의 모든 줄이 아니라)
    def cite_first(user):
        return json.dumps({"summary": [{"text": "배포 목요일 이야기가 나옴", "topic": None, "evidence": [[1, 1]]}]}, ensure_ascii=False)
    c, s = fresh(llm=cite_first)
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.process()
    assert [x["evidenceSeqs"] for x in board_of(s.take_board(), "a1")["summary"]] == [[1]]

    # 12-4) version 은 시계가 멈춰 있어도 계속 커진다
    c, s = fresh()
    s.now = lambda: 1000.0
    v1 = s.take_board()["version"]
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.process()
    v2 = s.take_board()["version"]
    assert v1 == 1000000 and v2 == 1000001, (v1, v2)

    # 13) 재시작 복구: 새 요약기에 안건 목록 -> 고친 문장 -> 줄 순서로 와도 고친 문장이 유지되고,
    #     같은 안건으로 분류되면 확인 필요가 켜지지 않는다. 다른 안건으로 분류되면 켜진다
    for target, expect in (("a1", False), ("a2", True)):
        c, s = fresh()
        s.apply_edits([{"agenda_id": "a1", "item_id": "old-1", "action": "edit", "text": "사람이 쓴 문장", "evidence_seqs": [1, 2], "rev": 3}])
        b = s.take_board()
        assert board_of(b, "a1")["summary"][0]["needsCheck"] is False, "줄이 오기 전에는 비교하지 않음"
        if target == "a2":
            c.apply_corrections([{"seq": 1, "agenda_id": "a2", "rev": 1}])
        feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
        s.process()
        b = s.take_board()
        mine = [x for x in board_of(b, "a1")["summary"] if x["id"] == "old-1"]
        assert mine and mine[0]["text"] == "사람이 쓴 문장" and mine[0]["needsCheck"] is expect, (target, mine)

    # 14) 회의가 끝나면(final) 기다리던 1줄도 요약한다
    c, s = fresh()
    feed(c, [ln(1, 0, "배포는 목요일로")], 1000)
    assert s.process() == 0 and s.process(final=True) == 1 and board_of(s.take_board(), "a1")["summary"]

    # 15) 고친 문장이 3개를 다 차지하면 모델을 부르지 않는다
    c, s = fresh()
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.apply_edits([{"agenda_id": "a1", "item_id": f"k-{i}", "action": "edit", "text": f"문장 {i}", "evidence_seqs": [1], "rev": 1} for i in range(3)])
    assert s.process() == 0
    assert [x["id"] for x in board_of(s.take_board(), "a1")["summary"]] == ["k-0", "k-1", "k-2"]

    # 16) 숫자·문자열 안건 번호: 받은 타입 그대로 돌려준다
    c = AgendaClassifier("t", ClassifyCfg(refresh_sec=0))
    c.set_agendas(1, [{"id": 101, "key": "101", "position": 1, "title": "배포 일정", "decision_point": "배포 날짜", "added": False}])
    s = AgendaSummarizer(c, SummarizeCfg(), id_prefix="p")
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.process()
    b = s.take_board()
    assert b["agendas"][0]["agendaId"] == 101 and b["currentAgendaId"] == 101, b
    json.dumps(b)

    # 17) 프롬프트: 시스템 프롬프트에 추가 규칙이 들어갔고, 사람이 확정한 항목은 "다시 쓰지 마"로, 이전 요약은 맥락으로만 준다
    seen = []

    def spy(user):
        seen.append(user)
        return echo_llm(user)
    c, s = fresh(llm=spy)
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.process()
    c.receive({"lines": [ln(3, 8000, "배포 서버 확인"), ln(4, 9000, "배포 점검")], "edits": [], "sent_ms": 10000})
    c.process()
    s.apply_edits([{"agenda_id": "a1", "item_id": "h-1", "action": "edit", "text": "사람이 쓴 문장", "evidence_seqs": [1], "rev": 1}])
    s.process()
    assert "18. 지금 주는 전사는" in AGENDA_SYSTEM_PROMPT and "[사람이 확정한 항목" in seen[-1] and "[이전 요약" in seen[-1]
    assert "- (근거 줄 1~1) 사람이 쓴 문장" in seen[-1] and "제목: 배포 일정" in seen[-1] and "항목은 " in seen[-1]
    assert seen[0].count("[이전 요약") == 0, "처음에는 이전 요약이 없다"

    # 17-2) leftover (AI-07): 없으면 null. 있으면 넘길 후보만 담고 요약 문장은 복사해 담는다. 바뀌면 보드를 다시 낸다
    c, s = fresh()
    feed(c, [ln(1, 0, "배포는 목요일로"), ln(2, 4000, "배포 날짜는 목요일")], 5000)
    s.process()
    main_status = {"a1": {"status": "DISCUSSING", "reason": {"text": "논의 중", "evidenceSeqs": [2]}}, "a2": {"status": "NOT_STARTED", "reason": None}}
    preview = {"a1": {"status": "UNDECIDED", "reason": {"text": "종료 요청까지 결정 없음", "evidenceSeqs": [2]}}, "a2": {"status": "NOT_STARTED", "reason": None}}
    lf_meta = lambda rev, final=False: {"requestRev": rev, "final": final, "status_info": preview}
    b = s.take_board(status_info=main_status)
    assert b["leftover"] is None and "leftover" in b
    b = s.take_board(status_info=main_status, leftover=lf_meta(3))
    assert b is not None, "leftover 가 생기면 보드가 바뀐 것이다"
    lf = b["leftover"]
    assert lf["requestRev"] == 3 and lf["final"] is False and [x["agendaId"] for x in lf["agendas"]] == ["a1", "a2"], lf
    assert board_of(b, "a1")["status"] == "DISCUSSING" and lf["agendas"][0]["status"] == "UNDECIDED", "보드의 상태는 그대로, 목록은 종료를 가정한 값"
    assert lf["agendas"][0]["summary"] == board_of(b, "a1")["summary"] and lf["agendas"][0]["summary"], "보드의 요약 문장과 같다"
    assert lf["agendas"][0]["summary"] is not board_of(b, "a1")["summary"], "복사해 담는다"
    assert lf["agendas"][1]["summary"] == [] and lf["agendas"][1]["statusReason"] is None
    assert s.take_board(status_info=main_status, leftover=lf_meta(3)) is None, "같은 내용이면 다시 보내지 않는다"
    b = s.take_board(status_info=main_status, leftover=lf_meta(4))
    assert b and b["leftover"]["requestRev"] == 4, "요청 번호가 바뀌면 다시 보낸다"
    b = s.take_board(status_info=main_status, leftover=lf_meta(4, True))
    assert b and b["leftover"]["final"] is True
    b = s.take_board(status_info=main_status)
    assert b and b["leftover"] is None, "이어서 논의하기: 칸이 null 로 돌아간다"
    json.dumps(b)

    # 17-3) todaySummary (AI-08): leftover 와 같은 시점에, 같은 재료로 정리본을 만든다. 만들다 실패해도 보드는 나간다
    assert b["todaySummary"] is None and "todaySummary" in b, "종료 버튼 전에는 null"
    assert s.today_info() == {"built": False, "agendas": 0, "decided": 0, "todos": 0, "failures": 0}
    preview2 = {"a1": {"status": "DECIDED", "reason": {"text": "목요일로 확정", "evidenceSeqs": [2]}}, "a2": {"status": "NOT_STARTED", "reason": None}}
    lf2 = lambda rev, info, final=False: {"requestRev": rev, "final": final, "status_info": info}
    b = s.take_board(status_info=main_status, leftover=lf2(5, preview))
    ts = b["todaySummary"]
    assert ts["requestRev"] == 5 and ts["final"] is False and [x["agendaId"] for x in ts["agendas"]] == [x["agendaId"] for x in b["agendas"]], ts
    assert all(set(x) == {"agendaId", "status", "statusReason", "decisionPoints", "summary", "opinions", "todos"} for x in ts["agendas"])
    assert [(x["agendaId"], x["status"]) for x in ts["agendas"] if x["status"] != "DECIDED"] == [(x["agendaId"], x["status"]) for x in b["leftover"]["agendas"]], \
        "결정이 아닌 안건의 상태는 미결 안건 목록과 같다"
    b = s.take_board(status_info=main_status, leftover=lf2(5, preview2))
    ts = b["todaySummary"]
    t1 = [x for x in ts["agendas"] if x["agendaId"] == "a1"][0]
    assert [(x["agendaId"], x["status"]) for x in ts["agendas"]] == [("a1", "DECIDED"), ("a2", "NOT_STARTED")], ts
    assert t1["summary"] == board_of(b, "a1")["summary"] and t1["summary"], "보드의 요약 문장과 같다"
    assert t1["summary"] is not board_of(b, "a1")["summary"], "복사해 담는다"
    assert t1["statusReason"] == {"text": "목요일로 확정", "evidenceSeqs": [2]} and "decision" not in t1
    assert t1["opinions"] == board_of(b, "a1")["opinions"] and t1["todos"] == board_of(b, "a1")["todos"]
    assert [(x["agendaId"], x["status"]) for x in b["leftover"]["agendas"]] == [("a2", "NOT_STARTED")]
    assert s.today_info() == {"built": True, "agendas": 2, "decided": 1, "todos": len(t1["todos"]) + len(ts["agendas"][1]["todos"]), "failures": 0}
    assert s.take_board(status_info=main_status, leftover=lf2(5, preview2)) is None, "같은 내용이면 다시 보내지 않는다"
    lf_before = b["leftover"]
    preview3 = {"a1": {"status": "DECIDED", "reason": {"text": "다시 확정", "evidenceSeqs": [1, 2]}}, "a2": preview2["a2"]}
    b = s.take_board(status_info=main_status, leftover=lf2(5, preview3))
    assert b and b["todaySummary"]["agendas"][0]["statusReason"]["evidenceSeqs"] == [1, 2], "정리본만 바뀌어도 보드를 다시 낸다"
    assert b["leftover"] == lf_before, "미결 안건 목록은 그대로다 (정리본의 변화만으로 보드가 다시 나간다)"
    real_build = globals()["build_today_summary"]

    def broken(meta, ents, unassigned=None):
        raise ValueError("기밀단어를 담은 오류 메시지")
    globals()["build_today_summary"] = broken
    try:
        b = s.take_board(status_info=main_status, leftover=lf2(6, preview2))
    finally:
        globals()["build_today_summary"] = real_build
    assert globals()["build_today_summary"] is real_build, "시험용 바꿔치기를 원래대로 되돌렸다"
    assert b is not None and b["todaySummary"] is None and b["leftover"] and b["leftover"]["requestRev"] == 6, "정리본만 null, 보드와 leftover 는 나간다"
    assert s.today_info() == {"built": False, "agendas": 0, "decided": 0, "todos": 0, "failures": 1}
    b = s.take_board(status_info=main_status, leftover=lf2(6, preview2))
    assert b and b["todaySummary"] and b["todaySummary"]["requestRev"] == 6, "다음 보드에서는 다시 만든다"
    b = s.take_board(status_info=main_status, leftover=lf2(6, preview2, True))
    assert b and b["todaySummary"]["final"] is True
    b = s.take_board(status_info=main_status)
    assert b and b["todaySummary"] is None and b["leftover"] is None, "이어서 논의하기: 정리본도 거둔다"
    assert s.today_info()["built"] is False
    json.dumps(b)

    # 17-4) decisionPoints (AI-04 v0.2): 판정기가 준 사항별 결과를 보드에 담고, 정리본과 미결 목록에도 복사해 담는다
    pts_a1 = [{"decisionPointId": 7, "status": "DECIDED", "decisionText": "목요일로 정함", "evidenceSeqs": [1, 2], "edited": False, "needsCheck": False}]
    with_pts = {"a1": {"status": "DECIDED", "reason": {"text": "결정할 사항 1개가 모두 결정됐어요", "evidenceSeqs": [1, 2]}, "points": pts_a1},
                "a2": {"status": "NOT_STARTED", "reason": None, "points": [{"decisionPointId": 8, "status": "NOT_STARTED", "decisionText": "아직 논의되지 않았어요",
                                                                            "evidenceSeqs": [], "edited": False, "needsCheck": False}]}}
    b = s.take_board(status_info=with_pts, leftover=lf2(7, with_pts))
    assert board_of(b, "a1")["decisionPoints"] == pts_a1 and board_of(b, "a1")["decisionPoints"] is not pts_a1
    assert board_of(b, "a2")["decisionPoints"][0]["evidenceSeqs"] == [], "근거가 비어 있어도 그대로 담는다"
    pts_a1[0]["evidenceSeqs"].append(99)
    assert board_of(b, "a1")["decisionPoints"][0]["evidenceSeqs"] == [1, 2], "보드에는 복사해 담는다"
    t1 = [x for x in b["todaySummary"]["agendas"] if x["agendaId"] == "a1"][0]
    assert t1["decisionPoints"] == board_of(b, "a1")["decisionPoints"] and t1["decisionPoints"] is not board_of(b, "a1")["decisionPoints"]
    assert [x["agendaId"] for x in b["leftover"]["agendas"]] == ["a2"] and b["leftover"]["agendas"][0]["decisionPoints"][0]["decisionPointId"] == 8
    b = s.take_board(status_info={k: {"status": v["status"], "reason": v["reason"]} for k, v in with_pts.items()}, leftover=lf2(7, with_pts))
    assert board_of(b, "a1")["decisionPoints"] == [], "판정기가 사항을 주지 않으면 빈 배열"
    json.dumps(b)

    # 17-5) 맥락 교정(프롬프트 v2): 프롬프트, 정정 목록 검사, 경고 정리, 요약기 연결 (모두 비용 0원)
    assert SummarizeCfg().prompt_version == "v1", "평가를 통과하기 전에는 기본값이 v1이다"
    assert system_prompt("v1") is AGENDA_SYSTEM_PROMPT and system_prompt("v2") is AGENDA_SYSTEM_PROMPT_V2
    for bad_v in ("v9", None):
        try:
            SummarizeCfg(prompt_version=bad_v)
            raise AssertionError("알 수 없는 프롬프트 버전을 받음")
        except ValueError:
            pass
    try:
        system_prompt("v9")
        raise AssertionError("알 수 없는 프롬프트 버전을 받음")
    except ValueError:
        pass
    old14 = "STT가 틀린 것 같은 단어를 네가 맞는 단어로 고쳐 쓰지 마"
    assert old14 in AGENDA_SYSTEM_PROMPT and old14 not in AGENDA_SYSTEM_PROMPT_V2, "v1은 그대로, v2에서는 교정 금지 문구가 빠져야 함"
    for need in ('"corrections": [{"from"', "고친 말은 모두 corrections에 적어", "그 말을 빼도 문장이 성립하면 빼고", "숫자, 금액, 날짜, 사람 이름은 절대 고치지 마",
                 "단, corrections의 to에 적은 고친 말은 써도 돼", "26. corrections는 고친 말이 없으면"):
        assert need in AGENDA_SYSTEM_PROMPT_V2 and need not in AGENDA_SYSTEM_PROMPT, need
    old4 = "뜻을 네가 짐작해 고쳐 쓰지 마"
    assert old4 in AGENDA_SYSTEM_PROMPT and old4 not in AGENDA_SYSTEM_PROMPT_V2, "v2 규칙 4에 교정 금지 문구가 남으면 규칙 14와 부딪힌다"
    assert "앞뒤 줄의 맥락으로 뜻이 분명한 오류는 맞는 말로 고쳐 쓰고" in AGENDA_SYSTEM_PROMPT_V2
    assert "corrections" not in AGENDA_SYSTEM_PROMPT and "corrections" not in SYSTEM_PROMPT, "현행(v1)과 공유 원문에는 정정 목록 문구가 없어야 함"
    assert "18. 지금 주는 전사는" in AGENDA_SYSTEM_PROMPT_V2 and "25. 전사에 없는 명사나" in AGENDA_SYSTEM_PROMPT_V2 and "출력은 JSON만." in AGENDA_SYSTEM_PROMPT_V2
    for num in (4, 5, 14, 17, 24):
        assert len(re.findall(r"(?m)^%d\. " % num, AGENDA_SYSTEM_PROMPT_V2)) == 1, f"규칙 {num}이 하나여야 함"
    # 시스템 프롬프트는 설정의 버전을 따른다 (모델 호출을 가짜로 바꿔 어느 프롬프트가 갔는지 본다. 끝나면 원래대로 되돌린다)
    got_sys = []
    real_call = globals()["call_llm"]

    def spy_call(provider, model, system, user, task=None):
        got_sys.append(system)
        return echo_llm(user)
    globals()["call_llm"] = spy_call
    try:
        make_llm(SummarizeCfg(provider="gemini", prompt_version="v2"))("u")
        make_llm(SummarizeCfg(provider="gemini"))("u")
    finally:
        globals()["call_llm"] = real_call
    assert globals()["call_llm"] is real_call, "시험용 바꿔치기를 원래대로 되돌렸다"
    assert got_sys == [AGENDA_SYSTEM_PROMPT_V2, AGENDA_SYSTEM_PROMPT], "설정의 프롬프트 버전대로 시스템 프롬프트가 가야 함"

    # 정정 목록 검사
    kl = [ln(1, 0, "에스티티 모델을 레그로 바꾸자"), ln(2, 4000, "비용은 이십오만 원이에요")]
    good = {"text": "STT 모델을 RAG 방식으로 바꾸자는 의견이 나옴", "topic": None, "evidence": [[1, 1]],
            "corrections": [{"from": "에스티티", "to": "STT", "line": 1}, {"from": "레그", "to": "RAG", "line": 1}]}

    def chk(item, lines=None):
        L = lines or kl
        return check_corrections(validate_items([item], L), L)[0]
    r = chk(good)
    assert not r[1], r[1]
    assert good["_corr"] == [{"from": "에스티티", "to": "STT", "seq": 1}, {"from": "레그", "to": "RAG", "seq": 1}], good["_corr"]
    assert not any("rag" in w.lower() for w in r[2]), "정정 목록에 있는 고친 말은 '전사에 없는 단어' 경고에서 빠져야 함"
    kl3 = [ln(11, 0, "에스티티 모델을 바꾸자")]
    it3 = {"text": "STT 모델을 바꾸자는 의견이 나옴", "topic": None, "evidence": [[1, 1]], "corrections": [{"from": "에스티티", "to": "STT", "line": 1}]}
    assert not chk(it3, kl3)[1] and it3["_corr"] == [{"from": "에스티티", "to": "STT", "seq": 11}], "seq 는 줄 번호가 아니라 전사 줄 id"
    r0 = chk(dict(good, corrections=[]))
    assert not r0[1] and any("rag" in w.lower() for w in r0[2]), "정정 목록이 없으면 경고가 남아야 함(위 검사가 의미 있는지 확인)"
    assert not chk({"text": "모델을 바꾸자는 의견이 나옴", "topic": None, "evidence": [[1, 1]]})[1], "corrections 칸이 없어도 된다"

    def bad(corr, expect, text=None, ev=None):
        it = dict(good, corrections=corr)
        if text is not None:
            it["text"] = text
        if ev is not None:
            it["evidence"] = ev
        errs = chk(it)[1]
        assert any(expect in e for e in errs), (expect, errs)
    bad([{"from": "없는말", "to": "STT", "line": 1}], "번 줄에 없음")
    bad([{"from": "에스티티", "to": "STT", "line": 2}], "근거 구간 밖", ev=[[1, 1]])
    bad([{"from": "에스티티", "to": "엠엘", "line": 1}], "문장에 없음")
    bad([{"from": "에스티티", "to": "에스티티", "line": 1}], "같음")
    bad([{"from": "에스티티", "to": "STT", "line": 1}], "그대로 남아 있음", text="에스티티 모델을 STT로 바꾸자는 의견이 나옴")
    bad([{"from": "에스티티", "to": "STT"}], "형식")
    bad([{"from": "에스티티", "to": "STT", "line": True}], "형식")
    bad([{"from": "", "to": "STT", "line": 1}], "형식")
    bad("STT", "목록이 아님")
    bad([{"from": "이십오만 원", "to": "삼십만 원", "line": 2}], "숫자", text="비용은 「이십오만 원」(250,000원으로 읽힘)이라는 말이 나옴", ev=[[2, 2]])
    bad([{"from": "이번", "to": "다음", "line": 1}], "숫자")
    bad([{"from": "에스티티", "to": "2번", "line": 1}], "숫자")
    bad([{"from": "에스티티", "to": "3분기", "line": 1}], "숫자")
    # 근거 줄의 STT 불확실 글자가 문장에 그대로 남으면 경고(거르지는 않는다). 고쳐 썼으면 경고가 없다
    kl2 = [dict(ln(1, 0, "레그를 붙이자"), text_marked="⟨레그⟩를 붙이자")]
    r = chk({"text": "레그를 붙이자는 의견이 나옴", "topic": None, "evidence": [[1, 1]]}, kl2)
    assert not r[1] and any("그대로 있음" in w for w in r[2]), r
    r = chk({"text": "RAG를 붙이자는 의견이 나옴", "topic": None, "evidence": [[1, 1]], "corrections": [{"from": "레그", "to": "RAG", "line": 1}]}, kl2)
    assert not r[1] and not any("그대로 있음" in w for w in r[2]), r
    r = chk({"text": "붙이자는 의견이 나옴", "topic": None, "evidence": [[1, 1]]}, kl2)
    assert not r[1] and not any("그대로 있음" in w for w in r[2]), "빼서 쓰지 않은 말은 경고가 없다"

    # v3·v4: 프롬프트가 서로 다르고, 정정한 원문이 「」 인용 안이나 괄호 안에 남아도 탈락한다 (v2는 통과)
    p2, p3, p4 = system_prompt("v2"), system_prompt("v3"), system_prompt("v4")
    assert len({p2, p3, p4, system_prompt("v1")}) == 4 and system_prompt("v3") is AGENDA_SYSTEM_PROMPT_V3 and system_prompt("v4") is AGENDA_SYSTEM_PROMPT_V4
    assert "한 글자도 쓰지 마" in p3 and "한 글자도 쓰지 마" not in p4 and "종류만 말하는 일반어" in p4 and "종류만 말하는 일반어" not in p3
    assert all("「」 인용 안이나 괄호 안에도 쓰지 마" in p for p in (p3, p4)) and "「」 인용 안이나 괄호 안에도" not in p2
    assert "이름을 짐작해서 만들어 쓰지 마" in p4 and "이름을 짐작해서 만들어 쓰지 마" not in p3 and "corrections에 적지 않아도 돼" in p4
    kl2s = [dict(ln(1, 0, "레그를 붙이자"), text_marked="레그를 붙이자")]
    two = {"text": "「레그」(RAG)를 붙이자는 의견이 나옴", "topic": None, "evidence": [[1, 1]], "corrections": [{"from": "레그", "to": "RAG", "line": 1}]}
    assert any("그대로 남아 있음" in e for e in check_corrections(validate_items([dict(two)], kl2s), kl2s, strict=True)[0][1]), "두 글자 원문도 strict 에서 걸러진다"
    assert all(p.count("\n14. ") == 1 and "corrections" in p for p in (p2, p3, p4))
    assert CORRECTING_VERSIONS == ("v2", "v3", "v4", "v5", "v6", "v7", "v8") and STRICT_VERSIONS == ("v3", "v4", "v5", "v6", "v7", "v8")
    quoted = dict(good, text="현재 「에스티티」(STT)만 쓰자는 의견이 나옴", corrections=[{"from": "에스티티", "to": "STT", "line": 1}])
    assert not check_corrections(validate_items([dict(quoted)], kl), kl)[0][1], "v2 검사는 「」 안의 원문을 통과시킨다(측정 때와 같은 동작 유지)"
    errs = check_corrections(validate_items([dict(quoted)], kl), kl, strict=True)[0][1]
    assert any("그대로 남아 있음" in e for e in errs), errs
    paren = dict(good, text="에스티티(STT)를 쓰자는 의견이 나옴", corrections=[{"from": "에스티티", "to": "STT", "line": 1}])
    assert any("그대로 남아 있음" in e for e in check_corrections(validate_items([dict(paren)], kl), kl, strict=True)[0][1])
    okc = dict(good, text="STT를 쓰자는 의견이 나옴", corrections=[{"from": "에스티티", "to": "STT", "line": 1}])
    assert not check_corrections(validate_items([dict(okc)], kl), kl, strict=True)[0][1], "원문이 없으면 strict 도 통과"
    for v in ("v3", "v4"):
        calls_v = []

        def fake_q(user, calls_v=calls_v):
            calls_v.append(user)
            t = "현재 「에스티티」(STT) 정확도가 낮다는 의견이 나옴" if len(calls_v) == 1 else "STT 정확도가 낮다는 의견이 나옴"
            return json.dumps({"summary": [{"text": t, "topic": None, "evidence": [[1, 2]], "corrections": [{"from": "에스티티", "to": "STT", "line": 2}]}]}, ensure_ascii=False)
        c, s = fresh(sum_kw={"prompt_version": v}, llm=fake_q)
        feed(c, [ln(1, 0, "기밀단어 배포 일정 이야기"), ln(2, 4000, "배포 에스티티 정확도가 낮아요")], 5000)
        assert s.process() == 2 and "그대로 남아 있음" in calls_v[1], f"{v}: 「」 안에 원문이 남으면 오류를 알려 주고 다시 부른다"
        assert s.ag["a1"]["items"][0]["text"] == "STT 정확도가 낮다는 의견이 나옴"
    calls_v = []

    def fake_q2(user):
        calls_v.append(user)
        return json.dumps({"summary": [{"text": "현재 「에스티티」(STT) 정확도가 낮다는 의견이 나옴", "topic": None, "evidence": [[1, 2]],
                                        "corrections": [{"from": "에스티티", "to": "STT", "line": 2}]}]}, ensure_ascii=False)
    c, s = fresh(sum_kw={"prompt_version": "v2"}, llm=fake_q2)
    feed(c, [ln(1, 0, "기밀단어 배포 일정 이야기"), ln(2, 4000, "배포 에스티티 정확도가 낮아요")], 5000)
    assert s.process() == 1 and "「에스티티」" in s.ag["a1"]["items"][0]["text"], "v2 동작은 그대로"

    # v5: 풀리지 않는 말은 빼지 않고 「」 인용 + 표시로 남긴다. 다른 버전과 프롬프트가 다르다
    p5 = system_prompt("v5")
    assert p5 is AGENDA_SYSTEM_PROMPT_V5 and len({p2, p3, p4, p5, system_prompt("v1")}) == 5
    assert UNSURE_MARK == "(받아쓰기 불확실)" and __import__("meeting_summary").HEDGE.search(UNSURE_MARK), "표시는 검증기의 불확실 표시에 걸려야 한다"
    assert UNSURE_MARK in p5 and all(UNSURE_MARK not in x for x in (p2, p3, p4)) and "빼지도" in p5 and "한 글자도 쓰지 마" not in p5 and "종류만 말하는 일반어" not in p5
    assert "규칙 14의 풀리지 않는 말이 아니면 「」 인용을 쓰지 말고" in p5 and "규칙 14의 풀리지 않는 말" not in p3
    assert "v5" in PROMPT_VERSIONS and SummarizeCfg(prompt_version="v5").prompt_version == "v5"
    assert "따로 반복해서 쓰지 마" in p5 and "따로 반복해서 쓰지 마" not in p3
    assert "표시해서 남겨" in p5 and "표시해서 남겨" not in p3 and "text에 쓰지 마" not in p5.split("\n4. ")[1].split("\n")[0]
    kl5 = [dict(ln(1, 0, "세르비나 서비스를 쓰자"), text_marked="⟨세르비나⟩ 서비스를 쓰자")]
    marked = {"text": "「세르비나」(받아쓰기 불확실) 서비스를 쓰자는 의견이 나옴", "topic": None, "evidence": [[1, 1]]}
    assert not check_corrections(validate_items([dict(marked)], kl5), kl5, strict=True)[0][1], "표시를 붙인 인용은 통과한다"
    unmarked_q = {"text": "「세르비나」 서비스를 쓰자는 의견이 나옴", "topic": None, "evidence": [[1, 1]]}
    assert any("불확실 표시" in e for e in check_corrections(validate_items([dict(unmarked_q)], kl5), kl5, strict=True)[0][1]), "⟨⟩ 글자를 표시 없이 인용하면 탈락한다"

    # v6: v5 + 해요체 + 철자만 복원 금지. 다른 버전은 어미 규칙이 그대로다(명사형)
    p6 = system_prompt("v6")
    assert p6 is AGENDA_SYSTEM_PROMPT_V6 and len({p2, p3, p4, p5, p6, system_prompt("v1")}) == 6
    assert "v6" in PROMPT_VERSIONS and "v6" in CORRECTING_VERSIONS and "v6" in STRICT_VERSIONS and SummarizeCfg(prompt_version="v6").prompt_version == "v6"
    assert UNSURE_MARK in p6 and "해요체" in p6 and "해요체" not in p5 and "해요체" not in system_prompt("v1")
    assert '"~했어요", "~있었어요"' in p6 and '"~함", "~임", "~나옴" 같은 명사형으로 끝내지 마' in p6
    assert '"~함", "~임", "~나옴" 같은 명사형으로 끝내.' in p5 and "나옴" in system_prompt("v1") and "나옴" not in p6.split("\n3. ")[1].split("\n")[0].replace('"~나옴" 같은 명사형으로 끝내지 마', "")
    assert "읽힘" in p5 and "읽힘" not in p6 and '"(250,000원)"처럼 괄호 안에' in p6
    assert "하자는 제안이 있었어요" in p6 and "라는 제안이 나옴" in p5 and "라는 제안이 나옴" not in p6
    assert "논의했어요" in p6 and "논의했어요" not in p5 and "논의함" in p5 and "논의함" not in p6
    assert "알 수 없는 이름" in p6 and "알 수 없는 이름" not in p5 and "철자만 영문으로 복원하지 말고" in p6
    assert p6.count(UNSURE_MARK) == p5.count(UNSURE_MARK) + 0 and "공용 프롬프트" not in p6
    from meeting_summary import SYSTEM_PROMPT as shared_prompt
    assert "해요체" not in shared_prompt and "나옴" in shared_prompt, "공용 프롬프트(주기 요약)는 건드리지 않는다"
    kl6 = [dict(ln(1, 0, "세르비나 서비스를 쓰면 빨리 붙일 수 있어요"), text_marked="세르비나 서비스를 쓰면 빨리 붙일 수 있어요")]
    r6 = check_corrections(validate_items([{"text": "「세르비나」(받아쓰기 불확실) 서비스를 쓰면 빨리 붙일 수 있다는 의견이 있었어요.", "topic": None, "evidence": [[1, 1]]}], kl6), kl6, strict=True)[0]
    assert not r6[1], r6[1]

    # v7: v6 + 한글 외래어 보존 + 어미 섞기
    p7 = system_prompt("v7")
    assert p7 is AGENDA_SYSTEM_PROMPT_V7 and len({p2, p3, p4, p5, p6, p7, system_prompt("v1")}) == 7
    assert "v7" in PROMPT_VERSIONS and "v7" in CORRECTING_VERSIONS and "v7" in STRICT_VERSIONS and SummarizeCfg(prompt_version="v7").prompt_version == "v7"
    assert "한글 외래어와 기술 용어는 영문 철자로 바꾸지 마" in p7 and "한글 외래어" not in p6 and "한글 외래어" not in p5
    assert "말의 성격에 맞게" in p7 and "말의 성격에 맞게" not in p6 and '"~라고 했어요", "~을 제안했어요"' in p7
    assert all(x in p7 for x in (UNSURE_MARK, "해요체", "알 수 없는 이름", '"(250,000원)"처럼 괄호 안에', "하자는 제안이 있었어요", "논의했어요"))
    assert p7.count("\n3. ") == 1 and p7.count("\n14. ") == 1

    # v8: v7 + 마침표까지 해요체 + 숫자·요일은 전사 표기 그대로. 규칙 24 가 규칙 14 의 표시와 어긋나지 않는다
    p8 = system_prompt("v8")
    assert p8 is AGENDA_SYSTEM_PROMPT_V8 and p8 != p7 and "v8" in PROMPT_VERSIONS and "v8" in CORRECTING_VERSIONS and "v8" in STRICT_VERSIONS and PLAIN_VERSIONS == ("v8",)
    assert SummarizeCfg(prompt_version="v8").prompt_version == "v8"
    assert "마침표로 끝내" in p8 and "환산해서 덧붙이지 마" in p8 and "숫자, 날짜, 요일, 금액, 수량은 인용하지 마" in p8
    assert '"(250,000원)"처럼 괄호 안에' not in p8 and '"(250,000원)"처럼 괄호 안에' in p7
    assert '꼭 적어' in p7 and 'STT 불확실"이라고 꼭 적어' not in p8 and "(받아쓰기 불확실)\"만 붙이고" in p8, "v7 은 규칙 24 와 14 가 어긋나 있었고 v8 에서 맞췄다"
    assert all(p8.count("\n%d. " % n) == 1 for n in (3, 5, 6, 14, 24))
    plain_calls = []

    def fake_plain(user):
        plain_calls.append(user)
        t = "배포 정확도가 18퍼센트 낮다는 의견이 있었어요"
        if len(plain_calls) == 1:
            t = "배포 정확도가 20퍼센트 낮다는 의견이 있었어요"      # 근거 줄에 없는 숫자 -> 탈락 후 다시 부름
        return json.dumps({"summary": [{"text": t, "topic": None, "evidence": [[1, 2]], "corrections": []}]}, ensure_ascii=False)
    c, s = fresh(sum_kw={"prompt_version": "v8"}, llm=fake_plain)
    feed(c, [ln(1, 0, "기밀단어 배포 일정 이야기"), ln(2, 4000, "배포 정확도가 18퍼센트 낮아요")], 5000)
    assert s.process() == 2 and "숫자·날짜·요일 표현이 근거 줄에 그대로 없음" in plain_calls[1], "v8 은 바뀐 숫자를 탈락시키고 다시 부른다"
    assert s.ag["a1"]["items"][0]["text"] == "배포 정확도가 18퍼센트 낮다는 의견이 있었어요.", "전사 표기 그대로 쓰고 마침표를 붙인다"

    # 요약기 연결: v2는 정정 목록이 어긋나면 오류를 알려 주고 다시 부른다. 통과한 정정은 항목에 보관하되 보드에는 내지 않는다
    seen_calls = []

    def fake_corr(user):
        seen_calls.append(user)
        corr = [{"from": "없는말", "to": "STT", "line": 2}] if len(seen_calls) == 1 else [{"from": "에스티티", "to": "STT", "line": 2}]
        return json.dumps({"summary": [{"text": "STT 정확도가 낮다는 의견이 나옴", "topic": None, "evidence": [[1, 2]], "corrections": corr}]}, ensure_ascii=False)
    corr_lines = [ln(1, 0, "기밀단어 배포 일정 이야기"), ln(2, 4000, "배포 에스티티 정확도가 낮아요")]
    c, s = fresh(sum_kw={"prompt_version": "v2"}, llm=fake_corr)
    feed(c, corr_lines, 5000)
    assert s.process() == 2 and "[검증 오류]" in seen_calls[1] and "번 줄에 없음" in seen_calls[1], "정정이 어긋나면 오류를 알려 주고 다시 부름"
    item = s.ag["a1"]["items"][0]
    assert item["corrections"] == [{"from": "에스티티", "to": "STT", "seq": 2}], item
    b = s.take_board()
    entry = board_of(b, "a1")["summary"][0]
    assert entry["text"] == "STT 정확도가 낮다는 의견이 나옴" and set(entry) == {"id", "text", "evidenceSeqs", "edited", "needsCheck"}, entry
    assert "corrections" not in json.dumps(b, ensure_ascii=False), "정정 목록은 보드에 내지 않는다"
    seen_calls.clear()
    c, s = fresh(llm=fake_corr)                                  # v1(기본)은 정정 목록을 검사하지도 보관하지도 않는다
    feed(c, corr_lines, 5000)
    assert s.process() == 1 and s.ag["a1"]["items"][0]["corrections"] == [], "v1은 정정 목록을 쓰지 않는다"

    # 17-6) 안건 없이 시작한 회의 (no-agenda-contract.md): 전체 묶음을 안건 하나처럼 요약해 unassigned 칸으로 낸다
    seen = []
    spy = lambda u: (seen.append(u), echo_llm(u))[1]
    c, s = fresh(agendas=(), llm=spy, sum_kw={"unassigned_segment_sentences": 3})   # 고친 문장과 AI 문장이 한 구간에 같이 있는 경우를 보려고 3
    feed(c, [ln(1, 0, "배포는 목요일로 하죠"), ln(2, 4000, "점심은 김밥으로 해요"), ln(3, 8000, "비용 한도는 얼마로 할까요"),
             ln(4, 12000, "주말에 등산을 가기로 했어요"), ln(5, 16000, "회의실 예약은 제가 할게요"), ln(6, 20000, "다음 주 휴가 계획을 공유해요")], 21000)
    assert s.process() == 0 and s.take_board() is None, "첫 목록 전에는 요약도 보드도 없다"
    c.set_agendas(1, [])
    assert s.process() == 1, "안건이 없어도 회의 전체를 한 묶음으로 요약한다"
    assert "제목: 안건 없음" in seen[-1] and all(f"[{k}] 00:" in seen[-1] for k in range(1, 7)), "전체 묶음은 '안건 없음'으로 모든 줄을 준다"
    b = s.take_board()
    assert b["agendas"] == [] and b["currentAgendaId"] is None and set(b["unassigned"]) == {"summary", "opinions", "todos"}, b
    un = b["unassigned"]["summary"]
    assert un and all(set(x) == {"id", "text", "evidenceSeqs", "edited", "needsCheck"} for x in un)
    assert {q for x in un for q in x["evidenceSeqs"]} <= set(range(1, 7)) and b["unassigned"]["opinions"] == [] and b["unassigned"]["todos"] == []
    b2 = s.take_board(opinions={UNASSIGNED: [{"id": "o1"}]}, todos={UNASSIGNED: [{"id": "t1"}]})
    assert b2["unassigned"]["opinions"] == [{"id": "o1"}] and b2["unassigned"]["todos"] == [{"id": "t1"}], "의견·할 일도 전체 묶음 칸에 담는다"
    b2 = s.take_board(status_info={}, leftover={"requestRev": 1, "final": False, "status_info": {}})
    assert b2["todaySummary"]["agendas"] == [] and b2["todaySummary"]["unassigned"] == b2["unassigned"], "정리본에도 전체 묶음을 담는다"
    assert b2["leftover"]["agendas"] == [], "전체 묶음은 미결 목록에 넣지 않는다 (상태가 없다)"
    # 사람이 고친 전체 묶음 문장: agendaId 가 null 로 온다
    iid = un[0]["id"]
    r = s.apply_edits([{"agenda_id": None, "item_id": iid, "action": "edit", "text": "사람이 쓴 전체 문장", "evidence_seqs": [1], "rev": 1}])
    assert r == {"applied": 1, "ignored": []}, r
    s.process()
    b = s.take_board()
    mine = [x for x in b["unassigned"]["summary"] if x["id"] == iid][0]
    assert mine["edited"] is True and mine["needsCheck"] is False and mine["text"] == "사람이 쓴 전체 문장"
    # 회의 중에 안건이 추가됨: 앞 발언까지 새 안건으로 나눈다. 같은 줄이 안건과 전체 묶음에 겹쳐 나오지 않는다
    c.set_agendas(2, [dict(A1, added=True)])
    c.process()
    assert c.labels == {1: "a1", 2: None, 3: None, 4: None, 5: None, 6: None}, c.labels
    assert s.process() == 2, "새 안건과, 줄이 빠진 전체 묶음을 다시 요약한다"
    b = s.take_board()
    a1 = board_of(b, "a1")
    assert a1["summary"] and {q for x in a1["summary"] for q in x["evidenceSeqs"]} == {1}
    ai_rows = [x for x in b["unassigned"]["summary"] if not x["edited"]]
    assert ai_rows and all(1 not in x["evidenceSeqs"] for x in ai_rows), "새 안건으로 옮겨 간 줄은 전체 묶음의 AI 문장에서 빠진다"
    mine = [x for x in b["unassigned"]["summary"] if x["id"] == iid][0]
    assert mine["edited"] is True and mine["needsCheck"] is True, "고친 문장은 전체 묶음에 남기고 확인 필요를 켠다"
    # 안건을 두고 시작한 회의는 unassigned 가 null 이고, null 로 온 고침은 보드에 나오지 않는다
    c, s = fresh()
    feed(c, [ln(1, 0, "배포는 목요일로 하죠"), ln(2, 4000, "점심은 김밥으로 해요")], 5000)
    s.process()
    b = s.take_board()
    assert b["unassigned"] is None and [x["agendaId"] for x in b["agendas"]] == ["a1", "a2"], b
    s.apply_edits([{"agenda_id": None, "item_id": "zz-1", "action": "edit", "text": "늦게 온 안건의 문장", "evidence_seqs": [2], "rev": 1}])
    b = s.take_board()
    assert b is None or b["unassigned"] is None
    json.dumps(b)

    # 17-7) 전체 묶음을 회의 시간 구간으로 나눠 요약한다 (SCRUM-508). 구간마다 문장 상한, 새 줄이 들어온 구간만 다시 요약
    seen = []
    spy = lambda u: (seen.append(u), echo_llm(u))[1]
    seg_lines = [ln(1, 0, "배포는 목요일로 하죠"), ln(2, 20000, "점심은 김밥으로 해요"),          # 구간 0 (0~3분)
                 ln(3, 190000, "주말에 등산을 가요"), ln(4, 200000, "회의실 예약은 제가 할게요"),   # 구간 1 (3~6분)
                 ln(5, 370000, "다음 주 휴가 계획이 있어요"), ln(6, 380000, "사내 행사가 있대요")]  # 구간 2 (6~9분)
    c, s = fresh(agendas=(), llm=spy, sum_kw={"unassigned_segment_sec": 180})
    c.set_agendas(1, [])
    feed(c, seg_lines, 381000)
    assert s.process() == 3, "구간마다 따로 요약한다"
    assert [("00:00~03:00 구간" in u, "03:00~06:00 구간" in u, "06:00~09:00 구간" in u) for u in seen[-3:]] == \
        [(True, False, False), (False, True, False), (False, False, True)], "구간마다 그 구간의 줄만 준다"
    assert all(u.count("\n[") <= 4 for u in seen[-3:]) and "[3] " not in seen[-3], "구간 하나에는 그 구간의 줄 2개만 들어간다"
    b = s.take_board()
    rows = b["unassigned"]["summary"]
    assert [x["evidenceSeqs"] for x in rows] == [[1, 2], [3, 4], [5, 6]], rows
    assert all("항목은 1~1개" in u for u in seen[-3:]), "구간마다 문장은 1개 (unassigned_segment_sentences 기본 1)"
    assert s.info()["agendas"] == 1, "구간들은 묶음 하나로 센다"
    feed(c, [ln(7, 390000, "행사 장소는 강당이래요"), ln(8, 400000, "행사 시간은 오후래요")], 401000)
    n = len(seen)
    assert s.process() == 1 and "06:00~09:00 구간" in seen[n], "새 줄이 들어온 마지막 구간만 다시 요약한다"
    # 고친 문장은 그 문장이 있던 구간에 남고, 확인도 구간을 찾아간다
    iid = s.take_board()["unassigned"]["summary"][1]["id"]
    assert s.apply_edits([{"agenda_id": None, "item_id": iid, "action": "edit", "text": "사람이 쓴 전체 문장", "evidence_seqs": [3, 4], "rev": 1}])["applied"] == 1
    assert any(it["id"] == iid and it["edited"] for it in s.ag[_seg_key(1)]["items"])
    new = s.apply_edits([{"agenda_id": None, "item_id": "hand-9", "action": "edit", "text": "사람이 쓴 전체 문장", "evidence_seqs": [6, 5], "rev": 1}])
    assert new["applied"] == 1 and any(it["id"] == "hand-9" for it in s.ag[_seg_key(2)]["items"]), "새 고침은 근거 줄의 구간에 둔다"
    s.process()
    # 회의 중 안건 추가: 옮겨 간 줄이 있는 구간만 다시 요약하고, 다른 구간과 고친 문장은 그대로
    c.set_agendas(2, [dict(A1, added=True)])
    c.process()
    n = len(seen)
    assert s.process() == 2 and "제목: 배포 일정" in "".join(seen[n:]) and "00:00~03:00 구간" in "".join(seen[n:]), "새 안건과 줄이 빠진 구간 0만"
    b = s.take_board()
    assert [x["evidenceSeqs"] for x in b["unassigned"]["summary"] if x["id"] == iid] == [[3, 4]] and board_of(b, "a1")["summary"]
    assert 1 not in {q for x in b["unassigned"]["summary"] for q in x["evidenceSeqs"]}, "옮겨 간 줄은 전체 묶음에서 빠진다"
    # 0 이면 나누지 않는다 (회의 전체를 한 번에)
    seen.clear()
    c, s = fresh(agendas=(), llm=spy, sum_kw={"unassigned_segment_sec": 0})
    c.set_agendas(1, [])
    feed(c, seg_lines, 381000)
    assert s.process() == 1 and "구간" not in seen[0] and "[6] " in seen[0]
    assert set(s.ag) == {UNASSIGNED}
    # 줄이 많아도 구간 하나는 1문장, 나누지 않으면 안건과 같은 상한(max_sentences 3)을 쓴다 (SCRUM-507)
    many = [ln(k, k * 10000, f"발언 {k}번째 내용이에요") for k in range(1, 13)]
    for sec, want in ((300, "항목은 1~1개"), (0, "항목은 2~3개")):
        seen.clear()
        c, s = fresh(agendas=(), llm=spy, sum_kw={"unassigned_segment_sec": sec})
        c.set_agendas(1, [])
        feed(c, many, 121000)
        assert s.process() == 1 and want in seen[0], (sec, want)
        n_rows = len(s.take_board()["unassigned"]["summary"])
        assert (n_rows == 1) if sec else (n_rows >= 2), (sec, n_rows)

    # 18) 로그에는 전사, 안건 제목, 요약 문장이 남지 않는다
    logging.getLogger("ai-service").removeHandler(h)
    text = "\n".join(records)
    for secret in ("기밀단어", "배포 일정", "사람이 쓴 문장", "늦게 온 안건의 문장"):
        assert secret not in text, f"로그에 내용이 남음: {secret}"
    assert records, "로그가 하나도 없음 (검사가 의미 없음)"
    print("agenda_summarizer selftest OK")


if __name__ == "__main__":
    selftest()
