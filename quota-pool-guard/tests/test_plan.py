"""T-L01~T-L16 — 배분 수식·계획 수명(§6.3, §5.5.2)."""

from __future__ import annotations

import sqlite3
import unittest

import support
from support import LedgerTest

from quota_pool_guard.errors import PolicyError, UsageError
from quota_pool_guard.models import Ladder, Pool
from quota_pool_guard.params import Thresholds
from quota_pool_guard.policy import allocate, ladder_for

TH = Thresholds()


class AllocateTest(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self.pools = support.base_config(Path(self._tmp.name)).pools

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _alloc(self, remaining: int, ladder: Ladder | None = None, **kwargs):
        chosen = ladder if ladder is not None else ladder_for(remaining, TH)
        distributable, allocations = allocate(
            weekly_remaining_ppm=remaining, ladder=chosen, pools=kwargs.pop("pools", self.pools),
            thresholds=TH, horizon_days=7, **kwargs,
        )
        return distributable, allocations, [allocation.budget_ppm for allocation in allocations]

    def test_l01_normal_full(self) -> None:
        distributable, _, budgets = self._alloc(1_000_000)
        self.assertEqual(budgets, [400_000, 300_000, 200_000, 100_000])
        self.assertEqual(sum(budgets), 1_000_000)
        self.assertEqual(distributable, 950_000)

    def test_l02_guarded_quarter(self) -> None:
        _, _, budgets = self._alloc(250_000)
        self.assertEqual(budgets, [150_000, 75_000, 25_000, 0])

    def test_l03_tight(self) -> None:
        _, _, budgets = self._alloc(120_000)
        self.assertEqual(budgets, [84_000, 36_000, 0, 0])

    def test_l04_critical(self) -> None:
        _, _, budgets = self._alloc(40_000)
        self.assertEqual(budgets, [40_000, 0, 0, 0])

    def test_l05_normal_boundary(self) -> None:
        distributable, _, budgets = self._alloc(300_000)
        self.assertEqual(budgets, [120_000, 90_000, 60_000, 30_000])
        self.assertEqual(distributable, 250_000)

    def test_l06_guarded_boundary_minus_one(self) -> None:
        _, _, budgets = self._alloc(299_999)
        self.assertEqual(budgets, [179_999, 90_000, 30_000, 0])

    def test_l07_trim_uses_priority(self) -> None:
        _, _, budgets = self._alloc(299_999, ladder=Ladder.NORMAL)
        self.assertEqual(budgets, [120_000, 90_000, 60_000, 29_999])
        self.assertEqual(sum(budgets), 299_999)

    def test_l08_disabled_pool(self) -> None:
        from dataclasses import replace

        pools = [replace(row, enabled=False) if row.pool == Pool.DUET_BRIEF.value else row
                 for row in self.pools]
        _, _, budgets = self._alloc(500_000, pools=pools)
        self.assertEqual(budgets, [250_000, 187_500, 0, 62_500])

    def test_l09_invariants(self) -> None:
        for remaining in (1_000_000, 500_000, 299_999, 250_000, 150_000, 120_000, 50_000, 40_000,
                          1, 0):
            _, allocations, budgets = self._alloc(remaining)
            self.assertEqual(sum(budgets), remaining, remaining)
            for allocation in allocations:
                self.assertLessEqual(allocation.floor_ppm, allocation.budget_ppm)
                self.assertLessEqual(allocation.budget_ppm, allocation.cap_ppm)
                if allocation.budget_ppm == 0:
                    self.assertTrue(allocation.floor_ppm == 0)

    def test_l16_trim_normal_300005(self) -> None:
        _, _, budgets = self._alloc(300_005)
        self.assertEqual(budgets, [120_002, 90_002, 60_001, 30_000])
        self.assertEqual(sum(budgets), 300_005)


class PlanLedgerTest(LedgerTest):
    def test_l10_no_snapshot(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(PolicyError) as caught:
            ledger.plan(now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E401")

    def test_l11_horizon_range(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000)
        for horizon in (0, 15):
            with self.assertRaises(UsageError) as caught:
                ledger.plan(horizon_days=horizon, now=self.now)
            self.assertEqual(caught.exception.code, "QPG-E408")

    def test_l12_dry_run_writes_nothing(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000)
        before = (support.row_count(ledger.store.raw, "plans"),
                  support.row_count(ledger.store.raw, "allocations"),
                  ledger.store.chain_tip()[0])
        plan = ledger.plan(dry_run=True, now=self.now)
        after = (support.row_count(ledger.store.raw, "plans"),
                 support.row_count(ledger.store.raw, "allocations"),
                 ledger.store.chain_tip()[0])
        self.assertEqual(plan.plan_id, "0" * 32)
        self.assertEqual(before, after)

    def test_l13_allocations_append_only(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000)
        ledger.plan(now=self.now)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.store.raw.execute("UPDATE allocations SET budget_ppm = 1")

    def test_l14_plan_age(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000, at=self.now - 7_200)
        first = ledger.plan(now=self.now - 3_600)
        self.assertIsNotNone(ledger.latest_plan(max_age_sec=3_600, now=self.now - 3_600 + 60))
        self.assertIsNone(ledger.latest_plan(max_age_sec=3_600, now=self.now + 7_200))
        self.snapshot(ledger, weekly=480_000, at=self.now)
        second = ledger.plan(now=self.now)
        self.assertNotEqual(first.plan_id, second.plan_id)

    def test_l15_stale_snapshot(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=500_000, at=self.now - 21_601)
        with self.assertRaises(PolicyError) as caught:
            ledger.plan(now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E402")
        self.assertEqual(support.row_count(ledger.store.raw, "plans"), 0)


if __name__ == "__main__":
    unittest.main()
