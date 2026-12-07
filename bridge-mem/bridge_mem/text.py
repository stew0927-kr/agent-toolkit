"""텍스트 정규화·해시·질의 용어·절단·예산·구조 이스케이프(§4.5, §12.4)."""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Sequence

from .constants import (MAX_DETAIL_CHARS, MAX_QUERY_CHARS, MAX_QUERY_TERMS,
                        MAX_SESSION_CHARS, MAX_SOURCE_REF_CHARS,
                        MAX_SUMMARY_CHARS)
from .errors import UsageError

STRUCTURAL = ("[", "===", "Summary:", "Source:", "Raw:")

# 유니코드 "줄 구분자" — 저장 정본에서 전부 "\n" 하나로 접는다(H-4).
# U+2028/U+2029(LS/PS), U+0085(NEL), VT/FF, U+001C~U+001E(파일/그룹/레코드 구분자).
LINE_SEPARATORS = "\u2028\u2029\u0085\u000b\u000c\u001c\u001d\u001e"

# 줄 앞에 붙어도 사람 눈에는 보이지 않는 공백 — 이스케이프 판정에서 무시한다(H-4).
LEADING_WHITESPACE = (" \t\f\v\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
                      "\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000\ufeff")

_FIELD_CODES = {
    "summary": "BM-E105",
    "detail": "BM-E106",
    "source_ref": "BM-E104",
    "session_id": "BM-E103",
    "rule_topic": "BM-E107",
    "query": "BM-E102",
}

_FIELD_LIMITS = {
    "summary": MAX_SUMMARY_CHARS,
    "detail": MAX_DETAIL_CHARS,
    "source_ref": MAX_SOURCE_REF_CHARS,
    "session_id": MAX_SESSION_CHARS,
    "query": MAX_QUERY_CHARS,
}


def scrub_controls(text: str) -> str:
    """C0/C1 제어문자를 제거한다(개행·탭은 보존). ANSI 이스케이프 주입 방어(L-7).

    ESC(0x1B)를 지우면 `\\x1b[2J` 같은 시퀀스는 앞의 ESC 없이 남아 무해한 글자가 된다.
    """
    out: list[str] = []
    for ch in text:
        if ch in ("\n", "\t"):
            out.append(ch)
            continue
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            continue
        if 0x80 <= code <= 0x9F:
            continue
        out.append(ch)
    return "".join(out)


def normalize_line_separators(text: str) -> str:
    for separator in LINE_SEPARATORS:
        if separator in text:
            text = text.replace(separator, "\n")
    return text


def normalize_text(value: str, *, field: str, max_chars: int | None = None) -> str:
    """저장 정본: NUL 거절 → 줄 구분자/CRLF→LF → NFC → 제어문자 제거 → 길이 → strip."""
    text = value if isinstance(value, str) else str(value)
    if "\x00" in text:
        raise UsageError(message=f"{field} contains NUL", code="BM-U013")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = normalize_line_separators(text)
    text = unicodedata.normalize("NFC", text)
    text = scrub_controls(text)
    limit = max_chars if max_chars is not None else _FIELD_LIMITS.get(field)
    if limit is not None and len(text.strip()) > limit:
        raise UsageError(message=f"{field} exceeds {limit} characters",
                         code=_FIELD_CODES.get(field, "BM-U003"))
    return text.strip()


def content_hash(*, kind: str, ts: int, session_id: str | None,
                 summary: str, detail: str | None, source_ref: str | None,
                 rule_source: str = "user", rule_topic: str | None = None) -> str:
    import hashlib

    parts = ["v2", kind, str(ts), session_id or "", summary, detail or "",
             source_ref or "", rule_source, rule_topic or ""]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return "sha256:" + digest


def normalize_query(raw: str) -> str:
    text = raw if isinstance(raw, str) else str(raw)
    if "\x00" in text:
        raise UsageError(message="query contains NUL", code="BM-U013")
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(ch for ch in text if ch == "\n" or not unicodedata.category(ch).startswith("C"))
    text = collapse_ws(text)
    if len(text) > MAX_QUERY_CHARS:
        raise UsageError(message=f"query exceeds {MAX_QUERY_CHARS} characters",
                         code="BM-E102")
    return text


def query_terms(query: str, *, tokenizer: str) -> list[str]:
    raw = re.split(r"[^\w]+", query, flags=re.UNICODE)
    terms = [t for t in (piece.strip("_") for piece in raw) if t]
    if tokenizer == "trigram":
        terms = [t for t in terms if len(t) >= 3]
    return terms[:MAX_QUERY_TERMS]


def build_match(terms: Sequence[str]) -> str:
    return " OR ".join('"' + str(t).replace('"', '""') + '"' for t in terms)


def like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + escaped + "%"


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 3))


def collapse_ws(text: str) -> str:
    return " ".join(text.split())


def truncate_text(text: str, limit: int) -> tuple[str, int]:
    """limit 문자 안에서 줄바꿈 → 공백 → 강제 순으로 자른다.

    돌려주는 두 번째 값은 **잘려나간 문자 수**다(0이면 자르지 않았다).
    붙임표시는 호출자(render)가 ` …[+N chars]` 형태로 직접 붙인다(L-13).
    """
    if limit <= 0:
        return "", len(text)
    if len(text) <= limit:
        return text, 0
    window = max(1, int(limit * 0.8))
    head = text[:limit]
    cut = -1
    nl = head.rfind("\n", window)
    if nl > 0:
        cut = nl
    else:
        sp = head.rfind(" ", window)
        if sp > 0:
            cut = sp
    if cut <= 0:
        cut = limit
    kept = text[:cut]
    removed = len(text) - len(kept)
    return kept, removed


class CharBudget:
    """문자 예산. 구분자까지 센다(계약은 len(text))."""

    def __init__(self, limit: int) -> None:
        self.limit = int(limit)
        self.used = 0
        self.parts: list[str] = []

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def fits(self, text: str, *, sep: int = 1) -> bool:
        need = len(text) + (sep if self.used else 0)
        return need <= self.remaining

    def take(self, text: str, *, sep: int = 1, allow_over: bool = False) -> bool:
        need = len(text) + (sep if self.used else 0)
        if not allow_over and need > self.remaining:
            return False
        if self.used:
            self.used += sep
        self.used += len(text)
        self.parts.append(text)
        return True

    def text(self, sep: str = "\n") -> str:
        return sep.join(self.parts)


def escape_block(text: str) -> str:
    """본문의 줄 시작을 방어한다(구조 위조 방지, M4).

    - 줄 구분자(LS/PS/NEL/VT/FF 등)를 `\\n`으로 접은 뒤 줄을 나눈다(H-4).
    - 앞에 보이지 않는 공백이 붙어도 구조 라벨이면 `\\`를 붙인다(H-4).
    - 제어문자(ANSI 포함)는 지운다(L-7).
    """
    normalized = normalize_line_separators(scrub_controls(text))
    out: list[str] = []
    for line in normalized.split("\n"):
        stripped = line.lstrip(LEADING_WHITESPACE)
        out.append("\\" + line if stripped.startswith(STRUCTURAL) else line)
    return "\n".join(out)


def strip_escape(text: str) -> str:
    return "\n".join(
        line[1:] if line[:1] == "\\" and line[1:].startswith(STRUCTURAL) else line
        for line in text.split("\n")
    )
