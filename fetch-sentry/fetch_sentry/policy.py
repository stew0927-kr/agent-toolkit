"""계약 로드·검증·해시, 기본 정책 병합, robots(RFC 9309)·호스트 정책.

`policy`는 `models`만 import한다(§1.2). 소켓을 열지 않는다(T-SEC-01) — 실제 요청은
`extractor.fetch_url`·`extractor.fetch_robots`가 한다.
"""
from __future__ import annotations

import ipaddress
import json
import re
import unicodedata
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    DEFAULT_UA, HARD, Contract, ContractError, FieldSpec, Kind, Method, PolicyError,
    RobotsPolicy, Signals, canonical_json, sha256_hex,
)

# ---------------------------------------------------------------------------
# 정규식 정본 (부록 C.5)
# ---------------------------------------------------------------------------
RE_SEL_STEP = re.compile(
    r"^(?:[a-zA-Z][a-zA-Z0-9-]*|\*)?"
    r"(?:\.[A-Za-z0-9_-]+)*"
    r"(?:#[A-Za-z0-9_-]+)?"
    r"(?:\[[A-Za-z_:][A-Za-z0-9:._-]*(?:[\^$*]?=[^\s\"'\[\]\\]{1,128})?\])*$"
)
RE_SEL_TOKEN = re.compile(
    r"([a-zA-Z][a-zA-Z0-9-]*|\*)|(\.[A-Za-z0-9_-]+)|(#[A-Za-z0-9_-]+)|(\[[^\]]+\])")
RE_SEP_OUTSIDE = re.compile(r",|\+|~")
RE_PSEUDO = re.compile(r"::?[A-Za-z-]+")

RE_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
RE_TARGET = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
RE_ATTR_NAME = re.compile(r"^[A-Za-z_:][A-Za-z0-9:._-]*$")
RE_NESTED_Q = re.compile(r"\((?:[^()]*[+*]|\|[^()]*\*)[^()]*\)\s*[+*]")
RE_BACKREF = re.compile(r"\\[1-9]")

_TYPE_CHARS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}

_FIELD_TYPES = ("text", "money", "number", "date", "url", "boolean", "enum", "raw")
_KINDS = ("html-list", "html-single", "table", "json", "csv")
_SNAPSHOT_POLICIES = ("never", "on-fail", "always")
_DECIMAL_STYLES = ("auto", "comma", "dot")

CONTRACT_KEYS = frozenset({
    "name", "kind", "min_items", "max_items", "item_anchor", "fields",
    "blocked_markers", "robots", "max_age_hours", "extraction_order", "allow_empty",
    "empty_ok_max_streak", "allow_cross_host", "allowed_status", "record_key",
    "item_path", "empty_reason", "table", "snapshot",
})
FIELD_KEYS = frozenset({
    "type", "required", "currency", "decimal_style", "min", "max", "reject_zero",
    "min_length", "max_length", "pattern", "enum_values", "jsonld_path", "meta_key",
    "selector", "attr", "regex", "regex_group", "regex_flags", "default",
    "expect_change", "allow_missing_ratio", "unique",
})
TABLE_KEYS = frozenset({"header_row", "skip_rows", "delimiter", "header_map"})


# ---------------------------------------------------------------------------
# 정규식 안전성 (§12.5)
# ---------------------------------------------------------------------------
def compile_checked(pattern: str, flags: str = "", *, max_len: int = 400,
                    where: str = "$.fields") -> re.Pattern[str]:
    """계약 정규식을 컴파일한다. 길이·중첩·컴파일·시험 실행을 모두 통과해야 한다."""
    if not isinstance(pattern, str):
        raise ContractError("regex must be a string", code="FS-C006", where=where)
    if len(pattern) > max_len:
        raise ContractError(
            f"regex too long ({len(pattern)} > {max_len})", code="FS-C006", where=where,
            detail=pattern[:80])
    if RE_NESTED_Q.search(pattern):
        raise ContractError("regex has a nested quantifier (ReDoS risk)", code="FS-C006",
                            where=where, detail=pattern[:80])
    bits = 0
    for ch in flags or "":
        if ch not in _TYPE_CHARS:
            raise ContractError(f"unknown regex flag {ch!r}", code="FS-C004", where=where)
        bits |= _TYPE_CHARS[ch]
    try:
        compiled = re.compile(pattern, bits)
    except re.error as exc:
        raise ContractError(f"regex failed to compile: {exc}", code="FS-C006",
                            where=where, detail=pattern[:80]) from exc
    import time as _time
    sentinel = ("a" * 1024 + "!" + " " * 1024 + "1,230 원 " + "\n") * 2
    started = _time.perf_counter()
    try:
        compiled.search(sentinel)
    except Exception:                                        # pragma: no cover
        pass
    elapsed_ms = (_time.perf_counter() - started) * 1000.0
    if elapsed_ms > 50.0:
        raise ContractError(
            f"regex took {elapsed_ms:.0f}ms on a 4KiB probe (ReDoS risk)",
            code="FS-C006", where=where, detail=pattern[:80])
    return compiled


# ---------------------------------------------------------------------------
# 셀렉터 부분집합 (§6.4)
# ---------------------------------------------------------------------------
def _split_selector(selector: str, where: str) -> list[tuple[str, str]]:
    if not isinstance(selector, str) or not selector.strip():
        raise ContractError("selector is empty", code="FS-C005", where=where)
    if "\\" in selector:
        raise ContractError("selector escapes are not supported", code="FS-C005", where=where)
    steps: list[tuple[str, str]] = []
    combining = ""
    i, n = 0, len(selector)
    while i < n:
        ch = selector[i]
        if ch in " \t\r\n":
            j = i
            while j < n and selector[j] in " \t\r\n":
                j += 1
            if j < n and selector[j] == ">":
                i = j
                continue
            if j < n and steps:
                combining = " "
            i = j
            continue
        if ch == ">":
            if not steps:
                raise ContractError("selector starts with '>'", code="FS-C005", where=where)
            combining = ">"
            i += 1
            continue
        start, depth = i, 0
        while i < n:
            cur = selector[i]
            if cur == "[":
                depth += 1
            elif cur == "]":
                depth = max(0, depth - 1)
            elif depth == 0 and cur in " \t\r\n>":
                break
            i += 1
        step = selector[start:i]
        if not step:
            raise ContractError("empty selector step", code="FS-C005", where=where)
        outside = re.sub(r"\[[^\]]*\]", "", step)
        if RE_SEP_OUTSIDE.search(outside):
            raise ContractError("selector lists (',' '+' '~') are not supported",
                                code="FS-C005", where=where, detail=selector)
        if RE_PSEUDO.search(step):
            raise ContractError("pseudo classes are not supported", code="FS-C005",
                                where=where, detail=selector)
        if not RE_SEL_STEP.match(step):
            raise ContractError("selector step is outside the supported subset",
                                code="FS-C005", where=where, detail=step)
        steps.append((combining if steps else "", step))
        combining = " "
    if not steps:
        raise ContractError("selector is empty", code="FS-C005", where=where)
    return steps


def parse_selector(selector: str, where: str = "$.item_anchor") -> list[tuple[str, str]]:
    """셀렉터를 (결합자, 단계 텍스트) 목록으로 나눈다. 부분집합 밖이면 `FS-C005`."""
    return _split_selector(selector, where)


def parse_step(step: str) -> tuple[str | None, tuple[str, ...], str | None,
                                  tuple[tuple[str, str | None, str | None], ...]]:
    """단계 텍스트 → (tag, classes, id, attrs). attrs는 (이름, 연산자, 값)."""
    tag: str | None = None
    classes: list[str] = []
    ident: str | None = None
    attrs: list[tuple[str, str | None, str | None]] = []
    pos = 0
    if pos < len(step) and step[pos] != "." and step[pos] != "#" and step[pos] != "[":
        m = re.match(r"[a-zA-Z][a-zA-Z0-9-]*|\*", step[pos:])
        if m:
            tag = m.group(0).lower()
            pos += len(m.group(0))
    while pos < len(step):
        ch = step[pos]
        if ch == ".":
            m = re.match(r"\.([A-Za-z0-9_-]+)", step[pos:])
            if not m:
                raise ContractError("bad class selector", code="FS-C005", detail=step)
            classes.append(m.group(1))
            pos += len(m.group(0))
        elif ch == "#":
            m = re.match(r"#([A-Za-z0-9_-]+)", step[pos:])
            if not m:
                raise ContractError("bad id selector", code="FS-C005", detail=step)
            ident = m.group(1)
            pos += len(m.group(0))
        elif ch == "[":
            end = step.find("]", pos)
            if end < 0:
                raise ContractError("unclosed attribute selector", code="FS-C005", detail=step)
            body = step[pos + 1:end]
            m = re.match(r"([A-Za-z_:][A-Za-z0-9:._-]*)(?:([\^$*]?=)(.*))?$", body)
            if not m:
                raise ContractError("bad attribute selector", code="FS-C005", detail=step)
            name = m.group(1).lower()
            op = m.group(2)
            val = m.group(3)
            attrs.append((name, op, val))
            pos = end + 1
        else:
            raise ContractError("unexpected selector character", code="FS-C005", detail=step)
    return tag, tuple(classes), ident, tuple(attrs)


# ---------------------------------------------------------------------------
# 계약 로드·검증 (§3.2)
# ---------------------------------------------------------------------------
def _as_int(value: Any, where: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError("expected integer", code="FS-C004", where=where)
    if minimum is not None and value < minimum:
        raise ContractError(f"must be >= {minimum}", code="FS-C004", where=where)
    return value


def _as_bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ContractError("expected boolean", code="FS-C004", where=where)
    return value


def _as_num(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError("expected number", code="FS-C004", where=where)
    return float(value)


def _parse_field(name: str, payload: Any, where: str) -> FieldSpec:
    if not isinstance(payload, dict):
        raise ContractError("field must be an object", code="FS-C004", where=where)
    for key in payload:
        if key not in FIELD_KEYS:
            raise ContractError(f"unknown field key {key!r}", code="FS-C004", where=where)
    ftype = payload.get("type", "text")
    if ftype not in _FIELD_TYPES:
        raise ContractError(f"unknown field type {ftype!r}", code="FS-C004", where=where)
    currency = payload.get("currency")
    if ftype == "money":
        if not isinstance(currency, str) or not currency.strip():
            raise ContractError("type=money requires currency", code="FS-C004", where=where,
                                hint='add "currency": "KRW"')
        currency = currency.strip().upper()
    elif currency is not None and not isinstance(currency, str):
        raise ContractError("currency must be a string", code="FS-C004", where=where)
    style = payload.get("decimal_style", "auto")
    if style not in _DECIMAL_STYLES:
        raise ContractError("decimal_style must be auto|comma|dot", code="FS-C004",
                            where=where)
    fmin = payload.get("min")
    fmax = payload.get("max")
    fmin_v = None if fmin is None else _as_num(fmin, where + ".min")
    fmax_v = None if fmax is None else _as_num(fmax, where + ".max")
    if fmin_v is not None and fmax_v is not None and fmin_v > fmax_v:
        raise ContractError("min > max", code="FS-C004", where=where)
    selector = payload.get("selector")
    if selector is not None:
        if not isinstance(selector, str):
            raise ContractError("selector must be a string", code="FS-C004", where=where)
        parse_selector(selector, where + ".selector")
    attr = payload.get("attr")
    if attr is not None:
        if not isinstance(attr, str) or not RE_ATTR_NAME.match(attr):
            raise ContractError("bad attr name", code="FS-C004", where=where)
    flags = payload.get("regex_flags", "")
    if not isinstance(flags, str) or any(ch not in _TYPE_CHARS for ch in flags):
        raise ContractError("regex_flags may only contain i/m/s", code="FS-C004",
                            where=where)
    regex = payload.get("regex")
    if regex is not None:
        compile_checked(regex, flags, where=where + ".regex")
    pattern = payload.get("pattern")
    if pattern is not None:
        compile_checked(pattern, "", where=where + ".pattern")
    enum_values = payload.get("enum_values")
    if enum_values is not None:
        if not isinstance(enum_values, list) or not all(isinstance(v, str) for v in enum_values):
            raise ContractError("enum_values must be a string array", code="FS-C004",
                                where=where)
        enum_values = tuple(enum_values)
    required = _as_bool(payload.get("required", False), where + ".required")
    default = payload.get("default")
    if default is not None and not isinstance(default, str):
        raise ContractError("default must be a string", code="FS-C004", where=where)
    if default is not None and required:
        raise ContractError("required fields must not have a default", code="FS-C004",
                            where=where + ".default",
                            hint="default is only for optional fields")
    group = payload.get("regex_group", "v")
    if not isinstance(group, str):
        raise ContractError("regex_group must be a string", code="FS-C004", where=where)
    jsonld_path = payload.get("jsonld_path")
    if jsonld_path is not None and not isinstance(jsonld_path, str):
        raise ContractError("jsonld_path must be a string", code="FS-C004", where=where)
    meta_key = payload.get("meta_key")
    if meta_key is not None and not isinstance(meta_key, str):
        raise ContractError("meta_key must be a string", code="FS-C004", where=where)
    ratio = payload.get("allow_missing_ratio", 0.0)
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        raise ContractError("allow_missing_ratio must be a number", code="FS-C004",
                            where=where)
    if not 0.0 <= float(ratio) <= 1.0:
        raise ContractError("allow_missing_ratio must be within 0..1", code="FS-C004",
                            where=where)
    min_length = payload.get("min_length")
    max_length = payload.get("max_length")
    if min_length is not None:
        min_length = _as_int(min_length, where + ".min_length", minimum=0)
    if max_length is not None:
        max_length = _as_int(max_length, where + ".max_length", minimum=0)
    return FieldSpec(
        name=name, type=ftype, required=required, currency=currency,
        decimal_style=style, min=fmin_v, max=fmax_v,
        reject_zero=_as_bool(payload.get("reject_zero", False), where + ".reject_zero"),
        min_length=min_length, max_length=max_length, pattern=pattern,
        enum_values=enum_values, jsonld_path=jsonld_path, meta_key=meta_key,
        selector=selector, attr=attr, regex=regex, regex_group=group, regex_flags=flags,
        default=default,
        expect_change=_as_bool(payload.get("expect_change", False), where + ".expect_change"),
        allow_missing_ratio=float(ratio),
        unique=_as_bool(payload.get("unique", False), where + ".unique"),
    )


def _check_item_path(path: str, where: str) -> None:
    for part in path.split("."):
        if part == "":
            raise ContractError("empty item_path segment", code="FS-C004", where=where)
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*(\[\d+\])?$", part):
            continue
        raise ContractError(f"bad item_path segment {part!r}", code="FS-C004", where=where)


def validate_contract(data: Any, *, source_path: str = "") -> Contract:
    """계약 dict를 검증해 `Contract`를 만든다(§3.2 검증 순서)."""
    if not isinstance(data, dict):
        raise ContractError("contract must be a JSON object", code="FS-C004", where="$")
    for key in data:
        if key not in CONTRACT_KEYS:
            raise ContractError(f"unknown contract key {key!r}", code="FS-C004",
                                where=f"$.{key}")
    for key in ("name", "kind", "fields"):
        if key not in data:
            raise ContractError(f"missing required key {key!r}", code="FS-C002",
                                where=f"$.{key}")
    name = data["name"]
    if not isinstance(name, str) or not 1 <= len(name) <= 64:
        raise ContractError("name must be a 1..64 char string", code="FS-C004", where="$.name")
    kind_raw = data["kind"]
    if kind_raw not in _KINDS:
        raise ContractError(f"unknown kind {kind_raw!r}", code="FS-C004", where="$.kind")
    kind = Kind(kind_raw)

    item_anchor = data.get("item_anchor")
    if kind is Kind.HTML_LIST and not item_anchor:
        raise ContractError("html-list requires item_anchor", code="FS-C002",
                            where="$.item_anchor")
    if item_anchor is not None:
        if not isinstance(item_anchor, str):
            raise ContractError("item_anchor must be a string", code="FS-C004",
                                where="$.item_anchor")
        parse_selector(item_anchor, "$.item_anchor")
    elif kind is Kind.TABLE:
        item_anchor = "tr"

    fields_raw = data["fields"]
    if not isinstance(fields_raw, dict) or not fields_raw:
        raise ContractError("fields must be a non-empty object", code="FS-C004",
                            where="$.fields")
    if len(fields_raw) > HARD["max_fields"]:
        raise ContractError("too many fields", code="FS-C004", where="$.fields")
    fields: dict[str, FieldSpec] = {}
    for fname, payload in fields_raw.items():
        if not isinstance(fname, str) or not RE_FIELD_NAME.match(fname):
            raise ContractError(f"bad field name {fname!r}", code="FS-C004",
                                where="$.fields")
        fields[fname] = _parse_field(fname, payload, f"$.fields.{fname}")
    if not any(f.required for f in fields.values()):
        raise ContractError("at least one field must be required", code="FS-C004",
                            where="$.fields",
                            hint="all-optional contracts accept anything")
    regex_total = sum(1 for spec in fields.values() if spec.regex) + sum(
        1 for spec in fields.values() if spec.pattern)
    if regex_total > HARD["max_regex_count"]:
        raise ContractError(f"{regex_total} regexes exceed {HARD['max_regex_count']}",
                            code="FS-C006", where="$.fields")
    contract_warnings: list[str] = []
    for spec in fields.values():
        if spec.regex:
            try:
                if re.compile(spec.regex, 0).groups == 0:
                    contract_warnings.append("regex_no_group")
            except re.error:                             # pragma: no cover
                pass

    markers = data.get("blocked_markers", [])
    if not isinstance(markers, list) or not all(isinstance(m, str) for m in markers):
        raise ContractError("blocked_markers must be a string array", code="FS-C004",
                            where="$.blocked_markers")
    robots_raw = data.get("robots", "strict")
    if robots_raw not in ("strict", "warn", "off"):
        raise ContractError("robots must be strict|warn|off", code="FS-C004", where="$.robots")
    order_raw = data.get("extraction_order", ["jsonld", "meta", "selector", "regex"])
    if not isinstance(order_raw, list) or not all(isinstance(m, str) for m in order_raw):
        raise ContractError("extraction_order must be a string array", code="FS-C004",
                            where="$.extraction_order")
    seen: list[Method] = []
    for entry in order_raw:
        if entry not in [m.value for m in Method if m is not Method.NONE]:
            raise ContractError(f"unknown method {entry!r}", code="FS-C004",
                                where="$.extraction_order")
        if entry in [m.value for m in seen]:
            raise ContractError("duplicate method in extraction_order", code="FS-C004",
                                where="$.extraction_order")
        seen.append(Method(entry))
    if set(seen) != {Method.JSONLD, Method.META, Method.SELECTOR, Method.REGEX}:
        raise ContractError("extraction_order must list all four methods",
                            code="FS-C004", where="$.extraction_order")

    allow_empty = _as_bool(data.get("allow_empty", False), "$.allow_empty")
    empty_reason = data.get("empty_reason")
    if allow_empty:
        if not isinstance(empty_reason, str) or len(empty_reason.strip()) < 40:
            raise ContractError(
                "allow_empty requires empty_reason of 40+ chars", code="FS-C004",
                where="$.empty_reason")
    elif empty_reason is not None and not isinstance(empty_reason, str):
        raise ContractError("empty_reason must be a string", code="FS-C004",
                            where="$.empty_reason")

    min_items = _as_int(data.get("min_items", 1), "$.min_items", minimum=1)
    max_items = _as_int(data.get("max_items", 50), "$.max_items", minimum=1)
    if min_items > max_items:
        raise ContractError("min_items > max_items", code="FS-C004", where="$.max_items")
    max_age = _as_int(data.get("max_age_hours", 36), "$.max_age_hours", minimum=1)

    allowed_status = data.get("allowed_status", [200])
    if not isinstance(allowed_status, list) or not all(
            isinstance(s, int) and not isinstance(s, bool) for s in allowed_status):
        raise ContractError("allowed_status must be an integer array", code="FS-C004",
                            where="$.allowed_status")

    table_raw = data.get("table", {})
    if not isinstance(table_raw, dict):
        raise ContractError("table must be an object", code="FS-C004", where="$.table")
    for key in table_raw:
        if key not in TABLE_KEYS:
            raise ContractError(f"unknown table key {key!r}", code="FS-C004",
                                where="$.table")
    header_map = table_raw.get("header_map")
    if header_map is not None:
        if not isinstance(header_map, dict):
            raise ContractError("header_map must be an object", code="FS-C004",
                                where="$.table.header_map")
        for hkey, fname in header_map.items():
            if not isinstance(hkey, str) or not isinstance(fname, str):
                raise ContractError("header_map must map strings to strings",
                                    code="FS-C004", where="$.table.header_map")
            if fname not in fields:
                raise ContractError(f"header_map targets unknown field {fname!r}",
                                    code="FS-C004", where="$.table.header_map")

    item_path = data.get("item_path")
    if item_path is not None:
        if kind is not Kind.JSON:
            raise ContractError("item_path is only for kind=json", code="FS-C004",
                                where="$.item_path")
        if not isinstance(item_path, str):
            raise ContractError("item_path must be a string", code="FS-C004",
                                where="$.item_path")
        _check_item_path(item_path, "$.item_path")

    record_key = data.get("record_key")
    if record_key is not None:
        if not isinstance(record_key, str) or record_key not in fields:
            raise ContractError("record_key must name a contract field", code="FS-C004",
                                where="$.record_key")

    snapshot = data.get("snapshot", "never")
    if snapshot not in _SNAPSHOT_POLICIES:
        raise ContractError("snapshot must be never|on-fail|always", code="FS-C004",
                            where="$.snapshot")

    contract = Contract(
        name=name, kind=kind, sha256="", min_items=min_items, max_items=max_items,
        item_anchor=item_anchor, fields=fields,
        blocked_markers=tuple(markers), robots=RobotsPolicy(robots_raw),
        max_age_hours=max_age, extraction_order=tuple(seen),
        allow_empty=allow_empty,
        empty_ok_max_streak=_as_int(data.get("empty_ok_max_streak", 2),
                                   "$.empty_ok_max_streak", minimum=0),
        allow_cross_host=_as_bool(data.get("allow_cross_host", False),
                                  "$.allow_cross_host"),
        allowed_status=tuple(allowed_status), record_key=record_key,
        item_path=item_path, empty_reason=empty_reason, table=table_raw,
        snapshot=snapshot, source_path=source_path,
        warnings=tuple(dict.fromkeys(contract_warnings)),
    )
    payload = canonical_json(_contract_payload(contract))
    return replace(contract, sha256=sha256_hex(payload), canonical=payload)


def _contract_payload(contract: Contract) -> dict[str, Any]:
    """해시 대상 canonical 구조(계약 파일의 정규화된 표현)."""
    fields: dict[str, Any] = {}
    for name, spec in contract.fields.items():
        item: dict[str, Any] = {"type": spec.type, "required": spec.required}
        for key in ("currency", "decimal_style", "min", "max", "reject_zero",
                    "min_length", "max_length", "pattern", "enum_values",
                    "jsonld_path", "meta_key", "selector", "attr", "regex",
                    "regex_group", "regex_flags", "default", "expect_change",
                    "allow_missing_ratio", "unique"):
            value = getattr(spec, key)
            if value is None:
                continue
            if key == "enum_values":
                value = list(value)
            if key in ("decimal_style", "regex_group") and value in ("auto", "v"):
                continue
            if key in ("reject_zero", "expect_change", "unique") and value is False:
                continue
            if key == "allow_missing_ratio" and value == 0.0:
                continue
            if key == "regex_flags" and value == "":
                continue
            item[key] = value
        fields[name] = item
    return {
        "name": contract.name,
        "kind": contract.kind.value,
        "min_items": contract.min_items,
        "max_items": contract.max_items,
        "item_anchor": contract.item_anchor,
        "fields": fields,
        "blocked_markers": list(contract.blocked_markers),
        "robots": contract.robots.value,
        "max_age_hours": contract.max_age_hours,
        "extraction_order": [m.value for m in contract.extraction_order],
        "allow_empty": contract.allow_empty,
        "empty_ok_max_streak": contract.empty_ok_max_streak,
        "allow_cross_host": contract.allow_cross_host,
        "allowed_status": list(contract.allowed_status),
        "record_key": contract.record_key,
        "item_path": contract.item_path,
        "empty_reason": contract.empty_reason,
        "table": dict(contract.table),
        "snapshot": contract.snapshot,
    }


def load_contract(path: Path | str, *, root: Path | None = None,
                  allow_high_limits: bool = False) -> Contract:
    """계약 JSON을 읽어 검증한다. 파일 상한은 `HARD.max_contract_bytes`."""
    p = Path(path)
    if not p.is_absolute() and root is not None:
        p = Path(root) / p
    if not p.exists():
        raise ContractError(f"contract file not found: {p}", code="FS-C001",
                            hint="check --contract PATH")
    if p.is_dir():
        raise ContractError(f"contract path is a directory: {p}", code="FS-C003")
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ContractError(f"cannot stat contract: {exc}", code="FS-C003") from exc
    limit = HARD["max_contract_bytes"]
    if size > limit and not allow_high_limits:
        raise ContractError(f"contract file is {size} bytes (limit {limit})",
                            code="FS-C007")
    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ContractError("contract must be UTF-8", code="FS-C003") from exc
    return load_contract_text(text, source_path=str(p))


def load_contract_text(text: str, *, source_path: str = "") -> Contract:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(
            f"contract JSON error: {exc.msg}", code="FS-C003",
            where=f"line {exc.lineno}, col {exc.colno}") from exc
    return validate_contract(data, source_path=source_path)


# ---------------------------------------------------------------------------
# 정책 (§3.7·부록 B)
# ---------------------------------------------------------------------------
_DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_POLICY_PATH = _DATA_DIR / "policy.default.json"

_FALLBACK_POLICY: dict[str, Any] = {
    "schema": "fs-policy/1",
    "version": 1,
    "network": {
        "timeout_s": 10.0, "connect_timeout_s": 5.0, "max_redirects": 3,
        "allow_private": False, "allow_hosts": [], "user_agent": DEFAULT_UA,
        "min_interval_s": 2.0, "robots_ttl_h": 24, "robots_timeout_s": 5.0,
        "max_robots_bytes": 512000, "verify_tls": True, "max_location_bytes": 8192,
        "max_redirect_hops_cross_host": 1,
    },
    "limits": {
        "max_bytes": 8388608, "max_wire_bytes": 16777216, "max_tags": 200000,
        "max_depth": 200, "max_items": 1000, "max_field_bytes": 512,
        "max_ngram_chars": 200000, "max_findings": 300, "max_text_node": 1000000,
        "chain_verify_tail": 50, "regex_budget_ms": 2000, "max_regex_count": 64,
        "max_regex_len": 400,
    },
    "attention": {"fail_streak": 3, "suspect_streak": 5, "empty_streak": 2},
    "drift": {"count_ratio": 0.30, "anchor_jaccard": 0.70,
              "min_baseline_items": 3, "field_presence_delta": 0.25},
    "values": {"freeze_runs": 4, "min_distinct_for_freeze": 2, "range_tolerance": 0.02,
               "zero_sentinels": [-1, 999999999, 9999999], "max_price_jump_ratio": 10.0,
               "duplicate_ratio": 0.5},
    "extract": {"jsonld_items_priority": True, "document_regex_bytes": 65536,
                "item_regex_bytes": 4096},
    "signals": {"blocked_file": "signals.blocked.txt",
                "placeholder_file": "signals.placeholder.txt",
                "min_text_for_marker": 20,
                "challenge_statuses": [401, 403, 404, 429, 451, 503, 999]},
    "robots": {"crosscheck": "restrictive", "on_unavailable": "disallow",
               "percent_encode": True},
    "terms": {"reference_year": None},
    "accept": {"max_ratio": 0.50},
    "snapshot": {"keep_last": 20, "max_total_mb": 200,
                 "dir": "./.fetch-sentry/snapshots"},
    "security": {"redact_params": ["token", "key", "sig", "signature", "session",
                                   "password", "auth", "code", "access_token"],
                 "redact_values": True},
    "severity": {"strict_values": False, "policy_warn_is_exit16": True},
}


def _deep_copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_copy(v) for v in value]
    return value


def default_policy() -> dict[str, Any]:
    """데이터 파일의 기본 정책. 파일이 없으면 내장 폴백(부록 B와 같은 값)."""
    try:
        data = json.loads(DEFAULT_POLICY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):                 # pragma: no cover
        data = _FALLBACK_POLICY
    return _deep_copy(data)


def _leaf_paths(node: Mapping[str, Any], prefix: str = "") -> set[str]:
    out: set[str] = set()
    for key, value in node.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out |= _leaf_paths(value, dotted)
        else:
            out.add(dotted)
    return out


def _suggest(key: str, known: Iterable[str]) -> str | None:
    best, best_score = None, 0.0
    for candidate in known:
        prefix = 0
        for a, b in zip(key, candidate):
            if a != b:
                break
            prefix += 1
        score = prefix / max(len(key), len(candidate))
        if score > best_score:
            best, best_score = candidate, score
    return best if best_score >= 0.5 else None


def _coerce_override(value: str) -> Any:
    text = value.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


def _set_dotted(policy: dict[str, Any], dotted: str, value: Any, known: set[str]) -> None:
    if dotted not in known:
        hint = _suggest(dotted, known)
        raise PolicyError(f"unknown policy key {dotted!r}", code="FS-P002",
                          where=dotted,
                          hint=f"did you mean {hint!r}?" if hint else None)
    parts = dotted.split(".")
    node: Any = policy
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def _check_hard_limits(policy: Mapping[str, Any], *, allow_high_limits: bool) -> None:
    if allow_high_limits:
        return
    pairs = [
        ("limits.max_bytes", HARD["max_bytes"]),
        ("limits.max_wire_bytes", HARD["max_wire_bytes"]),
        ("limits.max_tags", HARD["max_tags"]),
        ("limits.max_depth", HARD["max_depth"]),
        ("limits.max_items", HARD["max_items"]),
        ("limits.max_field_bytes", HARD["max_field_bytes"]),
        ("limits.max_text_node", HARD["max_text_node"]),
        ("limits.max_regex_count", HARD["max_regex_count"]),
        ("limits.max_regex_len", HARD["max_regex_len"]),
        ("network.max_redirects", HARD["max_redirects"]),
    ]
    for dotted, hard in pairs:
        try:
            value = int(get(policy, dotted, hard))
        except (TypeError, ValueError):
            raise PolicyError(f"{dotted} must be an integer", code="FS-P002",
                              where=dotted)
        if value > hard:
            raise PolicyError(f"{dotted}={value} exceeds HARD limit {hard}",
                              code="FS-P003", where=dotted,
                              hint="use --allow-high-limits with a reason")


def load_policy(path: Path | str | None, overrides: Sequence[tuple[str, str]] = (), *,
                root: Path | None = None,
                allow_high_limits: bool = False) -> tuple[dict[str, Any], str]:
    """기본 정책 → 파일 → `--set` 순으로 깊은 병합하고 (policy, sha256)을 돌려준다."""
    base = default_policy()
    known = _leaf_paths(base)
    policy = _deep_copy(base)
    if path is not None:
        p = Path(path)
        if not p.is_absolute() and root is not None:
            p = Path(root) / p
        if not p.exists():
            raise PolicyError(f"policy file not found: {p}", code="FS-P001")
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PolicyError(f"policy JSON error: {exc.msg}", code="FS-P002",
                              where=f"line {exc.lineno}, col {exc.colno}") from exc
        if not isinstance(payload, dict):
            raise PolicyError("policy must be a JSON object", code="FS-P002")
        _merge(policy, payload, "", known)
    for entry in overrides:
        if "=" not in entry:
            raise PolicyError(f"--set expects K=V, got {entry!r}", code="FS-P002")
        dotted, value = entry.split("=", 1)
        dotted = dotted.strip()
        _set_dotted(policy, dotted, _coerce_override(value), known)
    _check_hard_limits(policy, allow_high_limits=allow_high_limits)
    _check_policy_values(policy)
    return policy, policy_hash(policy)


def _merge(node: dict[str, Any], payload: Mapping[str, Any], prefix: str,
           known: set[str]) -> None:
    for key, value in payload.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and isinstance(node.get(key), dict):
            _merge(node[key], value, dotted, known)
            continue
        if dotted not in known:
            hint = _suggest(dotted, known)
            raise PolicyError(f"unknown policy key {dotted!r}", code="FS-P002",
                              where=dotted,
                              hint=f"did you mean {hint!r}?" if hint else None)
        node[key] = _deep_copy(value)


def _check_policy_values(policy: Mapping[str, Any]) -> None:
    crosscheck = get(policy, "robots.crosscheck", "restrictive")
    if crosscheck not in ("restrictive", "rfc"):
        raise PolicyError("robots.crosscheck must be restrictive|rfc", code="FS-P002",
                          where="robots.crosscheck")
    if get(policy, "robots.on_unavailable", "disallow") not in ("disallow", "allow"):
        raise PolicyError("robots.on_unavailable must be disallow|allow", code="FS-P002",
                          where="robots.on_unavailable")
    ratio = get(policy, "drift.count_ratio", 0.3)
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or ratio < 0:
        raise PolicyError("drift.count_ratio must be a non-negative number",
                          code="FS-P002", where="drift.count_ratio")
    ua = get(policy, "network.user_agent", DEFAULT_UA)
    if not isinstance(ua, str) or not 1 <= len(ua) <= 200:
        raise PolicyError("network.user_agent must be 1..200 chars", code="FS-P002",
                          where="network.user_agent")
    hosts = get(policy, "network.allow_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
        raise PolicyError("network.allow_hosts must be a string array", code="FS-P002",
                          where="network.allow_hosts")
    sentinels = get(policy, "values.zero_sentinels", [])
    if not isinstance(sentinels, list) or not all(
            isinstance(s, int) and not isinstance(s, bool) for s in sentinels):
        raise PolicyError("values.zero_sentinels must be an integer array",
                          code="FS-P002", where="values.zero_sentinels")
    statuses = get(policy, "signals.challenge_statuses", [])
    if not isinstance(statuses, list) or not all(
            isinstance(s, int) and not isinstance(s, bool) for s in statuses):
        raise PolicyError("signals.challenge_statuses must be an integer array",
                          code="FS-P002", where="signals.challenge_statuses")


def policy_hash(policy: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(policy))


def get(policy: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    node: Any = policy
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return default
        node = node[part]
    return node


def limits_of(policy: Mapping[str, Any]) -> dict[str, Any]:
    """추출기·판정기가 쓰는 상한 묶음(정책 `limits` + 폴백)."""
    merged = dict(_FALLBACK_POLICY["limits"])
    merged.update(dict(policy.get("limits", {})))
    return merged


def merge_policy(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = _deep_copy(dict(base))
    _merge(out, extra, "", _leaf_paths(out))
    return out


# ---------------------------------------------------------------------------
# 시그니처 어휘 (§9.6·부록 C.3·C.4)
# ---------------------------------------------------------------------------
_FALLBACK_BLOCKED = {
    "blocked": ("unusual traffic", "access denied", "request blocked", "forbidden"),
    "login": ("로그인이 필요", "로그인 후 이용", "please log in", "session expired"),
    "captcha": ("로봇이 아닙니다", "captcha", "verify you are human"),
    "challenge": ("checking your browser", "just a moment", "__cf_chl"),
}
_FALLBACK_PLACEHOLDER = ("n/a", "n/a", "-", "--", "?", "가격문의", "가격 문의",
                         "lorem ipsum", "todo", "tbd", "test", "sample", "example",
                         "상품명", "제목", "undefined", "null")


def normalize_marker(text: str) -> str:
    """소문자·NFC·공백 접기(마커 비교의 단일 규칙)."""
    value = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"\s+", " ", value).strip()


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def load_signals(policy: Mapping[str, Any], root: Path | None = None,
                 *, data_dir: Path | None = None) -> Signals:
    """차단·로그인·캡차·챌린지 어휘와 자리표시 문구를 읽는다(없으면 내장 + 경고)."""
    base = Path(data_dir) if data_dir is not None else _DATA_DIR
    warnings: list[str] = []
    blocked_name = get(policy, "signals.blocked_file", "signals.blocked.txt")
    placeholder_name = get(policy, "signals.placeholder_file", "signals.placeholder.txt")
    sections: dict[str, list[str]] = {k: [] for k in ("blocked", "login", "captcha",
                                                      "challenge")}
    blocked_path = base / str(blocked_name)
    try:
        current = "blocked"
        for line in _read_lines(blocked_path):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                name = stripped[1:-1].strip().lower()
                current = name if name in sections else "blocked"
                continue
            marker = normalize_marker(stripped)
            if marker:
                sections[current].append(marker)
    except OSError:
        warnings.append("signals_missing")
        for key, values in _FALLBACK_BLOCKED.items():
            sections[key] = [normalize_marker(v) for v in values]
    placeholders: list[str] = []
    placeholder_path = base / str(placeholder_name)
    try:
        for line in _read_lines(placeholder_path):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            placeholders.append(normalize_marker(stripped))
    except OSError:
        warnings.append("signals_missing")
        placeholders = [normalize_marker(v) for v in _FALLBACK_PLACEHOLDER]
    return Signals(
        blocked=tuple(dict.fromkeys(sections["blocked"])),
        login=tuple(dict.fromkeys(sections["login"])),
        captcha=tuple(dict.fromkeys(sections["captcha"])),
        challenge=tuple(dict.fromkeys(sections["challenge"])),
        placeholder=tuple(dict.fromkeys(placeholders)),
        min_text_for_marker=int(get(policy, "signals.min_text_for_marker", 20)),
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# robots (RFC 9309 최장 일치 — D10·§9.2)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class RobotsRules:
    rules: tuple[tuple[bool, str], ...] = ()
    crawl_delay: float | None = None
    allow_all: bool = False
    disallow_all: bool = False
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class RobotsDecision:
    allowed: bool
    sub: str | None = None
    called: bool = False
    retry_after_s: int | None = None


@dataclass(frozen=True, slots=True)
class RobotsFetch:
    rules: RobotsRules
    http_status: int | None = None
    body_sha256: str | None = None
    fetched_at: str = ""
    error: str | None = None
    text: str | None = None


def _percent(path: str, enabled: bool) -> str:
    if not enabled:
        return path
    out: list[str] = []
    for ch in path:
        if ord(ch) < 128:
            out.append(ch)
        else:
            out.append(urllib.parse.quote(ch, safe=""))
    return "".join(out)


def _ua_tokens(ua: str) -> list[str]:
    return [t for t in re.split(r"[^A-Za-z0-9_.-]+", ua.lower()) if t]


def parse_robots(text: str, ua: str = DEFAULT_UA, *, truncated: bool = False) -> RobotsRules:
    """RFC 9309 최장 일치용 규칙 집합. **정규식으로 컴파일하지 않는다**(R34)."""
    groups: list[tuple[list[str], list[tuple[bool, str]], float | None]] = []
    current_agents: list[str] = []
    current_rules: list[tuple[bool, str]] = []
    current_delay: float | None = None
    seen_rule = False

    def flush() -> None:
        nonlocal current_agents, current_rules, current_delay, seen_rule
        if current_agents:
            groups.append((current_agents, current_rules, current_delay))
        current_agents, current_rules, current_delay, seen_rule = [], [], None, False

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if seen_rule or (current_agents and current_rules):
                flush()
            current_agents.append(value.lower())
        elif key in ("allow", "disallow"):
            seen_rule = True
            if not value:
                continue
            current_rules.append((key == "allow", value))
        elif key == "crawl-delay":
            try:
                current_delay = float(value)
            except ValueError:
                continue
    flush()

    best_group: tuple[list[str], list[tuple[bool, str]], float | None] | None = None
    best_len = -1
    for agents, rules, delay in groups:
        for agent in agents:
            if agent == "*":
                if best_len < 0:
                    best_group, best_len = (agents, rules, delay), 0
                continue
            if agent and agent in ua.lower():
                score = len(agent)
                if score > best_len:
                    best_group, best_len = (agents, rules, delay), score
    if best_group is None:
        return RobotsRules(rules=(), allow_all=True, truncated=truncated)
    rules = tuple(best_group[1])
    return RobotsRules(rules=rules, crawl_delay=best_group[2], truncated=truncated)


def rule_matches(pattern: str, path: str) -> int:
    """`*`(임의 열)·`$`(끝)만 지원하는 두 포인터 매칭. 매칭 길이(0=불일치)."""
    if not pattern:
        return 0
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    if not pattern:
        return 0
    parts = pattern.split("*")
    pos = 0
    head = parts[0]
    if head:
        if not path.startswith(head):
            return 0
        pos = len(head)
    for part in parts[1:]:
        if not part:
            continue
        idx = path.find(part, pos)
        if idx < 0:
            return 0
        pos = idx + len(part)
    if anchored:
        tail = parts[-1]
        if tail and pos != len(path):
            return 0
    return len(pattern)


def allows(rules: RobotsRules, url_or_path: str, ua: str = DEFAULT_UA,
           *, percent_encode: bool = True) -> bool:
    if rules.disallow_all:
        return False
    if rules.allow_all:
        return True
    path = urllib.parse.urlsplit(url_or_path).path if "://" in url_or_path else url_or_path
    path = _percent(path or "/", percent_encode)
    best_len = -1
    best_allow = True
    unknown = False
    for allow, pattern in rules.rules:
        pat = _percent(pattern, percent_encode)
        matched = rule_matches(pat, path)
        if matched > best_len:
            best_len, best_allow = matched, allow
        elif matched == best_len and matched > 0:
            best_allow = best_allow or allow          # 동점이면 allow가 이긴다
        if matched == 0 and not allow and pattern.strip() in ("*", "/*"):
            unknown = True
    if best_len <= 0:
        return not (rules.truncated or unknown)
    return best_allow


def crosscheck(text: str, url: str, ua: str, *, policy: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """`urllib.robotparser`와 교차 검증하고 정책(`robots.crosscheck`)대로 채택한다."""
    ours = allows(parse_robots(text, ua), url, ua,
                  percent_encode=bool(get(policy, "robots.percent_encode", True)))
    parser = urllib.robotparser.RobotFileParser()
    try:
        parser.parse(text.splitlines())
        theirs = bool(parser.can_fetch(ua, url))
    except Exception:                                        # pragma: no cover
        return ours, ()
    if theirs == ours:
        return ours, ()
    mode = get(policy, "robots.crosscheck", "restrictive")
    if mode == "rfc":
        return ours, ("robots_disagreement",)
    return (theirs and ours), ("robots_disagreement",)


# ---------------------------------------------------------------------------
# 호스트 정책 (§9.3 — R15)
# ---------------------------------------------------------------------------
_BLOCK_V4 = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "0.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10", "192.0.2.0/24",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "100.100.100.200/32", "255.255.255.255/32",
))
_BLOCK_V6 = tuple(ipaddress.ip_network(n) for n in (
    "::1/128", "::/128", "fe80::/10", "fc00::/7", "ff00::/8",
    "fd00:ec2::254/128", "64:ff9b:1::/48",
))
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_BLOCKED_HOSTNAMES = ("localhost", "metadata.google.internal", "metadata.azure.com",
                      "instance-data")


def unwrap_ip(ip: ipaddress._BaseAddress) -> ipaddress._BaseAddress | None:
    """IPv4-mapped·6to4·NAT64를 IPv4로 푼다(R15)."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def ip_blocked(value: str) -> bool:
    """명시적 대역 표로 거부 여부를 정한다(`is_private`에 의존하지 않는다)."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True
    inner = unwrap_ip(ip)
    if inner is not None:
        ip = inner
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _BLOCK_V4)
    return any(ip in net for net in _BLOCK_V6)


def hostname_blocked(host: str) -> bool:
    name = (host or "").strip().lower().rstrip(".")
    if not name:
        return True
    if name in _BLOCKED_HOSTNAMES:
        return True
    return name.endswith(".localhost")


def host_allowed(host: str, policy: Mapping[str, Any], *,
                 addresses: Sequence[str] | None = None,
                 allow_private: bool = False) -> tuple[bool, str | None, str | None]:
    """호스트 정책 판정. DNS 해석 결과는 호출자가 `addresses`로 넘긴다(§9.3)."""
    name = (host or "").strip().lower()
    allow_hosts = list(get(policy, "network.allow_hosts", []) or [])
    if allow_hosts:
        ok = False
        for entry in allow_hosts:
            item = entry.strip().lower()
            if not item:
                continue
            if item.startswith("."):
                if name.endswith(item):
                    ok = True
            elif name == item or name.endswith("." + item):
                ok = True
        if not ok:
            return False, "host_not_allowed", f"host {name!r} is not in allow_hosts"
    if allow_private:
        return True, None, None
    if hostname_blocked(name):
        return False, "ssrf", f"host {name!r} is a local/metadata name"
    candidates: list[str] = []
    if addresses is None:
        try:
            ipaddress.ip_address(name)
            candidates = [name]
        except ValueError:
            return True, None, None
    else:
        candidates = list(addresses)
    for address in candidates:
        if ip_blocked(address):
            return False, "ssrf", f"host {name!r} resolves to non-public address {address}"
    return True, None, None
