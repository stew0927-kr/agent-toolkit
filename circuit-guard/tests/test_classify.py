"""T06~T19 — 결과 분류(HTTP 상태·예외·순서·느림)."""

from __future__ import annotations

import socket
import unittest
import urllib.error

from tests.helpers import http_error, make_guard

from circuit_guard.outcome import Outcome, classify_exception, classify_status, is_slow
from circuit_guard.policy import BreakerPolicy


class StatusTests(unittest.TestCase):
    def test_t06_400_ignored(self) -> None:
        result = classify_status(400)
        self.assertIs(result.outcome, Outcome.IGNORED)
        self.assertFalse(result.retryable)

    def test_t07_client_errors_ignored(self) -> None:
        for code in (401, 403, 404, 410, 422):
            result = classify_status(code)
            self.assertIs(result.outcome, Outcome.IGNORED, code)
            self.assertFalse(result.retryable, code)

    def test_t08_404_client_error_failure_mode(self) -> None:
        policy = BreakerPolicy(client_error="failure")
        result = classify_status(404, policy=policy)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertFalse(result.retryable)

    def test_t09_408_failure_retryable(self) -> None:
        result = classify_status(408)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertTrue(result.retryable)

    def test_t10_429_retry_after(self) -> None:
        result = classify_status(429, {"Retry-After": "7"})
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertTrue(result.retryable)
        self.assertEqual(result.retry_after, 7.0)

    def test_t11_425_failure_retryable(self) -> None:
        result = classify_status(425)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertTrue(result.retryable)

    def test_t12_5xx_failure_retryable(self) -> None:
        for code in (500, 502, 503, 504):
            result = classify_status(code)
            self.assertIs(result.outcome, Outcome.FAILURE, code)
            self.assertTrue(result.retryable, code)

    def test_t13_501_permanent(self) -> None:
        result = classify_status(501)
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertFalse(result.retryable)

    def test_t14_abnormal_status(self) -> None:
        for code in (0, 999):
            result = classify_status(code)
            self.assertIs(result.outcome, Outcome.FAILURE, code)
            self.assertTrue(result.retryable, code)


class ExceptionTests(unittest.TestCase):
    def test_t15_builtin_timeout(self) -> None:
        result = classify_exception(TimeoutError("slow"))
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertTrue(result.retryable)

    def test_t16_urlerror_reason_types(self) -> None:
        reset = classify_exception(urllib.error.URLError(ConnectionResetError("reset")))
        self.assertIs(reset.outcome, Outcome.FAILURE)
        self.assertTrue(reset.retryable)
        dns = classify_exception(urllib.error.URLError(socket.gaierror("name")))
        self.assertIs(dns.outcome, Outcome.FAILURE)
        self.assertTrue(dns.retryable)
        timed = classify_exception(urllib.error.URLError(TimeoutError("t")))
        self.assertIs(timed.outcome, Outcome.TIMEOUT)

    def test_t17_unknown_exception_and_ignore_list(self) -> None:
        self.assertIs(classify_exception(ValueError("x")).outcome, Outcome.FAILURE)
        policy = BreakerPolicy(ignore_exceptions=(ValueError,))
        self.assertIs(classify_exception(ValueError("x"), policy).outcome, Outcome.IGNORED)

    def test_t18_slow_is_strict_greater(self) -> None:
        policy = BreakerPolicy(slow_after=5.0, timeout=10.0)
        self.assertFalse(is_slow(5.0, policy))
        self.assertTrue(is_slow(5.001, policy))

    def test_t19_keyboard_interrupt_propagates_without_record(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2))
        calls = {"n": 0}

        def interrupted() -> None:
            calls["n"] += 1
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            guard.invoke(interrupted, name="s")
        self.assertEqual(calls["n"], 1)
        row = guard.status("s")[0].row
        self.assertEqual(row.total_calls, 0)
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
