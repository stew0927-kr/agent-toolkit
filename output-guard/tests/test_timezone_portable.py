"""C5 / A2 — timezone handling must work without `zoneinfo` and refuse DST regions."""

from __future__ import annotations

import builtins
import datetime as dt
import importlib
import sys
import unittest
from unittest import mock

from output_guard import options
from output_guard.errors import OutputGuardError


class TimezonePortableTests(unittest.TestCase):
    def test_seoul_is_fixed_plus_9(self):
        tz = options.resolve_timezone("Asia/Seoul")
        self.assertEqual(tz.utcoffset(None), dt.timedelta(hours=9))
        self.assertEqual(tz.utcoffset(dt.datetime(2026, 7, 1)), dt.timedelta(hours=9))
        self.assertEqual(tz.utcoffset(dt.datetime(2026, 1, 1)), dt.timedelta(hours=9))

    def test_utc(self):
        self.assertEqual(options.resolve_timezone("UTC").utcoffset(None), dt.timedelta(0))

    def test_offsets(self):
        self.assertEqual(options.resolve_timezone("+05:30").utcoffset(None), dt.timedelta(hours=5, minutes=30))
        self.assertEqual(options.resolve_timezone("-0800").utcoffset(None), dt.timedelta(hours=-8))
        self.assertEqual(options.resolve_timezone("+09").utcoffset(None), dt.timedelta(hours=9))

    def test_dst_regions_rejected(self):
        for name in ("America/New_York", "Europe/London", "Asia/Kolkata"):
            with self.assertRaises(OutputGuardError) as ctx:
                options.resolve_timezone(name)
            self.assertEqual(ctx.exception.code, "OG407", name)

    def test_bad_offset(self):
        with self.assertRaises(OutputGuardError):
            options.resolve_timezone("+99:00")

    def test_works_without_zoneinfo_module(self):
        original = sys.modules.get("zoneinfo", "absent")
        sys.modules["zoneinfo"] = None  # simulate "not installed"
        real_import = builtins.__import__

        def guarded(name, *args, **kwargs):
            if name == "zoneinfo":
                raise ImportError("zoneinfo unavailable (Windows without tzdata)")
            return real_import(name, *args, **kwargs)

        try:
            with mock.patch("builtins.__import__", side_effect=guarded):
                importlib.reload(options)
                tz = options.resolve_timezone("Asia/Seoul")
                self.assertEqual(tz.utcoffset(None), dt.timedelta(hours=9))
                normalized = options.normalize({"tz": "Asia/Seoul", "now": "2026-12-05T09:00:00"})
                self.assertEqual(normalized["now_dt"].utcoffset(), dt.timedelta(hours=9))
        finally:
            if original == "absent":
                sys.modules.pop("zoneinfo", None)
            else:
                sys.modules["zoneinfo"] = original
            importlib.reload(options)

    def test_now_parse(self):
        value = options.parse_now("2026-12-05T09:00:00+09:00")
        self.assertEqual(value.year, 2026)
        with self.assertRaises(OutputGuardError):
            options.parse_now("not-a-date")

    def test_now_naive_gets_default_tz(self):
        value = options.parse_now("2026-12-05T09:00:00")
        self.assertIsNotNone(value.tzinfo)
        self.assertEqual(value.utcoffset(), dt.timedelta(hours=9))


if __name__ == "__main__":
    unittest.main()
