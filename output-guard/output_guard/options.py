"""Option defaults and resolution shared by CLI, gate and stages (PLAN §8.1, §18.5)."""

from __future__ import annotations

import datetime as _dt
import re
from decimal import Decimal, InvalidOperation

from .errors import OutputGuardError

DATE_GRANULARITIES = ("day", "minute", "month")
RANGE_POLICIES = ("endpoint", "within", "reject")
ROUNDING_MODES = ("none", "half-up", "half-even")
COMPAT_MODES = ("none", "openapi")
FAIL_ON = ("error", "warn")
ENCODINGS = ("auto", "utf-8", "utf-8-sig", "cp949", "euc-kr")

#: built-in fixed offsets. DST regions are deliberately absent (PLAN §18.5, v2 A2):
#: a fixed offset for America/New_York would be silently one hour wrong in summer.
TZ_TABLE = {
    "UTC": 0,
    "Z": 0,
    "GMT": 0,
    "Asia/Seoul": 9,
    "KST": 9,
    "JST": 9,
    "Asia/Tokyo": 9,
}

DEFAULTS: dict = {
    "fail_on": "error",
    "strict": False,
    "date_granularity": "day",
    "date_order": None,          # None | "mdy" | "dmy"
    "century_pivot": 70,
    "negation_window": 12,
    "range_policy": "endpoint",
    "amount_tolerance": "0",
    "rounding": "none",
    "precision": 0,
    "tz": "Asia/Seoul",
    "now": None,
    "format_check": False,
    "compat": "none",
    "lenient": False,
    "allow_risky_pattern": False,
    "max_pattern_input": 10000,
    "length_mode": "codepoint",
    # `$` in Python also matches before a trailing newline; JSON Schema's `$`
    # does not. `"123\n"` passed `^[0-9]{3}$` until this default was flipped.
    "pattern_strict_end": True,
    "coerce_integer": False,
    "legacy_tuple_items": False,
    "max_source_bytes": 5_000_000,
    "max_issues": 200,
    "report_unused": False,
    "check_weekday": False,
    "strict_multi": False,
    "allow_incomplete": False,
    "require_claims": True,       # M3/M7: check 기본은 claim 선언 필수(--claims auto로 명시 해제)
    "claims": None,
    "claim_source": "none",
    "no_timestamp": False,
    "ignore_unknown_keywords": False,
    "rule_module": None,
    "source_format": "text",
    "encoding": "auto",
    "no_crosscheck": False,
    "no_contract": False,
    "require_contract": False,
    "stop_on_first": False,
}


def normalize(options: dict | None) -> dict:
    out = dict(DEFAULTS)
    if options:
        for key, value in options.items():
            if key in out or key not in DEFAULTS:
                out[key] = value
    if out["strict"]:
        out["fail_on"] = "warn"
        out["require_claims"] = True
        out["range_policy"] = "endpoint"
    if out["fail_on"] not in FAIL_ON:
        raise OutputGuardError("OG407", f"--fail-on 값이 잘못됐습니다: {out['fail_on']}")
    if out["date_granularity"] not in DATE_GRANULARITIES:
        raise OutputGuardError("OG407", f"--date-granularity 값이 잘못됐습니다: {out['date_granularity']}")
    if out["range_policy"] not in RANGE_POLICIES:
        raise OutputGuardError("OG407", f"--range-policy 값이 잘못됐습니다: {out['range_policy']}")
    if out["rounding"] not in ROUNDING_MODES:
        raise OutputGuardError("OG407", f"--rounding 값이 잘못됐습니다: {out['rounding']}")
    if out["compat"] not in COMPAT_MODES:
        raise OutputGuardError("OG407", f"--compat 값이 잘못됐습니다: {out['compat']}")
    if out["date_order"] not in (None, "mdy", "dmy"):
        raise OutputGuardError("OG407", f"--date-order 값이 잘못됐습니다: {out['date_order']}")
    if out["encoding"] not in ENCODINGS:
        raise OutputGuardError("OG407", f"--encoding 값이 잘못됐습니다: {out['encoding']}")
    try:
        out["amount_tolerance"] = Decimal(str(out["amount_tolerance"]))
    except (InvalidOperation, ValueError) as exc:
        raise OutputGuardError("OG407", "--amount-tolerance가 수가 아닙니다") from exc
    if out["allow_risky_pattern"] and int(out["max_pattern_input"]) > 1000:
        out["max_pattern_input"] = 1000
    try:
        max_issues = int(out["max_issues"])
    except (TypeError, ValueError) as exc:
        raise OutputGuardError("OG407", f"--max-issues가 정수가 아닙니다: {out['max_issues']!r}") from exc
    if max_issues < 1:
        # `0` used to fall back to 200 and `-5` made every run "over the limit",
        # turning a values failure into a schema failure.
        raise OutputGuardError("OG407", f"--max-issues는 1 이상이어야 합니다: {max_issues}")
    out["max_issues"] = max_issues
    out["tzinfo"] = resolve_timezone(out["tz"])
    out["now_dt"] = parse_now(out["now"]) if out["now"] else None
    return out


def resolve_timezone(name: str) -> _dt.timezone:
    """Resolve `--tz`. Only offsets and the built-in fixed-offset table (OG407 otherwise)."""
    if not isinstance(name, str) or not name.strip():
        raise OutputGuardError("OG407", f"시간대 값이 비었습니다: {name!r}")
    text = name.strip()
    if text in TZ_TABLE:
        return _dt.timezone(_dt.timedelta(hours=TZ_TABLE[text]))
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", text)
    if match:
        sign = -1 if match.group(1) == "-" else 1
        hours = int(match.group(2))
        minutes = int(match.group(3))
        if hours > 14 or minutes > 59:
            raise OutputGuardError("OG407", f"시간대 오프셋이 범위를 넘습니다: {text}")
        return _dt.timezone(sign * _dt.timedelta(hours=hours, minutes=minutes))
    if re.fullmatch(r"[+-]\d{2}", text):
        sign = -1 if text[0] == "-" else 1
        hours = int(text[1:])
        if hours > 14:
            raise OutputGuardError("OG407", f"시간대 오프셋이 범위를 넘습니다: {text}")
        return _dt.timezone(sign * _dt.timedelta(hours=hours))
    raise OutputGuardError(
        "OG407",
        f"지원하지 않는 시간대입니다: {text}. 지원: Asia/Seoul, UTC, JST/Asia/Tokyo, +HH:MM 오프셋. "
        "DST 지역(IANA 이름)은 고정 오프셋으로 틀리므로 거부합니다.",
    )


def parse_now(text) -> _dt.datetime:
    if isinstance(text, _dt.datetime):
        value = text
    else:
        raw = str(text).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            value = _dt.datetime.fromisoformat(raw)
        except ValueError as exc:
            raise OutputGuardError("OG407", f"--now 형식이 잘못됐습니다: {text}") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=resolve_timezone("Asia/Seoul"))
    return value


def now_value(options: dict) -> _dt.datetime:
    value = options.get("now_dt")
    if value is None:
        value = _dt.datetime.now(resolve_timezone(options.get("tz") or "Asia/Seoul"))
    return value
