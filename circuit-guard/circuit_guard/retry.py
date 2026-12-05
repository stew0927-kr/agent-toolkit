"""재시도 — 지터·`Retry-After`·중단 가능한 수면·토큰 버킷."""

from __future__ import annotations

import math
import threading
from email.utils import parsedate_to_datetime
from typing import Any

JITTER_MODES = ("none", "full", "equal", "decorrelated")
SLEEP_CHUNK = 0.05
BUDGET_MIN_REFILL = 3600.0   # 1시간마다 최소 1토큰


def parse_retry_after_checked(value: Any, now_wall: float) -> tuple[float | None, str | None]:
    """`Retry-After` 파싱. (초, 오류사유)를 돌려준다.

    없으면 `(None, None)`, 해석 불가면 `(None, "parse")`.
    과거 날짜·음수는 0으로 clamp(JT-05: 2015년 날짜 → −351,004,254초).
    """
    if value is None:
        return None, None
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isnan(number):
            return float("inf"), None
        return max(0.0, number), None
    text = str(value).strip()
    if not text:
        return None, None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if math.isnan(seconds):
            return float("inf"), None
        if math.isinf(seconds):
            return float("inf"), None
        return max(0.0, seconds), None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None, "parse"
    if when is None:
        return None, "parse"
    try:
        epoch = when.timestamp()
    except (OverflowError, OSError, ValueError):
        return None, "parse"
    return max(0.0, epoch - now_wall), None


def parse_retry_after(value: Any, now_wall: float) -> float | None:
    seconds, _error = parse_retry_after_checked(value, now_wall)
    return seconds


def backoff_delay(policy: Any, attempt: int, rng: Any, *, prev: float | None = None,
                  retry_after: float | None = None) -> float:
    """`attempt`(1 = 첫 재시도)에 대한 대기 시간.

    `Retry-After`가 있으면 그것을 우선하고 `retry_after_max`로 자른다(R6).
    """
    if attempt < 1:
        attempt = 1
    if retry_after is not None:
        cap_ra = float(getattr(policy, "retry_after_max", 30.0))
        return max(0.0, min(float(retry_after), cap_ra))
    base = float(getattr(policy, "base_delay", 0.25))
    max_delay = float(getattr(policy, "max_delay", 5.0))
    mode = str(getattr(policy, "jitter", "full"))
    min_delay = float(getattr(policy, "min_retry_delay", 0.01))
    cap = min(max_delay, base * (2.0 ** (attempt - 1)))
    if cap <= 0:
        return 0.0
    if mode == "none":
        value = cap
    elif mode == "equal":
        value = cap / 2.0 + rng.uniform(0.0, cap / 2.0)
    elif mode == "decorrelated":
        previous = base if prev is None else max(base, prev)
        value = min(max_delay, rng.uniform(base, previous * 3.0))
    else:  # full (기본)
        value = rng.uniform(0.0, cap)
    return max(min_delay, value)


def sleep_interruptible(clock: Any, seconds: float, stop_event: threading.Event | None = None,
                        should_abort: Any = None) -> bool:
    """True=완료, False=중단. 50ms 청크로 이벤트를 확인한다(F-09)."""
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        if stop_event is not None and stop_event.is_set():
            return False
        if should_abort is not None and should_abort():
            return False
        chunk = min(SLEEP_CHUNK, remaining)
        clock.sleep(chunk)
        remaining -= chunk
    return not (stop_event is not None and stop_event.is_set())


class RetryBudget:
    """이름별 재시도 토큰 버킷. 실제 원자성은 `Store.budget_take()`가 보장한다."""

    __slots__ = ("store", "name", "ratio", "burst", "clock", "enabled")

    def __init__(self, store: Any, name: str, policy: Any, clock: Any, enabled: bool = True) -> None:
        self.store = store
        self.name = name
        self.ratio = float(getattr(policy, "budget_ratio", 0.2))
        self.burst = int(getattr(policy, "budget_burst", 10))
        self.clock = clock
        self.enabled = enabled

    def take(self) -> bool:
        if not self.enabled:
            return True
        return self.store.budget_take(self.name, self.ratio, self.burst, self.clock.wall())
