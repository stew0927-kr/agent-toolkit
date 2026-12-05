"""Clocks.  Wall clock is persisted, monotonic clock never is (D4 / CK-03)."""

from __future__ import annotations

import time


class Clock:
    """Two time sources, injected so tests never sleep."""

    def wall(self) -> float:  # pragma: no cover - interface
        raise NotImplementedError

    def monotonic(self) -> float:  # pragma: no cover - interface
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class RealClock(Clock):
    def wall(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class ManualClock(Clock):
    """Deterministic clock for tests and selftest."""

    def __init__(self, wall0: float = 1_760_000_000.0, mono0: float = 0.0):
        self._wall = float(wall0)
        self._mono = float(mono0)

    def wall(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._wall += float(seconds)
            self._mono += float(seconds)

    def set_wall(self, value: float) -> None:
        self._wall = float(value)

    def advance(self, seconds: float) -> None:
        self._wall += float(seconds)
        self._mono += float(seconds)

    def advance_wall(self, seconds: float) -> None:
        """Move only the wall clock (jump / clock skew)."""
        self._wall += float(seconds)

    def reboot(self) -> None:
        """Reboot: monotonic restarts at 0, wall clock keeps going."""
        self._mono = 0.0
