"""Five-field cron parsing for schedule/interval cross-checks.

cron-guard does not schedule anything; the agent's scheduler does. But a
registration that says ``--schedule "0 9 * * *"`` with ``--interval 7d`` will go
silent for six days while the staleness check waits a week. Parsing the
expression is enough to compare it with the expected interval and warn.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Sequence

FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
FIELD_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")
_MONTH_NAMES = {
    name: index
    for index, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
        start=1,
    )
}
_DOW_NAMES = {name: index for index, name in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))}


def _value(token: str, low: int, high: int, names: dict[str, int]) -> int:
    text = token.strip().lower()
    if names and text in names:
        return names[text]
    try:
        number = int(text, 10)
    except ValueError as exc:
        raise ValueError(f"숫자가 아닙니다: {token!r}") from exc
    if number < low or number > high:
        raise ValueError(f"범위를 벗어났습니다: {number} ({low}-{high})")
    return number


def _parse_field(text: str, low: int, high: int, names: Optional[dict[str, int]] = None) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError("빈 필드")
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            try:
                step = int(step_text, 10)
            except ValueError as exc:
                raise ValueError(f"간격이 숫자가 아닙니다: {step_text!r}") from exc
            if step <= 0:
                raise ValueError("간격은 1 이상이어야 합니다")
        if part in ("*", ""):
            start, end = low, high
        elif "-" in part:
            left, right = part.split("-", 1)
            start = _value(left, low, high, names or {})
            end = _value(right, low, high, names or {})
        else:
            single = _value(part, low, high, names or {})
            start, end = (single, high) if step != 1 else (single, single)
        if start > end:
            raise ValueError(f"범위의 시작이 끝보다 큽니다: {part!r}")
        values.update(range(start, end + 1, step))
    return values


def parse_cron(expression: str) -> list[set[int]]:
    """Parse five fields into value sets. Raises ``ValueError`` when invalid."""
    fields = str(expression).split()
    if len(fields) != 5:
        raise ValueError(f"cron 식은 5개 필드여야 합니다 (받은 값: {len(fields)}개)")
    parsed: list[set[int]] = []
    for index, field_text in enumerate(fields):
        low, high = FIELD_RANGES[index]
        names = _MONTH_NAMES if index == 3 else (_DOW_NAMES if index == 4 else None)
        parsed.append(_parse_field(field_text, low, high, names))
    # POSIX: 7 is Sunday as well.
    if 7 in parsed[4]:
        parsed[4].discard(7)
        parsed[4].add(0)
    return parsed


def looks_like_cron(expression: str) -> bool:
    """Heuristic: five whitespace-separated fields of cron-ish characters."""
    fields = str(expression).split()
    if len(fields) != 5:
        return False
    allowed = set("0123456789*/,-abcdefghijklmnopqrstuvwxyz")
    return all(field and set(field.lower()) <= allowed for field in fields)


def matches(parsed: Sequence[set[int]], moment: datetime) -> bool:
    minute, hour, dom, month, dow = (set(field) for field in parsed)
    if moment.minute not in minute or moment.hour not in hour or moment.month not in month:
        return False
    dom_restricted = dom != set(range(1, 32))
    dow_restricted = dow != set(range(0, 7))
    weekday = (moment.weekday() + 1) % 7  # Monday=0 -> Sunday=0
    if dom_restricted and dow_restricted:
        return moment.day in dom or weekday in dow
    return moment.day in dom and weekday in dow


def gaps_seconds(expression: str, *, start: datetime | None = None, days: int = 14) -> list[int]:
    """Gaps between consecutive matching minutes over ``days`` (wrapping).

    The scan covers the whole horizon. An earlier 5000-hit cap silently truncated
    frequent schedules (``* * * * *``) and then reported a bogus multi-day gap in
    the wrap-around sample, which made ``interval_warning`` fire on perfectly
    aligned registrations.
    """
    parsed = parse_cron(expression)
    horizon_minutes = max(1, min(int(days), 366)) * 24 * 60
    moment = (start or datetime(2026, 1, 1, 0, 0, 0)).replace(second=0, microsecond=0)
    hits: list[datetime] = []
    for _ in range(horizon_minutes):
        if matches(parsed, moment):
            hits.append(moment)
        moment += timedelta(minutes=1)
    if len(hits) < 2:
        return []
    gaps = [int((hits[i + 1] - hits[i]).total_seconds()) for i in range(len(hits) - 1)]
    period = horizon_minutes * 60
    gaps.append(int((hits[0] + timedelta(seconds=period) - hits[-1]).total_seconds()))
    return gaps


def interval_warning(
    expression: str, expected_interval_sec: int, *, tolerance: float = 0.5
) -> Optional[str]:
    """Return a human message when the cron expression and interval disagree."""
    if not looks_like_cron(expression):
        # A description such as "매일 09:00" is allowed; nothing to compare.
        # A string of only cron punctuation/digits with the wrong field count
        # is almost certainly a typo worth pointing out.
        fields = str(expression).split()
        if fields and all(set(field) <= set("0123456789*/,-abcp") for field in fields):
            return f"--schedule {expression!r}: cron 식은 5개 필드여야 합니다 (지금 {len(fields)}개)"
        return None
    try:
        gaps = gaps_seconds(expression)
    except ValueError as exc:
        return f"--schedule을 cron 식으로 해석하지 못했습니다: {exc}"
    if not gaps:
        return f"--schedule {expression!r}이 14일 안에 1회 이하로 실행됩니다 — 의도한 것인가요?"
    longest = max(gaps)
    shortest = min(gaps)
    expected = max(1, int(expected_interval_sec))
    if longest > expected * (1 + tolerance):
        return (
            f"--schedule {expression!r}의 최대 간격은 {longest}초인데 --interval은 "
            f"{expected}초입니다 — 실제 실행 간격이 더 길면 STALE 판정이 늦습니다"
        )
    if shortest * (1 + tolerance) < expected:
        return (
            f"--schedule {expression!r}의 최소 간격은 {shortest}초인데 --interval은 "
            f"{expected}초입니다 — 실제로 더 자주 돈다면 주기 설정을 확인하세요"
        )
    return None
