"""tests.test_timeutil — 시각 19건."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from bridge_mem.errors import UsageError
from bridge_mem.models import Warning
from bridge_mem.timeutil import (ManualClock, SystemClock, default_zone_fallback,
                                 format_ts, format_ts_short, parse_ts, resolve_clock,
                                 zone_for)

KST = timezone(timedelta(hours=9))
MS = 1796443440000          # 2026-12-05T13:04:00+09:00


class TestTimeutil(unittest.TestCase):
    def test_parse_epoch_seconds(self):
        self.assertEqual(parse_ts("1796443440", tz=KST, now_ms=0), MS)

    def test_parse_epoch_millis(self):
        self.assertEqual(parse_ts("1796443440123", tz=KST, now_ms=0), 1796443440123)

    def test_parse_iso_offset(self):
        self.assertEqual(parse_ts("2026-12-05T13:04:00+09:00", tz=KST, now_ms=0), MS)

    def test_parse_iso_z(self):
        self.assertEqual(parse_ts("2026-12-05T04:04:00Z", tz=KST, now_ms=0), MS)

    def test_parse_iso_basic_offset(self):
        self.assertEqual(parse_ts("2026-12-05 13:04:00+0900", tz=KST, now_ms=0), MS)

    def test_parse_date_only(self):
        expected = int(datetime(2026, 12, 5, tzinfo=KST).timestamp() * 1000)
        self.assertEqual(parse_ts("2026-12-05", tz=KST, now_ms=0), expected)

    def test_parse_now(self):
        self.assertEqual(parse_ts("now", tz=KST, now_ms=MS), MS)

    def test_parse_ambiguous_digits(self):
        for raw in ("17964434401", "179644344012"):
            with self.assertRaises(UsageError) as ctx:
                parse_ts(raw, tz=KST, now_ms=0)
            self.assertEqual(ctx.exception.code, "BM-U005")

    def test_parse_out_of_range(self):
        for raw in ("1969-12-31T23:59:00+00:00", "2100-01-01T00:00:00+00:00"):
            with self.assertRaises(UsageError) as ctx:
                parse_ts(raw, tz=KST, now_ms=0)
            self.assertEqual(ctx.exception.code, "BM-U005")

    def test_parse_garbage(self):
        with self.assertRaises(UsageError) as ctx:
            parse_ts("어제", tz=KST, now_ms=0)
        self.assertEqual(ctx.exception.code, "BM-U005")

    def test_format_ts_offset(self):
        self.assertEqual(format_ts(MS, KST), "2026-12-05T13:04+09:00")
        self.assertTrue(format_ts(MS, KST).endswith("+09:00"))

    def test_format_ts_short(self):
        self.assertEqual(format_ts_short(MS, KST), "2026-12-05 13:04")

    def test_zone_seoul(self):
        zone, message = zone_for("Asia/Seoul")
        # tzdata가 있으면 ZoneInfo가 해석되어 경고가 없다. tzdata가 없는 Windows에서는
        # 기본 시간대의 고정 오프셋 폴백이 의도된 정상 동작이고(M-7), 그 경우에만
        # 폴백 문구가 온다 — 호출자(memory.open)는 이때 BM-W117을 남기지 않는다.
        if message is not None:
            self.assertTrue(default_zone_fallback("Asia/Seoul", message), message)
        self.assertEqual(datetime(2026, 1, 1, tzinfo=zone).utcoffset(),
                         timedelta(hours=9))

    def test_zone_unknown_falls_back(self):
        zone, message = zone_for("Nowhere/Nope")
        self.assertIsNotNone(zone)
        self.assertIsNotNone(message)

    def test_manual_clock(self):
        clock = ManualClock(1000)
        self.assertEqual(clock.now_ms(), 1000)
        clock.set(2000)
        self.assertEqual(clock.now_ms(), 2000)

    def test_resolve_clock_without_meta_ignores_env(self):
        warnings: list[Warning] = []
        clock = resolve_clock(now_text="1796443440000", db_has_testing_clock=False,
                              warnings=warnings)
        self.assertIsInstance(clock, SystemClock)
        self.assertIn("BM-W112", [w.code for w in warnings])

    def test_resolve_clock_with_meta_uses_env(self):
        warnings: list[Warning] = []
        clock = resolve_clock(now_text="1796443440000", db_has_testing_clock=True,
                              warnings=warnings)
        self.assertIsInstance(clock, ManualClock)
        self.assertEqual(clock.now_ms(), 1796443440000)

    def test_kst_has_no_dst(self):
        zone, _ = zone_for("Asia/Seoul")
        winter = datetime(2026, 1, 15, tzinfo=zone).utcoffset()
        summer = datetime(2026, 7, 15, tzinfo=zone).utcoffset()
        self.assertEqual(winter, summer)

    def test_zone_unknown_warns_w117(self):
        _, message = zone_for("Nowhere/Nope")
        self.assertIn("Nowhere/Nope", message)


if __name__ == "__main__":
    unittest.main()
