"""시각·해시 유틸.

저장은 항상 UTC ISO-8601(초 단위), 표시만 시간대를 바꾼다.
"""

from __future__ import annotations

import hashlib
import warnings
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Optional, Union

KST = timezone(timedelta(hours=9), "KST")

# Windows에는 IANA 시간대 DB가 없다. `tzdata` 패키지를 깔 수 없는 환경(표준 라이브러리만
# 쓰는 이 툴의 기본 설치)에서는 ZoneInfo 생성이 실패하므로, DST가 없는 시간대만
# 고정 오프셋으로 정확히 대신한다. DST가 있는 시간대는 zoneinfo/tzdata 없이는
# 정확할 수 없으므로 아래 _FIXED_OFFSETS에 넣지 않는다.
_UTC_NAMES = {"utc", "etc/utc", "uct", "universal", "z", "gmt", "etc/gmt", "gmt0"}
_FIXED_OFFSETS = {
    "asia/seoul": 9,
    "asia/tokyo": 9,
    "asia/taipei": 8,
    "asia/shanghai": 8,
    "asia/hong_kong": 8,
    "asia/singapore": 8,
    "asia/manila": 8,
    "asia/kuala_lumpur": 8,
    "asia/bangkok": 7,
    "asia/jakarta": 7,
    "asia/ho_chi_minh": 7,
    "asia/kolkata": 5.5,
    "asia/calcutta": 5.5,
    "asia/dhaka": 6,
    "asia/dubai": 4,
    "asia/riyadh": 3,
    "asia/tehran": 3.5,
    "asia/karachi": 5,
    "asia/kathmandu": 5.75,
    "australia/perth": 8,
}

TimestampLike = Union[datetime, str, None]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: Optional[datetime] = None) -> str:
    """aware datetime → '2026-12-04T02:15:50+00:00'. naive는 UTC로 본다."""
    dt = value or utcnow()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_ts(value: TimestampLike, default_tz: Optional[tzinfo] = None) -> Optional[datetime]:
    """ISO-8601 문자열을 aware datetime으로. 오프셋이 없으면 default_tz(없으면 UTC)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=default_tz or timezone.utc)
        return dt.astimezone(timezone.utc)
    text = str(value).strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:  # noqa: TRY003 - 메시지를 그대로 CLI에 보여준다
        raise ValueError(f"시각 형식이 아닙니다: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz or timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_tz(name: Optional[str]) -> tzinfo:
    """IANA 이름을 tzinfo로 바꾼다.

    Windows에는 IANA DB가 없어 ZoneInfo가 실패할 수 있다. 그때는
    1) UTC 계열이면 UTC, 2) DST가 없는 시간대면 고정 오프셋,
    3) 그 밖에는 KST로 폴백하며 한 번 경고한다(조용한 오폭 방지).
    """
    if not name:
        return KST
    key = str(name).strip()
    if key.lower() in _UTC_NAMES:
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo  # noqa: PLC0415 - 3.9+ 표준

        return ZoneInfo(key)
    except Exception:  # ZoneInfoNotFoundError, 잘못된 이름, Windows tzdata 부재
        pass
    hours = _FIXED_OFFSETS.get(key.lower())
    if hours is not None:
        return timezone(timedelta(hours=hours), key)
    warnings.warn(
        f"시간대 {key!r}를 이 환경에서 해석할 수 없어 KST(+09:00)로 표시합니다. "
        "정확한 표시가 필요하면 `pip install tzdata` 또는 `display_tz` 변경이 필요합니다.",
        RuntimeWarning,
        stacklevel=2,
    )
    return KST


def display(value: TimestampLike, tz: Optional[tzinfo] = None, *, default: str = "-") -> str:
    """현지 시각 문자열 'YYYY-MM-DD HH:MM:SS'. 값이 없으면 default."""
    dt = parse_ts(value)
    if dt is None:
        return default
    return dt.astimezone(tz or KST).strftime("%Y-%m-%d %H:%M:%S")


def humanize_sec(seconds: Optional[float]) -> str:
    """초를 사람이 읽는 길이로: 45s, 12m, 2h18m, 3d4h."""
    if seconds is None:
        return "-"
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "-"
    sign = "-" if total < 0 else ""
    total = abs(total)
    if total < 60:
        return f"{sign}{total}s"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{sign}{minutes}m" if sec == 0 else f"{sign}{minutes}m{sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{sign}{hours}h" if minutes == 0 else f"{sign}{hours}h{minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{sign}{days}d" if hours == 0 else f"{sign}{days}d{hours}h"


def parse_duration(value: Any) -> int:
    """'90', '30m', '1h30m', '2d' 같은 기간 문자열을 초로. 0 이하면 오류."""
    if isinstance(value, bool):
        raise ValueError(f"기간이 아닙니다: {value!r}")
    if isinstance(value, (int, float)):
        seconds = int(value)
        if seconds <= 0:
            raise ValueError(f"기간은 0보다 커야 합니다: {value!r}")
        return seconds
    if not isinstance(value, str):
        raise ValueError(f"기간이 아닙니다: {value!r}")
    text = value.strip().lower()
    if not text:
        raise ValueError("기간이 비었습니다")
    if text.isdigit():
        seconds = int(text)
        if seconds <= 0:
            raise ValueError(f"기간은 0보다 커야 합니다: {value!r}")
        return seconds
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    total = 0
    index = 0
    matched = False
    while index < len(text):
        digits_start = index
        while index < len(text) and text[index].isdigit():
            index += 1
        if digits_start == index:
            raise ValueError(f"기간 형식이 아닙니다: {value!r}")
        number = int(text[digits_start:index])
        if index >= len(text) or text[index] not in units:
            raise ValueError(f"기간 단위가 없습니다(s/m/h/d): {value!r}")
        total += number * units[text[index]]
        index += 1
        matched = True
    if not matched or total <= 0:
        raise ValueError(f"기간은 0보다 커야 합니다: {value!r}")
    return total


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Union[str, Path], chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tail_text(data: bytes, limit: int) -> str:
    """마지막 limit 바이트만 UTF-8로. 경계에서 깨진 문자는 replace."""
    if limit <= 0:
        return ""
    chunk = data[-limit:] if len(data) > limit else data
    return chunk.decode("utf-8", errors="replace")


def json_default(value: Any) -> Any:  # json.dumps(default=...)용
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"JSON으로 바꿀 수 없는 값: {type(value).__name__}")
