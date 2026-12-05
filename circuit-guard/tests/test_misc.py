"""T109, T111 — 데드라인 안의 busy_timeout·종료 지연."""

from __future__ import annotations

import time
import unittest

from tests.helpers import real_guard

from circuit_guard.clock import ManualClock, RealClock
from circuit_guard.deadline import Deadline
from circuit_guard.policy import BreakerPolicy


class MiscTests(unittest.TestCase):
    def test_t109_busy_timeout_within_deadline(self) -> None:
        clock = ManualClock()
        deadline = Deadline(1.0, clock)
        clock.advance(0.8)
        value = deadline.busy_timeout_ms(5000)
        self.assertLessEqual(value, 200)
        self.assertGreaterEqual(value, 0)

    def test_t111_close_is_fast_with_stuck_worker(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.05, max_elapsed=0.3,
                                         slow_after=0.01))
        result = guard.invoke(time.sleep, 1.5, name="s")
        self.assertEqual(result.outcome.value, "timeout")
        started = time.monotonic()
        guard.close(wait=False)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
