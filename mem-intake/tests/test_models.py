"""test_models — 상수·Enum·시각·직렬화·종료 코드 (18)."""
from __future__ import annotations

import unittest

from tests.support import NOW  # noqa: F401  (경로 등록)

from mem_intake.models import (
    ExitCode, InputError, Kind, Layer, canonical_json, compute_expires_at,
    exit_for, parse_ts, add_days,
)


class TestModels(unittest.TestCase):
    def test_T_MOD_01_date_only_is_local_midnight(self):
        self.assertEqual(parse_ts("2026-12-11"), "2026-12-10T15:00:00Z")

    def test_T_MOD_02_naive_minute_is_local(self):
        self.assertEqual(parse_ts("2026-12-11T09:30"), "2026-12-11T00:30:00Z")

    def test_T_MOD_03_offset(self):
        self.assertEqual(parse_ts("2026-12-11T09:30:00+09:00"),
                         "2026-12-11T00:30:00Z")

    def test_T_MOD_04_zulu_passthrough(self):
        self.assertEqual(parse_ts("2026-12-11T00:30:00Z"),
                         "2026-12-11T00:30:00Z")

    def test_T_MOD_05_slash_date_rejected(self):
        with self.assertRaises(InputError) as ctx:
            parse_ts("12/11")
        self.assertEqual(ctx.exception.code, "MI-V005")

    def test_T_MOD_06_month_range(self):
        with self.assertRaises(InputError) as ctx:
            parse_ts("2026-13-01")
        self.assertEqual(ctx.exception.code, "MI-V005")

    def test_T_MOD_07_expires_90_days(self):
        self.assertEqual(compute_expires_at("2026-12-11T00:00:00Z", 90),
                         "2027-03-11T00:00:00Z")

    def test_T_MOD_08_expires_none(self):
        self.assertIsNone(compute_expires_at("2026-12-11T00:00:00Z", None))

    def test_T_MOD_09_month_rollover(self):
        self.assertEqual(add_days("2027-02-28T00:00:00Z", 1),
                         "2027-03-01T00:00:00Z")

    def test_T_MOD_10_canonical_sorted(self):
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_T_MOD_11_canonical_unicode(self):
        self.assertEqual(canonical_json({"한": "글"}), '{"한":"글"}')

    def test_T_MOD_12_str_enum(self):
        self.assertEqual(str(Kind.RULE), "rule")

    def test_T_MOD_13_enum_equals_string(self):
        self.assertTrue(Kind.RULE == "rule")

    def test_T_MOD_14_layer_format(self):
        self.assertEqual(f"{Layer.L3}", "L3")

    def test_T_MOD_15_integrity_code(self):
        self.assertEqual(int(ExitCode.INTEGRITY), 21)

    def test_T_MOD_16_exit_other_db(self):
        self.assertEqual(exit_for("MI-L003"), 21)

    def test_T_MOD_17_exit_usage(self):
        self.assertEqual(exit_for("MI-U001"), 2)

    def test_T_MOD_18_exit_unknown(self):
        self.assertEqual(exit_for("MI-ZZZ"), 1)


if __name__ == "__main__":
    unittest.main()
