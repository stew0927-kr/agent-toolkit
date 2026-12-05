"""Entities, URLs, emails, identifiers (PLAN §5.6)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .textnorm import collapse_spaces, normalize_for_match

JOSA = {
    "은", "는", "이", "가", "을", "를", "에", "에서", "에게", "께", "의", "로", "으로",
    "와", "과", "도", "만", "보다", "부터", "까지", "처럼", "라고", "라는", "이라",
    "라고는", "에서는", "으로는", "이나", "나", "랑", "이랑", "하고", "께서", "이며",
}
CORP_SUFFIX = ("유한회사", "주식회사", "합자회사", "유한책임회사", "합명회사", "(주)", "(유)",
               "㈜", "Inc.", "Co.", "Ltd.", "Corp.")
CORP_PREFIX = ("(주)", "(유)", "㈜", "주식회사", "유한회사")
REGION_SUFFIX = {"시": ("특별시", "광역시", "특별자치시"), "도": ("특별자치도", "특별도")}

_HANGUL = re.compile(r"[가-힣]")


@dataclass
class Occurrence:
    start: int
    end: int
    kind: str          # exact | josa | space | partial | abbrev
    matched: str


def _is_name_char(char: str) -> bool:
    """Letters (Hangul/ASCII) are name characters; digits and punctuation are boundaries."""
    if not char:
        return False
    return bool(_HANGUL.match(char)) or (char.isascii() and char.isalpha())


def normalize_entity(value) -> str:
    text = normalize_for_match(value)
    text = text.replace("·", "")
    text = text.replace("'", "").replace('"', "")
    for prefix in CORP_PREFIX:
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text


def _josa_prefix(rest: str) -> str:
    for josa in sorted(JOSA, key=len, reverse=True):
        if rest.startswith(josa):
            return josa
    return ""


def prepare_source(source: str) -> tuple[str, str]:
    """Normalize a source once; 1MB re-normalization per claim is not free."""
    normalized = normalize_entity(source)
    return re.sub(r"\s+", " ", normalized).strip(), collapse_spaces(normalized)


def find_entities(claim: str, source: str, *,
                  prepared: tuple[str, str] | None = None) -> list[Occurrence]:
    """Find `claim` in `source`; Korean has no \b so boundaries are explicit."""
    normalized_claim = normalize_entity(claim)
    if prepared is None:
        source_key, source_flat = prepare_source(source)
    else:
        source_key, source_flat = prepared
    claim_key = collapse_spaces(normalized_claim)
    claim_keys = [claim_key]
    for suffix in CORP_SUFFIX:
        if claim_key.endswith(suffix) and len(claim_key) > len(suffix):
            claim_keys.append(claim_key[: -len(suffix)].strip())
            break
    out: list[Occurrence] = []
    if not claim_key:
        return out

    def classify(rest: str) -> str | None:
        stripped = rest.lstrip(" ")
        if any(stripped.startswith(suffix) for suffix in CORP_SUFFIX):
            return "partial"
        if not rest or rest[0] == " ":
            return "exact"
        if _josa_prefix(rest):
            return "josa"
        if _is_name_char(rest[0]):
            return None
        return "exact"

    for key in claim_keys:
        start = 0
        while True:
            position = source_key.find(key, start)
            if position == -1:
                break
            end = position + len(key)
            before = source_key[position - 1] if position > 0 else ""
            after = source_key[end:end + 24]
            if before and _is_name_char(before) and before != " ":
                start = position + 1
                continue
            kind = classify(after)
            if kind is None:
                start = position + 1
                continue
            out.append(Occurrence(position, end, kind, source_key[position:end]))
            start = position + 1
        if out:
            return out

    # space-insensitive fallback: `삼성 전자` vs `삼성전자`
    position = source_flat.find(claim_key)
    if position != -1:
        end = position + len(claim_key)
        after = source_flat[end:end + 24]
        if not (after and _is_name_char(after[0]) and not _josa_prefix(after)):
            out.append(Occurrence(position, end, "space", source_flat[position:end]))
            return out

    # abbreviation check (서울시 vs 서울특별시, 경기도 vs 경기)
    for short, longs in REGION_SUFFIX.items():
        index = claim_key.find(short)
        if index == -1:
            continue
        stem = claim_key[:index]
        rest = claim_key[index + len(short):]
        for long_form in longs:
            if stem + long_form + rest in source_flat or stem + long_form in source_flat:
                out.append(Occurrence(0, len(claim_key), "abbrev", claim_key))
                return out
    return out


# ------------------------------------------------------------------ URLs
def parse_url(text: str) -> dict | None:
    if not isinstance(text, str):
        return None
    match = re.match(
        r"^(?:([A-Za-z][A-Za-z0-9+.-]*)://)?([^/\s?#]+)(?::(\d+))?([^?#\s]*)(\?[^#\s]*)?(#\S*)?$",
        text.strip(),
    )
    if not match:
        return None
    scheme, host, port, path, query, fragment = match.groups()
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if port and ((scheme or "http") == "http" and port == "80" or (scheme == "https" and port == "443")):
        port = None
    path = path or ""
    if path.endswith("/") and len(path) > 1:
        path = path[:-1]
    query_pairs = ()
    if query:
        query_pairs = tuple(sorted(part for part in query.lstrip("?").split("&") if part))
    return {"scheme": (scheme or "").lower(), "host": host, "port": port, "path": path,
            "query": query_pairs, "fragment": fragment or ""}


def url_differences(claim_url: dict, source_url: dict) -> list[str]:
    differences = []
    if claim_url["host"] != source_url["host"]:
        differences.append("host")
    if claim_url["path"] != source_url["path"]:
        differences.append("path")
    if claim_url["query"] != source_url["query"]:
        differences.append("query")
    if claim_url["port"] != source_url["port"]:
        differences.append("port")
    return differences


def find_bare_host(url: dict, source: str) -> int:
    key = url["host"]
    normalized = normalize_for_match(source).lower()
    return normalized.find(key)


# ------------------------------------------------------------------ emails / identifiers
def email_equal(claim: str, source: str) -> bool:
    claim = claim.strip()
    if "@" not in claim:
        return False
    local, _, domain = claim.partition("@")
    pattern = re.escape(local) + "@" + re.escape(domain.lower())
    return re.search(pattern, unicodedata.normalize("NFKC", source), re.IGNORECASE) is not None


def identifier_present(claim: str, source: str) -> bool:
    claim_key = normalize_for_match(claim).replace(" ", "")
    source_key = normalize_for_match(source).replace(" ", "")
    return claim_key in source_key
