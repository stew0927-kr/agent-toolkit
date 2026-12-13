"""T-B01~T-B21 — 쌍 델타·일 버킷·기저·급증·예측(§6.6)."""

from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timezone

import support
from support import LedgerTest

from quota_pool_guard.burn import (
    baseline,
    day_buckets,
    detect_spike,
    pair_points,
    project,
)
from quota_pool_guard.models import Snapshot
from quota_pool_guard.params import Thresholds
from quota_pool_guard.timeutil import day_start, tz_for
from quota_pool_guard.errors import IntegrityError, PolicyError

SEOUL, _ = tz_for("Asia/Seoul")
TH = Thresholds()


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp())


def snap(captured_at: int, used: int | None, sid: str = "0" * 32) -> Snapshot:
    return Snapshot(
        snapshot_id=sid, captured_at=captured_at, weekly_used_ppm=used, session_used_ppm=None,
        weekly_reset_at=None, session_reset_at=None, promo_credit_micro=None,
        plan_limit_micro=None, paid_credit_micro=None, source="manual", source_ref=None,
        note=None, origin_sha256="a" * 64, created_ms=captured_at * 1000,
    )


class BurnMathTest(unittest.TestCase):
    def test_b01_single_pair_delta(self) -> None:
        rows = [snap(at("2026-12-12T21:00:00+09:00"), 100_000),
                snap(at("2026-12-13T21:00:00+09:00"), 130_000)]
        points = pair_points(rows, SEOUL)
        self.assertEqual(sum(point.delta_ppm for point in points), 30_000)

    def test_b02_delta_belongs_to_endpoint_day(self) -> None:
        rows = [snap(at("2026-12-13T23:00:00+09:00"), 100_000),
                snap(at("2026-12-14T01:00:00+09:00"), 110_000)]
        points = pair_points(rows, SEOUL)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].day, "2026-12-14")
        self.assertEqual(points[0].delta_ppm, 10_000)

    def test_b03_reset_counts_without_delta(self) -> None:
        rows = [snap(at("2026-12-13T21:00:00+09:00"), 500_000),
                snap(at("2026-12-14T21:00:00+09:00"), 120_000)]
        points = pair_points(rows, SEOUL)
        self.assertEqual([point.delta_ppm for point in points], [0])
        self.assertEqual(sum(point.resets for point in points), 1)

    def test_b04_baseline_insufficient(self) -> None:
        buckets = {day_start(at("2026-12-12T00:00:00+09:00"), SEOUL): 30_000,
                   day_start(at("2026-12-13T00:00:00+09:00"), SEOUL): 31_000}
        target = day_start(at("2026-12-14T00:00:00+09:00"), SEOUL)
        value, used = baseline(buckets, day_start=target, baseline_days=7, min_days=3)
        self.assertIsNone(value)
        self.assertEqual(used, 2)

    def test_b05_baseline_half_up(self) -> None:
        target = day_start(at("2026-12-14T00:00:00+09:00"), SEOUL)
        buckets = {}
        for index, delta in enumerate((30_000, 31_000, 29_000, 29_000, 30_000, 6_000)):
            buckets[target - (index + 1) * support.DAY] = delta
        value, used = baseline(buckets, day_start=target, baseline_days=7, min_days=3)
        self.assertEqual(sum((30_000, 31_000, 29_000, 29_000, 30_000, 6_000)), 155_000)
        self.assertEqual(value, 25_833)
        self.assertEqual(used, 6)

    def test_b06_spike_warning(self) -> None:
        is_spike, ratio, severity = detect_spike(67_000, 25_833, TH)
        self.assertTrue(is_spike)
        self.assertEqual(ratio, 2_593_582)
        self.assertEqual(severity, "warning")

    def test_b07_spike_critical(self) -> None:
        is_spike, ratio, severity = detect_spike(90_000, 28_000, TH)
        self.assertTrue(is_spike)
        self.assertEqual(severity, "critical")
        self.assertGreaterEqual(ratio, 3_000_000)

    def test_b08_no_spike_below_ratio(self) -> None:
        is_spike, ratio, severity = detect_spike(38_000, 25_833, TH)
        self.assertFalse(is_spike)
        self.assertEqual(severity, "notice")

    def test_b09_zero_baseline(self) -> None:
        self.assertEqual(detect_spike(38_000, 0, TH), (False, 0, "notice"))
        self.assertEqual(detect_spike(38_000, None, TH), (False, 0, "notice"))

    def test_b10_projection(self) -> None:
        exhaustion, days_left = project(359_000, 25_833, 1_000)
        self.assertEqual(days_left, 13_897)
        self.assertEqual(exhaustion, 1_000 + 1_200_697)

    def test_b11_zero_burn(self) -> None:
        self.assertEqual(project(100_000, 0, 1_000), (None, None))

    def test_b12_long_gap_single_bucket(self) -> None:
        rows = [snap(at("2026-12-12T00:00:00+09:00"), 100_000),
                snap(at("2026-12-14T00:00:00+09:00"), 130_000)]
        points = pair_points(rows, SEOUL)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].span_sec, 172_800)
        self.assertEqual(points[0].delta_ppm, 30_000)

    def test_b13_same_day_pairs_merge(self) -> None:
        base = at("2026-12-13T00:30:00+09:00")
        rows = [snap(base, 100_000), snap(base + 3_600, 110_000),
                snap(base + 7_200, 130_000)]
        buckets = day_buckets(pair_points(rows, SEOUL))
        self.assertEqual(list(buckets.values()), [30_000])

    def test_b15_reset_then_delta(self) -> None:
        rows = [snap(at("2026-12-12T21:00:00+09:00"), 500_000),
                snap(at("2026-12-13T21:00:00+09:00"), 100_000),
                snap(at("2026-12-14T21:00:00+09:00"), 105_000)]
        points = pair_points(rows, SEOUL)
        self.assertEqual(sum(point.resets for point in points), 1)
        self.assertEqual(sum(point.delta_ppm for point in points), 5_000)

    def test_b16_same_timestamp_deterministic(self) -> None:
        when = at("2026-12-13T21:00:00+09:00")
        rows = [snap(when, 120_000, "b" * 32), snap(when - 3_600, 100_000, "a" * 32)]
        first = pair_points(rows, SEOUL)
        second = pair_points(list(reversed(rows)), SEOUL)
        self.assertEqual([point.delta_ppm for point in first],
                         [point.delta_ppm for point in second])


class BurnLedgerTest(LedgerTest):
    def test_b14_last24h(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000, at=self.now - 2 * support.DAY)
        self.snapshot(ledger, weekly=430_000, at=self.now - support.DAY)
        self.snapshot(ledger, weekly=440_000, at=self.now - 3_600)
        summary = ledger.burn(days=7, now=self.now)
        self.assertEqual(summary.last24h_ppm, 40_000)

    def test_b17_single_snapshot(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000)
        with self.assertRaises(PolicyError) as caught:
            ledger.burn(now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E405")

    def test_b18_burn_is_read_only(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000, at=self.now - support.DAY)
        self.snapshot(ledger, weekly=430_000, at=self.now - 3_600)
        before = {table: support.row_count(ledger.store.raw, table)
                  for table in ("snapshots", "plans", "decisions", "anomalies", "usage_events")}
        chain = ledger.store.chain_tip()[0]
        ledger.burn(days=7, now=self.now)
        after = {table: support.row_count(ledger.store.raw, table) for table in before}
        self.assertEqual(before, after)
        self.assertEqual(ledger.store.chain_tip()[0], chain)

    def test_b19_points_ascending(self) -> None:
        ledger = self.open_ledger()
        for day in range(8):
            self.snapshot(ledger, weekly=300_000 + day * 20_000,
                          at=self.now - (8 - day) * support.DAY)
        summary = ledger.burn(days=14, now=self.now)
        days = [point.day for point in summary.points]
        self.assertEqual(days, sorted(days))

    def test_b20_window_days(self) -> None:
        ledger = self.open_ledger()
        for day in range(8):
            self.snapshot(ledger, weekly=300_000 + day * 20_000,
                          at=self.now - (8 - day) * support.DAY)
        wide = ledger.burn(days=14, now=self.now)
        narrow = ledger.burn(days=3, now=self.now)
        self.assertGreater(len(wide.points), len(narrow.points))
        self.assertLessEqual(len(narrow.points), 3)

    def test_b21_sum_overflow(self) -> None:
        ledger = self.open_ledger()
        con = ledger.store.raw
        for index in range(2):
            con.execute(
                "INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano,"
                " input_tokens, output_tokens, cached_tokens, lost_tokens, model, job,"
                " window_kind, raw_ref, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{index:032x}", self.now, "manual", f"{index + 100:064x}", "cc-headless",
                 9_223_372_036_854_775_807, None, None, None, None, None, None, "unknown",
                 None, self.now * 1000),
            )
        with self.assertRaises(IntegrityError) as caught:
            ledger.pool_cost(since=self.now - support.DAY)
        self.assertEqual(caught.exception.code, "QPG-E603")


if __name__ == "__main__":
    unittest.main()
