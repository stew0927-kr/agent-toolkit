"""시간대·일 경계·ISO8601 (`docs/PLAN.md` §2.4, D13).

일 경계는 `display_tz`의 자정이고, 다음 날은 **달력 산술**로 구한다(`+86400` 금지).
"""

from __future__ import annotations

import datetime as _dt
import re
import time
from typing import Any

from .errors import ConfigError, UsageError

try:  # 3.9+
    from zoneinfo import ZoneInfo
    from zoneinfo import ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - 파이썬 3.9 미만은 대상 아님
    ZoneInfo = None  # type: ignore[assignment]

    class ZoneInfoNotFoundError(Exception):  # type: ignore[no-redef]
        pass


UTC = _dt.timezone.utc
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_FIXED_ZONES: dict[str, int] = {
    "UTC": 0,
    "Etc/UTC": 0,
    "GMT": 0,
    "Asia/Seoul": 9 * 3600,
    "Asia/Tokyo": 9 * 3600,
    "Asia/Shanghai": 8 * 3600,
    "Asia/Singapore": 8 * 3600,
}


class _UsEasternFallback(_dt.tzinfo):
    """Windows 등 시스템 tzdata가 없을 때의 America/New_York DST 폴백."""

    _STD = _dt.timedelta(hours=-5)
    _DST = _dt.timedelta(hours=1)

    @staticmethod
    def _nth_sunday(year: int, month: int, nth: int) -> _dt.date:
        first = _dt.date(year, month, 1)
        offset = (6 - first.weekday()) % 7
        return first + _dt.timedelta(days=offset + (nth - 1) * 7)

    def _is_dst(self, dt: _dt.datetime | None) -> bool:
        if dt is None:
            return False
        start = _dt.datetime.combine(self._nth_sunday(dt.year, 3, 2), _dt.time(2, 0))
        end = _dt.datetime.combine(self._nth_sunday(dt.year, 11, 1), _dt.time(2, 0))
        naive = dt.replace(tzinfo=None)
        return start <= naive < end

    def utcoffset(self, dt: _dt.datetime | None) -> _dt.timedelta:
        return self._STD + (self._DST if self._is_dst(dt) else _dt.timedelta(0))

    def dst(self, dt: _dt.datetime | None) -> _dt.timedelta:
        return self._DST if self._is_dst(dt) else _dt.timedelta(0)

    def tzname(self, dt: _dt.datetime | None) -> str:
        return "EDT" if self._is_dst(dt) else "EST"


_FALLBACK_ZONES: dict[str, _dt.tzinfo] = {
    **{k: _dt.timezone(_dt.timedelta(seconds=v), k) for k, v in _FIXED_ZONES.items()},
    "America/New_York": _UsEasternFallback(),
}


def system_tz() -> _dt.tzinfo:
    """시스템 고정 오프셋(초기 tz DB가 없을 때의 대체)."""
    offset = time.localtime().tm_gmtoff or 0
    return _dt.timezone(_dt.timedelta(seconds=int(offset)))


def tz_for(
    name: str | None,
    *,
    utc_offset_minutes: int | None = None,
    allow_system_local: bool = True,
    field: str = "display_tz",
) -> tuple[_dt.tzinfo, tuple[str, ...]]:
    """시간대 이름 해석. 실패 시 (고정 오프셋, `QPG-W017`) 또는 `QPG-E211`."""
    if name:
        if ZoneInfo is not None:
            try:
                return ZoneInfo(name), ()
            except (ZoneInfoNotFoundError, ValueError, KeyError, OSError):
                pass
        if name in _FALLBACK_ZONES:
            return _FALLBACK_ZONES[name], ()
    if utc_offset_minutes is not None:
        return _dt.timezone(_dt.timedelta(minutes=int(utc_offset_minutes))), ("QPG-W017",)
    if allow_system_local:
        return system_tz(), ("QPG-W017",)
    raise ConfigError(code="QPG-E211", detail=f"{field}={name!r}")


def to_local(epoch: int, tz: _dt.tzinfo) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(int(epoch), tz)


def day_start(epoch: int, tz: _dt.tzinfo) -> int:
    """`display_tz` 자정의 epoch 초."""
    local = to_local(epoch, tz)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp())


def _shift_day(epoch: int, tz: _dt.tzinfo, days: int) -> int:
    local = to_local(epoch, tz)
    moved = _dt.date(local.year, local.month, local.day) + _dt.timedelta(days=days)
    start = _dt.datetime(moved.year, moved.month, moved.day, tzinfo=tz)
    return int(start.timestamp())


def next_day(epoch: int, tz: _dt.tzinfo) -> int:
    """다음 날 자정(달력 산술)."""
    return _shift_day(epoch, tz, 1)


def prev_day(epoch: int, tz: _dt.tzinfo) -> int:
    return _shift_day(epoch, tz, -1)


def day_label(epoch: int, tz: _dt.tzinfo) -> str:
    return to_local(epoch, tz).strftime("%Y-%m-%d")


def iso_z(epoch: int) -> str:
    """`YYYY-MM-DDTHH:MM:SSZ` (UTC)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch)))


def iso_local(epoch: int, tz: _dt.tzinfo) -> str:
    return to_local(epoch, tz).isoformat()


def iso_parse(value: Any, tz: _dt.tzinfo | None = None, *, field: str = "time") -> int:
    """ISO8601 문자열 또는 epoch 정수를 초 정수로."""
    if isinstance(value, bool):
        raise UsageError(code="QPG-E306", detail=f"{field}={value!r}")
    if isinstance(value, int):
        return int(value)
    if value is None:
        raise UsageError(code="QPG-E306", detail=f"{field}=None")
    text = str(value).strip()
    if not text:
        raise UsageError(code="QPG-E306", detail=f"{field}={value!r}")
    candidate = text
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    parsed: _dt.datetime | None = None
    try:
        parsed = _dt.datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
    if parsed is None and _DATE_ONLY.match(text):
        try:
            date = _dt.date.fromisoformat(text)
        except ValueError:
            parsed = None
        else:
            parsed = _dt.datetime(date.year, date.month, date.day)
    if parsed is None:
        raise UsageError(code="QPG-E306", detail=f"{field}={value!r}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz if tz is not None else UTC)
    return int(parsed.timestamp())


def is_reset(prev_used_ppm: int | None, cur_used_ppm: int | None) -> bool:
    """사용량이 줄면 리셋(또는 오입력)이다."""
    if prev_used_ppm is None or cur_used_ppm is None:
        return False
    return int(cur_used_ppm) < int(prev_used_ppm)


def human_age(seconds: int | None) -> str:
    if seconds is None:
        return "알 수 없음"
    sec = int(seconds)
    if sec < 0:
        return f"{-sec}초 미래"
    if sec < 60:
        return f"{sec}초"
    if sec < 3600:
        return f"{sec // 60}분"
    if sec < 86400:
        hours, rest = divmod(sec, 3600)
        return f"{hours}시간" if rest == 0 else f"{hours}시간 {rest // 60}분"
    days, rest = divmod(sec, 86400)
    return f"{days}일" if rest == 0 else f"{days}일 {rest // 3600}시간"


def human_duration(seconds: int) -> str:
    sec = int(abs(seconds))
    if sec % 3600 == 0:
        return f"{sec // 3600}시간"
    if sec % 60 == 0:
        return f"{sec // 60}분"
    return f"{sec}초"
