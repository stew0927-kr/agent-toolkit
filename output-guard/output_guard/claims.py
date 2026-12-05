"""Claim declarations: explicit file, schema `x-og`, and auto inference (PLAN §5.2, §18.12)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import pointer as ptr
from .dates import parse_date_value
from .errors import OutputGuardError
from .schemacompile import CLAIM_KINDS, CURRENCIES, X_OG
from .textnorm import normalize_for_match

AMOUNT_NAMES = {"amount", "price", "total", "subtotal", "unit_price", "vat", "tax", "fee",
                "금액", "가격", "단가", "합계", "총액", "공급가액", "세액"}
DATE_NAMES = {"date", "day", "발행일", "일자", "날짜", "기한"}
URL_RE = re.compile(r"^(https?://|www\.)\S+$", re.IGNORECASE)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PROSE_LIMIT = 60


@dataclass(frozen=True)
class Claim:
    pointer: str
    kind: str
    currency: str | None = None
    vat: str | None = None
    scale: str = "auto"
    match: str = "host_path"
    multi: bool = False
    optional: bool = False
    skip: bool = False
    component: str | None = None
    josa: bool = True
    origin: str = "file"

    def to_dict(self) -> dict:
        out = {"pointer": self.pointer, "kind": self.kind}
        for key in ("currency", "vat", "component"):
            value = getattr(self, key)
            if value:
                out[key] = value
        if self.scale != "auto":
            out["scale"] = self.scale
        if self.match != "host_path":
            out["match"] = self.match
        if self.multi:
            out["multi"] = True
        if self.optional:
            out["optional"] = True
        if self.skip:
            out["skip"] = True
        return out


def _make_claim(raw: dict, origin: str) -> Claim:
    if not isinstance(raw, dict):
        raise OutputGuardError("OG312", f"claim은 객체여야 합니다: {raw!r}")
    pointer = raw.get("pointer")
    kind = raw.get("kind")
    if not isinstance(pointer, str) or not pointer:
        raise OutputGuardError("OG312", "claim에 pointer가 없습니다")
    if kind not in CLAIM_KINDS:
        raise OutputGuardError("OG312", f"claim kind가 잘못됐습니다: {kind!r}")
    try:
        tokens = ptr.parse_pattern(pointer)
    except ptr.PathError as exc:
        raise OutputGuardError("OG313", str(exc)) from exc
    has_wildcard = "*" in tokens
    multi = bool(raw.get("multi", False))
    if has_wildcard and not multi:
        raise OutputGuardError("OG312", f"와일드카드 claim에는 multi:true가 필요합니다: {pointer}")
    if multi and not has_wildcard:
        raise OutputGuardError("OG312", f"multi:true인데 와일드카드가 없습니다: {pointer}")
    currency = raw.get("currency")
    if currency is not None and currency not in CURRENCIES:
        raise OutputGuardError("OG312", f"통화가 잘못됐습니다: {currency!r}")
    vat = raw.get("vat")
    if vat not in (None, "included", "excluded", "exempt"):
        raise OutputGuardError("OG312", f"vat이 잘못됐습니다: {vat!r}")
    scale = raw.get("scale", "auto")
    if scale not in ("auto", "fraction", "hundred"):
        raise OutputGuardError("OG312", f"scale이 잘못됐습니다: {scale!r}")
    return Claim(
        pointer=pointer, kind=kind, currency=currency, vat=vat, scale=scale,
        match=raw.get("match", "host_path"), multi=multi,
        optional=bool(raw.get("optional", False)), skip=bool(raw.get("skip", False)),
        component=raw.get("component"), josa=bool(raw.get("josa", True)), origin=origin,
    )


def parse_claims(data, *, origin: str = "file") -> list[Claim]:
    if isinstance(data, dict):
        if "claims" in data:
            raw_claims = data["claims"]
            version = data.get("version", 1)
            if version != 1:
                raise OutputGuardError("OG312", f"claims version을 모릅니다: {version}")
        else:
            raw_claims = [data]
    elif isinstance(data, list):
        raw_claims = data
    else:
        raise OutputGuardError("OG312", "claims 파일은 객체 또는 배열이어야 합니다")
    if not isinstance(raw_claims, list):
        raise OutputGuardError("OG312", "claims는 배열이어야 합니다")
    claims = [_make_claim(raw, origin) for raw in raw_claims]
    seen = set()
    for claim in claims:
        key = (claim.pointer, claim.kind)
        if key in seen:
            raise OutputGuardError("OG312", f"claim이 중복됐습니다: {claim.pointer}/{claim.kind}")
        seen.add(key)
    return claims


def claims_from_schema(schema) -> list[Claim]:
    out: list[Claim] = []

    def walk(node, path: str):
        if not isinstance(node, dict):
            return
        x_og = node.get(X_OG)
        if isinstance(x_og, dict) and x_og.get("kind"):
            raw = {"pointer": path, "kind": x_og["kind"]}
            for key in ("currency", "vat", "scale", "component", "optional", "match"):
                if key in x_og:
                    raw[key] = x_og[key]
            if "*" in ptr.parse_pattern(path):
                raw["multi"] = True
            if path:
                out.append(_make_claim(raw, "schema"))
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, subschema in properties.items():
                walk(subschema, f"{path}/{ptr.escape(name)}")
        items = node.get("items")
        if isinstance(items, dict):
            walk(items, f"{path}[*]")

    walk(schema, "")
    return out


def infer_claims(document, schema=None, options: dict | None = None) -> list[Claim]:
    options = options or {}
    hints: dict[str, dict] = {}
    if isinstance(schema, dict):
        for claim in claims_from_schema(schema):
            hints[claim.pointer] = {"kind": claim.kind, "currency": claim.currency}
    out: list[Claim] = []

    def visit(node, path: str):
        if isinstance(node, dict):
            for key, value in node.items():
                visit(value, f"{path}/{ptr.escape(key)}")
            return
        if isinstance(node, list):
            for index, value in enumerate(node):
                visit(value, f"{path}/{index}")
            return
        name = ptr.leaf_name(path)
        hint = hints.get(path)
        if hint and hint.get("kind"):
            out.append(Claim(pointer=path, kind=hint["kind"], currency=hint.get("currency"),
                             origin="auto"))
            return
        if isinstance(node, bool) or node is None:
            return
        # M4: 라이브러리 API 호출자가 json.loads 결과(float)를 그대로 넘길 수 있다.
        if isinstance(node, (int, float)) or type(node).__name__ == "Decimal":
            kind = "amount" if name in AMOUNT_NAMES else "number"
            out.append(Claim(pointer=path, kind=kind, origin="auto"))
            return
        if isinstance(node, str):
            text = node.strip()
            if not text:
                return
            if len(text) > PROSE_LIMIT:
                out.append(Claim(pointer=path, kind="prose", skip=True, origin="auto"))
                return
            if parse_date_value(text, options) is not None:
                out.append(Claim(pointer=path, kind="date", origin="auto"))
                return
            if URL_RE.match(text):
                out.append(Claim(pointer=path, kind="url", origin="auto"))
                return
            if EMAIL_RE.match(text):
                out.append(Claim(pointer=path, kind="email", origin="auto"))
                return
            if len(normalize_for_match(text)) >= 2:
                out.append(Claim(pointer=path, kind="entity", origin="auto"))

    visit(document, "")
    return out


def claims_source_label(claims: list[Claim]) -> str:
    if not claims:
        return "none"
    origins = {claim.origin for claim in claims}
    if "file" in origins:
        return "file"
    if "schema" in origins:
        return "x-og"
    return "auto"
