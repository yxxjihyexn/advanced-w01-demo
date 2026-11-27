"""고도화 A: 구매일 표현 → 실제 날짜 (코드가 계산한다. 설계안 eval/IMPROVE_DESIGN.md 2-3, 부록 1.1 A-5).

LLM(추출)은 구매일을 가리키는 표현을 원문 그대로 옮기기만 하고(purchase_date_text), 날짜 계산은 이 코드가 기준일로 한다.
헤드리스 호출에는 실제 오늘 날짜가 들어가므로 LLM이 계산하면 기준일(config.REFERENCE_DATE)과 어긋날 수 있기 때문이다.

바꾸는 표현: 'M월 D일', 'M/D', 'M.D', '이번 달 D일'·'D일'(기준일과 같은 달), '지난달 D일', '어제', '그저께'·'그제',
'N일 전', '지난주 X요일'(월요일 시작 주의 바로 전 주), '이번 주 X요일'(기준일까지만).
바꾸지 않는 표현(None): 기간·막연한 표현('얼마 전', '며칠 전', '주말에'), 기준일 이후 날짜, 없는 날짜.
"""
import re
from datetime import date, timedelta

from src import config

WEEKDAYS = "월화수목금토일"
_TAIL = re.compile(r"(?:에서|에|쯤|경|께|날)+$")


def normalize(expr: str) -> str:
    """띄어쓰기를 없애고 끝의 조사·어미('에', '쯤', '경' 등)를 뗀다."""
    s = re.sub(r"\s+", "", expr or "")
    return _TAIL.sub("", s)


def resolve(expr: str | None, ref: date | str | None = None) -> date | None:
    """구매일 표현을 날짜로 바꾼다. 못 바꾸면 None. ref는 기준일(기본 config.REFERENCE_DATE)."""
    if not expr:
        return None
    if ref is None:
        ref = config.REFERENCE_DATE
    if isinstance(ref, str):
        ref = date.fromisoformat(ref)
    # 띄어쓰기만 없앤 그대로 먼저 보고, 안 되면 끝의 조사를 하나씩 떼며 다시 본다('그저께'·'그저께에'의 '께'가 잘리지 않게)
    s = re.sub(r"\s+", "", expr)
    d = _resolve(s, ref)
    while d is None:
        m = re.search(r"(?:에서|에|쯤|경|께|날)$", s)
        if not m:
            break
        s = s[:m.start()]
        d = _resolve(s, ref)
    if d is None or d > ref:
        return None
    return d


def _make(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _resolve(s: str, ref: date) -> date | None:
    m = re.fullmatch(r"(\d{1,2})월(\d{1,2})일", s) or re.fullmatch(r"(\d{1,2})[/.](\d{1,2})", s)
    if m:
        return _make(ref.year, int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"(?:이번달)?(\d{1,2})일", s)
    if m:
        return _make(ref.year, ref.month, int(m.group(1)))
    m = re.fullmatch(r"지난달(\d{1,2})일", s)
    if m:
        y, mo = (ref.year, ref.month - 1) if ref.month > 1 else (ref.year - 1, 12)
        return _make(y, mo, int(m.group(1)))
    if s == "어제":
        return ref - timedelta(days=1)
    if s in ("그저께", "그제"):
        return ref - timedelta(days=2)
    m = re.fullmatch(r"(\d{1,2})일전", s)
    if m:
        return ref - timedelta(days=int(m.group(1)))
    m = re.fullmatch(r"(지난주|이번주)([월화수목금토일])요일", s)
    if m:
        this_monday = ref - timedelta(days=ref.weekday())
        monday = this_monday - timedelta(days=7) if m.group(1) == "지난주" else this_monday
        return monday + timedelta(days=WEEKDAYS.index(m.group(2)))
    return None
