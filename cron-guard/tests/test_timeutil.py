"""timeutil 테스트 — 기간 파싱, 시각 표시, 해시/꼬리."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from cron_guard.timeutil import (
    KST,
    display,
    humanize_sec,
    iso,
    parse_duration,
    parse_ts,
    resolve_tz,
    sha256_file,
    sha256_text,
    tail_text,
)


class DurationTests(unittest.TestCase):
    def test_plain_and_units(self) -> None:
        self.assertEqual(parse_duration("90"), 90)
        self.assertEqual(parse_duration(90), 90)
        self.assertEqual(parse_duration("30m"), 1800)
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("2d"), 172800)
        self.assertEqual(parse_duration(" 5m "), 300)

    def test_invalid(self) -> None:
        for value in ("", "0", "0m", "abc", "10x", "m", -5, True):
            with self.assertRaises(ValueError):
                parse_duration(value)


class TimestampTests(unittest.TestCase):
    def test_iso_and_parse(self) -> None:
        moment = datetime(2026, 12, 4, 2, 0, 0, tzinfo=KST)
        self.assertEqual(iso(moment), "2026-12-03T17:00:00+00:00")
        parsed = parse_ts("2026-12-04T02:00:00+09:00")
        self.assertEqual(parsed, moment)
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_z_suffix_and_naive(self) -> None:
        self.assertEqual(iso(parse_ts("2026-12-04T00:00:00Z")), "2026-12-04T00:00:00+00:00")
        naive = parse_ts("2026-12-04T09:00:00", KST)
        self.assertEqual(iso(naive), "2026-12-04T00:00:00+00:00")

    def test_invalid(self) -> None:
        with self.assertRaises(ValueError):
            parse_ts("어제")

    def test_display(self) -> None:
        self.assertEqual(display("2026-12-03T17:00:00+00:00", KST), "2026-12-04 02:00:00")
        self.assertEqual(display(None, KST), "-")

    def test_tz_fallback(self) -> None:
        self.assertEqual(resolve_tz("Nope/Zone"), KST)
        self.assertEqual(resolve_tz(None), KST)


class HumanizeTests(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(humanize_sec(None), "-")
        self.assertEqual(humanize_sec(0), "0s")
        self.assertEqual(humanize_sec(45), "45s")
        self.assertEqual(humanize_sec(60), "1m")
        self.assertEqual(humanize_sec(125), "2m05s")
        self.assertEqual(humanize_sec(3600), "1h")
        self.assertEqual(humanize_sec(3600 * 2 + 18 * 60), "2h18m")
        self.assertEqual(humanize_sec(86400 * 3 + 3600 * 4), "3d4h")
        self.assertEqual(humanize_sec(-90), "-1m30s")


class HashTests(unittest.TestCase):
    def test_tail_text(self) -> None:
        self.assertEqual(tail_text(b"abcdef", 3), "def")
        self.assertEqual(tail_text(b"abcdef", 0), "")
        self.assertIn("\ufffd", tail_text("끝".encode(), 2))  # 경계 절단은 replace

    def test_sha256_text(self) -> None:
        self.assertEqual(
            sha256_text("abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )

    def test_sha256_file(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x"
            path.write_bytes(b"abc")
            self.assertEqual(sha256_file(path), sha256_text("abc"))


if __name__ == "__main__":
    unittest.main()
