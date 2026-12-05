"""T55~T68, T131 — 데드라인·재시도·지터·Retry-After·토큰 버킷."""

from __future__ import annotations

import json
import os
import time
import unittest

from tests.helpers import ROOT, TempDirMixin, make_guard, net_failing, real_guard

from circuit_guard.clock import ManualClock
from circuit_guard.deadline import Deadline
from circuit_guard.errors import ConfigError
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, RetryPolicy
from circuit_guard.retry import backoff_delay, parse_retry_after


class DeadlineTests(unittest.TestCase):
    def test_t55_attempt_timeout_respects_remaining(self) -> None:
        clock = ManualClock()
        deadline = Deadline(10.0, clock)
        clock.advance(7.0)
        value = deadline.attempt_timeout(10.0)
        self.assertAlmostEqual(value, 3.0 - deadline.reserve())

    def test_t56_budget_exhausted_returns_none(self) -> None:
        clock = ManualClock()
        deadline = Deadline(1.0, clock)
        clock.advance(1.0)
        self.assertIsNone(deadline.attempt_timeout(5.0))
        self.assertIsNone(deadline.can_sleep(0.1))

    def test_t57_three_attempts_stay_within_budget(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100, timeout=0.12, max_elapsed=0.35,
                                         slow_after=0.05))
        policy = RetryPolicy(max_attempts=3, idempotent=True, base_delay=0.02, jitter="none")
        started = time.monotonic()
        result = guard.invoke(time.sleep, 1.0, name="s", retry=policy)
        elapsed = time.monotonic() - started
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertLessEqual(elapsed, 0.35 + 0.15)
        guard.close(wait=False)

    def test_t58_can_sleep_clamps(self) -> None:
        clock = ManualClock()
        deadline = Deadline(5.0, clock)
        clock.advance(4.5)
        value = deadline.can_sleep(5.0)
        self.assertIsNotNone(value)
        self.assertLess(value or 0, 1.0)
        clock.advance(0.5)
        self.assertIsNone(deadline.can_sleep(5.0))


class RetryAfterTests(unittest.TestCase):
    def test_t59_retry_after_capped(self) -> None:
        clock = ManualClock()
        policy = RetryPolicy(base_delay=1.0, retry_after_max=30.0)
        value = backoff_delay(policy, 1, __import__("random").Random(1), retry_after=120.0)
        self.assertEqual(value, 30.0)

    def test_t60_retry_after_beyond_budget_no_retry(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100, timeout=0.1, max_elapsed=0.3,
                                         slow_after=0.05))
        policy = RetryPolicy(max_attempts=2, idempotent=True, retry_after_max=30.0)

        def throttled() -> None:
            import urllib.error
            import io
            raise urllib.error.HTTPError("http://x.invalid", 429, "throttled",
                                         {"Retry-After": "120"}, io.BytesIO(b""))

        result = guard.invoke(throttled, name="s", retry=policy)
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertEqual(result.reason, "budget_exhausted")
        self.assertEqual(result.attempts, 1)
        guard.close(wait=False)


class JitterTests(unittest.TestCase):
    def test_t61_full_jitter(self) -> None:
        policy = RetryPolicy(base_delay=1.0, max_delay=8.0, jitter="full")
        rng = __import__("random").Random(11)
        values = [backoff_delay(policy, 3, rng) for _ in range(1000)]
        cap = min(8.0, 1.0 * 2 ** 2)
        self.assertTrue(all(0 <= v <= cap for v in values))
        self.assertGreater(len({round(v, 2) for v in values}), 50)

    def test_t62_equal_jitter(self) -> None:
        policy = RetryPolicy(base_delay=2.0, max_delay=16.0, jitter="equal")
        rng = __import__("random").Random(12)
        values = [backoff_delay(policy, 2, rng) for _ in range(200)]
        cap = min(16.0, 2.0 * 2)
        self.assertTrue(all(cap / 2 <= v <= cap for v in values))

    def test_t63_decorrelated_not_monotonic(self) -> None:
        policy = RetryPolicy(base_delay=0.5, max_delay=5.0, jitter="decorrelated")
        rng = __import__("random").Random(13)
        values = []
        prev = None
        for _ in range(8):
            value = backoff_delay(policy, 1, rng, prev=prev)
            values.append(value)
            prev = value
        self.assertTrue(all(v <= 5.0 for v in values))
        self.assertTrue(any(b < a for a, b in zip(values, values[1:])), values)

class RetryLoopTests(unittest.TestCase):
    def test_t65_retry_stopped_by_open_returns_last_failure(self) -> None:
        policy = BreakerPolicy(minimum_calls=1, failure_rate=0.5)
        guard = make_guard(policy)
        retry = RetryPolicy(max_attempts=2, idempotent=True, base_delay=0.001, jitter="none")
        result = guard.invoke(net_failing, name="s", retry=retry)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.exit_code, 2)
        self.assertIn("CG-W019", result.warnings)
        self.assertEqual(result.reason, "stopped_by_open")
        self.assertNotEqual(result.exit_code, 3)
        guard.close(wait=False)

    def test_t66_ignored_not_retried(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100))
        retry = RetryPolicy(max_attempts=3, idempotent=True)
        calls = {"n": 0}

        def handler() -> None:
            calls["n"] += 1
            from tests.helpers import http_error
            raise http_error(404)

        result = guard.invoke(handler, name="s", retry=retry)
        self.assertIs(result.outcome, Outcome.IGNORED)
        self.assertEqual(calls["n"], 1)
        guard.close(wait=False)

    def test_t67_missing_idempotent_rejected(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100))
        with self.assertRaises(ConfigError) as caught:
            guard.invoke(lambda: 1, name="s",
                         retry=RetryPolicy(max_attempts=3, idempotent=False))
        self.assertEqual(caught.exception.code, "CG-E109")
        guard.close(wait=False)

    def test_t68_budget_exhausted_result(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100, timeout=0.1, max_elapsed=0.2,
                                         slow_after=0.05))
        retry = RetryPolicy(max_attempts=3, idempotent=True, base_delay=5.0, jitter="none")
        result = guard.invoke(net_failing, name="s", retry=retry)
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertEqual(result.reason, "budget_exhausted")
        self.assertEqual(result.exit_code, 5)
        guard.close(wait=False)

    def test_t131_last_attempt_budget_exhausted_keeps_error(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=100, timeout=0.06, max_elapsed=0.12,
                                         slow_after=0.02))
        retry = RetryPolicy(max_attempts=5, idempotent=True, base_delay=0.05, jitter="none")

        def slow_failure() -> None:
            import urllib.error
            time.sleep(0.05)
            raise urllib.error.URLError(ConnectionResetError("reset"))

        result = guard.invoke(slow_failure, name="s", retry=retry)
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertEqual(result.reason, "budget_exhausted")
        self.assertEqual(result.exit_code, 5)
        self.assertGreaterEqual(result.attempts, 1)
        # 직전 시도의 오류는 보존된다(MN-13)
        self.assertIsInstance(result.error, Exception)
        guard.close(wait=False)


def _net_failure() -> None:
    raise ConnectionResetError("reset")


class MultiProcessBudgetTests(TempDirMixin, unittest.TestCase):
    def test_t64_budget_across_four_processes(self) -> None:
        import subprocess
        import sys

        path = self.db_path("budget.db")
        code = f"""
import json, sys
sys.path.insert(0, {ROOT!r})
from circuit_guard.clock import RealClock
from circuit_guard.store.sqlite import SqliteStore
store = SqliteStore({path!r})
clock = RealClock()
allowed = 0
now = clock.wall()
for _ in range(25):
    if store.budget_take("s", 0.2, 10, now):
        allowed += 1
store.close()
print(json.dumps({{"allowed": allowed}}))
"""
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        procs = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, text=True) for _ in range(4)]
        total = 0
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
            total += json.loads(out.strip().splitlines()[-1])["allowed"]
        # burst 10 + 100 calls × 0.2 = 30
        self.assertLessEqual(total, 31)
        self.assertGreaterEqual(total, 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
