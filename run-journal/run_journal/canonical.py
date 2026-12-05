"""Canonical JSON and digests.  One byte sequence per value, on every platform."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .errors import UsageError

MAX_RESULT_BYTES = 8 * 1024
MAX_META_BYTES = 8 * 1024
MAX_PLAN_STEPS = 200


def canonical_json(obj: Any) -> str:
    """Sorted keys, no whitespace, UTF-8 preserved, no NaN/Infinity."""
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise UsageError(f"JSON 정규화 실패: {exc}", code="RJ-E111") from None


def canonical_bytes(obj: Any) -> bytes:
    return canonical_json(obj).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_of(obj: Any) -> str:
    return "sha256:" + sha256_hex(canonical_bytes(obj))


def hash_text(text: str) -> str:
    return sha256_hex(text.encode("utf-8"))


def parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise UsageError(f"JSON 파싱 실패: {exc}", code="RJ-E111") from None


def read_json_arg(value: str | None, what: str = "JSON") -> Any:
    """`--result '{...}'`, `--result @file`, or `--result -` (stdin)."""
    if value is None:
        return None
    if value.startswith("@"):
        try:
            with open(value[1:], "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            raise UsageError(f"{what} 파일을 읽을 수 없다: {exc}", code="RJ-E105") from None
    elif value == "-":
        import sys
        text = sys.stdin.read()
    else:
        text = value
    return parse_json(text)


def size_guard(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) > limit:
        raise UsageError(f"본문이 상한({limit} bytes)을 넘었다: {len(raw)} bytes",
                         code="RJ-E108")
    return text


def normalize_result(obj: Any) -> tuple[str | None, str | None]:
    """Return (result_json, result_hash).  ``None`` input stays ``None``."""
    if obj is None:
        return None, None
    text = size_guard(canonical_json(obj), MAX_RESULT_BYTES)
    return text, sha256_hex(text.encode("utf-8"))
