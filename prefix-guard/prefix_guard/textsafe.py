"""출력 새니타이저 (§11.11) — 입력에서 온 문자열이 사람이 읽는 줄을 위조하지 못하게 한다.

`session_id`·`model`·파일명은 **입력 데이터**다. 텍스트/마크다운 리포트와 stderr
오류 메시지에 그대로 넣으면 개행으로 판정 줄을 심거나 `\\x1b[...`로 터미널을
제어할 수 있다. JSON 출력은 `json.dumps`가 이스케이프하므로 대상이 아니다.
"""
from __future__ import annotations

_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f")


def escape_control(text: object, limit: int | None = None) -> str:
    """제어문자·개행·양방향 재정의를 눈에 보이는 표기로 바꾼다."""
    value = text if isinstance(text, str) else str(text)
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append("\\x%02x" % code)
        elif 0x80 <= code <= 0x9F or ch in _BIDI:
            out.append("\\u%04x" % code)
        else:
            out.append(ch)
    text_out = "".join(out)
    if limit is not None and len(text_out) > limit:
        text_out = text_out[:limit] + "…"
    return text_out


def escape_md(text: object, limit: int | None = None) -> str:
    """마크다운 표 셀용 — 제어문자와 `|`를 이스케이프한다."""
    return escape_control(text, limit).replace("|", "\\|")


def label(text: object | None, limit: int = 80) -> str:
    """식별자 한 토큰을 사람이 읽는 자리에 넣을 안전한 라벨로."""
    if text is None or text == "":
        return "-"
    return escape_control(text, limit)
