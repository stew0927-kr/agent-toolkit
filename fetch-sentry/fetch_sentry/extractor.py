"""읽기·디코딩·HTML 파서·JSON-LD·meta·표/목록·셀렉터·정규식·값 정규화·앵커·`--url` fetch.

`models`·`policy`만 import한다(`ledger`·`cli`·`detector` 금지, §1.2).
"""
from __future__ import annotations

import csv
import hashlib
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import policy as P
from .models import (
    DEFAULT_UA, HARD, Anchors, Contract, ContractError, Dom, ExtractResult, FieldSpec,
    FieldValue, InputError, Item, Kind, Method, NetworkError, Node, RawDoc, sha256_hex,
)

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
         "meta", "param", "source", "track", "wbr"}
_SCOPE_TAGS = {"ul", "ol", "table", "dl", "select", "div", "#document"}
_AUTO_CLOSE = {
    "li": {"li"},
    "p": {"p"},
    "tr": {"tr"},
    "td": {"td", "th"},
    "th": {"td", "th"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "option": {"option"},
}
_BLOCK_TAGS = {"address", "article", "aside", "blockquote", "div", "dl", "fieldset",
               "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
               "main", "nav", "ol", "p", "pre", "section", "table", "ul"}
_SKIP_TEXT = {"script", "style", "template", "noscript", "svg", "math"}
RE_KO_UNIT = re.compile(r"(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>조|억|만|천)")
RE_CUR_SYM = re.compile(r"(?P<sym>[₩￦$€¥£])")
RE_CUR_CODE = re.compile(r"\b(?P<code>KRW|USD|EUR|JPY|CNY|GBP)\b", re.I)
RE_RANGE = re.compile(r"\d[\d,.]*\s*(?:~|-|부터|to)\s*\d[\d,.]*")
RE_INT = re.compile(r"^-?\d+$")
RE_FLOAT = re.compile(r"^-?\d+(?:\.\d+)?$")
RE_PERCENT = re.compile(r"^(-?\d+(?:\.\d+)?)\s*%$")
RE_URL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
RE_ISO = re.compile(r"(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})")
RE_KO_DATE = re.compile(r"(?P<y>\d{4})년\s*(?P<m>\d{1,2})월\s*(?P<d>\d{1,2})일")
RE_MD = re.compile(r"(?<!\d)(?P<m>\d{1,2})[/.](?P<d>\d{1,2})(?!\d)")
RE_TIME = re.compile(r"(?P<H>[01]?\d|2[0-3]):(?P<M>[0-5]\d)")
RE_DDAY = re.compile(r"[Dd]\s*([+-])\s*(\d{1,3})")
RE_RELATIVE = re.compile(r"(어제|오늘|내일|\d+\s*일\s*(전|후)|yesterday|tomorrow)", re.I)
RE_DIGITS = re.compile(r"\d+")

_UNIT_FACTOR = {"조": 10 ** 12, "억": 10 ** 8, "만": 10 ** 4, "천": 10 ** 3}
_CUR_SYMBOLS = {"₩": "KRW", "￦": "KRW", "$": "USD", "€": "EUR", "¥": "JPY", "£": "GBP"}
_FREE_WORDS = ("무료", "free", "0원", "0 원", "공짜")


# ---------------------------------------------------------------------------
# 경로 봉인 (§6.1·§12.3)
# ---------------------------------------------------------------------------
def _is_reparse(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
        st = path.stat()
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    flag = getattr(__import__("stat"), "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & flag)


def head_is_reparse(path: Path) -> bool:
    current = Path(path)
    for _ in range(64):
        if _is_reparse(current):
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent
    return False


def _bad_component(name: str) -> bool:
    if name in ("", ".", ".."):
        return True
    if name != name.rstrip(" .") and os.name == "nt":
        return True
    base = name.split(".")[0].upper()
    if base in {"CON", "PRN", "AUX", "NUL"} or re.match(r"^(COM|LPT)[1-9]$", base):
        return os.name == "nt"
    return False


def sealed_path(raw: str | Path, root: Path, *, allow_outside: bool, what: str = "input",
                must_exist: bool = True) -> Path:
    """`root` 안으로 봉인된 절대경로를 돌려준다. 위반은 `InputError`."""
    text = str(raw)
    if not text:
        raise InputError(f"{what} path is empty", code="FS-S001")
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise InputError(f"{what} path contains control characters", code="FS-S005")
    if os.name == "nt":
        if text.startswith("\\\\?\\") or text.startswith("\\\\.\\"):
            raise InputError("extended-length paths are not accepted", code="FS-S005")
        if re.match(r"^[A-Za-z]:[^\\/]", text):
            raise InputError("drive-relative paths are not accepted", code="FS-S005")
    candidate = Path(os.path.expanduser(text))
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    if os.name == "nt":
        parts = candidate.parts[1:] if candidate.is_absolute() else candidate.parts
        for part in parts:
            if _bad_component(part):
                raise InputError(f"{what} path component {part!r} is not allowed",
                                 code="FS-S005")
    if must_exist and _is_reparse(candidate):
        raise InputError(f"{what} is a symlink/junction", code="FS-S006",
                         hint="only regular files")
    resolved = Path(os.path.realpath(str(candidate)))
    root_resolved = Path(os.path.realpath(str(Path(root))))
    if not allow_outside:
        try:
            common = os.path.commonpath([os.path.normcase(str(resolved)),
                                         os.path.normcase(str(root_resolved))])
        except ValueError as exc:
            raise InputError(f"{what} is on a different drive than --root",
                             code="FS-S005") from exc
        if common != os.path.normcase(str(root_resolved)):
            raise InputError(f"{what} is outside --root", code="FS-S005",
                             hint="use --root or --allow-outside-root")
    if must_exist:
        if not resolved.exists():
            raise InputError(f"{what} not found: {resolved}", code="FS-S001")
        if _is_reparse(resolved):
            raise InputError(f"{what} is a symlink/junction", code="FS-S006",
                             hint="only regular files")
        if resolved.is_dir():
            raise InputError(f"{what} is a directory", code="FS-S001")
        mode = resolved.stat().st_mode
        if not os.path.isfile(resolved) or not (mode & 0o170000) == 0o100000:
            raise InputError(f"{what} is not a regular file", code="FS-S006")
    return resolved


def resolve_input(path: Path | str, root: Path, *, allow_outside: bool = False) -> Path:
    return sealed_path(path, root, allow_outside=allow_outside, what="input")


def read_local_file(path: Path | str, *, limits: Mapping[str, Any] | None = None,
                    expect_sha256: str | None = None,
                    root: Path | None = None,
                    allow_outside: bool = False) -> RawDoc:
    """로컬 파일을 상한까지 읽어 `RawDoc`으로 만든다(네트워크 0)."""
    limits = dict(limits or {})
    max_bytes = int(limits.get("max_bytes", 8 * 1024 * 1024))
    resolved = path if isinstance(path, Path) and path.is_absolute() else Path(path)
    if root is not None and not resolved.is_absolute():
        resolved = Path(root) / resolved
    if not resolved.exists():
        raise InputError(f"input not found: {resolved}", code="FS-S001")
    if resolved.is_dir():
        raise InputError(f"input is a directory: {resolved}", code="FS-S001")
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise InputError(f"cannot stat input: {exc}", code="FS-S001") from exc
    with open(resolved, "rb") as handle:
        body = handle.read(min(size, max_bytes) + 1)
    truncated = len(body) > max_bytes
    if truncated:
        body = body[:max_bytes]
    digest = hashlib.sha256(body).hexdigest()
    suffix = resolved.suffix.lower().lstrip(".")
    content_type = {"json": "application/json", "csv": "text/csv",
                    "tsv": "text/tab-separated-values", "html": "text/html",
                    "htm": "text/html", "xml": "application/xml"}.get(suffix)
    warnings: tuple[str, ...] = ()
    if expect_sha256 and expect_sha256.lower() != digest:
        warnings = ("expect_sha_mismatch",)
    return RawDoc(body=body, sha256=digest, mode="file" if suffix else "html",
                  source=resolved.name, status=None, content_type=content_type,
                  bytes_raw=len(body), bytes_body=len(body), truncated=truncated,
                  warnings=warnings)


# ---------------------------------------------------------------------------
# 디코딩·정규화 (§6.2)
# ---------------------------------------------------------------------------
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u2060\ufeff]")


def normalize_text(text: str) -> str:
    """NFC → 개행 정리 → zero-width 제거 → 공백 접기 → trim(대소문자·엔터티는 건드리지 않는다)."""
    if not text:
        return ""
    value = unicodedata.normalize("NFC", text)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace("\f", "\n").replace("\v", "\n")
    value = _ZERO_WIDTH.sub("", value)
    value = value.replace("\u00a0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _bom_encoding(body: bytes) -> tuple[str, bytes] | None:
    if body.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", body[3:]
    if body.startswith(b"\xff\xfe\x00\x00"):
        return "utf-32-le", body[4:]
    if body.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32-be", body[4:]
    if body.startswith(b"\xff\xfe"):
        return "utf-16-le", body[2:]
    if body.startswith(b"\xfe\xff"):
        return "utf-16-be", body[2:]
    return None


def _charset_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    match = re.search(r"charset\s*=\s*\"?([A-Za-z0-9_.:-]+)", content_type, re.I)
    return match.group(1).lower() if match else None


def _charset_from_meta(body: bytes) -> str | None:
    head = body[:4096].decode("ascii", "ignore")
    match = re.search(r"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9_.:-]+)", head, re.I)
    return match.group(1).lower() if match else None


def decode_body(body: bytes, content_type: str | None = None, *,
                allow_cp949: bool = False) -> tuple[str, str, tuple[str, ...]]:
    """BOM → Content-Type → `<meta charset>` → UTF-8 → (허용 시) cp949."""
    warnings: list[str] = []
    bom = _bom_encoding(body)
    if bom is not None:
        encoding, payload = bom
        try:
            return payload.decode(encoding), encoding, tuple(warnings)
        except UnicodeDecodeError as exc:
            raise InputError(f"cannot decode body as {encoding}", code="FS-S003") from exc
    for candidate in (_charset_from_content_type(content_type),
                      _charset_from_meta(body)):
        if not candidate:
            continue
        if candidate in ("cp949", "euc-kr", "euckr") and not allow_cp949:
            continue
        try:
            text = body.decode(candidate)
            if candidate in ("cp949", "euc-kr", "euckr"):
                warnings.append("cp949")
            return text, candidate, tuple(warnings)
        except (UnicodeDecodeError, LookupError):
            continue
    try:
        return body.decode("utf-8"), "utf-8", tuple(warnings)
    except UnicodeDecodeError:
        pass
    if allow_cp949:
        try:
            warnings.append("cp949")
            return body.decode("cp949"), "cp949", tuple(warnings)
        except UnicodeDecodeError as exc:
            raise InputError("cannot decode body (utf-8/cp949)", code="FS-S003",
                             hint="check the file encoding") from exc
    raise InputError("cannot decode body as utf-8", code="FS-S003",
                     hint="use --allow-cp949 for legacy Korean pages")


# ---------------------------------------------------------------------------
# HTML 파서 (§6.3)
# ---------------------------------------------------------------------------
@dataclass
class _RawNode:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[int] = field(default_factory=list)
    parent: int | None = None
    depth: int = 0
    start: int = 0
    text_parts: list[str] = field(default_factory=list)


class _DomBuilder(HTMLParser):
    def __init__(self, limits: Mapping[str, Any]):
        super().__init__(convert_charrefs=True)
        self.limits = limits
        self.max_tags = int(limits.get("max_tags", 200000))
        self.max_depth = int(limits.get("max_depth", 200))
        self.max_text = int(limits.get("max_text_node", 1000000))
        self.nodes: list[_RawNode] = [_RawNode(tag="#document", depth=0)]
        self.stack: list[int] = [0]
        self.text_nodes: list[tuple[int, str]] = []
        self.title_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.jsonld_raw: list[str] = []
        self.tag_count = 0
        self.depth_seen = 0
        self.truncated = False
        self.warnings: list[str] = []
        self._skip_depth = 0
        self._script_buf: list[str] | None = None
        self._in_title = False
        self._saw_noscript = False

    # -- helpers ---------------------------------------------------------
    def _current(self) -> int:
        return self.stack[-1]

    def _add(self, node: _RawNode) -> int:
        index = len(self.nodes)
        self.nodes.append(node)
        self.nodes[self._current()].children.append(index)
        return index

    def _open_tags(self) -> list[str]:
        return [self.nodes[i].tag for i in self.stack]

    def _auto_close(self, tag: str) -> None:
        targets = _AUTO_CLOSE.get(tag)
        if not targets:
            return
        if tag == "p":
            targets = {"p"}
        for i in range(len(self.stack) - 1, 0, -1):
            current = self.nodes[self.stack[i]].tag
            if current in targets:
                del self.stack[i:]
                return
            if current in _SCOPE_TAGS:
                return

    def _close_p_for_block(self, tag: str) -> None:
        if tag not in _BLOCK_TAGS:
            return
        for i in range(len(self.stack) - 1, 0, -1):
            current = self.nodes[self.stack[i]].tag
            if current == "p":
                del self.stack[i:]
                return
            if current in _SCOPE_TAGS and current != "div":
                return

    # -- HTMLParser hooks ------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skip_depth:
            if tag not in _VOID:
                self._skip_depth += 1
            return
        if tag == "tr" and self.nodes[self._current()].tag == "table":
            tbody = _RawNode(tag="tbody", parent=self._current(),
                             depth=self.nodes[self._current()].depth + 1,
                             start=self.nodes[self._current()].start)
            index = self._add(tbody)
            self.stack.append(index)
        self._close_p_for_block(tag)
        self._auto_close(tag)
        if self.tag_count >= self.max_tags:
            self.truncated = True
            self.warnings.append("tags_capped")
            return
        attribute_map: dict[str, str] = {}
        for name, value in attrs:
            attribute_map[name.lower()] = value if value is not None else ""
        if tag == "meta":
            self._record_meta(attribute_map)
        if tag == "script":
            self._script_buf = [] if "ld+json" in attribute_map.get("type", "").lower() else None
        if tag == "noscript":
            self._saw_noscript = True
        if tag == "title":
            self._in_title = True
            self.title_parts = []
        depth = self.nodes[self._current()].depth + 1
        if depth > self.max_depth:
            self.warnings.append("depth_capped")
            self.truncated = True
            self._skip_depth = 1
            return
        if tag == "template":
            self._skip_depth = 1
            return
        node = _RawNode(tag=tag, attrs=attribute_map, parent=self._current(),
                        depth=depth, start=self._pos())
        index = self._add(node)
        self.tag_count += 1
        self.depth_seen = max(self.depth_seen, depth)
        if tag == "noscript":
            self._skip_depth = 1
            return
        if tag not in _VOID:
            self.stack.append(index)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID and self.stack and not self._skip_depth:
            if len(self.stack) > 1:
                self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._script_buf is not None:
            text = "".join(self._script_buf).strip()
            if text:
                self.jsonld_raw.append(text)
            self._script_buf = None
        for i in range(len(self.stack) - 1, 0, -1):
            if self.nodes[self.stack[i]].tag == tag:
                del self.stack[i:]
                return
        # 짝 없는 종료 태그는 무시(브라우저 유사)

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._script_buf is not None:
            self._script_buf.append(data)
            return
        open_tags = self._open_tags()
        if any(t in _SKIP_TEXT for t in open_tags):
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        text = normalize_text(data)
        if not text:
            return
        if len(text) > self.max_text:
            text = text[: self.max_text]
            self.warnings.append("text_node_truncated")
        index = self._add(_RawNode(tag="#text", parent=self._current(),
                                   depth=self.nodes[self._current()].depth + 1,
                                   start=self._pos()))
        self.nodes[index].text_parts.append(text)
        self.nodes[self._current()].text_parts.append(text)
        self.text_nodes.append((index, text))

    def handle_comment(self, data: str) -> None:
        return

    def _pos(self) -> int:
        try:
            line, col = self.getpos()
        except Exception:                                    # pragma: no cover
            return 0
        return line * 100000 + col

    def _record_meta(self, attrs: Mapping[str, str]) -> None:
        key = attrs.get("property") or attrs.get("name") or attrs.get("http-equiv")
        content = attrs.get("content", "")
        if attrs.get("http-equiv", "").lower() == "refresh":
            self.meta.setdefault("refresh", content)
        if attrs.get("charset"):
            self.meta.setdefault("charset", attrs["charset"])
        if key:
            lowered = key.strip().lower()
            if lowered not in self.meta:
                self.meta[lowered] = content


def parse_html(text: str, *, limits: Mapping[str, Any] | None = None,
               kind: Kind | str = Kind.HTML_LIST) -> Dom:
    limits = dict(limits or {})
    builder = _DomBuilder(limits)
    try:
        builder.feed(text)
        builder.close()
    except Exception:                                        # pragma: no cover
        builder.warnings.append("html_parse_error")
    jsonld: list[Mapping[str, Any]] = []
    warnings = list(builder.warnings)
    for chunk in builder.jsonld_raw:
        try:
            payload = json.loads(chunk)
        except json.JSONDecodeError:
            warnings.append("jsonld_invalid")
            continue
        if isinstance(payload, Mapping):
            jsonld.append(payload)
        elif isinstance(payload, list):
            for entry in payload:
                if isinstance(entry, Mapping):
                    jsonld.append(entry)
        else:
            warnings.append("jsonld_invalid")
    nodes = tuple(
        Node(tag=raw.tag, attrs=dict(raw.attrs), text=" ".join(raw.text_parts),
             children=tuple(raw.children), parent=raw.parent, depth=raw.depth,
             start=raw.start)
        for raw in builder.nodes
    )
    title = normalize_text(" ".join(builder.title_parts)) or None
    return Dom(nodes=nodes, text_nodes=tuple(builder.text_nodes), title=title,
               meta=dict(builder.meta), jsonld=tuple(jsonld),
               tag_count=builder.tag_count, max_depth=builder.depth_seen,
               truncated=builder.truncated, warnings=tuple(warnings))


def document_text(dom: Dom, *, max_chars: int | None = None) -> str:
    parts: list[str] = []
    total = 0
    for _, text in dom.text_nodes:
        parts.append(text)
        total += len(text) + 1
        if max_chars is not None and total >= max_chars:
            break
    joined = " ".join(parts)
    return joined[:max_chars] if max_chars is not None else joined


def text_of(dom: Dom, index: int, *, limit: int | None = None) -> str:
    parts: list[str] = []
    stack = [index]
    seen = 0
    while stack:
        current = stack.pop()
        node = dom.nodes[current]
        if node.tag == "#text":
            parts.append(node.text)
        else:
            stack.extend(reversed(node.children))
        seen += 1
        if seen > 200000:                                    # pragma: no cover
            break
    value = normalize_text(" ".join(parts))
    if limit is not None:
        value = value[:limit]
    return value


def own_text(dom: Dom, index: int) -> str:
    node = dom.nodes[index]
    return normalize_text(node.text)


def iter_descendants(dom: Dom, index: int) -> Iterable[int]:
    stack = [index]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(dom.nodes[current].children))


def ancestors(dom: Dom, index: int) -> Iterable[int]:
    parent = dom.nodes[index].parent
    while parent is not None:
        yield parent
        parent = dom.nodes[parent].parent


# ---------------------------------------------------------------------------
# 셀렉터 매칭 (§6.4)
# ---------------------------------------------------------------------------
def _class_tokens(node: Node) -> set[str]:
    raw = node.attrs.get("class", "")
    return {token for token in raw.split() if token}


def _match_step(node: Node, tag: str | None, classes: tuple[str, ...],
                ident: str | None,
                attrs: tuple[tuple[str, str | None, str | None], ...]) -> bool:
    if node.tag == "#text":
        return False
    if tag is not None and tag != "*" and node.tag != tag:
        return False
    if classes:
        tokens = _class_tokens(node)
        for name in classes:
            if name not in tokens:
                return False
    if ident is not None and node.attrs.get("id") != ident:
        return False
    for name, op, value in attrs:
        if name not in node.attrs:
            return False
        if op is None:
            continue
        actual = node.attrs.get(name, "")
        if op == "=" and actual != value:
            return False
        if op == "^=" and not actual.startswith(value or ""):
            return False
        if op == "$=" and not actual.endswith(value or ""):
            return False
        if op == "*=" and (value or "") not in actual:
            return False
    return True


def _subtree_indices(dom: Dom, start: int) -> list[int]:
    return sorted(iter_descendants(dom, start))


def match_selector(dom: Dom, selector: str, start: int | None = None) -> list[int]:
    """셀렉터 부분집합을 문서 순서로 평가한다(§6.4)."""
    steps = P.parse_selector(selector)
    scope = _subtree_indices(dom, start) if start is not None else list(range(len(dom.nodes)))
    first_tag, first_classes, first_id, first_attrs = P.parse_step(steps[0][1])
    current = [i for i in scope
               if _match_step(dom.nodes[i], first_tag, first_classes, first_id, first_attrs)]
    for combining, step in steps[1:]:
        tag, classes, ident, attrs = P.parse_step(step)
        current_set = set(current)
        nxt: list[int] = []
        for i in scope:
            node = dom.nodes[i]
            if not _match_step(node, tag, classes, ident, attrs):
                continue
            if combining == ">":
                if node.parent is not None and node.parent in current_set:
                    nxt.append(i)
            else:
                if any(a in current_set for a in ancestors(dom, i)):
                    nxt.append(i)
        current = nxt
        if not current:
            break
    return current


def table_rows(dom: Dom, contract: Contract) -> list[int]:
    selector = contract.item_anchor or "tr"
    rows = match_selector(dom, selector)
    if rows:
        return rows
    return match_selector(dom, "tr")


# ---------------------------------------------------------------------------
# JSON·CSV (§6.5)
# ---------------------------------------------------------------------------
def parse_json(text: str | bytes, *, limits: Mapping[str, Any] | None = None) -> Any:
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(f"input JSON error: {exc.msg}", code="FS-C008",
                            where=f"line {exc.lineno}, col {exc.colno}") from exc


def json_records(obj: Any, contract: Contract) -> list[Any]:
    if isinstance(obj, list):
        return list(obj)
    if not isinstance(obj, Mapping):
        return [obj]
    if contract.item_path:
        current: Any = obj
        for part in contract.item_path.split("."):
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$", part)
            if not match or not isinstance(current, Mapping):
                return [obj]
            current = current.get(match.group(1))
            if match.group(2) is not None:
                index = int(match.group(2))
                if isinstance(current, list) and index < len(current):
                    current = current[index]
                else:
                    return [obj]
        if isinstance(current, list):
            return list(current)
        return [current] if current is not None else []
    for key in ("items", "data", "results"):
        value = obj.get(key)
        if isinstance(value, list):
            return list(value)
    return [obj]


def parse_csv(text: str, contract: Contract) -> tuple[list[dict[str, str]], tuple[str, ...]]:
    table = dict(contract.table or {})
    delimiter = table.get("delimiter") or ","
    skip_rows = int(table.get("skip_rows", 0))
    header_row = int(table.get("header_row", 0))
    reader = csv.reader(io.StringIO(text), delimiter=str(delimiter))
    rows = [row for row in reader]
    if not rows:
        return [], ()
    rows = rows[skip_rows:]
    if not rows:
        return [], ()
    headers = [normalize_text(cell) for cell in rows[header_row]]
    mapping = _header_mapping(headers, contract)
    if mapping is None:
        raise ContractError("no CSV column matches a contract field", code="FS-C004",
                            where="$.table.header_map", hint="add header_map entries")
    header_map, warnings = mapping
    out: list[dict[str, str]] = []
    for row in rows[header_row + 1:]:
        if not any(cell.strip() for cell in row):
            continue
        record: dict[str, str] = {}
        for index, field_name in header_map.items():
            if index < len(row):
                record[field_name] = row[index]
        out.append(record)
    return out, tuple(warnings)


def _normalize_header(text: str) -> str:
    return re.sub(r"[\s_-]+", "", normalize_text(text)).lower()


def _header_mapping(headers: Sequence[str], contract: Contract
                    ) -> tuple[dict[int, str], list[str]] | None:
    table = dict(contract.table or {})
    explicit = dict(table.get("header_map") or {})
    warnings: list[str] = []
    mapping: dict[int, str] = {}
    used: set[str] = set()
    normalized_fields = {_normalize_header(name): name for name in contract.fields}
    for index, header in enumerate(headers):
        text = normalize_text(header)
        if not text:
            continue
        target = None
        if text in explicit:
            target = explicit[text]
        elif text in contract.fields:
            target = text
        else:
            target = normalized_fields.get(_normalize_header(text))
        if target and target in contract.fields and target not in used:
            mapping[index] = target
            used.add(target)
        elif target is None:
            warnings.append(f"unmapped_column:{text}")
    if not mapping:
        return None
    return mapping, warnings


# ---------------------------------------------------------------------------
# JSON-LD (§6.6)
# ---------------------------------------------------------------------------
_CANDIDATE_TYPES = {"product", "offer", "individualproduct", "productgroup",
                    "aggregateoffer"}


def _types(node: Mapping[str, Any]) -> set[str]:
    raw = node.get("@type")
    if isinstance(raw, str):
        return {raw.lower()}
    if isinstance(raw, list):
        return {str(v).lower() for v in raw if isinstance(v, str)}
    return set()


def flatten_jsonld(dom: Dom) -> tuple[list[Mapping[str, Any]], list[str]]:
    warnings: list[str] = []
    out: list[Mapping[str, Any]] = []
    stack: list[Any] = list(dom.jsonld)
    guard = 0
    while stack:
        node = stack.pop(0)
        guard += 1
        if guard > 5000:                                     # pragma: no cover
            break
        if isinstance(node, list):
            stack = list(node) + stack
            continue
        if not isinstance(node, Mapping):
            continue
        if "@graph" in node and isinstance(node["@graph"], list):
            stack = list(node["@graph"]) + stack
            continue
        out.append(node)
    return out, warnings


def jsonld_records(dom: Dom, contract: Contract) -> tuple[list[Mapping[str, Any]], list[str]]:
    flat, warnings = flatten_jsonld(dom)
    records: list[Mapping[str, Any]] = []
    names = {f.name for f in contract.fields.values()}
    for node in flat:
        types = _types(node)
        if "itemlist" in types:
            elements = node.get("itemListElement")
            if isinstance(elements, list):
                for element in elements:
                    if isinstance(element, Mapping):
                        item = element.get("item")
                        records.append(item if isinstance(item, Mapping) else element)
                    elif isinstance(element, str):
                        records.append({"url": element})
                continue
        if types & _CANDIDATE_TYPES:
            records.append(node)
            continue
        if "offers" in node and isinstance(node.get("offers"), (Mapping, list)):
            records.append(node)
            continue
        if not types and (set(node) & names):
            records.append(node)
    if not records:
        return [], warnings
    if len(records) == 1 and isinstance(records[0].get("offers"), list):
        warnings.append("offers_multiple")
    for record in records:
        offers = record.get("offers") if isinstance(record, Mapping) else None
        if isinstance(offers, Mapping) and "price" not in offers and "lowPrice" in offers:
            warnings.append("aggregate_offer")
    return records, warnings


def _jsonld_get(record: Any, path: str) -> Any:
    current: Any = record
    for part in path.split("."):
        match = re.match(r"^([A-Za-z_@][A-Za-z0-9_@]*)(?:\[(\d+)\])?$", part)
        if not match:
            return None
        key, index = match.group(1), match.group(2)
        if isinstance(current, Mapping):
            if key in current:
                current = current[key]
            elif key == "offers":
                return None
            else:
                current = _bfs_lookup(current, key)
        elif isinstance(current, list):
            if index is not None:
                idx = int(index)
                current = current[idx] if idx < len(current) else None
            else:
                current = [entry.get(key) for entry in current if isinstance(entry, Mapping)]
        else:
            return None
        if index is not None and isinstance(current, list):
            idx = int(index)
            current = current[idx] if idx < len(current) else None
    if isinstance(current, list):
        current = current[0] if current else None
    if isinstance(current, Mapping):
        if "@value" in current:
            return current["@value"]
        if "@id" in current:
            return current["@id"]
    return current


def _bfs_lookup(node: Mapping[str, Any], key: str, max_depth: int = 3) -> Any:
    frontier: list[tuple[Any, int]] = [(node, 0)]
    while frontier:
        current, depth = frontier.pop(0)
        if depth >= max_depth:
            continue
        if isinstance(current, Mapping):
            if key in current:
                return current[key]
            for value in current.values():
                if isinstance(value, (Mapping, list)):
                    frontier.append((value, depth + 1))
        elif isinstance(current, list):
            for value in current:
                if isinstance(value, (Mapping, list)):
                    frontier.append((value, depth + 1))
    return None


def _jsonld_offer_price(record: Mapping[str, Any], path: str) -> tuple[Any, list[str]]:
    warnings: list[str] = []
    offers = record.get("offers") if isinstance(record, Mapping) else None
    if isinstance(offers, list) and offers:
        warnings.append("offers_multiple")
    if path == "offers.price" and isinstance(offers, Mapping):
        if "price" not in offers and "lowPrice" in offers:
            warnings.append("aggregate_offer")
            return offers.get("lowPrice"), warnings
    return _jsonld_get(record, path), warnings


# ---------------------------------------------------------------------------
# meta (§6.7)
# ---------------------------------------------------------------------------
def extract_meta(dom: Dom) -> Mapping[str, str]:
    return dom.meta


def _meta_value(dom: Dom, spec: FieldSpec) -> tuple[str | None, str | None]:
    keys: list[str] = []
    if spec.meta_key:
        base = spec.meta_key.lower()
        keys.append(base)
        if ":" not in base:
            keys.extend([f"og:{base}", f"product:{base}"])
    name = spec.name
    keys.extend([f"og:{name}", f"product:{name}", name])
    if name == "price":
        keys.extend(["og:price:amount", "product:price:amount"])
    for key in keys:
        if key in dom.meta:
            value = dom.meta[key]
            if value:
                return value, f"meta:{key}"
    if spec.meta_key and ":" not in spec.meta_key:
        nodes = match_selector(dom, f"[itemprop={spec.meta_key}]")
        for index in nodes:
            node = dom.nodes[index]
            if "content" in node.attrs and node.attrs["content"]:
                return node.attrs["content"], f"itemprop:{spec.meta_key}"
            text = text_of(dom, index)
            if text:
                return text, f"itemprop:{spec.meta_key}"
    return None, None


# ---------------------------------------------------------------------------
# 정규식 (§6.8)
# ---------------------------------------------------------------------------
class RegexBudget:
    """호출 사이에만 초과를 알 수 있다(단일 호출은 중단 불가 — §12.5)."""

    def __init__(self, budget_ms: int = 2000):
        self.budget_ms = float(budget_ms)
        self.spent_ms = 0.0
        self.exhausted = False
        self._lock = threading.Lock()

    def spend(self, started: float) -> float:
        elapsed = (time.perf_counter() - started) * 1000.0
        with self._lock:
            self.spent_ms += elapsed
            if self.spent_ms > self.budget_ms:
                self.exhausted = True
        return elapsed


def apply_regex(pattern: str, text: str, *, group: str | int = "v", flags: str = "",
                budget: RegexBudget | None = None, limit: int = 4096,
                where: str = "$.fields") -> tuple[str | None, list[str]]:
    warnings: list[str] = []
    budget = budget or RegexBudget()
    if budget.exhausted:
        return None, ["regex_budget"]
    sliced = text[:limit]
    if len(text) > limit:
        warnings.append("regex_input_sliced")
    compiled = P.compile_checked(pattern, flags, where=where)
    started = time.perf_counter()
    try:
        match = compiled.search(sliced)
    finally:
        budget.spend(started)
    if match is None:
        return None, warnings
    if compiled.groups and len(compiled.findall(sliced)) > 1:
        warnings.append("regex_multi")
    try:
        if isinstance(group, str) and group and group in (compiled.groupindex or {}):
            value = match.group(group)
        elif isinstance(group, str) and group.isdigit():
            value = match.group(int(group))
        else:
            value = match.group(0)
            if not compiled.groups:
                warnings.append("regex_no_group")
    except IndexError:
        return None, warnings
    return value, warnings


# ---------------------------------------------------------------------------
# 값 정규화 (§6.10)
# ---------------------------------------------------------------------------
def _fmt_amount(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text


def _parse_amount(text: str, style: str) -> tuple[float | None, bool]:
    seps = [c for c in text if c in ".,"]
    if style == "comma":
        return float(text.replace(",", "")), False
    if style == "dot":
        return float(text.replace(".", "")), False
    if not seps:
        return float(text), False
    if "." in text and "," in text:
        if text.rfind(".") > text.rfind(","):
            return float(text.replace(",", "")), False
        return float(text.replace(".", "").replace(",", ".")), False
    sep = seps[0]
    if len(seps) >= 2:
        if all(c == sep for c in seps):
            return float(text.replace(sep, "")), False
        head, _, tail = text.rpartition(sep)
        return float(head.replace(sep, "") + "." + tail), False
    head, _, tail = text.partition(sep)
    if len(tail) == 3:
        return float(head + tail), False
    if len(tail) in (1, 2):
        return float(head + "." + tail), sep == ","
    return float(head + tail), False


def normalize_money(raw: str, currency: str, style: str = "auto"
                    ) -> tuple[str | None, str | None, str | None]:
    """`(norm 'KRW:189000', unit, invalid)` — 규칙은 D29."""
    if raw is None:
        return None, None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, None, "empty"
    lowered = text.lower()
    if RE_RANGE.fullmatch(text.strip()):
        return None, None, "range"
    detected: str | None = None
    match = RE_CUR_CODE.search(text)
    if match:
        detected = match.group("code").upper()
    else:
        symbol = RE_CUR_SYM.search(text)
        if symbol:
            detected = _CUR_SYMBOLS.get(symbol.group("sym"))
        elif "원" in text:
            detected = "KRW"
    code = detected or currency
    inferred = False
    compact = re.sub(r"\s+", "", lowered)
    if compact in ("무료", "free", "공짜", "공짜임") or re.fullmatch(r"0(?:원|krw)?", compact):
        return f"{code}:0", (detected or f"{code}(assumed)"), None
    cleaned = RE_CUR_CODE.sub(" ", text)
    cleaned = RE_CUR_SYM.sub(" ", cleaned)
    cleaned = cleaned.replace("원", " ").replace("KRW", " ")
    negative = False
    if cleaned.strip().startswith("(") and cleaned.strip().endswith(")"):
        negative = True
        cleaned = cleaned.strip()[1:-1]
    if "−" in cleaned or "-" in cleaned or "–" in cleaned:
        negative = True
        cleaned = cleaned.replace("−", " ").replace("-", " ").replace("–", " ")
    cleaned = cleaned.replace("'", "").replace("’", "").replace("\u00a0", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    total = 0.0
    found_unit = False
    for unit_match in RE_KO_UNIT.finditer(cleaned):
        amount_text = unit_match.group("num")
        try:
            amount, _ = _parse_amount(amount_text, style)
        except ValueError:
            continue
        if amount is None:
            continue
        total += amount * _UNIT_FACTOR[unit_match.group("unit")]
        found_unit = True
    rest = RE_KO_UNIT.sub(" ", cleaned)
    rest = rest.replace(" ", "")
    if rest and re.search(r"\d", rest):
        numeric = re.match(r"^[0-9.,]+$", rest)
        if not numeric:
            return None, None, "not_money"
        try:
            amount, inferred = _parse_amount(rest, style)
        except ValueError:
            return None, None, "not_money"
        total += amount
    elif not found_unit:
        return None, None, "not_money"
    if negative:
        total = -total
    base_unit = detected or f"{code}(assumed)"
    if inferred:
        unit = f"{detected or code}(sep-inferred)"
    else:
        unit = base_unit
    return f"{code}:{_fmt_amount(total)}", unit, None


def normalize_number(raw: str) -> tuple[str | None, str | None, str | None]:
    if raw is None:
        return None, None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, None, "empty"
    pct = RE_PERCENT.match(text)
    if pct:
        return f"number:{_fmt_amount(float(pct.group(1)))}", "%", None
    if re.search(r"\d\s*[kKmM]$", text):
        return None, None, "not_number"
    cleaned = text.replace(",", "")
    if RE_INT.match(cleaned) or RE_FLOAT.match(cleaned):
        return f"number:{_fmt_amount(float(cleaned))}", None, None
    return None, None, "not_number"


def normalize_date(raw: str, reference: Any = None) -> tuple[str | None, str | None, str | None]:
    import datetime as _dt
    if raw is None:
        return None, None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, None, "empty"
    if RE_RELATIVE.search(text):
        return None, None, "relative"
    ref_date = reference
    if not isinstance(ref_date, _dt.date):
        ref_date = _dt.date.today()
    day = RE_DDAY.search(text)
    if day:
        delta = int(day.group(2))
        target = ref_date - _dt.timedelta(days=delta) if day.group(1) == "-" \
            else ref_date + _dt.timedelta(days=delta)
        return target.isoformat(), None, None
    def build(y: int, m: int, d: int) -> tuple[str | None, str | None, str | None]:
        try:
            return _dt.date(y, m, d).isoformat(), None, None
        except ValueError:
            return None, None, "bad_date"
    ko = RE_KO_DATE.search(text)
    if ko:
        return build(int(ko.group("y")), int(ko.group("m")), int(ko.group("d")))
    iso = RE_ISO.search(text)
    if iso:
        value = build(int(iso.group("y")), int(iso.group("m")), int(iso.group("d")))
        if value[0] is None:
            return value
        time_match = RE_TIME.search(text[iso.end():])
        if time_match:
            return f"{value[0]}T{int(time_match.group('H')):02d}:{time_match.group('M')}", None, None
        return value
    md = RE_MD.search(text)
    if md:
        year = ref_date.year
        result = build(year, int(md.group("m")), int(md.group("d")))
        if result[0] is None:
            return result
        return result[0], f"year={year}(inferred)", None
    return None, None, "not_date"


def normalize_url(raw: str) -> tuple[str | None, str | None, str | None]:
    if raw is None:
        return None, None, "empty"
    text = normalize_text(raw)
    if not text:
        return None, None, "empty"
    text = text.rstrip(".,;:)]}")
    parts = urllib.parse.urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return None, None, "not_url"
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if ":" in netloc and netloc.endswith((":80", ":443")):
        netloc = netloc.rsplit(":", 1)[0]
    value = urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, ""))
    return f"url:{value}", None, None


_BOOL_TRUE = {"true", "yes", "y", "1", "재고있음", "사용", "예", "o"}
_BOOL_FALSE = {"false", "no", "n", "0", "품절", "미사용", "아니오", "x"}


def normalize_boolean(raw: str) -> tuple[str | None, str | None, str | None]:
    if raw is None:
        return None, None, "empty"
    text = normalize_text(raw).lower()
    if not text:
        return None, None, "empty"
    if text in _BOOL_TRUE:
        return "true", None, None
    if text in _BOOL_FALSE:
        return "false", None, None
    return None, None, "not_boolean"


def text_norm(value: str) -> str:
    return "text:" + sha256_hex(value)[:16]


# ---------------------------------------------------------------------------
# 필드 값 만들기 (§5.5·§6.9)
# ---------------------------------------------------------------------------
def build_field_value(spec: FieldSpec, raw: Any, *, method: Method,
                      max_field_bytes: int = 512, reference: Any = None,
                      rejected: list[str] | None = None) -> FieldValue:
    if raw is None:
        return FieldValue(spec.name, None, None, None, method, absent=True,
                          invalid="empty")
    if isinstance(raw, bool):
        raw = "true" if raw else "false"
    elif isinstance(raw, float):
        raw = _fmt_amount(raw) if abs(raw - round(raw)) < 1e-9 else str(raw)
    elif not isinstance(raw, str):
        raw = str(raw)
    text = normalize_text(raw)
    if not text:
        return FieldValue(spec.name, None, None, None, method, absent=True,
                          invalid="empty")
    value = text[:max_field_bytes]
    ftype = spec.type
    norm: str | None = None
    unit: str | None = None
    invalid: str | None = None
    if ftype == "money":
        norm, unit, invalid = normalize_money(value, spec.currency or "KRW",
                                              spec.decimal_style)
    elif ftype == "number":
        norm, unit, invalid = normalize_number(value)
    elif ftype == "date":
        norm, unit, invalid = normalize_date(value, reference)
    elif ftype == "url":
        norm, unit, invalid = normalize_url(value)
    elif ftype == "boolean":
        norm, unit, invalid = normalize_boolean(value)
    elif ftype == "enum":
        norm = None
        candidates = [v.lower() for v in (spec.enum_values or ())]
        if value.lower() in candidates:
            norm = f"enum:{value.lower()}"
        else:
            invalid = "not_in_enum"
    else:                                        # text·raw
        norm = text_norm(value) if ftype == "text" else "raw:" + sha256_hex(value)[:16]
        if spec.min_length is not None and len(value) < spec.min_length:
            invalid = "too_short"
        if spec.max_length is not None and len(value) > spec.max_length:
            invalid = invalid or "too_long"
    if invalid is None and spec.pattern:
        try:
            if not re.match(spec.pattern, value):
                invalid = "pattern"
        except re.error:                                     # pragma: no cover
            invalid = "pattern"
    if invalid is None and ftype in ("money", "number"):
        numeric = None
        if norm and ":" in norm:
            try:
                numeric = float(norm.split(":", 1)[1])
            except ValueError:
                numeric = None
        if numeric is not None:
            if spec.min is not None and numeric < spec.min:
                invalid = "below_min"
            if spec.max is not None and numeric > spec.max:
                invalid = "above_max"
    if invalid is None and spec.enum_values is not None and ftype != "enum":
        pass
    return FieldValue(spec.name, value, norm, unit, method, absent=False,
                      invalid=invalid)


# ---------------------------------------------------------------------------
# 앵커·해시 (§6.11)
# ---------------------------------------------------------------------------
def mask_digits(text: str) -> str:
    return RE_DIGITS.sub("#", text)


def anchor_key(node: Node, dom: Dom, text: str | None = None) -> str:
    classes = sorted(_class_tokens(node))
    base = node.tag
    if classes:
        base += "." + ".".join(classes)
    ident = node.attrs.get("id")
    if ident:
        base += "#" + ident
    body = text or normalize_text(node.text)
    return f"{base}|{sha256_hex(mask_digits(body))[:8]}"[:128]


def make_anchor_key(dom: Dom, index: int) -> str:
    node = dom.nodes[index]
    body = text_of(dom, index, limit=2000)
    classes = sorted(_class_tokens(node))
    base = node.tag + ("." + ".".join(classes) if classes else "")
    ident = node.attrs.get("id")
    if ident:
        base += "#" + ident
    return f"{base}|{sha256_hex(mask_digits(body))[:8]}"[:128]


def anchor_hash(item_keys: Sequence[str]) -> str:
    return sha256_hex("\n".join(sorted(item_keys)))


def structure_hash(items: Sequence[Item], anchors: Anchors, contract: Contract) -> str:
    payload = {
        "tags": sorted(Counter(anchors.tags).items()),
        "classes": sorted(Counter(anchors.classes).items()),
        "fields": {name: sum(1 for item in items
                             if name in item.values and not item.values[name].absent)
                   for name in contract.fields},
        "anchor": contract.item_anchor,
    }
    return sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False))


# ---------------------------------------------------------------------------
# 항목 조립
# ---------------------------------------------------------------------------
def _dedupe_keys(keys: list[str]) -> list[str]:
    seen: Counter[str] = Counter()
    out: list[str] = []
    for key in keys:
        seen[key] += 1
        out.append(key if seen[key] == 1 else f"{key}:{seen[key]}")
    return out


def _records_to_items(records: Sequence[Any], contract: Contract, *,
                      method: Method, limits: Mapping[str, Any],
                      reference: Any = None) -> tuple[list[Item], list[str], bool]:
    warnings: list[str] = []
    max_field_bytes = int(limits.get("max_field_bytes", 512))
    items: list[Item] = []
    keys: list[str] = []
    truncated_fields = False
    for record in records:
        values: dict[str, FieldValue] = {}
        for spec in contract.fields.values():
            raw = _record_value(record, spec)
            fv = build_field_value(spec, raw, method=method,
                                   max_field_bytes=max_field_bytes,
                                   reference=reference)
            if raw is not None and len(str(raw)) > max_field_bytes:
                truncated_fields = True
            values[spec.name] = fv
        required = contract.required_fields
        filled = any(not values[s.name].absent for s in required)
        if contract.kind in (Kind.HTML_SINGLE, Kind.JSON) and len(records) == 1:
            filled = any(not v.absent for v in values.values())
        if not filled:
            continue
        key = _record_key(record, values, contract)
        keys.append(key)
        items.append(Item(index=len(items), key=key, values=values,
                          anchor=None, method=method))
    keys = _dedupe_keys(keys)
    fixed: list[Item] = []
    for index, item in enumerate(items):
        fixed.append(Item(index=index, key=keys[index], values=item.values,
                          anchor=item.anchor, method=item.method))
    return fixed, warnings, truncated_fields


def _record_value(record: Any, spec: FieldSpec) -> Any:
    if isinstance(record, Mapping):
        value = None
        if spec.jsonld_path:
            value = _jsonld_get(record, spec.jsonld_path)
            if value is None and spec.jsonld_path.endswith(".price"):
                offers = record.get("offers")
                if isinstance(offers, Mapping) and "lowPrice" in offers:
                    value = offers["lowPrice"]
        if value is None and spec.name in record:
            value = record[spec.name]
        if value is None and not spec.jsonld_path:
            # §5.5: jsonld_path가 없으면 `spec.name`과 같은 이름을 **중첩 탐색**한다
            # (`Product.offers.price`를 `price` 필드가 집어야 한다, 깊이 3).
            value = _bfs_lookup(record, spec.name, max_depth=3)
        if value is None and spec.meta_key and spec.meta_key in record:
            value = record[spec.meta_key]
        if value is None:
            for key, candidate in record.items():
                if isinstance(key, str) and _normalize_header(key) == _normalize_header(
                        spec.name):
                    value = candidate
                    break
        if value is None and spec.name in ("title", "name"):
            for key in ("url", "@id", "link", "href"):
                if key in record and record[key]:
                    value = record[key]
                    break
        if value is not None and spec.type == "money":
            currency = record.get("priceCurrency") or record.get("currency")
            offers = record.get("offers")
            if not currency and isinstance(offers, Mapping):
                currency = offers.get("priceCurrency")
            if currency and isinstance(currency, str) and str(value).strip():
                return f"{currency} {value}"
        return value
    return record


def _record_key(record: Any, values: Mapping[str, FieldValue], contract: Contract) -> str:
    if contract.record_key and contract.record_key in values:
        fv = values[contract.record_key]
        if fv.norm or fv.raw:
            return (fv.norm or fv.raw or "")[:128]
    if isinstance(record, Mapping):
        for key in ("id", "sku", "url", "@id"):
            if key in record and record[key] is not None:
                return str(record[key])[:128]
        for name in ("title", "name", "제목"):
            if name in record and record[name]:
                return normalize_text(str(record[name]))[:128]
    return "item"


def _jsonld_priority(policy: Mapping[str, Any] | None) -> bool:
    if policy is None:
        return True
    return bool(P.get(policy, "extract.jsonld_items_priority", True))


def extract(raw: RawDoc, doc: Any, contract: Contract,
            limits: Mapping[str, Any] | None = None,
            policy: Mapping[str, Any] | None = None, *,
            reference: Any = None) -> ExtractResult:
    """`dom_or_records` → `ExtractResult`(jsonld → meta → selector → regex 사슬)."""
    limits = dict(limits or {})
    warnings: list[str] = list(raw.warnings)
    max_items_hard = int(limits.get("max_items", 1000))
    truncated_items = False
    truncated_fields = False
    methods: dict[str, int] = {}

    if contract.kind in (Kind.JSON, Kind.CSV):
        records = doc if isinstance(doc, list) else [doc]
        method = Method.SELECTOR if contract.kind is Kind.CSV else Method.JSONLD
        items, rec_warn, truncated_fields = _records_to_items(
            records, contract, method=method, limits=limits, reference=reference)
        warnings.extend(rec_warn)
        kind_method = "csv" if contract.kind is Kind.CSV else "json"
        anchors = Anchors(selector=kind_method, matched=len(records), filled=len(items),
                          item_keys=tuple(item.key for item in items),
                          tags=(kind_method,), classes=())
        if len(items) > contract.max_items:
            truncated_items = True
            items = items[: contract.max_items]
    elif contract.kind is Kind.TABLE:
        items, anchors, extra = _extract_table(doc, contract, limits, reference)
        warnings.extend(extra)
        if len(items) > contract.max_items:
            truncated_items = True
            items = items[: contract.max_items]
    else:
        dom: Dom = doc
        warnings.extend(dom.warnings)
        jsonld_items: list[Item] = []
        if _jsonld_priority(policy):
            records, jwarn = jsonld_records(dom, contract)
            warnings.extend(jwarn)
            if records:
                jsonld_items, _, truncated_fields = _records_to_items(
                    records, contract, method=Method.JSONLD, limits=limits,
                    reference=reference)
        if jsonld_items and (contract.kind is Kind.HTML_SINGLE
                             or len(jsonld_items) >= 1):
            items = jsonld_items
            anchors = Anchors(selector="jsonld", matched=len(jsonld_items),
                              filled=len(items), item_keys=tuple(i.key for i in items),
                              tags=("jsonld",), classes=())
            methods["_items"] = len(items)
        elif contract.kind is Kind.HTML_SINGLE:
            items, anchors, extra = _extract_single(dom, contract, limits, policy,
                                                    reference)
            warnings.extend(extra)
        else:
            items, anchors, extra, cut = _extract_list(dom, contract, limits, policy,
                                                       reference)
            warnings.extend(extra)
            truncated_items = truncated_items or cut
        if len(items) > contract.max_items:
            truncated_items = True
            items = items[: contract.max_items]
        if len(items) > max_items_hard:                      # pragma: no cover
            truncated_items = True
            items = items[:max_items_hard]

    for item in items:
        for name, value in item.values.items():
            if not value.absent:
                methods[name] = methods.get(name, 0) + 1
    methods.setdefault("_items", len(items))
    final_anchors = Anchors(
        selector=anchors.selector, matched=anchors.matched, filled=len(items),
        item_keys=tuple(item.key for item in items), tags=anchors.tags,
        classes=anchors.classes)
    return ExtractResult(
        items=tuple(items), anchors=final_anchors, methods=methods,
        structure_sha256=structure_hash(items, final_anchors, contract),
        anchor_hash=anchor_hash([item.key for item in items]),
        truncated_items=truncated_items, truncated_fields=truncated_fields,
        warnings=tuple(dict.fromkeys(warnings)))


def _resolve_dom_field(dom: Dom, spec: FieldSpec, contract: Contract, *,
                       start: int, policy: Mapping[str, Any] | None,
                       budget: RegexBudget, reference: Any,
                       max_field_bytes: int, warnings: list[str]) -> FieldValue:
    order = contract.extraction_order
    last_reason = "empty"
    for method in order:
        if method is Method.JSONLD:
            continue
        raw: Any = None
        actual = method
        if method is Method.META:
            raw, _ref = _meta_value(dom, spec)
        elif method is Method.SELECTOR:
            raw = _selector_value(dom, spec, start)
        elif method is Method.REGEX:
            if not spec.regex:
                continue
            scope_text = text_of(dom, start) if start else document_text(
                dom, max_chars=int(P.get(policy or {}, "extract.document_regex_bytes", 65536)))
            limit = int(P.get(policy or {}, "extract.item_regex_bytes", 4096)) if start \
                else int(P.get(policy or {}, "extract.document_regex_bytes", 65536))
            value, rx_warn = apply_regex(spec.regex, scope_text, group=spec.regex_group,
                                         flags=spec.regex_flags, budget=budget,
                                         limit=limit, where=f"$.fields.{spec.name}.regex")
            warnings.extend(rx_warn)
            raw = value
            actual = Method.REGEX
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            last_reason = last_reason if raw is None else "empty"
            continue
        candidate = build_field_value(spec, raw, method=actual,
                                      max_field_bytes=max_field_bytes, reference=reference)
        if candidate.absent:
            last_reason = candidate.invalid or "empty"
            continue
        if candidate.invalid and method is not Method.SELECTOR:
            last_reason = candidate.invalid
            continue
        return candidate
    default = spec.default if not spec.required else None
    if default is not None:
        candidate = build_field_value(spec, default, method=Method.NONE,
                                      max_field_bytes=max_field_bytes,
                                      reference=reference)
        return FieldValue(spec.name, candidate.raw, candidate.norm, candidate.unit,
                          Method.NONE, absent=False, invalid=candidate.invalid)
    return FieldValue(spec.name, None, None, None, Method.NONE, absent=True,
                      invalid=last_reason)


def _selector_value(dom: Dom, spec: FieldSpec, start: int | None) -> str | None:
    selectors = []
    if spec.selector:
        selectors.append(spec.selector)
    selectors.append(f"[itemprop={spec.name}]")
    selectors.append(f".{spec.name}")
    for selector in selectors:
        nodes = match_selector(dom, selector, start)
        for index in nodes:
            node = dom.nodes[index]
            if spec.attr:
                if spec.attr in node.attrs:
                    return node.attrs[spec.attr]
                continue
            text = text_of(dom, index)
            if text:
                return text
    return None


def _item_from_anchor(dom: Dom, index: int, contract: Contract, *,
                      policy: Mapping[str, Any] | None, budget: RegexBudget,
                      reference: Any, max_field_bytes: int,
                      warnings: list[str]) -> Item:
    values: dict[str, FieldValue] = {}
    for spec in contract.fields.values():
        if spec.jsonld_path or spec.meta_key:
            warning = f"jsonld_ignored_in_list:{spec.name}"
            if warning not in warnings:
                warnings.append(warning)
        values[spec.name] = _resolve_dom_field(
            dom, spec, contract, start=index, policy=policy, budget=budget,
            reference=reference, max_field_bytes=max_field_bytes, warnings=warnings)
    return Item(index=0, key=make_anchor_key(dom, index), values=values,
                anchor=f"{dom.nodes[index].tag}:nth={index}", method=Method.SELECTOR)


def _extract_list(dom: Dom, contract: Contract, limits: Mapping[str, Any],
                  policy: Mapping[str, Any] | None, reference: Any
                  ) -> tuple[list[Item], Anchors, list[str], bool]:
    warnings: list[str] = []
    budget = RegexBudget(int(P.get(policy or {}, "limits.regex_budget_ms", 2000)))
    max_field_bytes = int(limits.get("max_field_bytes", 512))
    anchor_nodes = match_selector(dom, contract.item_anchor or "tr")
    anchor_set = set(anchor_nodes)
    outermost: list[int] = []
    for index in anchor_nodes:
        if any(a in anchor_set for a in ancestors(dom, index)):
            warnings.append("nested_anchor")
            continue
        outermost.append(index)
    if len(outermost) > HARD["max_items"]:
        warnings.append("anchor_scan_capped")
        outermost = outermost[: HARD["max_items"]]
    tags = tuple(dom.nodes[i].tag for i in outermost)
    classes: list[str] = []
    for index in outermost:
        classes.extend(sorted(_class_tokens(dom.nodes[index])))
    items: list[Item] = []
    cut = False
    for index in outermost:
        item = _item_from_anchor(dom, index, contract, policy=policy, budget=budget,
                                 reference=reference,
                                 max_field_bytes=max_field_bytes, warnings=warnings)
        values = item.values
        filled = any(not values[s.name].absent for s in contract.required_fields)
        if not filled:
            continue
        if len(items) >= contract.max_items:
            cut = True
            break
        items.append(Item(index=len(items), key=item.key, values=values,
                          anchor=item.anchor, method=Method.SELECTOR))
    keys = _dedupe_keys([item.key for item in items])
    items = [Item(index=i, key=keys[i], values=item.values, anchor=item.anchor,
                  method=item.method) for i, item in enumerate(items)]
    anchors = Anchors(selector=contract.item_anchor or "tr", matched=len(outermost),
                      filled=len(items), item_keys=tuple(item.key for item in items),
                      tags=tags, classes=tuple(classes))
    return items, anchors, warnings, cut


def _extract_single(dom: Dom, contract: Contract, limits: Mapping[str, Any],
                    policy: Mapping[str, Any] | None, reference: Any
                    ) -> tuple[list[Item], Anchors, list[str]]:
    warnings: list[str] = []
    budget = RegexBudget(int(P.get(policy or {}, "limits.regex_budget_ms", 2000)))
    max_field_bytes = int(limits.get("max_field_bytes", 512))
    values: dict[str, FieldValue] = {}
    for spec in contract.fields.values():
        values[spec.name] = _resolve_dom_field(
            dom, spec, contract, start=0, policy=policy, budget=budget,
            reference=reference, max_field_bytes=max_field_bytes, warnings=warnings)
    filled = any(not value.absent for value in values.values())
    items: list[Item] = []
    if filled:
        items.append(Item(index=0, key="single", values=values, anchor=None,
                          method=Method.SELECTOR))
    anchors = Anchors(selector="document", matched=1, filled=len(items),
                      item_keys=tuple(item.key for item in items),
                      tags=("document",), classes=())
    return items, anchors, warnings


def _cell_text(dom: Dom, index: int) -> str:
    return text_of(dom, index)


def _extract_table(dom: Dom, contract: Contract, limits: Mapping[str, Any],
                   reference: Any) -> tuple[list[Item], Anchors, list[str]]:
    warnings: list[str] = []
    table = dict(contract.table or {})
    header_row = int(table.get("header_row", 0))
    skip_rows = int(table.get("skip_rows", 0))
    rows = table_rows(dom, contract)
    if not rows:
        return [], Anchors(selector=contract.item_anchor or "tr", matched=0, filled=0,
                           item_keys=(), tags=(), classes=()), ["empty_table"]
    table_index = None
    for ancestor in ancestors(dom, rows[0]):
        if dom.nodes[ancestor].tag == "table":
            table_index = ancestor
            break
    all_rows: list[int] = []
    if table_index is not None:
        all_rows = [index for index in iter_descendants(dom, table_index)
                    if dom.nodes[index].tag == "tr"]
    if skip_rows:
        all_rows = all_rows[skip_rows:]
    header_index: int | None = None
    if all_rows and 0 <= header_row < len(all_rows):
        header_index = all_rows[header_row]
    header_cells = _row_cells(dom, header_index, warnings) if header_index is not None else []
    mapping = _header_mapping(header_cells, contract)
    if header_index is not None and header_index in all_rows:
        body_rows = all_rows[all_rows.index(header_index) + 1:]
    else:
        body_rows = rows
    if mapping is None:
        return [], Anchors(selector=contract.item_anchor or "tr", matched=len(body_rows),
                           filled=0, item_keys=(), tags=(), classes=()), \
            warnings + ["unmapped_table"]
    header_map, map_warnings = mapping
    warnings.extend(map_warnings)
    records: list[dict[str, str]] = []
    for row in body_rows:
        cells = _row_cells(dom, row, warnings)
        if not any(cell.strip() for cell in cells):
            continue
        record: dict[str, str] = {}
        for index, field_name in header_map.items():
            if index < len(cells):
                record[field_name] = cells[index]
        records.append(record)
    items, rec_warn, _truncated = _records_to_items(
        records, contract, method=Method.SELECTOR, limits=limits, reference=reference)
    warnings.extend(rec_warn)
    tags = tuple(dom.nodes[row].tag for row in body_rows)
    anchors = Anchors(selector=contract.item_anchor or "tr", matched=len(body_rows),
                      filled=len(items), item_keys=tuple(i.key for i in items),
                      tags=tags, classes=())
    return items, anchors, warnings


def _row_cells(dom: Dom, row_index: int, warnings: list[str]) -> list[str]:
    cells: list[str] = []
    for child in dom.nodes[row_index].children:
        node = dom.nodes[child]
        if node.tag in ("td", "th"):
            text = _cell_text(dom, child)
            try:
                colspan = int(node.attrs.get("colspan", "1") or "1")
            except ValueError:
                colspan = 1
            try:
                rowspan = int(node.attrs.get("rowspan", "1") or "1")
            except ValueError:
                rowspan = 1
            if colspan > 1:
                warnings.append("colspan")
            if rowspan > 1:
                warnings.append("rowspan")
            cells.append(text)
            for _ in range(max(0, colspan - 1)):
                cells.append("")
    return cells


# ---------------------------------------------------------------------------
# `--url` fetch (§6.12·§12.2)
# ---------------------------------------------------------------------------
RESOLVER = socket.getaddrinfo


@dataclass(frozen=True, slots=True)
class TransportResponse:
    status: int | None
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    truncated: bool = False
    error: str | None = None
    bytes_raw: int = 0
    warnings: tuple[str, ...] = ()


def _decompress_body(raw: bytes, encoding: str, limit: int
                     ) -> tuple[bytes, bool, list[str]]:
    warnings: list[str] = []
    if not encoding or encoding == "identity":
        return raw[:limit], len(raw) > limit, warnings
    if encoding == "gzip":
        wbits = 16 + zlib.MAX_WBITS
    elif encoding == "deflate":
        wbits = zlib.MAX_WBITS
    else:
        return b"", False, ["unknown_encoding"]
    try:
        decoder = zlib.decompressobj(wbits)
    except zlib.error:                                       # pragma: no cover
        return b"", False, ["decompress_error"]
    out = bytearray()
    truncated = False
    for start in range(0, len(raw), 65536):
        chunk = raw[start:start + 65536]
        try:
            piece = decoder.decompress(chunk, limit - len(out) + 1)
        except zlib.error:
            return bytes(out), True, ["decompress_error"]
        out.extend(piece)
        if len(out) > limit:
            truncated = True
            out = out[:limit]
            break
    if len(out) >= limit:
        truncated = True
    if raw and len(out) > 0 and (len(raw) / max(len(out), 1)) < 0.01:
        warnings.append("high_compression_ratio")
    return bytes(out), truncated, warnings


def _resolve_addresses(host: str, port: int) -> list[str]:
    try:
        infos = RESOLVER(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError):
        return []
    addresses: list[str] = []
    for info in infos:
        try:
            address = info[4][0]
        except (IndexError, TypeError):
            continue
        if address not in addresses:
            addresses.append(address)
    return addresses


def validate_url(url: str) -> tuple[str, int, str, str]:
    """스킴·userinfo·호스트를 검사한다(위반은 `FS-N001`, D25)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise NetworkError(f"unparsable URL: {url!r}", code="FS-N001") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise NetworkError(f"scheme {scheme or '(none)'!r} is not allowed",
                           code="FS-N001", hint="http and https only")
    if parts.username is not None or parts.password is not None:
        raise NetworkError("URL contains userinfo (user:pass@)", code="FS-N001",
                           hint="use a redirect or the vault")
    host = parts.hostname or ""
    if not host or len(host) > 255:
        raise NetworkError("URL has no usable host", code="FS-N001")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        # `:99999`·`:abc` 같은 포트는 사용법 오류다(FS-N001, exit 2) —
        # 그대로 두면 ValueError가 FS-X001(1)로 새어 나간다.
        raise NetworkError(f"URL has an invalid port: {url!r}", code="FS-N001",
                           hint="port must be 1-65535") from exc
    return scheme, port, host, parts.path or "/"


def _host_addresses(host: str, port: int) -> list[str]:
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        return _resolve_addresses(host, port)


class _PinnedBase:
    """`self.host`는 원래 호스트 이름으로 둔다(Host·SNI·인증서가 모두 이것을 쓴다)."""

    _pinned_ip: str = ""

    def _pinned_socket(self) -> socket.socket:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout,
                                        self.source_address)
        try:
            peer = sock.getpeername()[0]
            if P.ip_blocked(peer):
                raise NetworkError(f"connection landed on a blocked address {peer}",
                                   code="FS-N001", detail="ssrf")
            if getattr(self, "_tunnel_host", None):
                raise NetworkError("proxy tunnel is not supported", code="FS-N001")
        except BaseException:
            sock.close()
            raise
        return sock


class _PinnedHTTPConnection(_PinnedBase, http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = self._pinned_socket()


class _PinnedHTTPSConnection(_PinnedBase, http.client.HTTPSConnection):
    def connect(self) -> None:
        sock = self._pinned_socket()
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _tls_context(verify: bool = True) -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = bool(verify)
    context.verify_mode = ssl.CERT_REQUIRED if verify else ssl.CERT_NONE
    return context


def read_bounded(resp: http.client.HTTPResponse, *, wire_limit: int, body_limit: int
                 ) -> tuple[bytes, bool, int, list[str]]:
    """증분 읽기 + 증분 해제. 상한을 넘으면 멈추고 `truncated`."""
    encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
    raw = bytearray()
    truncated = False
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        raw.extend(chunk)
        if len(raw) > wire_limit:
            raw = raw[:wire_limit]
            truncated = True
            break
    body, dtrunc, warnings = _decompress_body(bytes(raw), encoding, body_limit)
    return body, truncated or dtrunc, len(raw), warnings


def _http_transport(url: str, *, policy: Mapping[str, Any], pinned_ips: Sequence[str],
                    deadline: float) -> TransportResponse:
    scheme, port, host, path = validate_url(url)
    if not pinned_ips:
        return TransportResponse(status=None, error="dns")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return TransportResponse(status=None, error="timeout")
    timeout = min(float(P.get(policy, "network.connect_timeout_s", 5.0)), remaining)
    verify = bool(P.get(policy, "network.verify_tls", True))
    headers = {
        "User-Agent": str(P.get(policy, "network.user_agent", DEFAULT_UA)),
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    last_error = "unreachable"
    query = ""
    parts = urllib.parse.urlsplit(url)
    if parts.query:
        query = "?" + parts.query
    target = (parts.path or "/") + query
    for address in pinned_ips:
        if P.ip_blocked(address):
            continue
        try:
            if scheme == "https":
                conn = _PinnedHTTPSConnection(host, port, timeout=timeout)
                conn._pinned_ip = address
                conn._context = _tls_context(verify)
            else:
                conn = _PinnedHTTPConnection(host, port, timeout=timeout)
                conn._pinned_ip = address
            try:
                conn.request("GET", target, headers=headers)
                resp = conn.getresponse()
                body, truncated, raw_bytes, warnings = read_bounded(
                    resp, wire_limit=int(P.get(policy, "limits.max_wire_bytes",
                                               16777216)),
                    body_limit=int(P.get(policy, "limits.max_bytes", 8388608)))
                header_map = {k.lower(): v for k, v in resp.getheaders()}
                error = "encoding" if "unknown_encoding" in warnings else None
                return TransportResponse(status=resp.status, headers=header_map,
                                         body=body, truncated=truncated,
                                         bytes_raw=raw_bytes, error=error,
                                         warnings=tuple(warnings))
            finally:
                conn.close()
        except ssl.SSLError:
            last_error = "tls"
        except socket.timeout:
            last_error = "timeout"
        except ConnectionRefusedError:
            last_error = "refused"
        except (socket.gaierror, OSError):
            last_error = "unreachable"
        except http.client.HTTPException:                    # pragma: no cover
            last_error = "unreachable"
    return TransportResponse(status=None, error=last_error)


#: 테스트가 교체하는 단일 지점(§14.3-3) — 소켓만 대체된다.
FETCH_TRANSPORT = _http_transport


def fetch_url(url: str, *, policy: Mapping[str, Any], contract: Contract,
              allow_network: bool, robots: Any = None,
              limits: Mapping[str, Any] | None = None,
              allow_private: bool = False,
              scheme_hint: str | None = None) -> RawDoc:
    """단발 요청 1회(재시도 0회) + 리다이렉트 홉별 SSRF 재검증(§12.2)."""
    if not allow_network:
        raise NetworkError("offline mode refuses --url", code="FS-N002",
                           hint="use --html or --file")
    limits = dict(limits or {})
    max_redirects = int(P.get(policy, "network.max_redirects", 3))
    max_location = int(P.get(policy, "network.max_location_bytes", 8192))
    cross_host_limit = int(P.get(policy, "network.max_redirect_hops_cross_host", 1))
    timeout_s = float(P.get(policy, "network.timeout_s", 10.0))
    deadline = time.monotonic() + timeout_s
    warnings: list[str] = []
    visited: set[str] = set()
    current = url
    redirects = 0
    cross_host = 0
    original_host = ""
    while True:
        scheme, port, host, _path = validate_url(current)
        single, sub, detail = P.host_allowed(
            host, policy, addresses=_host_addresses(host, port), allow_private=allow_private)
        if not single:
            return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                          status=None, error=f"policy:{sub}", warnings=tuple(warnings))
        if not original_host:
            original_host = host
        elif host != original_host:
            cross_host += 1
            if not contract.allow_cross_host and cross_host > 0:
                return RawDoc(body=None, sha256="", mode="url",
                              source=_redact(current), status=None,
                              error="policy:host_not_allowed",
                              warnings=tuple(warnings + ["cross_host_redirect"]))
            if cross_host > cross_host_limit:
                return RawDoc(body=None, sha256="", mode="url",
                              source=_redact(current), status=None,
                              error="policy:host_not_allowed", warnings=tuple(warnings))
        if current in visited:
            return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                          status=None, error="redirect_loop",
                          warnings=tuple(warnings))
        visited.add(current)
        addresses = _host_addresses(host, port)
        if not addresses:
            return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                          status=None, error="dns", warnings=tuple(warnings))
        response = FETCH_TRANSPORT(current, policy=policy, pinned_ips=addresses,
                                   deadline=deadline)
        warnings.extend(response.warnings)
        if response.error:
            return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                          status=None, error=response.error,
                          bytes_raw=response.bytes_raw, warnings=tuple(warnings))
        if response.status in (301, 302, 303, 307, 308):
            location = response.headers.get("location", "")
            if not location:
                return RawDoc(body=response.body, sha256=sha256_hex(response.body),
                              mode="url", source=_redact(current),
                              status=response.status, final_url=_redact(current),
                              content_type=response.headers.get("content-type"),
                              bytes_raw=response.bytes_raw,
                              bytes_body=len(response.body),
                              warnings=tuple(warnings))
            if len(location.encode("utf-8")) > max_location:
                return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                              status=response.status, error="location_too_large",
                              warnings=tuple(warnings))
            nxt = urllib.parse.urljoin(current, location)
            next_scheme = (urllib.parse.urlsplit(nxt).scheme or "").lower()
            if scheme == "https" and next_scheme == "http":
                return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                              status=response.status, error="scheme_downgrade",
                              warnings=tuple(warnings))
            redirects += 1
            if redirects > max_redirects:
                return RawDoc(body=None, sha256="", mode="url", source=_redact(current),
                              status=response.status, error="too_many_redirects",
                              warnings=tuple(warnings))
            current = nxt
            continue
        body = response.body
        return RawDoc(
            body=body, sha256=sha256_hex(body), mode="url", source=_redact(url),
            status=response.status, final_url=_redact(current), redirects=redirects,
            content_type=response.headers.get("content-type"),
            bytes_raw=response.bytes_raw, bytes_body=len(body),
            truncated=response.truncated, headers=dict(response.headers),
            warnings=tuple(dict.fromkeys(warnings)))


def _redact(url: str) -> str:
    from .models import redact_url
    return redact_url(url)


def _robots_unavailable(policy: Mapping[str, Any], status: int | None, now: str,
                        text: str, error: str) -> P.RobotsFetch:
    """5xx·무응답·교차 호스트 리다이렉트 → `robots.on_unavailable`(기본 disallow, D27)."""
    mode = P.get(policy, "robots.on_unavailable", "disallow")
    if error == "unavailable" and mode == "allow":
        return P.RobotsFetch(rules=P.RobotsRules(allow_all=True), http_status=status,
                             error=error, fetched_at=now, text=text)
    return P.RobotsFetch(rules=P.RobotsRules(disallow_all=True), http_status=status,
                         error=error, fetched_at=now, text=text)


def fetch_robots(host: str, scheme: str, *, policy: Mapping[str, Any],
                 allow_network: bool, allow_private: bool = False,
                 now: str = "") -> P.RobotsFetch:
    """`{scheme}://{host}/robots.txt` — 리다이렉트는 같은 호스트만 3회(§9.1),
    5xx·무응답은 전면 disallow(§9.1·D27)."""
    if not allow_network:
        return P.RobotsFetch(rules=P.RobotsRules(disallow_all=True),
                             error="offline", fetched_at=now)
    url = urllib.parse.urlunsplit((scheme, host, "/robots.txt", "", ""))
    deadline = time.monotonic() + float(P.get(policy, "network.robots_timeout_s", 5.0))
    max_bytes = int(P.get(policy, "network.max_robots_bytes", 512000))
    max_redirects = 3
    max_location = int(P.get(policy, "network.max_location_bytes", 8192))
    base_host = (host or "").strip().lower().rstrip(".")
    visited: set[str] = set()
    redirects = 0
    retries = 0
    status: int | None = None
    text = ""
    while True:
        # 홉마다 스킴·호스트·SSRF를 다시 검증한다(§12.2 9).
        try:
            scheme_v, port, host_v, _ = validate_url(url)
        except NetworkError:
            return P.RobotsFetch(rules=P.RobotsRules(disallow_all=True),
                                 error="unreachable", http_status=status,
                                 fetched_at=now, text=text)
        ok, _sub, _detail = P.host_allowed(
            host_v, policy, addresses=_host_addresses(host_v, port),
            allow_private=allow_private)
        if not ok:
            return P.RobotsFetch(rules=P.RobotsRules(disallow_all=True),
                                 error="policy", http_status=status,
                                 fetched_at=now, text=text)
        if host_v.strip().lower().rstrip(".") != base_host:
            # 같은 호스트만 따라간다 — 다른 호스트의 robots는 우리 대상의 정책이 아니다.
            return _robots_unavailable(policy, status, now, text, "redirect_host")
        response = FETCH_TRANSPORT(url, policy=policy,
                                   pinned_ips=_host_addresses(host_v, port),
                                   deadline=deadline)
        if response.error:
            if retries < 1:
                retries += 1
                continue
            return _robots_unavailable(policy, status, now, text, "unreachable")
        status = response.status
        if status is not None and 500 <= status <= 599:
            if retries < 1:
                retries += 1
                continue
            return _robots_unavailable(policy, status, now, text, "unavailable")
        if status is not None and 300 <= status < 400:
            location = response.headers.get("location", "")
            if not location or len(location.encode("utf-8")) > max_location:
                return _robots_unavailable(policy, status, now, text, "redirect")
            nxt = urllib.parse.urljoin(url, location)
            next_scheme = (urllib.parse.urlsplit(nxt).scheme or "").lower()
            if scheme_v == "https" and next_scheme == "http":
                return _robots_unavailable(policy, status, now, text, "scheme_downgrade")
            redirects += 1
            if redirects > max_redirects:
                return _robots_unavailable(policy, status, now, text,
                                           "too_many_redirects")
            if nxt in visited:
                return _robots_unavailable(policy, status, now, text, "redirect_loop")
            visited.add(nxt)
            url = nxt
            continue
        raw = response.body[:max_bytes]
        truncated = len(response.body) > max_bytes
        text = raw.decode("utf-8", "replace")
        if status in (404, 410):
            return P.RobotsFetch(rules=P.RobotsRules(allow_all=True), http_status=status,
                                 body_sha256=sha256_hex(raw), fetched_at=now, text=text)
        if status in (401, 403):
            return P.RobotsFetch(rules=P.RobotsRules(disallow_all=True),
                                 http_status=status, body_sha256=sha256_hex(raw),
                                 fetched_at=now, text=text)
        ua = str(P.get(policy, "network.user_agent", DEFAULT_UA))
        rules = P.parse_robots(text, ua, truncated=truncated)
        if truncated:
            rules = P.RobotsRules(rules=rules.rules, crawl_delay=rules.crawl_delay,
                                  allow_all=False, disallow_all=False, truncated=True)
        return P.RobotsFetch(rules=rules, http_status=status,
                             body_sha256=sha256_hex(raw), fetched_at=now, text=text)
