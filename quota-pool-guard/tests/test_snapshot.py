"""T-N01~T-N19 — 스냅샷 기록·dedupe·목록(§4.8, §5.5.3)."""

from __future__ import annotations

import json
import unittest

import support
from support import LedgerTest

from quota_pool_guard.config import load_config
from quota_pool_guard.errors import UsageError
from quota_pool_guard.models import SnapshotInput


class SnapshotTest(LedgerTest):
    def test_n01_record_weekly(self) -> None:
        ledger = self.open_ledger()
        before = ledger.store.chain_tip()[0]
        result = ledger.record_snapshot(support.snapshot_input(weekly=425_000))
        self.assertEqual(result.snapshot.weekly_used_ppm, 425_000)
        self.assertEqual(support.row_count(ledger.store.raw, "snapshots"), 1)
        self.assertEqual(ledger.store.chain_tip()[0], before + 1)
        self.assertFalse(result.deduplicated)

    def test_n02_same_input_twice(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=425_000)
        chain = ledger.store.chain_tip()[0]
        second = self.snapshot(ledger, weekly=425_000)
        self.assertTrue(second.deduplicated)
        self.assertIn("QPG-W002", second.warnings)
        self.assertEqual(support.row_count(ledger.store.raw, "snapshots"), 1)
        self.assertEqual(ledger.store.chain_tip()[0], chain)

    def test_n03_note_does_not_break_dedupe(self) -> None:
        ledger = self.open_ledger()
        ledger.record_snapshot(support.snapshot_input(weekly=425_000, note="첫 메모"))
        second = ledger.record_snapshot(support.snapshot_input(weekly=425_000, note="다른 메모"))
        self.assertTrue(second.deduplicated)

    def test_n04_session_only(self) -> None:
        ledger = self.open_ledger()
        result = self.snapshot(ledger, session=120_000)
        self.assertIsNone(result.snapshot.weekly_used_ppm)
        self.assertEqual(result.snapshot.session_used_ppm, 120_000)

    def test_n05_no_window(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.record_snapshot(SnapshotInput(captured_at=self.now))
        self.assertEqual(caught.exception.code, "QPG-E113")

    def test_n06_pct_and_ppm_together(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "snapshot", "--weekly", "42.5", "--weekly-ppm", "425000",
            "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E112", err)

    def test_n07_earlier_captured_at_warns(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000, at=self.now)
        result = self.snapshot(ledger, weekly=400_000, at=self.now - 3_600)
        self.assertIn("QPG-W001", result.warnings)
        self.assertEqual(support.row_count(ledger.store.raw, "snapshots"), 2)

    def test_n08_future_within_day_warns(self) -> None:
        ledger = self.open_ledger()
        result = self.snapshot(ledger, weekly=500_000, at=self.now + 3_600)
        self.assertIn("QPG-W018", result.warnings)

    def test_n09_future_two_days_rejected(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            self.snapshot(ledger, weekly=500_000, at=self.now + 2 * support.DAY)
        self.assertEqual(caught.exception.code, "QPG-E307")

    def test_n10_credits_are_micro(self) -> None:
        ledger = self.open_ledger()
        result = ledger.record_snapshot(
            SnapshotInput(captured_at=self.now, weekly_used_ppm=1,
                          promo_credit_micro=120_500_000, plan_limit_micro=500_000_000)
        )
        self.assertEqual(result.snapshot.promo_credit_micro, 120_500_000)
        self.assertEqual(result.snapshot.plan_limit_micro, 500_000_000)
        payload = result.snapshot.to_dict()
        self.assertEqual(payload["credits"]["promo_micro"], 120_500_000)

    def test_n11_note_too_long(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.record_snapshot(
                SnapshotInput(captured_at=self.now, weekly_used_ppm=1, note="a" * 201)
            )
        self.assertEqual(caught.exception.code, "QPG-E110")

    def test_n12_note_control_char(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.record_snapshot(
                SnapshotInput(captured_at=self.now, weekly_used_ppm=1, note="a\x1b[31mb")
            )
        self.assertEqual(caught.exception.code, "QPG-E322")

    def test_n13_latest_uses_captured_at(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=600_000, at=self.now)
        self.snapshot(ledger, weekly=300_000, at=self.now - support.DAY)
        latest = ledger.latest_weekly()
        self.assertEqual(latest.used_ppm, 600_000)

    def test_n14_latest_skips_null_weekly(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000, at=self.now - 60)
        self.snapshot(ledger, session=100_000, at=self.now)
        latest = ledger.latest_weekly()
        self.assertEqual(latest.used_ppm, 500_000)

    def test_n15_list_limit(self) -> None:
        ledger = self.open_ledger()
        for index, weekly in enumerate((100_000, 200_000, 300_000)):
            self.snapshot(ledger, weekly=weekly, at=self.now - (3 - index) * 60)
        code, out, err = support.cli(
            "snapshot", "--list", "--limit", "2", "--json",
            "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 0, err)
        payload = support.envelope(out)
        self.assertEqual(payload["data"]["count"], 2)
        used = [item["weekly"]["used_ppm"] for item in payload["data"]["snapshots"]]
        self.assertEqual(used, [300_000, 200_000])

    def test_n16_dedupe_twice_keeps_chain(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=425_000)
        chain = ledger.store.chain_tip()[0]
        self.snapshot(ledger, weekly=425_000)
        self.snapshot(ledger, weekly=425_000)
        self.assertEqual(ledger.store.chain_tip()[0], chain)

    def test_n17_bad_source(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "snapshot", "--weekly", "1", "--source", "bogus",
            "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E105", err)

    def test_n18_hundred_percent_leaves_zero(self) -> None:
        ledger = self.open_ledger()
        result = self.snapshot(ledger, weekly=1_000_000)
        self.assertEqual(result.snapshot.weekly_remaining_ppm(), 0)

    def test_n19_cost_conversion(self) -> None:
        support.make_config(self.tmp, {
            "version": 1,
            "db_path": "qpg.db",
            "quota": {"weekly_nano": 100_000_000_000},
            "ingest": {"budgetctl": {"enabled": True, "path": "budget.db"}},
        })
        config = load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        self.assertEqual(config.quota.weekly_nano, 100_000_000_000)
        budget = support.make_budgetctl_db(self.tmp / "budget.db", [
            {"id": "r1", "job": "job-a", "est_nano": 5_000_000_000, "started_at": self.now - 60},
        ])
        ledger = self.open_ledger(config=config)
        result = ledger.ingest("budgetctl", path=budget)
        self.assertEqual(result.events_added, 1)
        usage = ledger.pool_usage(since=self.now - support.DAY)
        self.assertIn("QPG-W007", ledger.take_warnings())
        self.assertEqual(sum(usage.values()), 50_000)


if __name__ == "__main__":
    unittest.main()
