"""T33~T47 — 상태 전이·프로브·운영자 명령."""

from __future__ import annotations

import unittest

from tests.helpers import make_guard, net_failing

from circuit_guard.errors import GuardError
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, WindowSpec


def failing() -> None:
    raise RuntimeError("downstream failed")


class TransitionTests(unittest.TestCase):
    def _opened(self, **kwargs):
        policy = BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0)
        for key, value in kwargs.items():
            setattr(policy, key, value) if False else None
        policy = BreakerPolicy(**{**policy.__dict__, **kwargs}) if kwargs else policy
        guard = make_guard(policy)
        guard.invoke(failing, name="s")
        guard.invoke(failing, name="s")
        return guard

    def test_t33_open_rejects_with_retry_after_and_rowcount(self) -> None:
        guard = self._opened()
        decision = guard.before_call("s")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "open")
        self.assertGreater(decision.retry_after or 0, 0)
        # 실패한 claim은 상태를 바꾸지 않는다(rowcount 0 → generation 불변)
        generation = guard.status("s")[0].row.generation
        with guard.store.transaction():
            self.assertFalse(guard.store.claim_probe("s", "x", 1.0, guard.clock.wall()))
        self.assertEqual(guard.status("s")[0].row.generation, generation)
        guard.close(wait=False)

    def test_t34_open_expiry_claims_probe(self) -> None:
        guard = self._opened()
        before = guard.status("s")[0].row.generation
        guard.clock.advance(31)
        decision = guard.before_call("s")
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.state, "half_open")
        self.assertEqual(decision.permit.generation, before + 1)
        guard.close(wait=False)

    def test_t35_second_permit_probe_in_flight(self) -> None:
        guard = self._opened()
        guard.clock.advance(31)
        self.assertTrue(guard.before_call("s").allowed)
        second = guard.before_call("s")
        self.assertFalse(second.allowed)
        self.assertEqual(second.reason, "probe_in_flight")
        guard.close(wait=False)

    def test_t36_probe_success_closes_and_clears_window(self) -> None:
        guard = self._opened()
        guard.clock.advance(31)
        result = guard.invoke(lambda: 1, name="s")
        self.assertIs(result.outcome, Outcome.SUCCESS)
        status = guard.status("s")[0]
        self.assertEqual(status.state, "closed")
        self.assertEqual(status.window.calls, 0)
        self.assertEqual(status.row.trip_count, 1)
        guard.close(wait=False)

    def test_t37_probe_failure_reopens_with_backoff_2(self) -> None:
        guard = self._opened()
        guard.clock.advance(31)
        now = guard.clock.wall()
        guard.invoke(failing, name="s")
        status = guard.status("s")[0]
        self.assertEqual(status.state, "open")
        self.assertEqual(status.row.trip_count, 2)
        duration = (status.row.open_until or 0) - now
        self.assertGreaterEqual(duration, 30.0)
        self.assertLessEqual(duration, 60.0 * 1.2 + 1e-6)
        guard.close(wait=False)

    def test_t38_three_failures_backoff_capped(self) -> None:
        guard = self._opened(open_jitter=0.0, open_multiplier=2.0, open_duration=30.0,
                             open_duration_max=100.0)
        durations = [(guard.status("s")[0].row.open_until or 0) - guard.clock.wall()]
        for expected in (60.0, 100.0):
            guard.clock.advance(durations[-1] + 0.1)
            guard.invoke(failing, name="s")
            durations.append((guard.status("s")[0].row.open_until or 0) - guard.clock.wall())
        self.assertAlmostEqual(durations[0], 30.0, delta=0.5)
        self.assertAlmostEqual(durations[1], 60.0, delta=0.5)
        self.assertAlmostEqual(durations[2], 100.0, delta=0.5)
        guard.close(wait=False)

    def test_t39_open_duration_jitter_bounds(self) -> None:
        for seed in range(20):
            guard = self._opened(open_jitter=0.2, open_duration=30.0, open_multiplier=2.0)
            duration = (guard.status("s")[0].row.open_until or 0) - guard.clock.wall()
            self.assertGreaterEqual(duration, 15.0)
            self.assertLessEqual(duration, 36.0 + 1e-6)
            guard.close(wait=False)

    def test_t40_expired_probe_recovers_to_open(self) -> None:
        guard = self._opened(probe_ttl=40.0)
        guard.clock.advance(31)
        self.assertTrue(guard.before_call("s").allowed)
        guard.clock.advance(41)
        decision = guard.before_call("s")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "probe_abandoned")
        status = guard.status("s")[0]
        self.assertEqual(status.state, "open")
        self.assertEqual(status.row.trip_count, 2)
        self.assertEqual(status.window.calls, 3)   # 실패 2 + 만료 프로브 1
        self.assertIn("CG-W002", {e.code for e in guard.events("s", 20)})
        guard.close(wait=False)

    def test_t41_abandon_returns_probe_without_failure(self) -> None:
        guard = self._opened()
        guard.clock.advance(31)
        decision = guard.before_call("s")
        self.assertTrue(decision.allowed)
        before = guard.status("s")[0]
        guard.abandon("s", decision.permit, "bulkhead_full")
        after = guard.status("s")[0]
        self.assertEqual(after.state, "open")
        self.assertEqual(after.row.trip_count, before.row.trip_count)
        self.assertEqual(after.window.calls, before.window.calls)
        self.assertIn("CG-W020", {e.code for e in guard.events("s", 20)})
        self.assertTrue(guard.before_call("s").allowed)   # 즉시 재프로브
        guard.close(wait=False)

    def test_t42_trip_duration(self) -> None:
        guard = make_guard(BreakerPolicy())
        guard.trip("s", duration=60.0)
        self.assertFalse(guard.before_call("s").allowed)
        guard.clock.advance(59)
        self.assertFalse(guard.before_call("s").allowed)
        guard.clock.advance(2)
        self.assertTrue(guard.before_call("s").allowed)
        guard.close(wait=False)

    def test_t43_trip_force(self) -> None:
        guard = make_guard(BreakerPolicy())
        guard.trip("s", force=True, reason="maintenance")
        for _ in range(3):
            decision = guard.before_call("s")
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason, "forced_open")
        guard.clock.advance(10 ** 6)
        self.assertFalse(guard.before_call("s").allowed)
        guard.close(wait=False)

    def test_t44_reset(self) -> None:
        guard = self._opened()
        row = guard.reset("s")
        self.assertEqual(row.state, "closed")
        self.assertEqual(row.trip_count, 0)
        self.assertEqual(guard.status("s")[0].window.calls, 0)
        self.assertTrue(guard.before_call("s").allowed)
        guard.close(wait=False)

    def test_t45_disable_allows_without_window(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
        guard.disable("s")
        result = guard.invoke(lambda: 7, name="s")
        self.assertIs(result.outcome, Outcome.SUCCESS)
        status = guard.status("s")[0]
        self.assertEqual(status.state, "disabled")
        self.assertEqual(status.window.calls, 0)
        guard.close(wait=False)

    def test_t46_enable_closes(self) -> None:
        guard = self._opened()
        row = guard.enable("s")
        self.assertEqual(row.state, "closed")
        self.assertTrue(guard.before_call("s").allowed)
        guard.close(wait=False)

    def test_t47_metrics_only_never_opens(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
        guard.breaker.set_state("s", "metrics_only", "observe")
        for _ in range(5):
            guard.invoke(failing, name="s")
        status = guard.status("s")[0]
        self.assertEqual(status.state, "metrics_only")
        self.assertEqual(status.window.calls, 5)
        self.assertTrue(guard.before_call("s").allowed)
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
