"""정규 JSON 출력 — 키 정렬·`ensure_ascii=False`·float 6자리·NaN 금지."""

from __future__ import annotations

import json
import math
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
