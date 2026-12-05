"""T01~T05 — 시계·기본·Outcome."""

from __future__ import annotations

import unittest

from tests.helpers import ROOT

from circuit_guard.clock import ManualClock, RealClock
from circuit_guard.guard import CallResult
from circuit_guard.outcome import Outcome, classify_status


class ClockTests(unittest.TestCase):
    def test_t01_manual_clock_advance_and_sleep(self) -> None:
        clock = ManualClock(mono=100.0, wall_time=1_700_000_000.0)
        clock.sleep(1.5)
        self.assertEqual(clock.monotonic(), 101.5)
        self.assertEqual(clock.wall_time, 1_700_000_001.5)
        self.assertEqual(clock.sleeps, [1.5])
        clock.advance(2.0)
        self.assertEqual(clock.monotonic(), 103.5)
        self.assertAlmostEqual(clock.wall() - 1_700_000_000.0, 3.5)

    def test_t02_real_clock_monotonic_non_decreasing(self) -> None:
        clock = RealClock()
        first = clock.monotonic()
        second = clock.monotonic()
        self.assertGreaterEqual(second, first)

    def test_t03_outcome_ok_matrix(self) -> None:
        self.assertTrue(CallResult("n", Outcome.SUCCESS).ok)
        self.assertTrue(CallResult("n", Outcome.IGNORED).ok)
        for outcome in (Outcome.FAILURE, Outcome.TIMEOUT, Outcome.REJECTED_OPEN,
                        Outcome.REJECTED_BULKHEAD, Outcome.UNKNOWN):
            self.assertFalse(CallResult("n", outcome).ok, outcome)
        self.assertFalse(CallResult("n", Outcome.UNKNOWN, attempts=0).called)
        self.assertTrue(CallResult("n", Outcome.UNKNOWN, attempts=1).called)

    def test_t04_classify_status_200(self) -> None:
        result = classify_status(200)
        self.assertIs(result.outcome, Outcome.SUCCESS)
        self.assertFalse(result.retryable)

    def test_t05_classify_status_204_304(self) -> None:
        self.assertIs(classify_status(204).outcome, Outcome.SUCCESS)
        self.assertIs(classify_status(304).outcome, Outcome.SUCCESS)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
