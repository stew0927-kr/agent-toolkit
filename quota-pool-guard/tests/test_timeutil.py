"""T-T01~T-T13 — 시간대·일 경계·ISO8601(§2.4)."""

from __future__ import annotations

import datetime as dt
import unittest

from support import PROJECT_ROOT  # noqa: F401

from quota_pool_guard.errors import ConfigError, UsageError
from quota_pool_guard.timeutil import (
    day_start,
    is_reset,
    iso_parse,
    iso_z,
    next_day,
    tz_for,
)

SEOUL, _ = tz_for("Asia/Seoul")


def _epoch(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).timestamp())


class TimeutilTest(unittest.TestCase):
    def test_t01_day_start_seoul(self) -> None:
        at = _epoch("2026-12-14T03:10:42+09:00")
        self.assertEqual(day_start(at, SEOUL), _epoch("2026-12-13T15:00:00+00:00"))
        self.assertEqual(iso_z(day_start(at, SEOUL)), "2026-12-13T15:00:00Z")

    def test_t02_day_start_month_end(self) -> None:
        at = _epoch("2026-12-31T23:59:00+09:00")
        self.assertEqual(day_start(at, SEOUL), _epoch("2026-12-31T00:00:00+09:00"))

    def test_t03_next_day_calendar(self) -> None:
        jan31 = _epoch("2026-01-31T12:00:00+09:00")
        self.assertEqual(next_day(jan31, SEOUL), _epoch("2026-02-01T00:00:00+09:00"))

    def test_t04_dst_day_span(self) -> None:
        new_york, _ = tz_for("America/New_York")
        at = _epoch("2026-03-08T12:00:00-04:00")
        start = day_start(at, new_york)
        self.assertEqual(next_day(at, new_york) - start, 82_800)

    def test_t05_iso_parse_offsets(self) -> None:
        utc = iso_parse("2026-12-14T03:10:42Z")
        seoul = iso_parse("2026-12-14T12:10:42+09:00")
        self.assertEqual(utc, seoul)

    def test_t06_iso_parse_naive_uses_display_tz(self) -> None:
        naive = iso_parse("2026-12-14T03:10:42", SEOUL)
        self.assertEqual(naive, iso_parse("2026-12-14T03:10:42+09:00"))

    def test_t07_iso_parse_date_only(self) -> None:
        value = iso_parse("2026-12-14", SEOUL)
        self.assertEqual(value, _epoch("2026-12-14T00:00:00+09:00"))

    def test_t08_iso_parse_garbage(self) -> None:
        for value in ("garbage", ""):
            with self.assertRaises(UsageError) as caught:
                iso_parse(value, SEOUL)
            self.assertEqual(caught.exception.code, "QPG-E306")

    def test_t09_iso_z_format(self) -> None:
        self.assertEqual(iso_z(1_797_217_842), "2026-12-14T03:10:42Z")

    def test_t10_is_reset(self) -> None:
        self.assertTrue(is_reset(500_000, 120_000))
        self.assertFalse(is_reset(100, 100))

    def test_t11_tz_for_unknown_falls_back_with_warning(self) -> None:
        tz, warnings = tz_for("Nowhere/City")
        self.assertIsNotNone(tz)
        self.assertIn("QPG-W017", warnings)
        seoul, warnings_ok = tz_for("Asia/Seoul")
        self.assertEqual(warnings_ok, ())
        self.assertEqual(isinstance(seoul, dt.tzinfo), True)

    def test_t12_day_bucket_endpoint(self) -> None:
        early = _epoch("2026-12-13T23:00:00+09:00")
        late = _epoch("2026-12-14T01:00:00+09:00")
        self.assertNotEqual(day_start(early, SEOUL), day_start(late, SEOUL))
        self.assertEqual(
            day_start(late, SEOUL), _epoch("2026-12-14T00:00:00+09:00")
        )

    def test_t13_tz_for_unknown_without_offset_fails(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            tz_for("Nowhere/City", allow_system_local=False)
        self.assertEqual(caught.exception.code, "QPG-E211")
        fixed, warnings = tz_for("Nowhere/City", utc_offset_minutes=540)
        self.assertEqual(warnings, ("QPG-W017",))
        self.assertIsNotNone(fixed)


if __name__ == "__main__":
    unittest.main()
