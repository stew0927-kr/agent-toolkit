"""TOML 부분집합 파서 (Python 3.10 호환, tomllib 미사용). 지원하지 않는 문법은 E102."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import CfbError

MAX_BYTES = 65536
MAX_DEPTH = 3
MAX_KEYS = 512

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_INT_RE = re.compile(r"[+-]?[0-9_]+")
_HEX = set("0123456789abcdefABCDEF")
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r",
            '"': '"', "\\": "\\"}


class TomlError(CfbError):
    code = "CFB-E102"

    def __init__(self, message: str, line: int = 0, col: int = 0) -> None:
        self.line = line
        self.col = col
        detail = f"줄 {line}: {message}" if line else message
        super().__init__("CFB-E102", detail=detail)


@dataclass(frozen=True)
class TomlDoc:
    data: dict
    source: str
    lines: int
    sha256: str


def _hexval(text: str) -> int:
    try:
        return int(text, 16)
    except ValueError:
        return -1


class _Parser:
    def __init__(self, text: str, source: str) -> None:
        self.text = text
        self.source = source
        self.root: dict[str, Any] = {}
        self.tables: dict[tuple, dict] = {(): self.root}
        self.explicit: set[tuple] = set()
        self.current: tuple = ()
        self.key_count = 1

    # ── 유틸 ──────────────────────────────────────────────────────
    def err(self, msg: str, line: int, col: int = 0) -> TomlError:
        return TomlError(msg, line, col)

    def _count_key(self, line: int) -> None:
        self.key_count += 1
        if self.key_count > MAX_KEYS:
            raise self.err("키가 너무 많습니다", line)

    # ── 문자열 ────────────────────────────────────────────────────
    def _basic_string(self, s: str, i: int, line: int) -> tuple[str, int]:
        # i는 여는 따옴표 위치
        if s.startswith('"""', i):
            raise self.err("여러 줄 문자열은 지원하지 않습니다", line)
        i += 1
        out: list[str] = []
        while i < len(s):
            ch = s[i]
            if ch == '"':
                return "".join(out), i + 1
            if ch == "\\":
                i += 1
                if i >= len(s):
                    raise self.err("문자열이 끝나지 않았습니다", line)
                esc = s[i]
                if esc in _ESCAPES:
                    out.append(_ESCAPES[esc])
                    i += 1
                    continue
                if esc in ("u", "U"):
                    width = 4 if esc == "u" else 8
                    digits = s[i + 1: i + 1 + width]
                    if len(digits) != width or any(c not in _HEX for c in digits):
                        raise self.err("잘못된 유니코드 이스케이프", line)
                    code = _hexval(digits)
                    if 0xD800 <= code <= 0xDFFF:
                        raise self.err("서로게이트 코드포인트는 지원하지 않습니다", line)
                    if code > 0x10FFFF:
                        raise self.err("유니코드 범위 초과", line)
                    out.append(chr(code))
                    i += 1 + width
                    continue
                raise self.err(f"지원하지 않는 이스케이프 \\{esc}", line)
            code = ord(ch)
            if code < 0x20 or code == 0x7F:
                raise self.err("문자열 안의 제어문자", line)
            out.append(ch)
            i += 1
        raise self.err("문자열이 끝나지 않았습니다", line)

    def _literal_string(self, s: str, i: int, line: int) -> tuple[str, int]:
        if s.startswith("'''", i):
            raise self.err("여러 줄 문자열은 지원하지 않습니다", line)
        i += 1
        out: list[str] = []
        while i < len(s):
            ch = s[i]
            if ch == "'":
                return "".join(out), i + 1
            out.append(ch)
            i += 1
        raise self.err("문자열이 끝나지 않았습니다", line)

    # ── 값 ────────────────────────────────────────────────────────
    def _value(self, s: str, i: int, line: int) -> tuple[Any, int]:
        if i >= len(s):
            raise self.err("값이 없습니다", line)
        ch = s[i]
        if ch == '"':
            return self._basic_string(s, i, line)
        if ch == "'":
            return self._literal_string(s, i, line)
        if ch == "[":
            return self._array(s, i, line)
        if ch == "{":
            raise self.err("인라인 테이블은 지원하지 않습니다", line)
        if ch == "[" and s.startswith("[[", i):
            raise self.err("테이블 배열은 지원하지 않습니다", line)
        m = _INT_RE.match(s, i)
        if m:
            token = m.group(0)
            end = m.end()
            # float·날짜·식별자 꼬리
            if end < len(s) and s[end] in ".eE-:TZ":
                raise self.err("부동소수점·날짜는 지원하지 않습니다", line)
            low = token.lstrip("+-")
            if not low:
                raise self.err("정수가 아닙니다", line)
            if "_" in low:
                if low.startswith("_") or low.endswith("_") or "__" in low:
                    raise self.err("숫자 사이에만 _를 쓸 수 있습니다", line)
            else:
                pass
            if len(low) > 1 and low[0] == "0" and "_" not in low:
                raise self.err("앞 0은 허용되지 않습니다", line)
            if low.startswith("0") and len(low) > 1:
                # 0_1 같은 형태도 앞 0
                raise self.err("앞 0은 허용되지 않습니다", line)
            try:
                value = int(token.replace("_", ""))
            except ValueError:
                raise self.err("정수가 아닙니다", line)
            if value < -(2 ** 63) or value > 2 ** 63 - 1:
                raise self.err("64비트 정수 범위를 넘었습니다", line)
            return value, end
        for word, val in (("true", True), ("false", False)):
            if s.startswith(word, i):
                end = i + len(word)
                if end < len(s) and (s[end].isalnum() or s[end] == "_"):
                    raise self.err("알 수 없는 값입니다", line)
                return val, end
        raise self.err("해석할 수 없는 값입니다", line)

    def _array(self, s: str, i: int, line: int) -> tuple[list, int]:
        i += 1
        items: list[Any] = []
        kind: type | None = None
        while True:
            while i < len(s) and s[i] in " \t":
                i += 1
            if i >= len(s):
                raise self.err("배열이 끝나지 않았습니다", line)
            if s[i] == "]":
                return items, i + 1
            if s[i] == "[":
                raise self.err("중첩 배열은 지원하지 않습니다", line)
            value, i = self._value(s, i, line)
            vtype = type(value)
            if kind is None:
                kind = vtype
            elif vtype is not kind:
                raise self.err("배열 원소 타입이 섞였습니다", line)
            items.append(value)
            while i < len(s) and s[i] in " \t":
                i += 1
            if i >= len(s):
                raise self.err("배열이 끝나지 않았습니다", line)
            if s[i] == ",":
                i += 1
                continue
            if s[i] == "]":
                return items, i + 1
            raise self.err("배열 구분자가 잘못되었습니다", line)

    # ── 키 ────────────────────────────────────────────────────────
    def _key_segment(self, s: str, i: int, line: int) -> tuple[str, int]:
        if i >= len(s):
            raise self.err("키가 없습니다", line)
        if s[i] == '"':
            value, i = self._basic_string(s, i, line)
            if not value:
                raise self.err("빈 키는 허용되지 않습니다", line)
            return value, i
        if s[i] == "'":
            value, i = self._literal_string(s, i, line)
            if not value:
                raise self.err("빈 키는 허용되지 않습니다", line)
            return value, i
        j = i
        while j < len(s) and s[j] not in ".= \t]":
            j += 1
        token = s[i:j]
        if not token:
            raise self.err("키가 없습니다", line)
        if not _BARE_KEY_RE.match(token):
            raise self.err(f"지원하지 않는 키: {token[:40]}", line)
        return token, j

    def _key_path(self, s: str, i: int, line: int, end_char: str) -> list[str]:
        parts: list[str] = []
        while True:
            while i < len(s) and s[i] in " \t":
                i += 1
            key, i = self._key_segment(s, i, line)
            parts.append(key)
            while i < len(s) and s[i] in " \t":
                i += 1
            if i < len(s) and s[i] == ".":
                i += 1
                continue
            break
        if len(parts) > MAX_DEPTH:
            raise self.err("테이블 경로가 너무 깊습니다", line)
        return parts, i

    # ── 표 ────────────────────────────────────────────────────────
    def _header(self, line_text: str, line: int) -> None:
        if line_text.startswith("[["):
            raise self.err("테이블 배열은 지원하지 않습니다", line)
        parts, i = self._key_path(line_text, 1, line, "]")
        if i >= len(line_text) or line_text[i] != "]":
            raise self.err("표 헤더가 끝나지 않았습니다", line)
        i += 1
        rest = line_text[i:]
        self._check_tail(rest, line)
        path = tuple(parts)
        node = self.root
        for depth in range(1, len(path) + 1):
            sub = path[:depth]
            if sub in self.tables:
                node = self.tables[sub]
                continue
            child = node.get(path[depth - 1])
            if child is None:
                child = {}
                node[path[depth - 1]] = child
                self.tables[sub] = child
            elif not isinstance(child, dict):
                raise self.err("부모 경로가 표가 아닙니다", line)
            else:
                self.tables[sub] = child
            node = child
        if path in self.explicit:
            raise self.err("중복 표입니다", line)
        self.explicit.add(path)
        self.current = path
        self._count_key(line)

    def _check_tail(self, rest: str, line: int) -> None:
        stripped = rest.strip()
        if stripped and not stripped.startswith("#"):
            if stripped.startswith("\\"):
                raise self.err("줄 연속(\\\\)은 지원하지 않습니다", line)
            raise self.err("값 뒤에 예상하지 못한 문자열", line)

    def _keyval(self, line_text: str, line: int) -> None:
        i = 0
        while i < len(line_text) and line_text[i] in " \t":
            i += 1
        key, i = self._key_segment(line_text, i, line)
        while i < len(line_text) and line_text[i] in " \t":
            i += 1
        if i < len(line_text) and line_text[i] == ".":
            raise self.err("점 키(a.b = 1)는 지원하지 않습니다", line)
        if i >= len(line_text) or line_text[i] != "=":
            raise self.err("키 뒤에 =가 없습니다", line)
        i += 1
        while i < len(line_text) and line_text[i] in " \t":
            i += 1
        value, i = self._value(line_text, i, line)
        rest = line_text[i:]
        self._check_tail(rest, line)
        table = self.tables[self.current]
        if key in table:
            raise self.err(f"중복 키: {key}", line)
        table[key] = value
        self._count_key(line)

    # ── 줄 ────────────────────────────────────────────────────────
    def parse(self) -> dict:
        lines = self.text.split("\n")
        for idx, raw in enumerate(lines, start=1):
            stripped = raw.lstrip(" \t")
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("["):
                self._header(stripped.rstrip(" \t"), idx)
            else:
                self._keyval(raw, idx)
        return self.root


def parse(text: str, *, source: str = "<toml>") -> TomlDoc:
    if not isinstance(text, str):
        raise TomlError("텍스트가 아닙니다")
    if "\x00" in text:
        raise TomlError("NUL 바이트가 있습니다")
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    norm = unicodedata.normalize("NFC", norm)
    parser = _Parser(norm, source)
    data = parser.parse()
    return TomlDoc(data=data, source=source,
                   lines=norm.count("\n") + (1 if norm else 0),
                   sha256=__import__("hashlib").sha256(text.encode("utf-8")).hexdigest())


def parse_bytes(raw: bytes, *, source: str = "<toml>") -> TomlDoc:
    from .text import sha256_hex

    if len(raw) > MAX_BYTES:
        raise TomlError(f"파일이 너무 큽니다 ({len(raw)} > {MAX_BYTES} 바이트)")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise CfbError("CFB-E112", detail=source)
    doc = parse(text, source=source)
    return TomlDoc(data=doc.data, source=source, lines=doc.lines,
                   sha256=sha256_hex(raw))


def parse_file(path: Path, *, max_bytes: int = MAX_BYTES) -> TomlDoc:
    path = Path(path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except FileNotFoundError:
        raise CfbError("CFB-E101", detail=str(path))
    except OSError as exc:
        raise CfbError("CFB-E122", detail=f"{path}: {exc}")
    if len(raw) > max_bytes:
        raise TomlError(f"파일이 너무 큽니다 ({max_bytes} 바이트 초과)")
    return parse_bytes(raw, source=str(path))


def format_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(format_scalar(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
