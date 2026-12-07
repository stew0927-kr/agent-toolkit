"""정규 JSON — 반올림·allow_nan=False·결정론(§4.2)."""

from __future__ import annotations

import json
import math
from typing import Any

_ROUND = 9


def _round_floats(obj: Any) -> Any:
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            raise ValueError("non-finite float is not JSON serializable")
        return round(obj, _ROUND)
    if isinstance(obj, dict):
        return {k: _round_floats(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_round_floats(v) for v in obj]
    return obj


def dumps(obj: Any) -> str:
    """정규 JSON 한 줄. ensure_ascii=False, allow_nan=False, sort_keys=True."""
    return json.dumps(
        _round_floats(obj),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def dumps_pretty(obj: Any) -> str:
    return json.dumps(
        _round_floats(obj),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        indent=2,
    )


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {name}")


def loads_strict(text: str) -> Any:
    """parse_constant로 NaN/Infinity를 거절한다(실측: json.loads는 통과시킨다)."""
    return json.loads(text, parse_constant=_reject_constant)
