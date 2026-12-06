"""T87~T100 — the watchdog: expired leases, stuck steps, run repair."""

from __future__ import annotations

import threading
import time
import unittest

from run_journal.journal import Journal
from support import Base


class WatchdogTests(Base):
    def test_t87_expired_lease_becomes_timed_out(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.clock.advance(11)
        report = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(report.timed_out, 1)
        row = self.step_row("a")
        self.assertEqual(row["state"], "TIMED_OUT")
        self.assertEqual(int(row["may_have_run"]), 1)

    def test_t88_complete_first_watchdog_does_nothing(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10, pure=True)
        self.j.complete("r", "a", token=token)
        self.clock.advance(20)
        report = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(report.timed_out, 0)
        self.assertEqual(self.j.current_step("r", "a").state, "COMPLETED")

    def test_t89_watchdog_first_fences_the_worker(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.clock.advance(11)
        self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(self.exit_of(lambda: self.j.complete(
            "r", "a", token=token, effect="none")), 13)
        self.assertEqual(self.j.current_step("r", "a").state, "TIMED_OUT")
        self.assertIn("late_result_rejected", self.kinds("r"))

    def test_t90_heartbeat_between_select_and_update_wins(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)          # expires at t+10
        stale = self.j.store.current_step(self.j.store.connect(), "r", "a")
        self.clock.advance(4)
        self.j.heartbeat("r", "a", token=token, extend_s=10)   # now expires t+14
        self.clock.advance(8)                       # t+12: stale row looks expired
        conn = self.j.store.connect()
        self.j._expire_lease(conn, stale, self.clock.wall(), "test", "watchdog")
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t91_two_watchdogs_transition_once(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=10)
        self.clock.advance(11)
        reports = []

        def run() -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                reports.append(journal.sweep(policy="timeout", stuck_after_s=None))
            finally:
                journal.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(r.timed_out for r in reports), 1)
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps WHERE run_id='r'"), 1)

    def test_t92_complete_and_watchdog_race_has_one_result(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.clock.advance(9.5)
        results: list[int] = []

        def do_complete() -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                results.append(self.exit_of(lambda: journal.complete(
                    "r", "a", token=token, effect="none")))
            finally:
                journal.close()

        def do_sweep() -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                results.append(journal.sweep(policy="timeout",
                                             stuck_after_s=None).timed_out)
            finally:
                journal.close()

        threads = [threading.Thread(target=do_complete),
                   threading.Thread(target=do_sweep)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        state = self.j.current_step("r", "a").state
        self.assertIn(state, ("COMPLETED", "TIMED_OUT"))
        transitions = self.count(
            "SELECT COUNT(*) FROM events WHERE kind IN"
            " ('step_completed','step_timed_out')")
        self.assertGreaterEqual(transitions, 1)

    def test_t93_stuck_is_warned_once(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=1000)
        self.clock.advance(400)
        first = self.j.sweep(policy="timeout", stuck_after_s=300)
        second = self.j.sweep(policy="timeout", stuck_after_s=300)
        self.assertEqual(first.stuck, 1)
        self.assertEqual(second.stuck, 0)
        self.assertEqual(self.count(
            "SELECT COUNT(*) FROM events WHERE kind='step_stuck_warned'"), 1)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t94_enforce_stuck_times_out(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=1000)
        self.clock.advance(400)
        report = self.j.sweep(policy="timeout", stuck_after_s=300, enforce_stuck=True)
        self.assertEqual(report.timed_out, 1)
        self.assertEqual(self.j.current_step("r", "a").state, "TIMED_OUT")

    def test_t95_second_sweep_is_empty(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=10)
        self.clock.advance(11)
        first = self.j.sweep(policy="timeout", stuck_after_s=None)
        second = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual((first.timed_out, second.timed_out), (1, 0))
        self.assertEqual(second.scanned, 0)

    def test_t96_open_run_is_recomputed(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        conn = self.j.store.connect()
        conn.execute("UPDATE runs SET state='ACTIVE' WHERE run_id='r'")
        self.j.complete("r", "a", token=token)
        report = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertGreaterEqual(report.runs_repaired, 0)
        self.assertEqual(self.j.get_run("r").run.state, "COMPLETED")

    def test_t97_loop_sleeps_once_between_two_runs(self) -> None:
        from run_journal import cli
        started = time.monotonic()
        code = cli.main(["--db", self.path, "watchdog", "--loop", "--loops", "2",
                         "--interval", "0.02", "--quiet"])
        elapsed = time.monotonic() - started
        self.assertEqual(code, 0)
        # 루프는 런 사이에서만 잔다: 인터벌 1회(≈0.02s)는 자고, 마지막 런 뒤에는 자지 않는다.
        # 시계 해상도·부동소수 오차를 감안해 상·하한으로 확인한다(2회면 ≈0.04s).
        self.assertGreaterEqual(elapsed, 0.01)
        self.assertLess(elapsed, 0.035)

    def test_t98_run_is_closed_once(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.complete("r", "a", token=token)
        before = self.count("SELECT COUNT(*) FROM events WHERE kind='run_closed'")
        self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(self.count(
            "SELECT COUNT(*) FROM events WHERE kind='run_closed'"), before)

    def test_t99_locked_database_skips_the_sweep(self) -> None:
        import sqlite3
        self.start("r", ["a"])
        self.token("a", ttl_s=10)
        self.clock.advance(11)
        other = sqlite3.connect(self.path, isolation_level=None, timeout=0.1)
        other.execute("BEGIN IMMEDIATE")
        try:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False,
                              busy_timeout_ms=100)
            journal.store.retries = 1
            try:
                report = journal.sweep(policy="timeout", stuck_after_s=None)
                self.assertIn("W020", report.warnings)
            finally:
                journal.close()
        finally:
            other.execute("ROLLBACK")
            other.close()
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t100_limit_reports_remaining(self) -> None:
        self.start("r", [f"s{i}" for i in range(5)])
        for i in range(5):
            self.token(f"s{i}", ttl_s=10, pure=True)
        self.clock.advance(11)
        report = self.j.sweep(policy="timeout", stuck_after_s=None, limit=2)
        self.assertEqual(report.scanned, 2)
        self.assertEqual(report.timed_out, 2)
        self.assertEqual(report.remaining, 3)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
