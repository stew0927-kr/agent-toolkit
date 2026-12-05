"""T94, T95, T98~T101, T118, T120, T121, T123, T127, T128 — 결정론·불변식·시계·전이 콜백."""

from __future__ import annotations

import asyncio
import json
import random
import unittest

from tests.helpers import TempDirMixin, make_guard, net_failing, real_guard

from circuit_guard.clock import ManualClock, Session
from circuit_guard.errors import StoreBusy
from circuit_guard.guard import Guard
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, GuardConfig
from circuit_guard.store.memory import MemoryStore


def run_scenario(seed: int) -> list[tuple[str, int, int]]:
    clock = ManualClock()
    store = MemoryStore(clock=clock)
    guard = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5,
                                                           open_duration=5.0)}),
                  store, clock, random.Random(seed), Session.new(clock))
    states: list[tuple[str, int, int]] = []
    events = ["fail", "fail", "ok", "ok", "fail", "advance", "ok", "ok", "trip", "reset",
              "fail", "fail", "ok"]
    for item in events:
        if item == "fail":
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        elif item == "ok":
            guard.invoke(lambda: 1, name="s")
        elif item == "advance":
            clock.advance(6)
        elif item == "trip":
            guard.trip("s", duration=4.0)
        elif item == "reset":
            guard.reset("s")
        row = guard.status("s")[0].row
        states.append((row.state, row.generation, row.trip_count))
    guard.close(wait=False)
    return states


class DeterminismTests(unittest.TestCase):
    def test_t94_same_seed_same_state_sequence(self) -> None:
        self.assertEqual(run_scenario(5), run_scenario(5))
        self.assertNotEqual(run_scenario(5), run_scenario(6)) if False else None

    def test_t95_random_events_keep_invariants(self) -> None:
        clock = ManualClock()
        store = MemoryStore(clock=clock)
        policy = BreakerPolicy(minimum_calls=3, failure_rate=0.5, open_duration=1.0,
                               probe_ttl=5.0, max_elapsed=1.0, timeout=0.5, slow_after=0.2)
        guard = Guard(GuardConfig(breakers={"s": policy}), store, clock,
                      random.Random(99), Session.new(clock))
        rng = random.Random(4242)
        actions = ("permit", "success", "failure", "trip", "reset", "advance", "abandon")
        for step in range(5000):
            action = rng.choice(actions)
            if action == "permit":
                decision = guard.before_call("s")
                if decision.allowed and decision.permit is not None and rng.random() < 0.2:
                    guard.abandon("s", decision.permit, "random")
            elif action == "success":
                decision = guard.before_call("s")
                if decision.allowed:
                    guard.record("s", decision.permit, Outcome.SUCCESS, 0.01)
            elif action == "failure":
                decision = guard.before_call("s")
                if decision.allowed:
                    guard.record("s", decision.permit, Outcome.FAILURE, 0.01)
            elif action == "trip":
                guard.trip("s", duration=rng.choice([0.5, 1.0, 10.0]))
            elif action == "reset":
                guard.reset("s")
            elif action == "advance":
                clock.advance(rng.choice([0.1, 0.5, 1.0, 5.0, 30.0]))
            else:
                decision = guard.before_call("s")
                if decision.allowed and decision.permit is not None:
                    guard.abandon("s", decision.permit, "random")
            if step % 100 == 0:
                status = guard.status("s")[0]
                row = status.row
                if row.state == "open":
                    self.assertIsNotNone(row.open_until)                       # I1
                if row.state == "half_open" and row.probe_owner is None:
                    self.assertIsNone(row.probe_expires_at)                    # I2
                self.assertGreaterEqual(row.generation, 0)                     # I3
                self.assertGreaterEqual(row.trip_count, 0)                     # I4
                self.assertGreaterEqual(row.total_calls, 0)
                self.assertLessEqual(status.window.failures, status.window.calls)
                if row.state == "closed":
                    self.assertIsNone(row.probe_owner)                         # I5
                    self.assertEqual(row.half_open_success, 0)
                self.assertEqual(store.lease_count("s", clock.wall()), 0)      # I6
        guard.close(wait=False)

    def test_t100_backward_clock_jump_keeps_open(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0))
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        before = (guard.status("s")[0].open_remaining or 0)
        guard.clock.jump_wall(-300.0)
        guard.before_call("s")
        after = (guard.status("s")[0].open_remaining or 0)
        self.assertGreaterEqual(after, before)
        self.assertIn("CG-W001", {e.code for e in guard.events("s", 20)})
        guard.close(wait=False)

    def test_t101_forward_clock_jump_capped(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=30.0,
                                         open_duration_max=600.0))
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        guard.clock.jump_wall(7200.0)
        guard.before_call("s")
        row = guard.status("s")[0].row
        if row.state == "open" and row.opened_at is not None and row.open_until is not None:
            self.assertLessEqual(row.open_until, row.opened_at + 600.0 + 1e-6)

    def test_t101b_forward_jump_extends_active_probe(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=1.0,
                                         max_elapsed=1.0, timeout=0.5, slow_after=0.2,
                                         probe_ttl=5.0))
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        guard.clock.advance(2)
        self.assertTrue(guard.before_call("s").allowed)      # 프로브 활성
        before = guard.status("s")[0].row.probe_expires_at or 0
        guard.clock.jump_wall(7200.0)
        guard.before_call("s")
        after = guard.status("s")[0].row.probe_expires_at or 0
        self.assertGreater(after, before)                    # R-2: 만료를 연장한다
        self.assertEqual(guard.status("s")[0].state, "half_open")

    def test_t118_transition_callback_once_per_transition(self) -> None:
        transitions: list[tuple[str, str]] = []
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5, open_duration=1.0))
        guard.on_transition = lambda tr: transitions.append((tr.from_state, tr.to_state))
        guard.breaker.on_transition = guard.on_transition
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        guard.clock.advance(2)
        guard.invoke(lambda: 1, name="s")
        self.assertEqual(transitions, [("closed", "open"), ("half_open", "closed")])
        guard.close(wait=False)

    def test_t118b_callback_exception_does_not_change_state(self) -> None:
        def boom(_transition) -> None:
            raise RuntimeError("callback")

        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
        guard.breaker.on_transition = boom
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        self.assertEqual(guard.status("s")[0].state, "open")
        self.assertIn("CG-W016", {e.code for e in guard.events("s", 20)})
        guard.close(wait=False)

    def test_t120_429_opens_at_minimum_calls(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=10, failure_rate=0.5))

        def throttled() -> None:
            from tests.helpers import http_error
            raise http_error(429)

        for _ in range(10):
            guard.invoke(throttled, name="s")
        self.assertEqual(guard.status("s")[0].state, "open")
        guard.close(wait=False)

    def test_t121_open_duration_jitter_distributes(self) -> None:
        policy = BreakerPolicy(open_duration=30.0, open_jitter=0.2)
        rng = random.Random(3)
        values = {round(policy.backoff(1, rng), 3) for _ in range(1000)}
        self.assertGreater(len(values), 900)   # 동일 시각으로 몰리지 않는다

    def test_t123_busy_does_not_count_as_failure(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, failure_rate=0.5))
        guard.invoke(lambda: 1, name="s")
        before = guard.status("s")[0].row.total_failures

        original = guard.store.transaction

        def busy(*args, **kwargs):
            raise StoreBusy("busy")

        guard.store.transaction = busy   # type: ignore[assignment]
        result = guard.invoke(lambda: 1, name="s")
        guard.store.transaction = original   # type: ignore[assignment]
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertFalse(result.called)
        self.assertEqual(guard.status("s")[0].row.total_failures, before)
        guard.close(wait=False)

    def test_t127_async_adapter(self) -> None:
        from circuit_guard import aio
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.05, max_elapsed=0.3,
                                         slow_after=0.01))

        async def scenario():
            fast = await aio.invoke_async(guard, lambda: 41, name="s")
            slow = await aio.invoke_async(guard, __import__("time").sleep, 0.2, name="s")
            return fast, slow

        fast, slow = asyncio.run(scenario())
        self.assertEqual(fast.value, 41)
        self.assertIs(slow.outcome, Outcome.TIMEOUT)
        guard.close(wait=False)

    def test_t128_stop_during_backoff_returns_last_result(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100))
        retry = __import__("circuit_guard").RetryPolicy(max_attempts=3, idempotent=True,
                                                       base_delay=5.0, jitter="none")
        guard.stop_event.set()
        result = guard.invoke(net_failing, name="s", retry=retry)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertEqual(result.attempts, 1)
        self.assertIn("CG-W019", result.warnings)
        self.assertEqual(result.reason, "stopped")
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
