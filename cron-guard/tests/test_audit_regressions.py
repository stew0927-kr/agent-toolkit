"""Regression tests from the 1st cross-audit (cron-guard)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cron_guard import outbox as outbox_mod
from cron_guard.cronexpr import interval_warning, parse_cron
from cron_guard.errors import ConfigError, StateError
from cron_guard.ledger import Ledger
from cron_guard.migration import audit, parse_before
from cron_guard.runner import run_wrapped
from cron_guard.timeutil import iso

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def at(hours: float = 0) -> str:
    return iso(T0 + timedelta(hours=hours))


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class LedgerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "state.db"
        self.ledger = Ledger(self.path)
        self.ledger.register_job("job-a", expected_interval_sec=3600, now=at())


class ConcurrencyTests(LedgerCase):
    def test_second_start_is_refused(self):
        first = self.ledger.start_run("job-a", trigger="test", now=at())
        with self.assertRaises(StateError):
            self.ledger.start_run("job-a", trigger="test", now=at())
        self.assertEqual(len(self.ledger.running_runs()), 1)
        self.assertEqual(first, self.ledger.running_runs()[0]["run_id"])

    def test_allow_overlap(self):
        self.ledger.start_run("job-a", trigger="test", now=at())
        second = self.ledger.start_run("job-a", trigger="test", now=at(), allow_overlap=True)
        self.assertEqual(len(self.ledger.running_runs()), 2)
        self.assertGreater(second, 0)

    def test_threads_cannot_both_start(self):
        errors: list[BaseException] = []
        barrier = threading.Barrier(2)

        def worker() -> None:
            try:
                barrier.wait()
                self.ledger.start_run("job-a", trigger="test", now=at())
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], StateError)


class OrphanTests(LedgerCase):
    def test_reclaim_closes_run_and_alerts(self):
        run_id = self.ledger.start_run("job-a", trigger="test", now=at(), pid=9999999)
        reclaimed = self.ledger.reclaim_orphan_runs(now=at(hours=13), max_age_sec=12 * 3600)
        self.assertEqual([row["run_id"] for row in reclaimed], [run_id])
        run = self.ledger.get_run(run_id)
        self.assertEqual(run["status"], "error")
        self.assertIn("orphaned", run["error"])
        self.assertEqual(self.ledger.get_job("job-a")["consecutive_failures"], 1)
        pending = self.ledger.list_outbox(status="pending")
        self.assertEqual(len(pending), 1)
        payload = json.loads(pending[0]["payload"])
        self.assertTrue(payload["orphaned"])

    def test_alive_local_pid_is_not_reclaimed_by_age_alone(self):
        run_id = self.ledger.start_run("job-a", trigger="test", now=at())
        self.assertEqual(
            self.ledger.reclaim_orphan_runs(now=at(hours=13), max_age_sec=12 * 3600), []
        )
        finished = self.ledger.finish_run(run_id, status="success", exit_code=0, finished_at=at(hours=14))
        self.assertEqual(finished["status"], "success")

    def test_young_running_row_is_kept(self):
        self.ledger.start_run("job-a", trigger="test", now=at())
        self.assertEqual(
            self.ledger.reclaim_orphan_runs(now=at(hours=1), max_age_sec=12 * 3600), []
        )

    def test_start_run_reclaims_before_refusing(self):
        old = self.ledger.start_run("job-a", trigger="test", now=at(), pid=9999999)
        new = self.ledger.start_run(
            "job-a", trigger="test", now=at(hours=13), reclaim_after_sec=12 * 3600
        )
        self.assertGreater(new, old)
        self.assertEqual(self.ledger.get_run(old)["status"], "error")


class SchemaVersionTests(unittest.TestCase):
    def test_mismatched_schema_is_refused_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO schema_meta VALUES('schema_version','2')")
            conn.commit()
            conn.close()
            with self.assertRaises(StateError):
                Ledger(path)
            conn = sqlite3.connect(path)
            value = conn.execute("SELECT value FROM schema_meta").fetchone()[0]
            conn.close()
            self.assertEqual(value, "2")

    def test_current_schema_opens(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            Ledger(path)
            Ledger(path)  # idempotent


class RunnerTests(LedgerCase):
    def test_missing_cwd_is_config_error(self):
        with self.assertRaises(ConfigError):
            run_wrapped(self.ledger, "job-a", py("print(1)"), cwd="/definitely/not/here")

    @unittest.skipIf(sys.platform == "win32", "POSIX signal exit codes only")
    def test_signal_exit_is_normalized(self):
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py("import os, signal; os.kill(os.getpid(), signal.SIGKILL)"),
            now=T0,
        )
        self.assertEqual(outcome.exit_code, 137)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(self.ledger.get_run(outcome.run_id)["exit_code"], 137)


class OutboxOrderTests(LedgerCase):
    def test_oldest_due_items_survive_a_large_queue(self):
        for index in range(1005):
            self.ledger.enqueue_outbox("topic", {"i": index}, now=at())
        due = outbox_mod.due_items(self.ledger, now=at(hours=1), limit=5)
        self.assertEqual([row["id"] for row in due], [1, 2, 3, 4, 5])


class OutboxCasTests(LedgerCase):
    def setUp(self) -> None:
        super().setUp()
        self.ledger.enqueue_outbox("topic", {"x": 1}, now=at())

    def test_late_complete_does_not_rewrite_sent(self):
        claimed = self.ledger.claim_outbox(limit=1, now=at())[0]
        first = self.ledger.complete_outbox(claimed["id"], now=at())
        self.assertNotIn("late_result", first)
        late = self.ledger.complete_outbox(claimed["id"], now=at(hours=1))
        self.assertTrue(late.get("late_result"))
        self.assertEqual(late["status"], "sent")

    def test_fail_after_sent_is_ignored(self):
        claimed = self.ledger.claim_outbox(limit=1, now=at())[0]
        self.ledger.complete_outbox(claimed["id"], now=at())
        row = self.ledger.fail_outbox(claimed["id"], error="late", now=at(hours=1))
        self.assertEqual(row["status"], "sent")


class CronExpressionTests(unittest.TestCase):
    def test_parse(self):
        minute, hour, dom, month, dow = parse_cron("*/15 9-17 * * 1-5")
        self.assertEqual(sorted(minute)[:3], [0, 15, 30])
        self.assertEqual(sorted(dow), [1, 2, 3, 4, 5])

    def test_interval_mismatch(self):
        self.assertIsNotNone(interval_warning("0 9 * * *", 7 * 86400))
        self.assertIsNone(interval_warning("0 9 * * *", 86400))
        self.assertIsNone(interval_warning("매일 09:00", 86400))

    def test_wrong_field_count(self):
        self.assertIn("5개 필드", interval_warning("0 9 * *", 86400) or "")

    def test_invalid_expression(self):
        self.assertIsNotNone(interval_warning("61 9 * * *", 86400))


class MigrationIdReuseTests(unittest.TestCase):
    def test_same_id_with_different_name_and_schedule_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "state.db")
            ledger.register_job(
                "hourly-report",
                name="완전 다른 작업",
                schedule="0 3 * * *",
                expected_interval_sec=86400,
                now=at(),
            )
            before = {
                "source": "legacy",
                "captured_at": "2026-01-01T00:00:00+00:00",
                "jobs": [
                    {"id": "hourly-report", "name": "리포트", "schedule": "5 * * * *", "enabled": True}
                ],
            }
            snapshot = parse_before(json.dumps(before))
            result = audit(ledger, snapshot, now=T0)
            codes = [issue.code for issue in result.issues]
            self.assertIn("W_ID_REUSED", codes)


class Cycle2RegressionTests(LedgerCase):
    def test_complete_outbox_requires_claimed_sending_state(self):
        item_id = self.ledger.enqueue_outbox("run.failed", {"k": "v"}, now=at())
        row = self.ledger.complete_outbox(item_id, http_status=200, now=at(hours=1))
        self.assertTrue(row.get("late_result"))
        self.assertEqual(self.ledger.get_outbox(item_id)["status"], "pending")

    def test_claimed_outbox_item_is_marked_sent(self):
        item_id = self.ledger.enqueue_outbox("run.failed", {"k": "v"}, now=at())
        claimed = self.ledger.claim_outbox(limit=1, now=at())
        self.assertEqual([row["id"] for row in claimed], [item_id])
        row = self.ledger.complete_outbox(item_id, http_status=204, now=at(hours=1))
        self.assertFalse(row.get("late_result"))
        stored = self.ledger.get_outbox(item_id)
        self.assertEqual(stored["status"], "sent")
        self.assertEqual(stored["http_status"], 204)

    def test_cronexpr_sunday_7_and_step_offset(self):
        from cron_guard.cronexpr import parse_cron
        fields = parse_cron("5/15 * * * 7")
        self.assertEqual(fields[0], {5, 20, 35, 50})
        self.assertEqual(fields[4], {0})


if __name__ == "__main__":
    unittest.main()
