"""STT 오인식 교정의 소리 비교. 회의록 초안 교정(minutes/correction.py, 명세 7.7)과 전사 속 용어의 교정
(summary/transcript_terms.py, heardAs)이 같은 기준을 쓴다.

  비슷함        한글을 자모(초성·중성·종성)로 풀어 편집 거리로 잰다 (0~1). 띄어쓰기는 보지 않는다.
                예: 테로폰·테라폼 0.71, 태로폰·테라폼 0.57, 예산·일정 0.29
  기준          글자 수가 같으면 MIN_SIMILARITY, 다르면(MAX_LENGTH_GAP 자까지) MIN_SIMILARITY_GAP 이상.
                STT 는 글자 수를 바꿔 적기도 한다 (실제 회의: 「기능면 시선」 ← 기능 명세). 글자 수가 다르면 뜻이 다른 말이
                끼기 쉬워 기준을 높인다 (요고사항 문서 / 요구사항 0.57, 백앤드 서버 / 백엔드 0.58 은 막고
                기능면 시선 / 기능 명세 0.62 는 받음)
  숫자          숫자와 수 낱말(다섯 개, 세 시)이 든 말은 교정하지 않는다 (뜻을 바꾸는 교정을 막는다)
"""
import re

MIN_SIMILARITY = 0.5
MIN_SIMILARITY_GAP = 0.6                # 글자 수가 다를 때
MAX_LENGTH_GAP = 2                      # 글자 수 차이 상한 (띄어쓰기는 세지 않음)
_NUMBER = re.compile(r"(?:한|두|세|네|하나|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열|스물|서른|마흔|쉰|"
                     r"일|이|삼|사|오|육|칠|팔|구|십|백|천|만)+"
                     r"(?:개|주|명|시|분|초|번|일|달|년|월|시간|주일|퍼센트|차|살|배|등)?")


def sounds_alike(wrong: str, heard: str) -> bool:
    """잘못 적힌 말(wrong)과 맞는 말의 한글 소리(heard)가 교정해도 될 만큼 비슷한가. 둘 다 한글이라고 보고 부른다.
    한쪽이 다른 쪽을 품거나, 두 글자 미만이거나, 숫자·수 낱말이 있으면 아니다."""
    if wrong in heard or heard in wrong or syllables(wrong) < 2 or syllables(heard) < 2:
        return False
    if has_number(wrong) or has_number(heard):
        return False
    gap = abs(syllables(wrong) - syllables(heard))
    if gap > MAX_LENGTH_GAP:
        return False
    return similarity(wrong, heard) >= (MIN_SIMILARITY if gap == 0 else MIN_SIMILARITY_GAP)


def similarity(a: str, b: str) -> float:
    """자모로 풀어 편집 거리로 잰 비슷함 (0~1). 띄어쓰기는 보지 않는다."""
    x, y = _jamo(a), _jamo(b)
    return 1 - _distance(x, y) / max(len(x), len(y), 1)


def syllables(text: str) -> int:
    """띄어쓰기를 뺀 글자 수."""
    return len(text.replace(" ", ""))


def has_number(text: str) -> bool:
    """숫자나 수 낱말(낱말 하나가 통째로 수일 때)이 있는가."""
    return any(ch.isdigit() for ch in text) or any(_NUMBER.fullmatch(t) for t in text.split())


def _jamo(text: str) -> list[str]:
    out = []
    for ch in text.replace(" ", ""):
        code = ord(ch) - 0xAC00
        if not 0 <= code < 11172:                       # 한글 음절이 아니면 글자 그대로 하나로 본다
            out.append(ch)
            continue
        cho, jung, jong = code // 588, code % 588 // 28, code % 28
        out += [f"c{cho}", f"v{jung}"] + ([f"j{jong}"] if jong else [])
    return out


def _distance(x: list[str], y: list[str]) -> int:
    row = list(range(len(y) + 1))
    for i, a in enumerate(x, 1):
        prev, row[0] = row[0], i
        for j, b in enumerate(y, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (a != b))
    return row[-1]
