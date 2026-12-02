"""STT 오인식 교정의 소리 비교 시험 (shared/jamo.py)."""
import pytest

from shared.jamo import has_number, similarity, sounds_alike, syllables


def test_소리가_비슷할수록_비슷함이_높다():
    assert similarity("테로폰", "테라폼") > similarity("태로폰", "테라폼") >= 0.5
    assert similarity("예산", "일정") < 0.5
    assert similarity("쿠버 네티스", "쿠버네티스") == 1.0                 # 띄어쓰기는 보지 않는다


@pytest.mark.parametrize("wrong, heard, ok", [
    ("테로폰", "테라폼", True),
    ("쿠버내티스", "쿠버네티스", True),
    ("기능면 시선", "기능 명세", True),            # 글자 수가 달라도 0.62
    ("백앤드 서버", "백엔드", False),              # 글자 수가 다르면 기준이 높다 (0.58)
    ("요고사항 문서", "요구사항", False),
    ("예산", "일정", False),                       # 소리가 다름
    ("리텐", "리텐션", False),                     # 한쪽이 다른 쪽을 품음
    ("숀", "션", False),                           # 한 글자
    ("다섯 개", "여섯 개", False),                 # 수 낱말
    ("버전3", "버전삼", False),                    # 숫자
    ("에이비", "에이비씨디이에프", False),         # 글자 수 차이 3 이상
])
def test_교정해도_되는_소리인지(wrong, heard, ok):
    assert sounds_alike(wrong, heard) is ok


def test_글자_수와_숫자():
    assert syllables("기능면 시선") == 5
    assert has_number("3일") and has_number("세 시") and not has_number("세미나")
