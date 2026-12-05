"""전체 데드라인 — wall-clock 예산 강제.

소켓 타임아웃은 연산별 상한이지 호출 전체 상한이 아니다(실측 TO-01: 1.21초 성공).
`Deadline`이 `max_elapsed`를 강제하고, 모든 수면·시도 타임아웃을 그 안으로 clamp한다.
"""

from __future__ import annotations

from typing import Any

MIN_ATTEMPT = 0.05
HARD_GRACE = 2.0


class Deadline:
    __slots__ = ("budget", "clock", "started")

    def __init__(self, budget: float, clock: Any, started: float | None = None) -> None:
        self.budget = float(budget)
        self.clock = clock
        self.started = clock.monotonic() if started is None else float(started)

    def elapsed(self) -> float:
        return self.clock.monotonic() - self.started

    def remaining(self) -> float:
        return max(0.0, self.budget - self.elapsed())

    def reserve(self) -> float:
        return min(0.5, max(0.05, 0.02 * self.budget))

    def attempt_timeout(self, request: float, harvest: float = 0.0) -> float | None:
        usable = self.remaining() - self.reserve() - harvest
        if usable < MIN_ATTEMPT:
            return None
        return min(float(request), usable)

    def can_sleep(self, seconds: float) -> float | None:
        usable = self.remaining() - self.reserve() - MIN_ATTEMPT
        if usable <= 0:
            return None
        return min(float(seconds), usable)

    def busy_timeout_ms(self, configured_ms: int) -> int:
        available = self.remaining() - self.reserve()
        return max(0, min(int(configured_ms), int(available * 1000.0)))

    def grace(self, requested: float = HARD_GRACE) -> float:
        """하드 모드의 SIGTERM→SIGKILL 사이 시간. 남은 예산으로 clamp(MJ-6)."""
        available = self.remaining() - 0.2
        if available <= 0:
            return 0.0
        return min(float(requested), available)

    def harvest(self, requested_grace: float = HARD_GRACE) -> float:
        """SIGTERM→SIGKILL→회수에 떼어 둘 시간. 예산의 절반을 넘지 않는다(MJ-6)."""
        grace = self.grace(requested_grace)
        cap = max(0.0, self.remaining() * 0.5 - self.reserve())
        if cap <= 0:
            return 0.0
        return min(grace + 0.1, cap)
