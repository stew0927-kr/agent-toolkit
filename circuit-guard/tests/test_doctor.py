"""T98, T99, T112 — selftest·doctor·Retry-After 파싱."""

from __future__ import annotations

import os
import sqlite3
import unittest

from tests.helpers import TempDirMixin, parse_json, run_cli

from circuit_guard.doctor import run_doctor
from circuit_guard.retry import parse_retry_after, parse_retry_after_checked
from circuit_guard.selftest import run_selftest


class SelftestTests(unittest.TestCase):
    def test_t98_selftest_40_pass(self) -> None:
        report = run_selftest()
        self.assertEqual(report["total"], 40)
        self.assertEqual(report["failed"], 0, [s for s in report["scenarios"] if not s["ok"]])
        self.assertEqual(report["schema"], "circuit-guard.selftest/1")


class DoctorTests(TempDirMixin, unittest.TestCase):
    def test_t99_doctor_corrupt_db(self) -> None:
        path = self.db_path("corrupt.db")
        with open(path, "wb") as handle:
            handle.write(b"not a sqlite database at all" * 100)
        completed = run_cli(["--json", "doctor", "--db", path])
        self.assertEqual(completed.returncode, 6, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertIn("CG-E203", payload.get("code", "") + payload.get("message", ""))

    def test_t99b_doctor_healthy_db(self) -> None:
        path = self.db_path("healthy.db")
        run_cli(["--db", path, "trip", "s"])
        completed = run_cli(["--json", "doctor", "--db", path])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertTrue(payload["ok"])
        self.assertTrue(any(c["name"] == "integrity_check" for c in payload["checks"]))

    def test_t99c_doctor_fixes_expired_lease(self) -> None:
        from circuit_guard.clock import ManualClock, Session
        from circuit_guard.guard import Guard
        from circuit_guard.policy import BreakerPolicy, GuardConfig
        from circuit_guard.store.sqlite import SqliteStore
        clock = ManualClock()
        store = SqliteStore(self.db_path("fix.db"), clock=clock)
        guard = Guard(GuardConfig(breakers={"s": BreakerPolicy()}), store, clock,
                      __import__("random").Random(7), Session.new(clock))
        with store.transaction():
            store.lease_acquire("s", 1, "dead", 5.0, clock.wall())
        clock.advance(10)
        report = run_doctor(guard, fix=True)
        self.assertIn("lease:1", report["fixed"])
        self.assertEqual(store.lease_count("s", clock.wall()), 0)
        guard.close(wait=False)


class RetryAfterParseTests(unittest.TestCase):
    def test_t112_past_date_and_garbage(self) -> None:
        self.assertEqual(parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", 1_800_000_000.0), 0.0)
        value, error = parse_retry_after_checked("abc", 0.0)
        self.assertIsNone(value)
        self.assertEqual(error, "parse")
        self.assertEqual(parse_retry_after("-3", 0.0), 0.0)
        self.assertEqual(parse_retry_after("86400", 0.0), 86400.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
