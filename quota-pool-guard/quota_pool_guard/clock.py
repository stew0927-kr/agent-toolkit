"""시계 — `now()` 하나뿐 (`docs/PLAN.md` §2.4, D14).

영속 데이터 비교에 단조 시계를 쓰지 않는다. 테스트는 `ManualClock`을
주입한다(환경변수 우회 금지).
"""

from __future__ import annotations

import os
import time


class Clock:
    """초 단위 epoch 시계."""

    def now(self) -> int:  # pragma: no cover - 인터페이스
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> int:
        return int(time.time())


class ManualClock(Clock):
    """테스트·selftest용 고정 시계."""

    def __init__(self, start: int) -> None:
        self._now = int(start)

    def now(self) -> int:
        return self._now

    def set(self, value: int) -> int:
        self._now = int(value)
        return self._now

    def advance(self, seconds: int) -> int:
        self._now += int(seconds)
        return self._now

    # --- 테스트 편의 별칭 ---
    def set_now(self, value: int) -> int:
        return self.set(value)

    def tick(self, seconds: int) -> int:
        return self.advance(seconds)


def clock_from_env(environ: dict[str, str] | None = None) -> Clock:
    """`QPG_NOW`은 `QPG_TESTING=1`일 때만 유효하다(§2.4)."""
    env = os.environ if environ is None else environ
    if env.get("QPG_TESTING") == "1" and env.get("QPG_NOW"):
        try:
            return ManualClock(int(env["QPG_NOW"]))
        except ValueError:
            return SystemClock()
    return SystemClock()


def manual_clock_allowed(meta_value: str | None) -> bool:
    """`meta.testing_clock='manual'`이 함께 있어야 수동 시계가 유효하다."""
    if os.environ.get("QPG_TESTING") != "1":
        return False
    return meta_value == "manual"
