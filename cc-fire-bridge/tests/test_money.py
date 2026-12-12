import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cc_fire_bridge import money
from cc_fire_bridge.errors import CfbError


class MoneyTests(unittest.TestCase):
    def test_mn01_parse_decimal_string(self):
        self.assertEqual(money.parse_usd("0.0042"), 4200)

    def test_mn02_parse_whole(self):
        self.assertEqual(money.parse_usd("1"), 1_000_000)

    def test_mn03_parse_half(self):
        self.assertEqual(money.parse_usd("1.5"), 1_500_000)

    def test_mn04_parse_zero(self):
        self.assertEqual(money.parse_usd("0"), 0)

    def test_mn05_parse_sub_micro(self):
        with self.assertRaises(CfbError) as ctx:
            money.parse_usd("0.0000001")
        self.assertEqual(ctx.exception.code, "CFB-E120")

    def test_mn06_parse_over_max(self):
        with self.assertRaises(CfbError) as ctx:
            money.parse_usd("1000001")
        self.assertEqual(ctx.exception.code, "CFB-E121")

    def test_mn07_parse_negative(self):
        with self.assertRaises(CfbError) as ctx:
            money.parse_usd("-1")
        self.assertEqual(ctx.exception.code, "CFB-E121")

    def test_mn08_parse_rejects_numbers(self):
        for value in (1, 1.0):
            with self.assertRaises(CfbError) as ctx:
                money.parse_usd(value)
            self.assertEqual(ctx.exception.code, "CFB-E104")

    def test_mn09_parse_decimal_object(self):
        self.assertEqual(money.parse_usd(Decimal("2.5")), 2_500_000)

    def test_mn10_format_zero(self):
        self.assertEqual(money.format_micros(0), "0.00")

    def test_mn11_format_fraction(self):
        self.assertEqual(money.format_micros(4200), "0.0042")

    def test_mn12_from_json_number(self):
        self.assertEqual(money.from_json_number(Decimal("0.41235")), (412350, False))
        self.assertEqual(money.from_json_number(Decimal("0.00000049")), (0, True))

    def test_mn13_exact_boundaries(self):
        self.assertEqual(money.parse_usd("0.000001"), 1)
        with self.assertRaises(CfbError) as ctx:
            money.parse_usd("0.0000001")
        self.assertEqual(ctx.exception.code, "CFB-E120")
        with self.assertRaises(CfbError) as ctx:
            money.parse_usd("0.1234565")
        self.assertEqual(ctx.exception.code, "CFB-E120")


if __name__ == "__main__":
    unittest.main()
