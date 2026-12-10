"""Normalization with a cumulative raw-offset map (PLAN §5.3, §18.14).

Every step can change the length (markup removal, NFKC expansion, whitespace
collapse, zero-width deletion, dash/quote replacement, middle-dot→comma),
so the map is rebuilt at *each* step. Evidence spans are always reported against
the raw source so the user can open the file and find the text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_SPACES = {"\u00a0", "\u2002", "\u2003", "\u2004", "\u2005", "\u2006", "\u2007",
           "\u2008", "\u2009", "\u200a", "\u202f", "\u205f", "\u3000"}
_ZERO_WIDTH = {"\u200b", "\u200d", "\ufeff"}
_DASHES = {"\u2013", "\u2014", "\u2015", "\u223c", "\uff5e", "\u301c"}
_QUOTES = {"\u201c", "\u201d", "\u201e", "\u2018", "\u2019", "\u2032", "\u2033"}
_TAG_RE = re.compile(r"<[^>]*>")
_ENTITY_RE = re.compile(r"&(#x?[0-9a-fA-F]+|[a-zA-Z]+);")
# 사용자에게 보이지 않는 블록. 값 대조의 근거가 될 수 없으므로 먼저 지운다.
_HIDDEN_BLOCK_RE = re.compile(
    r"<!--.*?-->"
    r"|<script\b[^>]*>.*?</script\s*>"
    r"|<style\b[^>]*>.*?</style\s*>"
    r"|<template\b[^>]*>.*?</template\s*>"
    r"|<noscript\b[^>]*>.*?</noscript\s*>",
    re.IGNORECASE | re.DOTALL,
)
_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ",
             "middot": "·", "hellip": "…", "ndash": "–", "mdash": "—"}


_SPACE_NEEDED = re.compile("[\u00a0\u2000-\u200d\u202f\u205f\u3000\r\t]|  ")
_DASH_NEEDED = re.compile("[\u2013-\u2015\u223c\uff5e\u301c\u201c\u201d\u201e\u2018\u2019]")
_MIDDOT_NEEDED = re.compile("[\u00b7\u30fb\u318d]")


@dataclass
class NormText:
    text: str
    map: list[int]
    raw: str

    def span(self, start: int, end: int) -> tuple[int, int]:
        if start < 0:
            start = 0
        if end > len(self.text):
            end = len(self.text)
        if end < start:
            end = start
        return self.map[start], self.map[end]

    def raw_slice(self, start: int, end: int) -> str:
        a, b = self.span(start, end)
        return self.raw[a:b]


def _identity(text: str) -> list[int]:
    return list(range(len(text) + 1))


def _transform(text: str, mapping: list[int], fn) -> tuple[str, list[int]]:
    out: list[str] = []
    new_map: list[int] = []
    for index, char in enumerate(text):
        replacement = fn(char, index)
        if not replacement:
            continue
        for produced in replacement:
            out.append(produced)
            new_map.append(mapping[index])
    new_map.append(mapping[len(text)])
    return "".join(out), new_map


def _strip_hidden_blocks(text: str, mapping: list[int]) -> tuple[str, list[int]]:
    """`<script>`·`<style>`·주석처럼 화면에 보이지 않는 구역을 지운다.

    예전에는 태그만 벗기고 본문을 남겨 두어, 렌더된 페이지에는 없는 숫자·이름을
    소스에서 "확인"할 수 있었다(값 대조가 조용히 느슨해짐).
    """
    out: list[str] = []
    new_map: list[int] = []
    position = 0
    for match in _HIDDEN_BLOCK_RE.finditer(text):
        for index in range(position, match.start()):
            out.append(text[index])
            new_map.append(mapping[index])
        position = match.end()
    for index in range(position, len(text)):
        out.append(text[index])
        new_map.append(mapping[index])
    new_map.append(mapping[len(text)])
    return "".join(out), new_map


def _strip_tags(text: str, mapping: list[int]) -> tuple[str, list[int]]:
    out: list[str] = []
    new_map: list[int] = []
    position = 0
    for match in _TAG_RE.finditer(text):
        for index in range(position, match.start()):
            out.append(text[index])
            new_map.append(mapping[index])
        tag = match.group(0).lower()
        replacement = ""
        if tag.startswith("<br"):
            replacement = "\n"
        elif tag.startswith("<td") or tag.startswith("<th"):
            replacement = "\t"
        elif tag.startswith("<p") or tag.startswith("</p") or tag.startswith("<div"):
            replacement = "\n"
        for char in replacement:
            out.append(char)
            new_map.append(mapping[match.start()])
        position = match.end()
    for index in range(position, len(text)):
        out.append(text[index])
        new_map.append(mapping[index])
    new_map.append(mapping[len(text)])
    return "".join(out), new_map


def _restore_entities(text: str, mapping: list[int]) -> tuple[str, list[int]]:
    out: list[str] = []
    new_map: list[int] = []
    position = 0
    for match in _ENTITY_RE.finditer(text):
        for index in range(position, match.start()):
            out.append(text[index])
            new_map.append(mapping[index])
        name = match.group(1)
        replacement = _ENTITIES.get(name)
        if replacement is None and name.startswith("#"):
            try:
                code = int(name[2:], 16) if name[1:2] in ("x", "X") else int(name[1:])
                replacement = chr(code)
            except (ValueError, OverflowError):
                replacement = match.group(0)
        if replacement is None:
            replacement = match.group(0)
        for char in replacement:
            out.append(char)
            new_map.append(mapping[match.start()])
        position = match.end()
    for index in range(position, len(text)):
        out.append(text[index])
        new_map.append(mapping[index])
    new_map.append(mapping[len(text)])
    return "".join(out), new_map


def normalize(raw: str, source_format: str = "text") -> NormText:
    text = raw
    mapping = _identity(text)
    if source_format in ("html", "htm"):
        text, mapping = _strip_hidden_blocks(text, mapping)
        text, mapping = _strip_tags(text, mapping)
        text, mapping = _restore_entities(text, mapping)
    elif source_format in ("markdown", "md"):
        text, mapping = _restore_entities(text, mapping)

    def nfkc(char, index):
        return unicodedata.normalize("NFKC", char)

    if not unicodedata.is_normalized("NFKC", text):
        text, mapping = _transform(text, mapping, nfkc)

    last_space = False

    def space(char, index):
        nonlocal last_space
        if char in _ZERO_WIDTH:
            return ""
        if char in _SPACES:
            char = " "
        if char == "\r":
            char = " "
        if char == "\n":
            last_space = True
            return "\n"
        if char == " ":
            if last_space:
                return ""
            last_space = True
            return " "
        last_space = False
        return char

    if _SPACE_NEEDED.search(text):
        text, mapping = _transform(text, mapping, space)

    def dashes(char, index):
        if char in _DASHES:
            return "-"
        if char in _QUOTES:
            return '"' if char in "\u201c\u201d\u201e" else "'"
        return char

    if _DASH_NEEDED.search(text):
        text, mapping = _transform(text, mapping, dashes)

    def middle_dot(char, index):
        if char in ("\u00b7", "\u30fb", "\u318d") and 0 < index < len(text) - 1:
            if text[index - 1].isdigit() and text[index + 1].isdigit():
                return ","
        return char

    if _MIDDOT_NEEDED.search(text):
        text, mapping = _transform(text, mapping, middle_dot)
    return NormText(text=text, map=mapping, raw=raw)


def normalize_for_match(value) -> str:
    """Normalization applied to BOTH source and claim values (PLAN §18.13 M8)."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    out: list[str] = []
    last_space = False
    for char in text:
        if char in _ZERO_WIDTH:
            continue
        if char in _SPACES or char in ("\r", "\t", "\n"):
            char = " "
        if char in _DASHES:
            char = "-"
        if char in _QUOTES:
            char = '"' if char in "\u201c\u201d\u201e" else "'"
        if char in ("\u00b7", "\u30fb", "\u318d"):
            char = "·"
        if char == " ":
            if last_space:
                continue
            last_space = True
        else:
            last_space = False
        if char.isascii() and char.isalpha():
            char = char.lower()
        out.append(char)
    return "".join(out).strip()


def collapse_spaces(value: str) -> str:
    return re.sub(r"\s+", "", value)


def window(text: str, start: int, end: int, radius: int = 12) -> str:
    return text[max(0, start - radius): min(len(text), end + radius)]
