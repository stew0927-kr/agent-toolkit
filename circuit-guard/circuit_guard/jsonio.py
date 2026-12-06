"""정규 JSON 출력 — 키 정렬·`ensure_ascii=False`·float 6자리·NaN 금지."""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any


def normalize(value: Any) -> Any:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(value, 6)
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if hasattr(value, "value") and isinstance(getattr(value, "value"), str):
        return value.value
    return value


def dumps(value: Any, *, sort_keys: bool = True, indent: int | None = None) -> str:
    return json.dumps(normalize(value), ensure_ascii=False, sort_keys=sort_keys,
                      indent=indent, allow_nan=False, separators=(",", ":") if indent is None else None)


def line(value: Any) -> str:
    return dumps(value)


def atomic_replace(source: str, target: str, *, attempts: int = 5,
                   delay: float = 0.05) -> None:
    """`os.replace` with a short retry for Windows sharing violations.

    A scanner, editor or another process can hold the destination open on
    Windows; `os.replace` then raises `PermissionError` for a moment. The retry
    is bounded (about 0.2 s in total) so a real permission problem still fails
    (audit X-04).
    """
    last: OSError | None = None
    for index in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:  # Windows sharing violation
            last = exc
            time.sleep(delay * (index + 1))
    if last is not None:
        raise last
