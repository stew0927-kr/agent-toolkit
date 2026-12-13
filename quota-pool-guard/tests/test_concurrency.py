"""T-Q01~T-Q10 — 동시성·WAL·체인(§14.2.20)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import support
from support import PROJECT_ROOT, LedgerTest

WORKER = Path(__file__).resolve().parent / "workers.py"


def run_worker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    environ = dict(os.environ)
    environ.update({"PYTHONPATH": str(PROJECT_ROOT), "PYTHONIOENCODING": "utf-8"})
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(WORKER), *args],
        cwd=str(PROJECT_ROOT), env=environ, capture_output=True, text=True, timeout=timeout,
    )


class ConcurrencyTest(LedgerTest):
    def _ready(self, *, weekly: int = 500_000):
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=weekly)
        return ledger

    def test_q01_same_snapshot(self) -> None:
        ledger = self._ready(weekly=400_000)
        db = str(ledger.store.path)
        self.snapshot(ledger, weekly=400_000)  # 기준 행
        first = run_worker("snapshot", db, str(self.now), "420000")
        second = run_worker("snapshot", db, str(self.now), "420000")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        results = [json.loads(first.stdout.strip()), json.loads(second.stdout.strip())]
        rows = [row for row in ledger.list_snapshots(limit=10) if row.weekly_used_ppm == 420_000]
        self.assertEqual(len(rows), 1)
        self.assertEqual(sum(1 for item in results if item["deduplicated"]), 1)

    def test_q02_same_pool_freeze(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        first = run_worker("freeze", db, str(self.now), "duet-routine")
        second = run_worker("freeze", db, str(self.now), "duet-routine")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        results = [json.loads(first.stdout.strip()), json.loads(second.stdout.strip())]
        self.assertEqual(support.row_count(ledger.store.raw, "holds"), 1)
        self.assertEqual(sum(1 for item in results if item["created"]), 1)

    def test_q03_freeze_and_check(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        freeze = run_worker("freeze", db, str(self.now), "duet-brief")
        check = run_worker("check", db, str(self.now), "duet-brief")
        self.assertEqual(freeze.returncode, 0, freeze.stderr)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertTrue(ledger.store.verify_chain().verified)

    def test_q04_four_checks(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        workers = [
            subprocess.Popen(
                [sys.executable, "-X", "utf8", str(WORKER), "check", db, str(self.now),
                 "cc-headless"],
                cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT)},
            )
            for _ in range(4)
        ]
        outputs = [worker.communicate(timeout=120) for worker in workers]
        for stdout, stderr in outputs:
            self.assertTrue(stdout.strip(), stderr)
        rows = ledger.store.raw.execute("SELECT decision_id FROM decisions").fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["decision_id"] for row in rows}), 4)

    def test_q05_lock_timeout_no_corruption(self) -> None:
        ledger = self._ready()
        other = support.base_config(self.tmp)
        from quota_pool_guard.store import RetryPolicy, Store
        from quota_pool_guard.errors import StoreError

        store = Store.connect(ledger.store.path, create=False, busy_timeout_ms=100,
                              retry=RetryPolicy(attempts=2, base_delay_s=0.01))
        try:
            ledger.store.raw.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaises(StoreError) as caught:
                    store.transaction(lambda con: con.execute("SELECT 1").fetchone())
                self.assertEqual(caught.exception.code, "QPG-E502")
            finally:
                ledger.store.raw.execute("ROLLBACK")
        finally:
            store.close()
        self.assertEqual(ledger.store.integrity_check(), "ok")
        self.assertTrue(ledger.store.verify_chain().verified)

    def test_q06_wal_reader_sees_committed(self) -> None:
        ledger = self._ready()
        from quota_pool_guard.clock import ManualClock
        from quota_pool_guard.ledger import QpgLedger

        reader = QpgLedger.open(ledger.store.path, config=self.config,
                                clock=ManualClock(self.now), create=False, read_only=True)
        try:
            before = reader.latest_weekly()
            ledger.store.raw.execute("BEGIN IMMEDIATE")
            ledger.store.raw.execute(
                "INSERT INTO snapshots (snapshot_id, captured_at, weekly_used_ppm,"
                " session_used_ppm, weekly_reset_at, session_reset_at, promo_credit_micro,"
                " plan_limit_micro, paid_credit_micro, source, source_ref, note, origin_sha256,"
                " created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("a" * 32, self.now + 1, 600_000, None, None, None, None, None, None, "manual",
                 None, None, "b" * 64, (self.now + 1) * 1000),
            )
            during = reader.latest_weekly()
            self.assertEqual(during.used_ppm, before.used_ppm)
            ledger.store.raw.execute("COMMIT")
            after = reader.latest_weekly()
            self.assertEqual(after.used_ppm, 600_000)
        finally:
            reader.close()

    def test_q07_fifty_appends(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        workers = [
            subprocess.Popen(
                [sys.executable, "-X", "utf8", str(WORKER), "append", db, str(self.now), "25"],
                cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT)},
            )
            for _ in range(2)
        ]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=180)
            self.assertEqual(worker.returncode, 0, stderr)
        rows = support.chain_rows(ledger.store.raw)
        seqs = [row[0] for row in rows]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        self.assertEqual(len(seqs), 52)
        self.assertTrue(ledger.store.verify_chain().verified)

    def test_q08_two_plans(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        first = run_worker("plan", db, str(self.now))
        second = run_worker("plan", db, str(self.now))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(support.row_count(ledger.store.raw, "plans"), 2)
        latest = ledger.latest_plan(now=self.now)
        row = ledger.store.raw.execute(
            "SELECT plan_id FROM plans ORDER BY created_at DESC, plan_id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(latest.plan_id, row["plan_id"])

    def test_q09_concurrent_ingest(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        rows = [{"total_cost_usd": 0.01, "session_id": f"s{index}"} for index in range(10)]
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", rows)
        workers = [
            subprocess.Popen(
                [sys.executable, "-X", "utf8", str(WORKER), "ingest", db, str(self.now),
                 str(path)],
                cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT)},
            )
            for _ in range(2)
        ]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=120)
            self.assertEqual(worker.returncode, 0, stderr)
        count = support.row_count(ledger.store.raw, "usage_events")
        self.assertEqual(count, 10)
        duplicates = ledger.store.raw.execute(
            "SELECT COUNT(*) FROM (SELECT source, source_key FROM usage_events"
            " GROUP BY source, source_key HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        self.assertEqual(duplicates, 0)

    def test_q10_doctor_during_write(self) -> None:
        ledger = self._ready()
        db = str(ledger.store.path)
        writer = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(WORKER), "append", db, str(self.now), "20"],
            cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT)},
        )
        try:
            code, out, err = support.cli("--json", "doctor", "--db", db, cwd=self.tmp)
        finally:
            stdout, stderr = writer.communicate(timeout=120)
        payload = support.envelope(out)
        self.assertIn(code, (0, 1), err)
        self.assertEqual(payload["data"]["fail"], 0)
        self.assertEqual(ledger.store.integrity_check(), "ok")


if __name__ == "__main__":
    unittest.main()
