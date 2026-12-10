"""정규화·슬롯 파서·토큰 7종·금지 규칙·n-gram·토큰 근사·파일 읽기·경로 봉인.

이 모듈이 도구의 절반이다. 판정은 "무엇을 뽑았나"에 의존하므로 규칙을 문자 단위로 고정한다.
"""
from __future__ import annotations

import bisect
import calendar
import codecs
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    CGError, InputError, NgramIndex, Polarity, Policy, Prohibition, ProtectSpec,
    ReadResult, SLOT_ORDER, SourceMeta, StoreError, SummaryLine, Slot, SlotBlock,
    SummaryMeta, Term, TermIndex, TermKind, char_grams, content_chars,
    identifiers_of, syllable_grams, word_set,
)
from .rules import Vocabulary, load_stopwords, load_vocabulary  # noqa: F401  (재수출)

# --------------------------------------------------------------------------
# 1. 정규화 (§6.1)
# --------------------------------------------------------------------------
_BOM = "\ufeff"
_HIDDEN = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u0080-\u009f]")
_C0 = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FULLWIDTH = {chr(0xFF10 + i): chr(0x30 + i) for i in range(10)}
_FULLWIDTH.update({chr(0xFF21 + i): chr(0x41 + i) for i in range(26)})
_FULLWIDTH.update({chr(0xFF41 + i): chr(0x61 + i) for i in range(26)})
_FW_TABLE = str.maketrans(_FULLWIDTH)


def normalize(text: str, *, keep_newlines: bool = True) -> str:
    """순서 고정: BOM → 개행 → NFC → 은닉문자 제거 → 제어문자 → 전각숫자/영문 → 공백."""
    if not text:
        return ""
    if text.startswith(_BOM):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\n" + _BOM, "\n")
    text = unicodedata.normalize("NFC", text)
    text = _HIDDEN.sub("", text)
    text = _C0.sub("\ufffd", text)
    text = text.replace("\t", " ")
    text = text.translate(_FW_TABLE)
    out_lines = []
    for line in text.split("\n"):
        out_lines.append(re.sub(r" {2,}", " ", line).strip())
    if keep_newlines:
        return "\n".join(out_lines)
    return " ".join(out_lines)


_PUNCT_FOLD = re.compile(r"[.,;:!?\"'()\[\]{}<>]")


def normalized_key(text: str) -> str:
    """비교용: casefold + 구두점 접기(숫자·하이픈·슬래시·@·#·_·% 유지)."""
    return _PUNCT_FOLD.sub("", normalize(text).casefold()).strip()


# --------------------------------------------------------------------------
# 2. 슬롯 파서 (§6.2)
# --------------------------------------------------------------------------
HEADER = re.compile(r"""
    ^\s{0,3}(?:\#{1,6}\s*)?(?:\*\*)?\s*\[?\s*
    (?P<slot>GOAL|목표|CONSTRAINTS?|제약(?:\s*조건)?|PROGRESS|진행(?:\s*상황)?|
             DECISIONS?|결정(?:\s*사항)?|OPEN(?:\s*QUESTIONS?)?|열린\s*질문|미해결|
             NEXT|다음(?:\s*단계)?)
    \s*\]?\s*(?:\*\*)?\s*:?\s*$
""", re.VERBOSE | re.IGNORECASE)

BULLET = re.compile(r"^\s*(?:[-*•·]|\(?\d{1,2}[.)]\)?)\s+")
FENCE = re.compile(r"^\s*(?:`{3}|~{3})")

_SLOT_ALIASES: dict[str, Slot] = {}
for _name in SLOT_ORDER:
    _SLOT_ALIASES[_name] = Slot(_name)
_SLOT_ALIASES.update({
    "목표": Slot.GOAL, "GOAL": Slot.GOAL,
    "제약": Slot.CONSTRAINTS, "제약조건": Slot.CONSTRAINTS, "제약 조건": Slot.CONSTRAINTS,
    "CONSTRAINT": Slot.CONSTRAINTS,
    "진행": Slot.PROGRESS, "진행상황": Slot.PROGRESS, "진행 상황": Slot.PROGRESS,
    "결정": Slot.DECISIONS, "결정사항": Slot.DECISIONS, "결정 사항": Slot.DECISIONS,
    "DECISION": Slot.DECISIONS,
    "OPEN QUESTION": Slot.OPEN, "OPEN QUESTIONS": Slot.OPEN,
    "열린질문": Slot.OPEN, "열린 질문": Slot.OPEN, "미해결": Slot.OPEN,
    "다음": Slot.NEXT, "다음단계": Slot.NEXT, "다음 단계": Slot.NEXT,
})

_QUOTE_PATTERNS = (
    re.compile(r'"([^"\n]{1,400})"'),
    re.compile(r"\u201c([^\u201d\n]{1,400})\u201d"),
    re.compile(r"`([^`\n]{1,400})`"),
    re.compile(r"\u300c([^\u300d\n]{1,400})\u300d"),
)


def slot_alias(name: str) -> Slot | None:
    key = " ".join(str(name).strip().split())
    if key.upper() in _SLOT_ALIASES:
        return _SLOT_ALIASES[key.upper()]
    if key in _SLOT_ALIASES:
        return _SLOT_ALIASES[key]
    squashed = key.replace("_", " ").replace("-", " ")
    squashed = " ".join(squashed.split())
    return _SLOT_ALIASES.get(squashed.upper()) or _SLOT_ALIASES.get(squashed)


def strip_bullet(line: str) -> str:
    return BULLET.sub("", line, count=1)


def _quotes_of(text: str) -> tuple[str, ...]:
    out: list[str] = []
    for pat in _QUOTE_PATTERNS:
        for m in pat.finditer(text):
            out.append(m.group(1))
    return tuple(out)


def _make_line(slot: Slot, line_no: int, text: str) -> SummaryLine:
    return SummaryLine(slot=slot, line_no=line_no, text=text,
                       normalized=normalized_key(text),
                       text_sha256=hashlib.sha256(
                           normalize(text).encode("utf-8")).hexdigest(),
                       quotes=_quotes_of(text))


def parse_slots(text: str, policy: Any, *, fmt: str = "text",
                limits: Any | None = None
                ) -> tuple[tuple[SlotBlock, ...], tuple[str, ...]]:
    """반환: (슬롯 블록 6개, 파싱 경고). 없는 슬롯은 lines=()."""
    if fmt == "json-slots":
        return _parse_json_slots(text)
    warnings: list[str] = []
    max_line_chars = getattr(limits, "max_line_chars", 4000)
    max_lines = getattr(limits, "max_summary_lines", 2000)
    max_per_slot = getattr(policy, "max_lines_per_slot", 40)
    allow_alias = getattr(policy, "allow_alias_headings", True)

    blocks: dict[Slot, list[SummaryLine]] = {Slot(s): [] for s in SLOT_ORDER}
    headers: dict[Slot, tuple[int, str]] = {}
    order_seen: list[Slot] = []
    preamble = 0
    orphans = 0
    current: Slot | None = None
    in_fence = False
    total_items = 0

    def warn(code: str) -> None:
        """같은 경고는 한 번만 남긴다(줄마다 반복하면 리포트·원장이 부풀어 오른다)."""
        if code not in warnings:
            warnings.append(code)

    for idx, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip()
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            m = HEADER.match(line)
            if m:
                slot = slot_alias(m.group("slot"))
                if slot is not None and (allow_alias or slot.value == m.group("slot").upper()):
                    if slot in headers:
                        warnings.append("duplicate_header")
                    else:
                        headers[slot] = (idx, normalize(line))
                        order_seen.append(slot)
                    current = slot
                    continue
        if not line.strip():
            continue
        if current is None:
            if in_fence:
                continue
            preamble += 1
            orphans += 1
            continue
        item = strip_bullet(line).strip()
        if not item:
            continue
        if len(item) > max_line_chars:
            item = item[:max_line_chars]
            warn(f"long_line:{idx}")
        total_items += 1
        if total_items > max_lines:
            warn("summary_truncated")
            break
        bucket = blocks[current]
        if len(bucket) >= max_per_slot:
            warn("slot_truncated")
            warn(f"C004_overflow:{current.value}")
            continue
        bucket.append(_make_line(current, idx, item))

    if not headers:
        raise InputError("요약에서 슬롯 헤더를 찾지 못했습니다", code="CG-V002",
                         hint="6슬롯 헤더(GOAL/CONSTRAINTS/PROGRESS/DECISIONS/OPEN/NEXT) "
                              "또는 --input-format json-slots 를 쓰세요")
    if preamble:
        warn(f"orphan_lines:{orphans}")

    out = []
    for name in SLOT_ORDER:
        slot = Slot(name)
        hdr = headers.get(slot)
        out.append(SlotBlock(slot=slot, header_line=hdr[0] if hdr else None,
                             header_text=hdr[1] if hdr else None,
                             lines=tuple(blocks[slot])))
    return tuple(out), tuple(warnings)


def _parse_json_slots(text: str) -> tuple[tuple[SlotBlock, ...], tuple[str, ...]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError("JSON 슬롯을 해석할 수 없습니다", code="CG-V003",
                         hint=f"line {exc.lineno}: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise InputError("JSON 슬롯은 객체여야 합니다", code="CG-V003")
    warnings: list[str] = []
    blocks: dict[Slot, list[SummaryLine]] = {Slot(s): [] for s in SLOT_ORDER}
    headers: dict[Slot, tuple[int, str]] = {}
    known = 0
    for raw_key, value in data.items():
        slot = slot_alias(raw_key)
        if slot is None:
            warnings.append(f"unknown_slot_key:{raw_key}")
            continue
        known += 1
        items: list[str]
        if isinstance(value, str):
            items = [ln for ln in value.split("\n")]
        elif isinstance(value, list):
            for v in value:
                if not isinstance(v, str):
                    raise InputError("슬롯 값은 문자열 또는 문자열 배열이어야 합니다",
                                     code="CG-V003", hint=f"키 {raw_key}")
            items = list(value)
        elif value is None:
            items = []
        else:
            raise InputError("슬롯 값은 문자열 또는 문자열 배열이어야 합니다",
                             code="CG-V003", hint=f"키 {raw_key}: {type(value).__name__}")
        headers.setdefault(slot, (0, f"[{slot.value}]"))
        line_no = 0
        for item in items:
            item = strip_bullet(item).strip()
            if not item:
                continue
            line_no += 1
            blocks[slot].append(_make_line(slot, line_no, item))
    if known == 0:
        raise InputError("JSON 슬롯에 알려진 키가 없습니다", code="CG-V002",
                         hint="GOAL/CONSTRAINTS/PROGRESS/DECISIONS/OPEN/NEXT")
    out = []
    for name in SLOT_ORDER:
        slot = Slot(name)
        hdr = headers.get(slot)
        out.append(SlotBlock(slot=slot, header_line=hdr[0] if hdr else None,
                             header_text=hdr[1] if hdr else None,
                             lines=tuple(blocks[slot])))
    return tuple(out), tuple(warnings)


# --------------------------------------------------------------------------
# 3. 토큰 추출 (§6.3, §5.6 우선순위)
# --------------------------------------------------------------------------
_UNIT_MULT = {"천": 1_000, "만": 10_000, "백만": 1_000_000, "천만": 10_000_000,
              "억": 100_000_000, "조": 1_000_000_000_000}

RX_URL = re.compile(r"https?://[^\s<>\"'`\)\]]+", re.IGNORECASE)
# 경로 패턴의 반복은 반드시 **상한을 둔다**. 상한이 없으면 구분자가 없는 긴 어절
# 하나(공백 없는 한글·base64 덩어리)에서 위치마다 끝까지 소비하고 되짚어 O(n²)이 된다.
RX_PATH_SEP = re.compile(
    r"(?<![\w.\-가-힣@+])"
    r"(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|[\\/])?"
    r"(?:[\w.\-가-힣@+]{1,256}[\\/]){1,64}[\w.\-가-힣@+]{1,256}")
RX_PATH_DIR = re.compile(
    r"(?<![\w.\-가-힣@+])(?:[\w.\-가-힣@+]{1,256}[\\/]){1,64}")
RX_PATH_EXT = re.compile(
    r"(?<![\w/])[\w.\-가-힣@+]{1,256}\.[A-Za-z][A-Za-z0-9]{0,4}\b")
RX_BACKTICK = re.compile(r"`([^`\n]{1,200})`")
RX_CMD_LINE = re.compile(r"^\s*[$>]\s+(?P<c>.+?)\s*$")
RX_TICKET = re.compile(r"\b(?P<p>[A-Z]{2,10})-(?P<n>\d{1,6})\b")
RX_HASHNUM = re.compile(r"(?<![\w#])#(?P<n>\d{1,6})(?!\d)")
RX_VERSION = re.compile(r"\bv(?P<v>\d{1,3}(?:\.\d{1,3}){1,3})\b")
RX_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
                     re.IGNORECASE)
RX_HEX = re.compile(r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
RX_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{2,30}\b")
RX_ISO = re.compile(r"\b(?P<y>20\d{2})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})\b")
RX_KO_YMD = re.compile(r"(?P<y>20\d{2})\s*년\s*(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일?")
RX_KO_MD = re.compile(r"(?<![\d:])(?P<m>\d{1,2})\s*월\s*(?P<d>\d{1,2})\s*일")
RX_SLASH = re.compile(r"(?<![\d/:])(?P<m>\d{1,2})/(?P<d>\d{1,2})(?![\d/:])")
RX_TIME = re.compile(r"(?<!\d)(?P<H>[01]?\d|2[0-3]):(?P<M>[0-5]\d)(?!\d)")
RX_DDAY = re.compile(r"\bD(?P<sign>[+-])(?P<n>\d{1,3})\b")
RX_MONEY = (
    ("KRW", re.compile(r"(?:₩|KRW\s?)\s?(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)")),
    ("KRW", re.compile(r"(?<![\d,])(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)\s?(?P<u>천만|백만|만|억|천)\s?원")),
    ("KRW", re.compile(r"(?<![\d,])(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)\s?원")),
    ("KRW", re.compile(r"(?<![\d,])(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)\s?(?P<u>천만|백만|만|억|천)\b")),
    ("USD", re.compile(r"(?:\$|USD\s?)\s?(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)")),
    ("USD", re.compile(r"(?<![\d,])(?P<n>\d[\d,]{0,32}(?:\.\d{1,18})?)\s?(?:달러|USD)")),
)
RX_NUMBER = re.compile(r"(?<![\w.,])(?P<n>\d{1,3}(?:,\d{3}){1,20}(?:\.\d{1,18})?"
                       r"|\d{1,64}(?:\.\d{1,18})?)"
                       r"(?![\dA-Za-z_.])")
RX_SENT_END = re.compile(r"(?<=[.!?。？！])\s+|\n")
RX_LIST_NUMBER = re.compile(r"(?m)^(\s*)\(?(\d{1,2})[.)]\)?(\s+)")
RX_SECRET_SPAN = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|xox[bap]-[A-Za-z0-9\-]{10,}"
    r"|AKIA[0-9A-Z]{16})\b")
RX_HEX_LONG = re.compile(r"\b[0-9a-fA-F]{64,4096}\b")

_MARKER_WORDS = {
    "하지", "마", "말", "말것", "것", "금지", "금한다", "절대", "결코", "안", "돼", "됨",
    "불가", "허용하지", "않는다", "쓰지", "남기지", "지우지", "피해야", "허용", "가능",
    "괜찮다", "해도", "never", "do", "not", "dont", "does", "doesn", "must", "mustn",
    "should", "shouldn", "may", "prohibited", "forbidden", "allowed", "no", "avoid",
    "need", "it's", "fine", "ok", "you", "d", "t", "s", "n", "shall", "will",
}
_PARTICLES_LOCAL = ("에서", "으로", "에게", "부터", "까지", "처럼", "보다",
                    "은", "는", "이", "가", "을", "를", "에", "로", "와", "과", "도", "만", "의")


def _fmt_amount(value: float) -> str:
    if float(value).is_integer():
        return str(int(round(value)))
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text


def parse_money(num_text: str, mult: int = 1) -> float:
    cleaned = num_text.replace(",", "")
    return float(cleaned) * mult


def canonical_date(y: int, m: int, d: int, *, ref_year: int | None = None) -> str:
    year = y if y is not None else (ref_year or 2000)
    if not (1 <= m <= 12):
        raise ValueError("month")
    max_day = calendar.monthrange(year, m)[1]
    if not (1 <= d <= max_day):
        raise ValueError("day")
    return f"{year:04d}-{m:02d}-{d:02d}"


def _merge_ranges(ranges: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    ordered = sorted((a, b) for a, b in ranges if b > a)
    merged: list[tuple[int, int]] = []
    for a, b in ordered:
        if merged and a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


@dataclass(slots=True)
class _Cand:
    start: int
    end: int
    kind: str            # 'date' | 'time' | 'dday'
    value: str
    raw: str
    approximate: bool = False


def _date_candidates(text: str, ref_year: int | None) -> list[_Cand]:
    out: list[_Cand] = []
    occupied = bytearray(len(text))

    def free(a: int, b: int) -> bool:
        return not any(occupied[a:b])

    def take(a: int, b: int) -> None:
        occupied[a:b] = b"\x01" * max(0, b - a)

    for m in RX_ISO.finditer(text):
        try:
            value = canonical_date(int(m["y"]), int(m["m"]), int(m["d"]))
        except ValueError:
            continue
        out.append(_Cand(m.start(), m.end(), "date", value, m.group(0)))
        take(m.start(), m.end())
    for m in RX_KO_YMD.finditer(text):
        if not free(m.start(), m.end()):
            continue
        try:
            value = canonical_date(int(m["y"]), int(m["m"]), int(m["d"]))
        except ValueError:
            continue
        out.append(_Cand(m.start(), m.end(), "date", value, m.group(0)))
        take(m.start(), m.end())
    for m in RX_KO_MD.finditer(text):
        if not free(m.start(), m.end()):
            continue
        try:
            value = canonical_date(ref_year or 2000, int(m["m"]), int(m["d"]),
                                   ref_year=ref_year)
        except ValueError:
            continue
        out.append(_Cand(m.start(), m.end(), "date", value,
                         f"{m.group(0)} (연도 추정 {ref_year or 2000})"))
        take(m.start(), m.end())
    for m in RX_SLASH.finditer(text):
        if not free(m.start(), m.end()):
            continue
        try:
            value = canonical_date(ref_year or 2000, int(m["m"]), int(m["d"]),
                                   ref_year=ref_year)
        except ValueError:
            continue
        out.append(_Cand(m.start(), m.end(), "date", value,
                         f"{m.group(0)} (연도 추정 {ref_year or 2000})"))
        take(m.start(), m.end())
    for m in RX_DDAY.finditer(text):
        if not free(m.start(), m.end()):
            continue
        out.append(_Cand(m.start(), m.end(), "dday", m.group(0), m.group(0)))
        take(m.start(), m.end())
    for m in RX_TIME.finditer(text):
        if not free(m.start(), m.end()):
            continue
        out.append(_Cand(m.start(), m.end(), "time",
                         f"{int(m['H']):02d}:{m['M']}", m.group(0)))
        take(m.start(), m.end())
    out.sort(key=lambda c: (c.start, c.end))
    return out


def _combine_dates(cands: list[_Cand], text: str, ref_date: str) -> list[_Cand]:
    """날짜 바로 뒤 시각은 하나로 결합한다(V18). 날짜 없는 시각은 T HH:MM."""
    merged: list[_Cand] = []
    i = 0
    used: set[int] = set()
    while i < len(cands):
        cur = cands[i]
        if i in used:
            i += 1
            continue
        if cur.kind == "date":
            j = i + 1
            if j < len(cands) and cands[j].kind == "time" and \
                    not text[cur.end:cands[j].start].strip():
                t = cands[j]
                used.add(j)
                merged.append(_Cand(cur.start, t.end, "date",
                                    f"{cur.value}T{t.value}", f"{cur.raw} {t.raw}"))
                i = j + 1
                continue
            merged.append(cur)
            i += 1
            continue
        if cur.kind == "time":
            merged.append(_Cand(cur.start, cur.end, "date", f"T{cur.value}", cur.raw))
            i += 1
            continue
        merged.append(_Cand(cur.start, cur.end, "date",
                            f"{cur.value}@{ref_date}", cur.raw))
        i += 1
    return merged


def _normalize_url(raw: str) -> str:
    url = raw.rstrip(".,;:!?")
    m = re.match(r"(?i)^(https?)://([^/?#]+)(.*)$", url)
    if not m:
        return url
    scheme, host, rest = m.group(1).lower(), m.group(2).lower(), m.group(3)
    host = re.sub(r":(80|443)$", "", host)
    rest = rest.split("#", 1)[0]
    if rest == "/":
        rest = ""
    return f"{scheme}://{host}{rest}"


def _normalize_path(raw: str) -> str:
    p = raw.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = re.sub(r"/{2,}", "/", p)
    return p


def _ref_year(policy: Any, reference_year: int | None) -> int | None:
    if reference_year is not None:
        return reference_year
    return getattr(policy, "reference_year", None)


def _protection_ranges(text: str, loss: Any, protect: ProtectSpec | None,
                       extra_spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    n = len(text)
    ranges: list[tuple[int, int]] = []
    head = int(getattr(loss, "protect_head_chars", 0) or 0)
    tail_chars = int(getattr(loss, "protect_tail_chars", 0) or 0)
    ratio = float(getattr(loss, "protect_tail_ratio", 0.0) or 0.0)
    if protect is not None and protect.tail_chars is not None:
        tail_chars = int(protect.tail_chars)
    tail = max(tail_chars, int(n * ratio))
    if head > 0:
        ranges.append((0, min(n, head)))
    if tail > 0:
        ranges.append((max(0, n - tail), n))
    window = int(getattr(loss, "critical_window_chars", 0) or 0)
    for pat in getattr(loss, "critical_patterns", ()) or ():
        start = 0
        while True:
            idx = text.find(pat, start)
            if idx < 0:
                break
            ranges.append((max(0, idx - window), min(n, idx + len(pat) + window)))
            start = idx + max(1, len(pat))
    ranges.extend(extra_spans)
    return ranges


def extract_terms(text: str, policy: Any, *, limits: Any,
                  reference_year: int | None = None,
                  reference_date: str | None = None,
                  protect: ProtectSpec | None = None,
                  extra_protect_spans: Sequence[tuple[int, int]] = (),
                  loss: Any | None = None) -> TermIndex:
    """한 번의 스캔으로 7종을 겹침 없이 뽑는다(우선순위 url→path→command→id→date→money→number)."""
    if not text:
        return TermIndex(by_kind={}, all_terms=(), truncated=())
    if RX_LIST_NUMBER.search(text):
        # 목록 번호는 토큰이 아니다 — 길이를 유지한 채 공백으로 가린다(오프셋 보존)
        text = RX_LIST_NUMBER.sub(lambda m: " " * len(m.group(0)), text)
    kinds = tuple(getattr(policy, "kinds", tuple(TermKind)))
    max_per_kind = int(getattr(limits, "max_terms_per_kind", 5000))
    occupied = bytearray(len(text))
    found: list[Term] = []

    def mark(a: int, b: int) -> None:
        for i in range(a, b):
            occupied[i] = 1

    def is_free(a: int, b: int) -> bool:
        return not any(occupied[a:b])

    # 시크릿·긴 hex는 토큰이 아니다(추출 전에 제외 구간으로 표시)
    for rx in (RX_SECRET_SPAN, RX_HEX_LONG):
        for m in rx.finditer(text):
            mark(m.start(), m.end())

    def add(kind: TermKind, a: int, b: int, value: str, raw: str,
            approximate: bool = False) -> None:
        found.append(Term(kind=kind, value=value, raw=raw, first_offset=a,
                          approximate=approximate))
        mark(a, b)

    order = {"url": 0, "path": 1, "command": 2, "id": 3, "date": 4,
             "money": 5, "number": 6}
    work: list[tuple[int, TermKind, int, int, str, str, bool]] = []

    if TermKind.URL in kinds:
        for m in RX_URL.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["url"], TermKind.URL, m.start(), m.end(),
                             f"url:{_normalize_url(m.group(0))}", m.group(0), False))
    if TermKind.PATH in kinds:
        exts = tuple(str(e).lower() for e in getattr(policy, "path_extensions", ()))
        for rx in (RX_PATH_SEP, RX_PATH_DIR):
            for m in rx.finditer(text):
                raw = m.group(0)
                if not re.search(r"[A-Za-z가-힣]", raw):
                    continue
                if rx is RX_PATH_DIR and not raw.endswith(("/", "\\")):
                    continue
                if is_free(m.start(), m.end()):
                    work.append((order["path"], TermKind.PATH, m.start(), m.end(),
                                 f"path:{_normalize_path(raw)}", raw, False))
        for m in RX_PATH_EXT.finditer(text):
            raw = m.group(0)
            dot = raw.rfind(".")
            ext = raw[dot:].lower()
            if exts and ext not in exts:
                continue
            if is_free(m.start(), m.end()):
                work.append((order["path"], TermKind.PATH, m.start(), m.end(),
                             f"path:{_normalize_path(raw)}", raw, False))
    if TermKind.COMMAND in kinds:
        commands = {str(c).lower() for c in getattr(policy, "commands", ())}
        for m in RX_BACKTICK.finditer(text):
            content = m.group(1).strip()
            first = content.split()[0].lower() if content.split() else ""
            if first in commands and is_free(m.start(1), m.end(1)):
                work.append((order["command"], TermKind.COMMAND, m.start(1), m.end(1),
                             f"cmd:{' '.join(content.split())}", content, False))
        for m in RX_CMD_LINE.finditer(text):
            content = m.group("c").strip().rstrip(".,;")
            if content and is_free(m.start("c"), m.start("c") + len(content)):
                work.append((order["command"], TermKind.COMMAND, m.start("c"),
                             m.start("c") + len(content),
                             f"cmd:{' '.join(content.split())}", content, False))
        for line_match in re.finditer(r"(?m)^(.+)$", text):
            line = line_match.group(1)
            first = line.split()[0].lower() if line.split() else ""
            if first in commands and not line.lstrip().startswith(("$", ">", "`")):
                content = line.strip().rstrip(".,;")
                if content and is_free(line_match.start(1),
                                       line_match.start(1) + len(content)):
                    work.append((order["command"], TermKind.COMMAND,
                                 line_match.start(1), line_match.start(1) + len(content),
                                 f"cmd:{' '.join(content.split())}", content, False))
    if TermKind.ID in kinds:
        for m in RX_TICKET.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["id"], TermKind.ID, m.start(), m.end(),
                             f"id:{m.group(0)}", m.group(0), False))
        for m in RX_HASHNUM.finditer(text):
            if not is_free(m.start(), m.end()):
                continue
            ctx = text[max(0, m.start() - 8):m.start()].lower()
            if "pr" in ctx:
                value = f"id:PR{m['n']}"
            elif "issue" in ctx or "이슈" in ctx:
                value = f"id:ISSUE{m['n']}"
            else:
                value = f"id:NUM{m['n']}"
            work.append((order["id"], TermKind.ID, m.start(), m.end(), value,
                         m.group(0), False))
        for m in RX_VERSION.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["id"], TermKind.ID, m.start(), m.end(),
                             f"id:{m.group(0)}", m.group(0), False))
        for m in RX_UUID.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["id"], TermKind.ID, m.start(), m.end(),
                             f"id:{m.group(0).lower()}", m.group(0), False))
        for m in RX_HEX.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["id"], TermKind.ID, m.start(), m.end(),
                             f"id:commit:{m.group(0)}", m.group(0), False))
        for m in RX_HANDLE.finditer(text):
            if is_free(m.start(), m.end()):
                work.append((order["id"], TermKind.ID, m.start(), m.end(),
                             f"id:{m.group(0)}", m.group(0), False))
    if TermKind.DATE in kinds:
        ref_year = _ref_year(policy, reference_year)
        ref_date = reference_date or f"{ref_year or 2000}-01-01"
        cands = _combine_dates(_date_candidates(text, ref_year), text, ref_date)
        for cand in cands:
            if is_free(cand.start, cand.end):
                work.append((order["date"], TermKind.DATE, cand.start, cand.end,
                             f"date:{cand.value}", cand.raw, False))
    if TermKind.MONEY in kinds:
        for cur_code, rx in RX_MONEY:
            for m in rx.finditer(text):
                if not is_free(m.start(), m.end()):
                    continue
                mult = _UNIT_MULT.get(m.groupdict().get("u") or "", 1)
                try:
                    amount = parse_money(m["n"], mult)
                except ValueError:
                    continue
                prefix = text[max(0, m.start() - 3):m.start()]
                approx = any(mark in prefix for mark in ("약", "~", "이상", "이하"))
                value = f"{cur_code}:{'~' if approx else ''}{_fmt_amount(amount)}"
                work.append((order["money"], TermKind.MONEY, m.start(), m.end(),
                             value, m.group(0), approx))
    if TermKind.NUMBER in kinds and getattr(policy, "include_bare_numbers", True):
        min_digits = int(getattr(policy, "min_number_digits", 1))
        for m in RX_NUMBER.finditer(text):
            if not is_free(m.start(), m.end()):
                continue
            raw = m["n"]
            digits = len(re.sub(r"\D", "", raw))
            if digits < min_digits:
                continue
            value = raw.replace(",", "")
            if value.startswith("0") and value.isdigit() and len(value) > 1:
                value = value.lstrip("0") or "0"
            work.append((order["number"], TermKind.NUMBER, m.start(), m.end(),
                         value, raw, False))

    # 우선순위 → 위치 순으로 확정(겹침은 앞선 우선순위가 이긴다)
    work.sort(key=lambda w: (w[0], w[2], -(w[3] - w[2])))
    for _, kind, a, b, value, raw, approx in work:
        if is_free(a, b):
            add(kind, a, b, value, raw, approx)

    protected_ranges = _protection_ranges(
        text, loss if loss is not None else _NullLoss(), protect, extra_protect_spans)
    protect_kinds = set(getattr(loss, "protect_kinds", ()) or ())
    user_terms = set(protect.terms) if protect is not None else set()
    regex_spans: list[tuple[int, int]] = []
    if protect is not None and protect.regexes:
        budget = int(getattr(limits, "regex_budget_ms", 2000))
        for pat in protect.regexes:
            regex_spans.extend(apply_protect_regex(pat, text, budget_ms=budget))
    # 보호 구간을 정렬·병합해 **토큰마다 전체 구간을 훑지 않게** 한다(큰 입력에서 O(n²) 방지)
    spans = _merge_ranges(list(protected_ranges) + regex_spans)
    span_starts = [a for a, _b in spans]

    def protected_at(offset: int) -> bool:
        i = bisect.bisect_right(span_starts, offset) - 1
        return i >= 0 and spans[i][0] <= offset < spans[i][1]

    by_kind: dict[TermKind, dict[str, Term]] = {k: {} for k in TermKind}
    truncated: list[str] = []
    all_terms: list[Term] = []
    for term in found:
        is_protected = False
        if term.kind in protect_kinds:
            if term.value in user_terms or protected_at(term.first_offset):
                is_protected = True
        term = replace(term, protected=is_protected)
        bucket = by_kind[term.kind]
        if term.value in bucket:
            prev = bucket[term.value]
            bucket[term.value] = replace(prev, occurrences=prev.occurrences + 1)
            continue
        if len(bucket) >= max_per_kind:
            if term.kind.value not in truncated:
                truncated.append(term.kind.value)
            continue
        bucket[term.value] = term
        all_terms.append(term)
    all_terms.sort(key=lambda t: t.first_offset)
    return TermIndex(by_kind={k: dict(v) for k, v in by_kind.items()},
                     all_terms=tuple(all_terms), truncated=tuple(truncated))


class _NullLoss:
    protect_head_chars = 0
    protect_tail_chars = 0
    protect_tail_ratio = 0.0
    critical_patterns: tuple[str, ...] = ()
    critical_window_chars = 0
    protect_kinds: tuple[TermKind, ...] = ()


# --------------------------------------------------------------------------
# 4. 금지 규칙 (§6.4, §5.5)
# --------------------------------------------------------------------------
def sentence_split(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    pos = 0
    for m in RX_SENT_END.finditer(text):
        chunk = text[pos:m.start()]
        if chunk.strip():
            out.append((pos, chunk))
        pos = m.end()
    tail = text[pos:]
    if tail.strip():
        out.append((pos, tail))
    return out


def _mask_regions(text: str) -> tuple[str, list[tuple[int, int]]]:
    """코드펜스·인용 구간을 공백으로 마스킹한 사본(규칙 추출 제외)."""
    chars = list(text)
    spans: list[tuple[int, int]] = []
    lines = text.split("\n")
    offset = 0
    fence_start = None
    for line in lines:
        length = len(line)
        if FENCE.match(line):
            if fence_start is None:
                fence_start = offset
            else:
                for i in range(fence_start, offset + length):
                    chars[i] = " "
                spans.append((fence_start, offset + length))
                fence_start = None
        offset += length + 1
    if fence_start is not None:
        for i in range(fence_start, len(chars)):
            chars[i] = " "
        spans.append((fence_start, len(chars)))
    masked = "".join(chars)
    for pat in _QUOTE_PATTERNS:
        for m in pat.finditer(masked):
            for i in range(m.start(), m.end()):
                chars[i] = " "
            spans.append((m.start(), m.end()))
    return "".join(chars), spans


def _strip_particle(word: str) -> str:
    for p in _PARTICLES_LOCAL:
        if len(word) > len(p) and word.endswith(p):
            return word[: -len(p)]
    return word


def core_tokens(text: str, stopwords: frozenset[str], *, max_tokens: int = 8,
                min_tokens: int = 1) -> tuple[str, ...]:
    """내용어(한글 2자+·영문 3자+·숫자·경로/식별자)를 순서대로, 중복 제거."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in re.split(r"[^0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ_]+", text):
        if not raw:
            continue
        for part in ([raw] if len(raw) <= 40 else [raw[:40]]):
            w = part
            for suffix in ("하지마", "하지말", "하지", "않는다", "않고"):
                if len(w) > len(suffix) + 1 and w.endswith(suffix):
                    w = w[: -len(suffix)]
                    break
            w = _strip_particle(w)
            low = w.lower()
            if not w or low in seen or low in stopwords or low in _MARKER_WORDS:
                continue
            if re.search(r"[가-힣]", w):
                if len(w) < 2:
                    continue
            elif re.fullmatch(r"\d+", w):
                if len(w) < 1:
                    continue
            elif len(w) < 3:
                continue
            seen.add(low)
            out.append(low)
            if len(out) >= max_tokens:
                return tuple(out)
    return tuple(out)


def _hedge_hit(lowered: str, policy: Any) -> str | None:
    for marker in getattr(policy, "hedge_markers", ()) or ():
        if marker and marker.lower() in lowered:
            return marker
    return None


def _dbl_hit(lowered: str, policy: Any) -> str | None:
    for phrase in getattr(policy, "double_negation", ()) or ():
        if phrase and phrase.lower() in lowered:
            return phrase
    return None


def _strong_marker(lowered: str, policy: Any) -> str | None:
    for marker in getattr(policy, "ko_markers", ()) or ():
        if marker and marker.lower() in lowered:
            return marker
    for marker in getattr(policy, "en_markers", ()) or ():
        low = marker.lower()
        if not low:
            continue
        if low.strip() == "no":
            if re.search(r"\bno\s+[a-z]+ing\b", lowered):
                return marker
            continue
        if low in lowered:
            return marker
    return None


def extract_prohibitions(text: str, policy: Any, *, limits: Any,
                         stopwords: frozenset[str] | None = None
                         ) -> tuple[Prohibition, ...]:
    """원문에서 부정 극성 문장만 뽑는다. 최대 limits.max_prohibitions."""
    if not text:
        return ()
    words = stopwords if stopwords is not None else load_stopwords()
    masked, _spans = _mask_regions(text)
    max_count = int(getattr(limits, "max_prohibitions", 200))
    max_sentence = int(getattr(limits, "max_prohibition_sentence_chars", 400))
    max_core = int(getattr(limits, "max_core_tokens", 8))
    min_core = int(getattr(policy, "min_core_tokens", 2))
    all_kinds_policy = _TermPolicyAll()
    rules: list[Prohibition] = []
    seen_sentences: set[str] = set()
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    jaccard = float(getattr(policy, "same_rule_jaccard", 0.5))

    def line_of(offset: int) -> int:
        return bisect.bisect_right(newlines, offset) + 1

    for offset, sentence in sentence_split(masked):
        s = sentence.strip()
        if not s:
            continue
        if len(s) > max_sentence:
            s = s[:max_sentence]
        low = s.lower()
        if _dbl_hit(low, policy):
            continue
        if s.rstrip().endswith("?") or s.rstrip().endswith("？"):
            continue
        hedge = _hedge_hit(low, policy)
        marker = _strong_marker(low, policy)
        strict = bool(getattr(policy, "strict", False))
        if hedge and not strict:
            continue
        if marker is None and hedge and strict:
            marker = hedge
        if marker is None:
            continue
        key = normalized_key(s)
        if key in seen_sentences:      # 같은 문장이 반복되는 로그의 빠른 탈락 경로
            continue
        seen_sentences.add(key)
        core = core_tokens(s, words, max_tokens=max_core)
        if len(core) < min_core:
            continue
        duplicate = False
        for prev in rules:
            if prev.is_same_rule(Prohibition(raw=s, line_no=0, polarity=Polarity.NEG,
                                             marker=marker, core=core),
                                 jaccard):
                duplicate = True
                break
        if duplicate:
            continue
        # 토큰 추출은 **살아남는 규칙에만** 한다(중복 문장마다 하면 긴 로그에서 비용이 곱해진다).
        terms = extract_terms(s, all_kinds_policy, limits=limits, loss=_NullLoss())
        rules.append(Prohibition(raw=s, line_no=line_of(offset),
                                 polarity=Polarity.NEG, marker=marker, core=core,
                                 terms=terms.all_terms, protected=True,
                                 start=offset, end=offset + len(sentence)))
        if len(rules) >= max_count:
            break
    return tuple(rules)


class _TermPolicyAll:
    kinds = tuple(TermKind)
    reference_year = None
    include_bare_numbers = True
    min_number_digits = 1
    path_extensions: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()


def count_hedge_suspects(text: str, policy: Any) -> int:
    """완곡·이중부정 표지가 있는데 규칙이 되지 않은 문장 수(판정 아님)."""
    if not text or not getattr(policy, "hedge_suspicion", True):
        return 0
    masked, _ = _mask_regions(text)
    count = 0
    for _offset, sentence in sentence_split(masked):
        low = sentence.lower()
        if _dbl_hit(low, policy) or _hedge_hit(low, policy):
            count += 1
    return count


# --------------------------------------------------------------------------
# 5. n-gram 지문 (§6.5)
# --------------------------------------------------------------------------
def build_ngrams(text: str, n: int = 5, *, stopwords: frozenset[str] | None = None,
                 max_chars: int = 2_097_152) -> NgramIndex:
    words = stopwords if stopwords is not None else load_stopwords()
    truncated = False
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    grams = char_grams(text, n)
    kgrams = syllable_grams(text) or frozenset()
    return NgramIndex(n=n, grams=grams, kgrams=kgrams,
                      words=word_set(text, words),
                      identifiers=identifiers_of(text),
                      truncated=truncated)


def line_coverage(line_norm: str, source: NgramIndex, *, n: int = 5) -> float:
    return source.coverage(line_norm)


def word_coverage(line_norm: str, source: NgramIndex,
                  stopwords: frozenset[str]) -> float:
    return source.word_coverage(line_norm, stopwords)


def korean_coverage(line_norm: str, source: NgramIndex) -> float:
    return source.korean_coverage(line_norm)


def content_token_count(line_norm: str, stopwords: frozenset[str]) -> int:
    return len(core_tokens(line_norm, stopwords, max_tokens=64))


def identifiers(text: str) -> frozenset[str]:
    return identifiers_of(text)


# --------------------------------------------------------------------------
# 6. 토큰 근사 (§6.6)
# --------------------------------------------------------------------------
def estimate_tokens(text: str, policy: Any) -> int:
    ascii_per = float(getattr(policy, "ascii_chars_per_token", 4.0))
    nonascii_per = float(getattr(policy, "nonascii_chars_per_token", 1.5))
    ascii_count = 0
    nonascii = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_count += 1
        else:
            nonascii += 1
    total = math.ceil(ascii_count / max(ascii_per, 0.1) + nonascii / max(nonascii_per, 0.1))
    return max(1, int(total))


def resolve_tokens(measured: int | None, text: str, policy: Any) -> tuple[int, bool]:
    if measured is not None:
        return int(measured), False
    return estimate_tokens(text, policy), True


# --------------------------------------------------------------------------
# 7. finding id (§6.7)
# --------------------------------------------------------------------------
def make_finding_id(code: str, sub_code: str, slot: Any, line_no: int | None,
                    term: Any) -> str:
    kind = ""
    value = ""
    if term is not None:
        kind = term.kind.value if hasattr(term, "kind") else str(term[0])
        value = term.value if hasattr(term, "value") else str(term[1])
    raw = "|".join([code, sub_code or "", str(slot) if slot else "-",
                    str(line_no or 0), kind or "-", value or "-"])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# 8. 파일 읽기·경로 봉인 (§6.8, §10.2)
# --------------------------------------------------------------------------
def is_reparse(path: Path) -> bool:
    p = Path(path)
    try:
        if os.path.islink(p):
            return True
    except OSError:
        return True
    if sys.platform.startswith("win"):
        try:
            st = os.lstat(p)
        except OSError:
            return False
        attrs = getattr(st, "st_file_attributes", 0)
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attrs & flag)
    return False


def _reject_windows_forms(raw: str) -> None:
    if raw.startswith("\\\\?\\") or raw.startswith("\\\\.\\"):
        raise StoreError("확장 길이 경로(\\\\?\\)는 허용하지 않습니다", code="CG-S002")
    if raw.startswith("\\\\"):
        raise StoreError("UNC 경로는 허용하지 않습니다", code="CG-S002")
    if re.match(r"^[A-Za-z]:[^\\/]", raw):
        raise StoreError("드라이브 상대 경로(C:foo)는 허용하지 않습니다", code="CG-S002")


def _inside(root: Path, target: Path) -> bool:
    try:
        common = os.path.commonpath([str(root), str(target)])
    except ValueError:
        return False
    return os.path.normcase(common) == os.path.normcase(str(root))


def resolve_input(path: Path | str, *, root: Path, must_exist: bool = True,
                  kind: str = "source", seal: bool = False,
                  warnings: list[str] | None = None) -> Path:
    raw = str(path)
    _reject_windows_forms(raw)
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = Path(root) / p
    original = Path(os.path.abspath(str(p)))
    try:
        p = p.resolve()
    except OSError as exc:
        raise StoreError(f"경로를 해석할 수 없습니다: {raw}", code="CG-S001",
                         hint=str(exc)) from exc
    if must_exist:
        if not p.exists():
            raise StoreError(f"입력 파일이 없습니다: {raw}", code="CG-S001")
        if p.is_dir():
            raise StoreError(f"디렉터리는 입력이 될 수 없습니다: {raw}", code="CG-S001")
        try:
            mode = p.stat().st_mode
        except OSError as exc:
            raise StoreError(f"파일 상태를 읽을 수 없습니다: {raw}", code="CG-S001",
                             hint=str(exc)) from exc
        if not stat.S_ISREG(mode):
            raise StoreError(f"정규 파일이 아닙니다: {raw}", code="CG-S001")
        if not os.access(p, os.R_OK):
            raise StoreError(f"파일을 읽을 수 없습니다: {raw}", code="CG-S001")
    if seal and not _inside(Path(root).resolve(), p):
        raise StoreError(f"경로 봉인 위반(--seal): {raw}", code="CG-S002",
                         hint="입력은 --root 안에 있어야 합니다")
    if warnings is not None:
        # 원본 문자열과 realpath가 다르면 링크를 따라간 사실을 숨기지 않는다(§6.8 규칙 1).
        # `p`는 이미 resolve된 값이므로 비교 대상은 **해석 전** 절대경로다.
        if os.path.normcase(str(p)) != os.path.normcase(str(original)):
            if "symlink_resolved" not in warnings:
                warnings.append("symlink_resolved")
    return p


def read_text_limited(path: Path, *, max_bytes: int, allow_cp949: bool = False,
                      encoding: str | None = None, root: Path | None = None
                      ) -> ReadResult:
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            data = fh.read(max_bytes + 1)
    except OSError as exc:
        raise StoreError(f"파일을 읽을 수 없습니다: {p}", code="CG-S001",
                         hint=str(exc)) from exc
    truncated = len(data) > max_bytes
    raw = data[:max_bytes]
    if len(data) == 0:
        raise InputError("입력 파일이 비어 있습니다(0바이트)", code="CG-V001",
                         hint=str(p))
    sha = hashlib.sha256(raw).hexdigest()
    warnings: list[str] = []
    text: str | None = None
    used = "utf-8"
    candidates: list[str] = []
    if encoding:
        candidates.append(encoding)
    else:
        candidates.extend(["utf-8-sig", "utf-8"])
        if allow_cp949:
            candidates.append("cp949")
    for enc in candidates:
        # 상한에서 잘린 바이트는 **문자 중간**일 수 있다(한글 UTF-8은 3바이트).
        # 증분 디코더에 final=False로 넘기면 마지막의 미완성 시퀀스만 버퍼에 남고
        # 본문의 진짜 오류는 그대로 UnicodeDecodeError로 드러난다.
        decoder = codecs.getincrementaldecoder(enc)(errors="strict")
        try:
            decoded = decoder.decode(raw, final=not truncated)
        except UnicodeDecodeError:
            continue
        text = decoded
        used = enc
        break
    if text is None:
        raise StoreError("입력을 UTF-8로 디코딩할 수 없습니다", code="CG-S003",
                         hint=f"{p} — 한국 Windows 로그면 --allow-cp949")
    if used == "cp949":
        warnings.append("cp949")
    if truncated:
        warnings.append("truncated")
    normalized = normalize(text)
    rel = str(p)
    try:
        base = Path(root) if root else Path.cwd()
        rel = Path(os.path.relpath(p, base)).as_posix()
    except (ValueError, OSError):
        rel = p.name
    meta = SourceMeta(path=rel, abs_path=p, sha256=sha, chars=len(normalized),
                      bytes_read=len(raw), truncated=truncated, encoding=used,
                      warnings=tuple(warnings), text=normalized, raw_text=text)
    return ReadResult(text=normalized, meta=meta)


# --------------------------------------------------------------------------
# 9. 사용자 정규식 안전 검사 (§10.5)
# --------------------------------------------------------------------------
_CATASTROPHIC = (
    re.compile(r"\([^)]*[+*][^)]*\)\s*[+*]"),
    re.compile(r"\([^)]*\{\d+,\}[^)]*\)\s*[+*]"),
    re.compile(r"\.\*\.\*"),
    re.compile(r"\(\s*[^|)]+\|\s*[^|)]+\s*\)\s*[+*]"),
)


def _brace_min(quant: str) -> int:
    body = quant[1:-1].split(",")[0].strip()
    try:
        return int(body)
    except ValueError:
        return 0


def _atom_tokens(pattern: str) -> list[tuple[str, str]]:
    """(원자 텍스트, 수량자) 목록. 정규식 파서가 아니라 **휴리스틱용** 단순 스캐너다."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            atom, i = pattern[i:i + 2], i + 2
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] in "^!":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                if pattern[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                return out
            atom, i = pattern[i:j + 1], j + 1
        elif ch == "(":
            depth, j = 0, i
            while j < n:
                if pattern[j] == "\\":
                    j += 2
                    continue
                if pattern[j] == "(":
                    depth += 1
                elif pattern[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            atom, i = pattern[i:min(j + 1, n)], min(j + 1, n)
        else:
            atom, i = ch, i + 1
        quant = ""
        if i < n and pattern[i] in "*+?":
            quant = pattern[i]
            i += 1
        elif i < n and pattern[i] == "{":
            j = pattern.find("}", i)
            if j > i:
                quant, i = pattern[i:j + 1], j + 1
        if quant.endswith("}") or quant in ("*", "+", "?"):
            if i < n and pattern[i] == "?":     # lazy 수량자 (`*?`, `+?`, `??`)
                i += 1
        out.append((atom, quant))
    return out


def _quant_nullable(quant: str) -> bool:
    if not quant:
        return False
    if quant[0] in "*?":
        return True
    if quant.startswith("{"):
        return _brace_min(quant) == 0
    return False


def _regex_nullable(inner: str, depth: int = 0) -> bool:
    """이 부분식이 빈 문자열과 매치될 수 있는가(휴리스틱)."""
    if depth > 3:
        return False
    for branch in re.split(r"(?<!\\)\|", inner):
        tokens = _atom_tokens(branch)
        if not tokens:
            return True
        ok = True
        for atom, quant in tokens:
            if quant:
                if not _quant_nullable(quant):
                    ok = False
                    break
            elif atom.startswith("(") and atom.endswith(")"):
                if not _regex_nullable(atom[1:-1], depth + 1):
                    ok = False
                    break
            else:
                ok = False
                break
        if ok:
            return True
    return False


def _repeated_nullable_atoms(pattern: str) -> bool:
    """`a*a*a*`·`(a*)(a*)`처럼 **빈 매치가 겹치는** 인접 원자를 잡는다.

    `(a+)+` 같은 그룹 규칙은 위 `_CATASTROPHIC`이 잡지만, 수량자 없는 그룹
    (`(a*)(a*)`)과 수량자만 늘어선 형태(`a*a*a*`)는 그 규칙을 빠져나가
    지수적 백트래킹을 만든다(T-SEC-19).
    """
    tokens = _atom_tokens(pattern)
    prev_nullable = False
    prev_atom = ""
    for atom, quant in tokens:
        nullable = _quant_nullable(quant) or (
            not quant and atom.startswith("(") and atom.endswith(")")
            and _regex_nullable(atom[1:-1]))
        if nullable and prev_nullable:
            if atom == prev_atom or atom == "." or prev_atom == ".":
                return True
        prev_nullable, prev_atom = nullable, atom
    return False


def _looks_catastrophic(pattern: str) -> bool:
    return (any(rx.search(pattern) for rx in _CATASTROPHIC)
            or _repeated_nullable_atoms(pattern))


def compile_safe(pattern: str, *, max_chars: int) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise StoreError("빈 정규식은 사용할 수 없습니다", code="CG-S006")
    if len(pattern) > max_chars:
        raise StoreError(f"정규식이 깁니다({len(pattern)} > {max_chars})", code="CG-S006")
    if _looks_catastrophic(pattern):
        raise StoreError("중첩 수량자(ReDoS 위험)가 있는 정규식입니다", code="CG-S006",
                         hint="패턴을 단순화하세요")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise StoreError(f"정규식을 컴파일할 수 없습니다: {exc}", code="CG-S006") from exc


def apply_protect_regex(pattern: re.Pattern[str], text: str, *, budget_ms: int
                        ) -> tuple[tuple[int, int], ...]:
    spans: list[tuple[int, int]] = []
    started = time.perf_counter()
    offset = 0
    for line in text.split("\n"):
        if (time.perf_counter() - started) * 1000.0 > budget_ms:
            raise StoreError(f"정규식 예산({budget_ms}ms)을 초과했습니다", code="CG-S006",
                             hint="패턴을 단순화하세요")
        for m in pattern.finditer(line):
            spans.append((offset + m.start(), offset + m.end()))
            if (time.perf_counter() - started) * 1000.0 > budget_ms:
                raise StoreError(f"정규식 예산({budget_ms}ms)을 초과했습니다", code="CG-S006",
                                 hint="패턴을 단순화하세요")
        offset += len(line) + 1
    return tuple(spans)


# --------------------------------------------------------------------------
# 10. 미리보기 새니타이즈 (§10.8)
# --------------------------------------------------------------------------
ESCAPE_CHARS = re.compile(
    "[\x00-\x1f\x7f\x80-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_RX_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_RX_PHONE = re.compile(r"\b0\d{1,2}-?\d{3,4}-?\d{4}\b")
_RX_HEX32 = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_RX_SECRET = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|xox[bap]-[A-Za-z0-9\-]{10,}"
    r"|AKIA[0-9A-Z]{16})\b")


def _escape_char(m: re.Match[str]) -> str:
    ch = m.group(0)
    if ch == "\x1b":
        return "\\x1b"
    code = ord(ch)
    if code <= 0x7F:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}"


def sanitize_preview(text: str, *, max_chars: int = 160,
                     mask: Sequence[str] = ("email", "phone", "long_hex", "secret")) -> str:
    s = ESCAPE_CHARS.sub(_escape_char, str(text))
    s = s.replace("`", "\\`").replace("|", "\\|")
    if "email" in mask:
        s = _RX_EMAIL.sub("[EMAIL]", s)
    if "phone" in mask:
        s = _RX_PHONE.sub("[PHONE]", s)
    if "long_hex" in mask:
        s = _RX_HEX32.sub("[HEX]", s)
    if "secret" in mask:
        s = _RX_SECRET.sub("[SECRET]", s)
    s = s.replace("![", "!\\[").replace("](", "\\](")
    s = re.sub(r"\s+", " ", s.replace("\n", " \u23ce ")).strip()
    if len(s) > max_chars:
        s = s[: max(0, max_chars - 1)] + "\u2026"
    return s
