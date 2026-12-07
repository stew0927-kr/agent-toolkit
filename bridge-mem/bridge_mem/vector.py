"""벡터: float32 pack/unpack, 코사인, 입력 검증(§4.6)."""

from __future__ import annotations

import math
import sys
from array import array
from typing import Any, Sequence

from .constants import MAX_DIM, VECTOR_FILE_MAX_BYTES
from .errors import UsageError, VectorError
from .jsonio import loads_strict

_MAX_FLOAT32 = 3.4028234663852886e38


def _as_float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise VectorError(message="vector components must be numbers", code="BM-E402")
    number = float(value)
    if not math.isfinite(number):
        raise VectorError(message="vector contains NaN or Infinity", code="BM-E402")
    if abs(number) > _MAX_FLOAT32:
        raise VectorError(message="vector component overflows float32", code="BM-E402")
    return number


def validate_vector(values: Sequence[float], *, field: str = "vector") -> tuple[float, ...]:
    items = list(values)
    if not items:
        raise VectorError(message=f"{field} is empty", code="BM-E401")
    if len(items) > MAX_DIM:
        raise VectorError(message=f"{field} exceeds {MAX_DIM} dimensions", code="BM-E405")
    out = tuple(_as_float(v) for v in items)
    if math.sqrt(sum(v * v for v in out)) <= 0.0:
        raise VectorError(message=f"{field} is a zero vector", code="BM-E403")
    return out


def pack_vector(values: Sequence[float]) -> bytes:
    checked = validate_vector(values)
    arr = array("f", checked)
    if sys.byteorder == "big":
        arr.byteswap()
    return arr.tobytes()


def unpack_vector(blob: bytes, dim: int) -> tuple[float, ...]:
    if dim <= 0 or len(blob) != 4 * dim:
        raise VectorError(message="stored vector length does not match its dimension",
                          code="BM-E401")
    arr = array("f")
    arr.frombytes(blob)
    if sys.byteorder == "big":
        arr.byteswap()
    values = tuple(float(v) for v in arr)
    # L-6: NaN/Inf 벡터는 D12/D14를 조용히 통과해 score=-1.0이 되었다.
    if not all(math.isfinite(value) for value in values):
        raise VectorError(message="stored vector contains NaN or Infinity",
                          code="BM-I603")
    return values


def norm(values: Sequence[float]) -> float:
    return math.sqrt(sum(float(v) * float(v) for v in values))


def cosine(a: Sequence[float], b: Sequence[float], *,
           norm_a: float | None = None, norm_b: float | None = None) -> float:
    if len(a) != len(b):
        raise VectorError(message="vector dimensions differ", code="BM-E401")
    na = norm_a if norm_a is not None else norm(a)
    nb = norm_b if norm_b is not None else norm(b)
    if na <= 0 or nb <= 0:
        raise VectorError(message="cosine of a zero vector", code="BM-E403")
    value = sum(float(x) * float(y) for x, y in zip(a, b)) / (na * nb)
    return round(min(1.0, max(-1.0, value)), 9)


def _read_source(source: str, *, max_bytes: int) -> str:
    if source == "-":
        data = sys.stdin.read()
        if not data or not data.strip():
            raise UsageError(message="stdin is empty", code="BM-U012")
        if len(data.encode("utf-8")) > max_bytes:
            raise UsageError(message="vector input is too large", code="BM-U014")
        return data
    from .inputio import read_text_file
    return read_text_file(source, max_bytes=max_bytes, kind="vector")


def _pick(obj: Any) -> Any:
    if isinstance(obj, dict):
        if "vector" in obj:
            return obj["vector"]
        raise UsageError(message="vector object needs a 'vector' key", code="BM-U014")
    return obj


def parse_vector(source: str, *, max_bytes: int = VECTOR_FILE_MAX_BYTES) -> tuple[float, ...]:
    text = _read_source(source, max_bytes=max_bytes)
    candidate: Any
    try:
        candidate = loads_strict(text.strip())
    except ValueError:
        first = next((line for line in text.splitlines() if line.strip()), "")
        try:
            candidate = loads_strict(first)
        except ValueError as exc:
            raise UsageError(message="vector is not valid JSON", code="BM-U014") from exc
    payload = _pick(candidate)
    if not isinstance(payload, (list, tuple)):
        raise UsageError(message="vector must be a JSON array", code="BM-U014")
    try:
        return validate_vector(payload)
    except VectorError as exc:
        raise UsageError(message=exc.message, code="BM-U014") from exc
