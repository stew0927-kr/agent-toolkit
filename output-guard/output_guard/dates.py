"""Date parser (PLAN §5.5). No `zoneinfo`: KST is a fixed +09:00 (1988- 이후 DST 없음)."""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

from .options import resolve_timezone

WEEKDAYS = "월화수목금토일"
RELATIVE_WORDS = ("오늘", "내일", "모레", "어제", "그제", "금일", "작일", "명일")
DATE_QUALIFIERS = ("이후", "이전", "까지", "부터", "이내", "당일", "전후", "사이", "동안", "기한")
RELATIVE_BY_FIRST = {}
for _word in RELATIVE_WORDS:
    RELATIVE_BY_FIRST.setdefault(_word[0], []).append(_word)


@dataclass
class DateToken:
    start: int
    end: int
    text: str
    y: int | None = None
    mo: int | None = None
    d: int | None = None
    hh: int | None = None
    mi: int | None = None
    year_given: bool = True
    two_digit: bool = False
    granularity: str = "day"
    weekday: str | None = None
    tz_offset: int | None = None   # minutes east of UTC
    relative: bool = False
    invalid: bool = False
    range_role: str | None = None
    ambiguous: bool = False
    has_time: bool = False

    def components(self) -> dict:
        return {"year": self.y, "month": self.mo, "day": self.d,
                "hour": self.hh, "minute": self.mi}

    def instant(self) -> _dt.datetime | None:
        if self.y is None or self.mo is None or self.d is None:
            return None
        try:
            naive = _dt.datetime(self.y, self.mo, self.d, self.hh or 0, self.mi or 0)
        except ValueError:
            return None
        offset = self.tz_offset or 0
        return (naive - _dt.timedelta(minutes=offset)).replace(tzinfo=_dt.timezone.utc)


def _valid(y: int, mo: int, d: int) -> bool:
    try:
        _dt.date(y, mo, d)
    except ValueError:
        return False
    return True


def _parse_offset(text: str | None) -> int | None:
    if text is None:
        return None
    if text in ("Z", "z"):
        return 0
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", text)
    if not match:
        return None
    sign = -1 if match.group(1) == "-" else 1
    return sign * (int(match.group(2)) * 60 + int(match.group(3)))


def _pivot(year: int, pivot: int) -> int:
    return year + 2000 if year <= pivot else year + 1900


_ISO_DT = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?)?")
_DOT3 = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})")
_SLASH3 = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})")
_UNDER3 = re.compile(r"(\d{4})_(\d{1,2})_(\d{1,2})")
_DOT2 = re.compile(r"(\d{2})\.(\d{1,2})\.(\d{1,2})(?!\d)")
_SLASH_MDY = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_KO_FULL = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일(?:\s*\(([월화수목금토일])\))?")
_KO_YM = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월")
_KO_MD = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")
_YM = re.compile(r"(\d{4})-(\d{2})(?![-]?\d)")
_MD = re.compile(r"(\d{1,2})/(\d{1,2})(?![\d/])")
_REL_WEEK = re.compile(r"(다음|이번|지난)\s*(주|달|해)\s*([월화수목금토일])?\s*(요일)?")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_KO_TIME = re.compile(r"(오전|오후)\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?")


def match_at(text: str, index: int, options: dict | None = None) -> tuple[DateToken, int] | None:
    options = options or {}
    candidates: list[tuple[int, int, DateToken]] = []  # (length, priority, token)

    def add(name: str, match, builder, priority: int):
        if not match:
            return
        if match.start() != index:
            return
        token = builder(match)
        if token is None:
            return
        candidates.append((match.end() - index, priority, token))

    def build_iso(match):
        y, mo, d, hh, mi, ss, tz = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), d=int(d), two_digit=False)
        if hh is not None:
            token.hh = int(hh)
            token.mi = int(mi or 0)
            token.has_time = True
            token.granularity = "minute"
            token.tz_offset = _parse_offset(tz)
        token.invalid = not _valid(token.y, token.mo, token.d) or token.hh is not None and token.hh > 23
        return token

    def build_ymd(match):
        y, mo, d = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), d=int(d))
        token.invalid = not _valid(token.y, token.mo, token.d)
        return token

    def build_2digit(match):
        y, mo, d = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=_pivot(int(y), int(options.get("century_pivot", 70))),
                          mo=int(mo), d=int(d), two_digit=True)
        token.invalid = not _valid(token.y, token.mo, token.d)
        return token

    def build_mdy(match):
        mo, d, y = match.groups()
        order = options.get("date_order")
        if order == "dmy":
            mo, d = d, mo
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), d=int(d),
                          ambiguous=order not in ("mdy", "dmy"))
        token.invalid = not _valid(token.y, token.mo, token.d)
        return token

    def build_ko_full(match):
        y, mo, d, weekday = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), d=int(d), weekday=weekday)
        token.invalid = not _valid(token.y, token.mo, token.d)
        return token

    def build_ko_ym(match):
        y, mo = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), granularity="month")
        token.invalid = not (1 <= token.mo <= 12)
        return token

    def build_ko_md(match):
        mo, d = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          mo=int(mo), d=int(d), year_given=False)
        token.invalid = not (1 <= token.mo <= 12 and 1 <= token.d <= 31)
        return token

    def build_ym(match):
        y, mo = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          y=int(y), mo=int(mo), granularity="month")
        token.invalid = not (1 <= token.mo <= 12)
        return token

    def build_md(match):
        mo, d = match.groups()
        token = DateToken(start=index, end=match.end(), text=match.group(0),
                          mo=int(mo), d=int(d), year_given=False)
        token.invalid = not (1 <= token.mo <= 12 and 1 <= token.d <= 31)
        return token

    def build_relative(match):
        return DateToken(start=index, end=match.end(), text=match.group(0), relative=True,
                         granularity="day")

    def build_time(match):
        hh, mi, ss = match.groups()
        if int(hh) > 23 or int(mi) > 59:
            return None
        return DateToken(start=index, end=match.end(), text=match.group(0),
                         hh=int(hh), mi=int(mi), granularity="minute", has_time=True)

    def build_ko_time(match):
        ampm, hh, mi = match.groups()
        hour = int(hh)
        if ampm == "오후" and hour < 12:
            hour += 12
        if ampm == "오전" and hour == 12:
            hour = 0
        if hour > 23:
            return None
        return DateToken(start=index, end=match.end(), text=match.group(0),
                         hh=hour, mi=int(mi or 0), granularity="minute", has_time=True)

    add("iso", _ISO_DT.match(text, index), build_iso, 0)
    add("dot3", _DOT3.match(text, index), build_ymd, 1)
    add("slash3", _SLASH3.match(text, index), build_ymd, 1)
    add("under3", _UNDER3.match(text, index), build_ymd, 1)
    add("dot2", _DOT2.match(text, index), build_2digit, 2)
    add("mdy", _SLASH_MDY.match(text, index), build_mdy, 0)
    add("ko_full", _KO_FULL.match(text, index), build_ko_full, 0)
    add("ko_ym", _KO_YM.match(text, index), build_ko_ym, 3)
    add("ko_md", _KO_MD.match(text, index), build_ko_md, 2)
    add("ym", _YM.match(text, index), build_ym, 4)
    add("md", _MD.match(text, index), build_md, 5)
    if index < len(text):
        for word in RELATIVE_BY_FIRST.get(text[index], ()):
            if text.startswith(word, index):
                candidates.append((len(word), 0, DateToken(start=index, end=index + len(word),
                                                          text=word, relative=True)))
    match = _REL_WEEK.match(text, index)
    if match:
        candidates.append((match.end() - index, 0,
                           DateToken(start=index, end=match.end(), text=match.group(0), relative=True)))
    add("time", _TIME.match(text, index), build_time, 6)
    add("ko_time", _KO_TIME.match(text, index), build_ko_time, 0)

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    length, _priority, token = candidates[0]
    return token, index + length


def parse_date_value(value, options: dict | None = None) -> DateToken | None:
    """Parse a claim value as a date. Returns None if it is not a date at all."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    candidates = []
    index = 0
    while index < len(text):
        match = match_at(text, index, options)
        if match is None:
            index += 1
            continue
        token, end = match
        candidates.append((end - token.start, token))
        index = max(end, index + 1)
    for length, token in candidates:
        if length == len(text):
            return token
    # ISO date-time with trailing Z/spaces already handled; try a lenient full strip
    return None


def now_value(options: dict | None = None) -> _dt.datetime:
    options = options or {}
    value = options.get("now_dt")
    if value is None:
        value = _dt.datetime.now(resolve_timezone(options.get("tz") or "Asia/Seoul"))
    return value


def resolve_relative(text: str, options: dict | None = None) -> _dt.date | None:
    """Best-effort resolution of relative dates (used only for evidence/hints)."""
    base = now_value(options).date()
    mapping = {"오늘": 0, "금일": 0, "내일": 1, "명일": 1, "모레": 2, "어제": -1,
               "작일": -1, "그제": -2}
    if text in mapping:
        return base + _dt.timedelta(days=mapping[text])
    match = _REL_WEEK.match(text)
    if match:
        which, unit, weekday, _ = match.groups()
        if unit == "주" and weekday:
            target = WEEKDAYS.index(weekday)
            offset = {"이번": 0, "다음": 7, "지난": -7}[which]
            monday = base - _dt.timedelta(days=base.weekday())
            return monday + _dt.timedelta(days=offset + target)
        if unit == "달":
            month = base.month + {"이번": 0, "다음": 1, "지난": -1}[which]
            year = base.year + (month - 1) // 12
            month = (month - 1) % 12 + 1
            return _dt.date(year, month, min(base.day, 28))
    return None
