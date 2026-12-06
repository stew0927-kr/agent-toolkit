"""Strict JSON loading (PLAN §4.2, §18.15 B1/B4/B15).

Rules enforced here, because `json.loads` is lenient in ways that hide data:
- duplicate keys are rejected (last-wins silently drops a value),
- NaN/Infinity are rejected (`parse_constant`, not `allow_nan` which is dumps-only),
- BOM is stripped before parsing,
- floats come back as `Decimal` (no binary float error in amount comparison),
- RecursionError becomes OG124 instead of a traceback,
- input size and document depth are budgeted.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal, InvalidOperation

from .errors import OutputGuardError

MAX_INPUT_BYTES = 5_000_000
MAX_DOC_DEPTH = 200
MAX_DOC_NODES = 200_000


def _reject_constant(name: str):
    raise OutputGuardError("OG402", f"표준 JSON이 아닌 수입니다: {name}", {"constant": name})


def _pairs_hook(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise OutputGuardError("OG126", f"중복 키: {key}", {"key": key})
        seen[key] = value
    return seen


def decode_bytes(data: bytes, encoding: str = "auto") -> tuple[str, str]:
    """Decode file bytes. `auto` tries BOM -> utf-8 -> cp949 (PLAN §5.1)."""
    if not isinstance(data, (bytes, bytearray)):
        raise OutputGuardError("OG401", "바이트가 아닙니다")
    if encoding and encoding != "auto":
        try:
            return data.decode(encoding), encoding
        except (LookupError, UnicodeDecodeError) as exc:
            raise OutputGuardError("OG401", f"인코딩 실패({encoding}): {exc}") from exc
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data[3:].decode("utf-8"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise OutputGuardError("OG401", f"BOM 제거 후 UTF-8 디코딩 실패: {exc}") from exc
    for candidate in ("utf-8", "cp949"):
        try:
            return data.decode(candidate), candidate
        except UnicodeDecodeError:
            continue
    raise OutputGuardError("OG401", "UTF-8/CP949 어느 쪽으로도 읽을 수 없습니다")


def read_text(path: str, encoding: str = "auto") -> tuple[str, str]:
    try:
        size = os.stat(path).st_size
    except OSError as exc:
        raise OutputGuardError("OG401", f"파일을 읽을 수 없습니다: {path} ({exc})") from exc
    # Check the size before allocating: a 1 GB file used to be read whole and
    # only then rejected against the 5 MB budget.
    if size > MAX_INPUT_BYTES:
        raise OutputGuardError("OG406", f"입력이 상한({MAX_INPUT_BYTES} bytes)을 넘었습니다: {path}")
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_INPUT_BYTES + 1)
    except OSError as exc:
        raise OutputGuardError("OG401", f"파일을 읽을 수 없습니다: {path} ({exc})") from exc
    if len(data) > MAX_INPUT_BYTES:
        raise OutputGuardError("OG406", f"입력이 상한({MAX_INPUT_BYTES} bytes)을 넘었습니다: {path}")
    text, used = decode_bytes(data, encoding)
    return _strip_bom(text), used


def _strip_bom(text: str) -> str:
    if text.startswith("\ufeff"):
        return text[1:]
    return text


def loads_strict(text: str, *, name: str = "input") -> object:
    """Parse strict JSON text. Raises OutputGuardError with a catalog code."""
    if not isinstance(text, str):
        raise OutputGuardError("OG402", f"{name}: 문자열이 아닙니다")
    if len(text.encode("utf-8", "surrogatepass")) > MAX_INPUT_BYTES:
        raise OutputGuardError("OG406", f"{name}: 상한({MAX_INPUT_BYTES} bytes) 초과")
    text = _strip_bom(text)
    if not text.strip():
        raise OutputGuardError("OG402", f"{name}: 빈 문서입니다")
    try:
        value = json.loads(
            text,
            parse_float=Decimal,
            parse_int=int,
            parse_constant=_reject_constant,
            object_pairs_hook=_pairs_hook,
        )
    except OutputGuardError:
        raise
    except RecursionError as exc:
        raise OutputGuardError("OG124", f"{name}: JSON 중첩이 너무 깊습니다") from exc
    except (json.JSONDecodeError, InvalidOperation, ValueError) as exc:
        raise OutputGuardError("OG402", f"{name}: JSON 파싱 실패: {exc}") from exc
    check_value_budget(value, name=name)
    return value


def check_value_budget(value: object, *, name: str = "input") -> None:
    """Walk the value once (iteratively) for depth, node count and finiteness."""
    stack = [(value, 1)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_DOC_NODES:
            raise OutputGuardError("OG124", f"{name}: 노드 수가 예산({MAX_DOC_NODES})을 넘었습니다")
        if depth > MAX_DOC_DEPTH:
            raise OutputGuardError("OG124", f"{name}: 깊이가 예산({MAX_DOC_DEPTH})을 넘었습니다")
        if isinstance(node, Decimal):
            if not node.is_finite():
                raise OutputGuardError("OG125", f"{name}: 유한하지 않은 수({node})")
            if node != 0 and node.adjusted() > 308:
                raise OutputGuardError("OG125", f"{name}: float로 표현할 수 없는 수({node})")
        elif isinstance(node, dict):
            for key, child in node.items():
                if not isinstance(key, str):
                    raise OutputGuardError("OG402", f"{name}: 객체 키가 문자열이 아닙니다")
                stack.append((child, depth + 1))
        elif isinstance(node, list):
            for child in node:
                stack.append((child, depth + 1))
        elif isinstance(node, bool) or node is None or isinstance(node, (int, str)):
            continue
        elif isinstance(node, float):
            if node != node or node in (float("inf"), float("-inf")):
                raise OutputGuardError("OG125", f"{name}: 유한하지 않은 수({node})")


def load_json_file(path: str, *, encoding: str = "auto", name: str | None = None) -> object:
    text, _used = read_text(path, encoding=encoding)
    return loads_strict(text, name=name or path)


def dumps(value: object, *, indent: int | None = 2) -> str:
    """JSON dump that keeps Decimal values exact and never emits NaN."""
    def convert(node):
        if isinstance(node, Decimal):
            if node == node.to_integral_value():
                return int(node)
            return float(node)
        if isinstance(node, dict):
            return {str(k): convert(v) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [convert(v) for v in node]
        return node

    return json.dumps(convert(value), ensure_ascii=False, indent=indent, allow_nan=False)


def sha256_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()
