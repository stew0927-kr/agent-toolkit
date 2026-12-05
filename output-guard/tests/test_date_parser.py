"""P4 — date parsing (PLAN §5.5 표 12행 + 경계)."""

from __future__ import annotations

import unittest

from output_guard import dates
from output_guard.claims import Claim
from support import value_codes


def parse(text):
    return dates.parse_date_value(text, {})


class DateParserTests(unittest.TestCase):
    def test_iso(self):
        token = parse("2026-12-05")
        self.assertEqual((token.y, token.mo, token.d), (2026, 12, 5))
        self.assertEqual(token.granularity, "day")

    def test_iso_datetime(self):
        token = parse("2026-12-05T09:00:00+09:00")
        self.assertEqual((token.hh, token.mi), (9, 0))
        self.assertEqual(token.tz_offset, 540)
        self.assertEqual(token.granularity, "minute")

    def test_iso_space_datetime(self):
        token = parse("2026-12-05 09:00")
        self.assertEqual((token.hh, token.mi), (9, 0))

    def test_dot(self):
        self.assertEqual((parse("2026.12.05").y, parse("2026.12.05").mo), (2026, 12))

    def test_slash(self):
        self.assertEqual(parse("2026/12/05").d, 5)

    def test_underscore(self):
        self.assertEqual(parse("2026_12_05").d, 5)

    def test_korean_full(self):
        token = parse("2026년 12월 5일 (금)")
        self.assertEqual((token.y, token.mo, token.d, token.weekday), (2026, 12, 5, "금"))

    def test_korean_year_month(self):
        token = parse("2026년 12월")
        self.assertEqual(token.granularity, "month")

    def test_korean_month_day(self):
        token = parse("12월 5일")
        self.assertFalse(token.year_given)
        self.assertEqual((token.mo, token.d), (12, 5))

    def test_two_digit_year(self):
        token = parse("26.12.05")
        self.assertTrue(token.two_digit)
        self.assertEqual(token.y, 2026)

    def test_two_digit_pivot(self):
        self.assertEqual(parse("99.01.01").y, 1999)

    def test_year_month(self):
        token = parse("2026-12")
        self.assertEqual((token.y, token.mo, token.granularity), (2026, 12, "month"))

    def test_month_day_slash(self):
        token = parse("12/5")
        self.assertEqual((token.mo, token.d), (12, 5))

    def test_relative_words(self):
        for word in ("오늘", "내일", "모레", "어제"):
            self.assertTrue(parse(word).relative, word)

    def test_relative_week(self):
        self.assertTrue(parse("다음 주 금요일").relative)

    def test_time(self):
        token = parse("15:30")
        self.assertEqual((token.hh, token.mi), (15, 30))

    def test_korean_time(self):
        token = parse("오후 3시 30분")
        self.assertEqual((token.hh, token.mi), (15, 30))

    def test_korean_am(self):
        self.assertEqual(parse("오전 9시").hh, 9)

    def test_leap_year_ok(self):
        token = parse("2024-02-29")
        self.assertFalse(token.invalid)

    def test_non_leap_invalid(self):
        self.assertTrue(parse("2025-02-29").invalid)

    def test_invalid_month(self):
        self.assertTrue(parse("2026-13-45").invalid)

    def test_24_hour_rejected(self):
        self.assertIsNone(parse("24:00"))

    def test_feb30_invalid(self):
        self.assertTrue(parse("2026-02-30").invalid)

    def test_not_a_date(self):
        self.assertIsNone(parse("삼성전자"))

    def test_relative_resolution(self):
        resolved = dates.resolve_relative("오늘", {"now_dt": __import__("datetime").datetime(2026, 12, 5, 9, 0)})
        self.assertEqual(resolved.day, 5)


class DateMatchTests(unittest.TestCase):
    def run_date(self, source, value, **options):
        return value_codes(source, {"date": value}, [Claim(pointer="/date", kind="date")], **options)[0]

    def test_c01_baseline(self):
        self.assertEqual(self.run_date("2026-12-05", "2026-12-05"), [])

    def test_c02a_dots(self):
        self.assertEqual(self.run_date("2026.12.05", "2026-12-05"), [])

    def test_c02b_korean(self):
        self.assertEqual(self.run_date("2026년 12월 5일", "2026-12-05"), [])

    def test_c02c_two_digit(self):
        self.assertIn("W2_TWO_DIGIT_YEAR", self.run_date("26.12.05", "2026-12-05"))

    def test_c03_timestamp_claim(self):
        self.assertEqual(self.run_date("2026년 12월 5일", "2026-12-05T00:00:00+09:00"), [])

    def test_c04_same_instant(self):
        self.assertEqual(self.run_date("2026-12-05T00:30:00+09:00", "2026-12-04T15:30:00Z"), [])

    def test_c05_day_off(self):
        self.assertIn("OG206", self.run_date("2026-12-05", "2026-12-04"))

    def test_c06_year_omitted(self):
        got = self.run_date("12월 5일", "2026-12-05")
        self.assertIn("W2_DATE_YEAR_OMITTED", got)

    def test_c07_relative(self):
        self.assertIn("W2_DATE_RELATIVE", self.run_date("다음 주 금요일", "2026-12-11"))

    def test_c08_invalid_date(self):
        self.assertIn("OG207", self.run_date("2026-02-30", "2026-02-30"))

    def test_c09_leap(self):
        self.assertEqual(self.run_date("2024-02-29", "2024-02-29"), [])

    def test_c10_non_leap(self):
        self.assertIn("OG207", self.run_date("2025-02-29", "2025-02-29"))

    def test_c11_ambiguous(self):
        self.assertIn("OG208", self.run_date("12/05/2026", "2026-12-05"))

    def test_c12_range_end(self):
        got = self.run_date("12월 5일~7일", "2026-12-07")
        self.assertIn("W2_RANGE_ENDPOINT", got)

    def test_c13_no_padding(self):
        self.assertEqual(self.run_date("2026-12-05", "2026-12-5"), [])

    def test_c14_time_truncated(self):
        self.assertEqual(self.run_date("2026-12-05 00:00", "2026-12-05"), [])

    def test_c16_qualifier(self):
        self.assertIn("W2_DATE_QUALIFIER", self.run_date("2026-12-05 이후", "2026-12-05"))

    def test_year_component_claim(self):
        got = value_codes("2026-12-05", {"year": 2026},
                          [Claim(pointer="/year", kind="number")])[0]
        self.assertEqual(got, [])

    def test_issued_year_component_review(self):
        got = value_codes("2026-12-05", {"issued_year": 2026},
                          [Claim(pointer="/issued_year", kind="number")])[0]
        self.assertIn("W2_CONTEXT_AMBIGUOUS", got)

    def test_explicit_component(self):
        got = value_codes("2026-12-05", {"y": 2026},
                          [Claim(pointer="/y", kind="number", component="year")])[0]
        self.assertEqual(got, [])

    def test_granularity_month(self):
        got = self.run_date("2026-12", "2026-12-05", date_granularity="month")
        self.assertEqual(got, [])

    def test_granularity_day_vs_month_token(self):
        self.assertIn("OG206", self.run_date("2026-12", "2026-12-05"))


if __name__ == "__main__":
    unittest.main()
