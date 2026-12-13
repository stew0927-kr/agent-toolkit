"""T-U01~T-U12 — 정수 단위 해석·표기(§4.1)."""

from __future__ import annotations

import unittest

from support import PROJECT_ROOT  # noqa: F401  (sys.path 설정)

from quota_pool_guard.errors import UsageError
from quota_pool_guard.units import (
    format_pct,
    format_usd_micro,
    mul_ppm,
    parse_pct,
    parse_ppm,
    parse_usd_micro,
    rate_per_day_ppm,
    ratio_ppm,
    remaining_ppm,
)


def _code(callable_, *args, **kwargs) -> str:
    try:
        callable_(*args, **kwargs)
    except UsageError as exc:
        return exc.code
    raise AssertionError("UsageError가 나지 않았습니다")


class UnitsTest(unittest.TestCase):
    def test_u01_parse_pct_ok(self) -> None:
        self.assertEqual(parse_pct("42.5"), 425_000)

    def test_u02_parse_pct_bounds(self) -> None:
        self.assertEqual(parse_pct("0"), 0)
        self.assertEqual(parse_pct("100"), 1_000_000)

    def test_u03_parse_pct_small_and_exponent(self) -> None:
        self.assertEqual(parse_pct("0.0001"), 1)
        self.assertEqual(parse_pct("4.25e1"), 425_000)

    def test_u04_parse_pct_too_many_decimals(self) -> None:
        self.assertEqual(_code(parse_pct, "42.55555"), "QPG-E303")

    def test_u05_parse_pct_out_of_range(self) -> None:
        self.assertEqual(_code(parse_pct, "100.01"), "QPG-E302")
        self.assertEqual(_code(parse_pct, "1e3"), "QPG-E302")

    def test_u06_parse_pct_bad_format(self) -> None:
        for value in ("-1", "nan", "inf"):
            self.assertEqual(_code(parse_pct, value), "QPG-E301", value)

    def test_u07_parse_pct_rejects_int_and_float(self) -> None:
        self.assertEqual(_code(parse_pct, 42), "QPG-E120")
        self.assertEqual(_code(parse_pct, 42.5), "QPG-E121")

    def test_u08_parse_ppm_range_and_bool(self) -> None:
        self.assertEqual(_code(parse_ppm, -1), "QPG-E304")
        self.assertEqual(_code(parse_ppm, 1_000_001), "QPG-E304")
        self.assertEqual(_code(parse_ppm, True), "QPG-E120")

    def test_u09_parse_usd_micro(self) -> None:
        self.assertEqual(parse_usd_micro("120.5"), 120_500_000)
        self.assertEqual(_code(parse_usd_micro, "1.2345678"), "QPG-E303")
        self.assertEqual(_code(parse_usd_micro, "1000001"), "QPG-E305")

    def test_u10_format_pct(self) -> None:
        self.assertEqual(format_pct(425_000), "42.50%")
        self.assertEqual(format_pct(1), "0.00%")
        self.assertEqual(format_pct(999_999), "100.00%")
        self.assertEqual(format_pct(425_000, places=0), "43%")
        self.assertEqual(format_usd_micro(120_500_000), "120.50")

    def test_u11_remaining_and_mul(self) -> None:
        self.assertEqual(remaining_ppm(0), 1_000_000)
        self.assertEqual(remaining_ppm(425_000), 575_000)
        self.assertEqual(remaining_ppm(1_000_000), 0)
        self.assertEqual(mul_ppm(200_000, 1_110_000), 222_000)
        self.assertEqual(ratio_ppm(67_000, 25_667), 2_610_356)

    def test_u12_rate_per_day(self) -> None:
        self.assertEqual(rate_per_day_ppm(60_000, 86_400), 60_000)
        self.assertEqual(rate_per_day_ppm(30_000, 43_200), 60_000)
        with self.assertRaises(ValueError):
            rate_per_day_ppm(1, 0)


if __name__ == "__main__":
    unittest.main()
