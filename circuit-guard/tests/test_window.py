"""T25~T32 — 슬라이딩 윈도우·판정 (Memory·SQLite 동일 실행)."""

from __future__ import annotations

import unittest

from tests.helpers import TempDirMixin, make_guard

from circuit_guard.clock import ManualClock
from circuit_guard.guard import Guard
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, GuardConfig, WindowSpec
from circuit_guard.store.memory import MemoryStore
from circuit_guard.store.sqlite import SqliteStore


class WindowTests(TempDirMixin, unittest.TestCase):
    def _guard(self, store_kind: str, policy: BreakerPolicy) -> Guard:
        clock = ManualClock()
        store = MemoryStore(clock=clock) if store_kind == "memory" else SqliteStore(
            self.db_path(f"{store_kind}.db"), clock=clock)
        import random
        from circuit_guard.clock import Session
        return Guard(GuardConfig(breakers={"s": policy}), store, clock, random.Random(7),
                     Session.new(clock))

    def _record(self, guard: Guard, outcome: Outcome, times: int, duration: float = 0.01) -> None:
        for _ in range(times):
            decision = guard.before_call("s")
            self.assertTrue(decision.allowed)
            guard.record("s", decision.permit, outcome, duration)

    def test_t25_count_window_keeps_last_n(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=100,
                                                        window=WindowSpec("count", 20, 10)))
                self._record(guard, Outcome.SUCCESS, 25)
                self.assertEqual(guard.status("s")[0].window.calls, 20)
                self.assertEqual(guard.status("s")[0].row.total_calls, 25)
                guard.close(wait=False)

    def test_t26_nine_failures_keeps_closed(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=10, failure_rate=0.5))
                self._record(guard, Outcome.FAILURE, 9)
                self.assertEqual(guard.status("s")[0].state, "closed")
                guard.close(wait=False)

    def test_t27_tenth_failure_opens(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                policy = BreakerPolicy(minimum_calls=10, failure_rate=0.5, open_duration=30.0,
                                       open_jitter=0.2)
                guard = self._guard(kind, policy)
                now = guard.clock.wall()
                self._record(guard, Outcome.FAILURE, 10)
                status = guard.status("s")[0]
                self.assertEqual(status.state, "open")
                self.assertEqual(status.row.trip_count, 1)
                self.assertIsNotNone(status.row.opened_at)
                duration = (status.row.open_until or 0) - now
                self.assertGreaterEqual(duration, 30.0 * 0.5)
                self.assertLessEqual(duration, 30.0 * 1.2 + 0.001)
                guard.close(wait=False)

    def test_t28_slow_rate_opens(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=10, slow_rate=0.5,
                                                        failure_rate=0.9, slow_after=5.0,
                                                        timeout=10.0))
                self._record(guard, Outcome.SUCCESS, 4, duration=0.1)
                self._record(guard, Outcome.SUCCESS, 6, duration=6.0)
                status = guard.status("s")[0]
                self.assertEqual(status.state, "open")
                self.assertAlmostEqual(status.window.slow_rate, 0.6)
                guard.close(wait=False)

    def test_t29_ignored_excluded_from_denominator(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=10, failure_rate=0.5))
                self._record(guard, Outcome.IGNORED, 8)
                self._record(guard, Outcome.FAILURE, 2)
                status = guard.status("s")[0]
                self.assertEqual(status.window.calls, 2)
                self.assertEqual(status.state, "closed")
                self.assertEqual(status.row.total_ignored, 8)
                guard.close(wait=False)

    def test_t30_time_window_excludes_old(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=100,
                                                        window=WindowSpec("time", 60, 10)))
                self._record(guard, Outcome.SUCCESS, 5)
                guard.clock.advance(61)
                self._record(guard, Outcome.SUCCESS, 3)
                self.assertEqual(guard.status("s")[0].window.calls, 3)
                guard.close(wait=False)

    def test_t31_rejects_and_unknown_not_samples(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=100, failure_rate=0.5))
                self._record(guard, Outcome.SUCCESS, 20)
                guard.trip("s", duration=1000.0)
                for _ in range(100):
                    decision = guard.before_call("s")
                    self.assertFalse(decision.allowed)
                status = guard.status("s")[0]
                self.assertEqual(status.window.calls, 20)
                self.assertEqual(status.row.total_rejected, 100)
                guard.close(wait=False)

    def test_t32_totals_survive_window_slide(self) -> None:
        for kind in ("memory", "sqlite"):
            with self.subTest(store=kind):
                guard = self._guard(kind, BreakerPolicy(minimum_calls=100,
                                                        window=WindowSpec("count", 10, 5)))
                self._record(guard, Outcome.SUCCESS, 15)
                status = guard.status("s")[0]
                self.assertEqual(status.window.calls, 10)
                self.assertEqual(status.row.total_calls, 15)
                guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
