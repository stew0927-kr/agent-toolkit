"""시각 해석·표기·시간대·Clock(§4.4)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Protocol

from .constants import DEFAULT_TZ, TS_MAX, TS_MIN
from .errors import UsageError
from .models import Warning

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

_FIXED_OFFSETS = {
    "UTC": 0,
    "Etc/UTC": 0,
    "Asia/Seoul": 9,
    "ROK": 9,
    "Asia/Tokyo": 9,
    "JST": 9,
    "Asia/Pyongyang": 9,
    "America/New_York": -5,
    "Europe/London": 0,
}


class Clock(Protocol):
    def now_ms(self) -> int: ...


class SystemClock:
    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000


class ManualClock:
    def __init__(self, now_ms: int) -> None:
        self._now = int(now_ms)

    def now_ms(self) -> int:
        return self._now

    def set(self, now_ms: int) -> None:
        self._now = int(now_ms)

    def advance(self, delta_ms: int) -> int:
        self._now += int(delta_ms)
        return self._now


_DST_PREFIXES = ("America/", "Europe/", "Australia/", "Atlantic/", "Pacific/")


def _fallback_tz(name: str) -> tuple[tzinfo, str | None]:
    hours = _FIXED_OFFSETS.get(name)
    if hours is not None:
        message = f"fixed offset for {name}"
        if name.startswith(_DST_PREFIXES) and name != DEFAULT_TZ:
            message += "; DST rules are unavailable (install the tzdata package)"
        return timezone(timedelta(hours=hours), name), message
    local = datetime.now().astimezone().tzinfo or timezone.utc
    return local, (f"unknown timezone {name!r}; using the local offset "
                   f"(install the tzdata package or pass a fixed-offset zone)")


def default_zone_fallback(name: str, message: str | None) -> bool:
    """기본 시간대의 고정 오프폫 폴백은 정상 동작이다(경고하지 않는다, M-7)."""
    return bool(message) and name == DEFAULT_TZ and message == f"fixed offset for {name}"


def zone_for(name: str) -> tuple[tzinfo, str | None]:
    """IANA 이름을 해석한다. 실패하면 고정 오프셋/로컬 폴백 + 경고 문구."""
    try:
        from zoneinfo import ZoneInfo  # 표준 라이브러리(3.9+)
    except Exception:  # pragma: no cover - 이론상 불가
        return _fallback_tz(name)
    try:
        return ZoneInfo(name), None
    except Exception:
        return _fallback_tz(name)


def _dt_from_ms(ms: int, tz: tzinfo) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz)


def _offset_text(dt: datetime) -> str:
    off = dt.utcoffset() or timedelta(0)
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def format_ts(ms: int, tz: tzinfo) -> str:
    dt = _dt_from_ms(ms, tz)
    return f"{dt.strftime('%Y-%m-%dT%H:%M')}{_offset_text(dt)}"


def format_ts_short(ms: int, tz: tzinfo) -> str:
    return _dt_from_ms(ms, tz).strftime("%Y-%m-%d %H:%M")


def format_date(ms: int, tz: tzinfo) -> str:
    return _dt_from_ms(ms, tz).strftime("%Y-%m-%d")


def ms_to_iso(ms: int, tz: tzinfo = timezone.utc) -> str:
    return format_ts(ms, tz)


def _dt_to_ms(dt: datetime) -> int:
    delta = dt.astimezone(timezone.utc) - _EPOCH
    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000


def iso_to_ms(text: str) -> int:
    """오프셋이 있는 ISO 8601만 받는다(내부용)."""
    raw = text.strip()
    if raw.endswith("Z") or raw.endswith("z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise UsageError(message=f"cannot parse ISO timestamp: {text!r}",
                         code="BM-U005") from exc
    if dt.tzinfo is None:
        raise UsageError(message="ISO timestamp needs an offset", code="BM-U005")
    return _dt_to_ms(dt)


def _check_range(ms: int) -> int:
    if ms < TS_MIN or ms >= TS_MAX:
        raise UsageError(message="timestamp is out of range [1970, 2100)",
                         code="BM-U005")
    return ms


def parse_ts(text: str, *, tz: tzinfo, now_ms: int) -> int:
    raw = (text or "").strip()
    if not raw:
        raise UsageError(message="empty timestamp", code="BM-U005")
    if raw.lower() == "now":
        return _check_range(now_ms)
    if raw.isdigit():
        if len(raw) == 10:
            return _check_range(int(raw) * 1000)
        if len(raw) == 13:
            return _check_range(int(raw))
        raise UsageError(message="ambiguous numeric timestamp (10 or 13 digits)",
                         code="BM-U005")
    iso = raw
    if iso.endswith("Z") or iso.endswith("z"):
        iso = iso[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise UsageError(message=f"cannot parse timestamp: {text!r}",
                         code="BM-U005") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return _check_range(_dt_to_ms(dt))


def resolve_clock(*, now_text: str | None, db_has_testing_clock: bool,
                  warnings: list[Warning]) -> Clock:
    """BRIDGE_MEM_NOW는 testing-clock DB에서만 유효하다(운영 시계 보호)."""
    if not now_text:
        return SystemClock()
    if not db_has_testing_clock:
        warnings.append(Warning(
            code="BM-W112",
            message="BRIDGE_MEM_NOW ignored: db was not initialized with --testing-clock",
        ))
        return SystemClock()
    raw = now_text.strip()
    try:
        if raw.isdigit():
            value = int(raw)
            if len(raw) == 10:
                value *= 1000
            elif len(raw) != 13:
                raise ValueError("ambiguous")
        else:
            value = parse_ts(raw, tz=timezone.utc, now_ms=0)
    except (ValueError, UsageError):
        warnings.append(Warning(code="BM-W112",
                                message="BRIDGE_MEM_NOW is invalid; using system clock"))
        return SystemClock()
    return ManualClock(value)
