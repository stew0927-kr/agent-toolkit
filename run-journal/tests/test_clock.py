"""T07~T12 — clocks: wall time is persisted, monotonic time never is."""

from __future__ import annotations

import unittest

from run_journal.clock import ManualClock, RealClock
from run_journal.render import iso
from support import Base


class ClockTests(Base):
    def test_t07_real_clock_is_a_float_that_does_not_go_back(self) -> None:
        clock = RealClock()
        values = [clock.wall() for _ in range(100)]
        self.assertTrue(all(isinstance(v, float) for v in values))
        self.assertEqual(values, sorted(values))

    def test_t08_epoch_to_iso_milliseconds(self) -> None:
        self.assertEqual(iso(1_700_000_000.123456), "2023-11-14T22:13:20.123Z")

    def test_t09_reboot_does_not_stop_orphan_recovery(self) -> None:
        self.start("r", ["a"])
        self.claim("a", ttl_s=60)
        self.clock.advance(61)
        self.clock.reboot()
        self.assertEqual(self.clock.monotonic(), 0.0)
        report = self.j.sweep(policy="timeout", skip_on_clock_jump=False)
        self.assertEqual(report.timed_out, 1)

    def test_t10_wall_clock_backwards_is_only_a_warning(self) -> None:
        self.start("r", ["a"])
        self.clock.advance_wall(-3600)
        self.claim("a", pure=True)
        self.assertIn("W001", self.j.warnings)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t11_forward_jump_skips_one_sweep(self) -> None:
        self.start("r", ["a"])
        self.claim("a", ttl_s=60)
        self.clock.advance_wall(4000)
        first = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertTrue(first.skipped)
        self.assertEqual(first.timed_out, 0)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")
        second = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(second.timed_out, 1)

    def test_t12_remaining_is_clamped_at_zero(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.clock.advance(5)
        state = self.j.heartbeat("r", "a", token=token, extend_s=10)
        self.assertGreaterEqual(state.remaining_s, 0.0)
        self.assertLessEqual(state.remaining_s, state.lease_expires_at - self.clock.wall())
        self.clock.advance(600)
        self.assertEqual(self.exit_of(lambda: self.j.heartbeat("r", "a", token=token)), 13)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
