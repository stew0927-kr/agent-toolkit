"""P4 — amount matching traps through the real crosscheck engine (PLAN §5.4.3)."""

from __future__ import annotations

import unittest
from decimal import Decimal

from output_guard.claims import Claim
from support import add_table, value_codes


def amount(source, value, **options):
    claim = Claim(pointer="/amount", kind="amount", **{k: v for k, v in options.items()
                                                     if k in ("currency", "vat")})
    return value_codes(source, {"amount": value}, [claim], **{k: v for k, v in options.items()
                                                              if k not in ("currency", "vat")})[0]


TRAPS = [
    ("b01_partial", "1,000원", 100, ["OG201"]),
    ("b02_comma", "1,000원", 1000, []),
    ("b03_multiplier_missing", "100만원", 100, ["OG204"]),
    ("b04_multiplier_ok", "100만원", 1000000, []),
    ("b05_two_level", "1억 2,000만원", 120000000, []),
    ("b06_mixed_scale", "1억2천3백만원", 123000000, []),
    ("b07_sino", "삼천오백원", 3500, []),
    ("b08_claim_string_multiplier", "100만원", "130만원", ["OG201"]),
    ("b09_thousand_only", "3천원", 3000, []),
    ("b10a_won_symbol", "₩1,000", 1000, []),
    ("b10c_krw_prefix", "KRW 1,000", 1000, []),
    ("b11_currency", "100달러", 100, ["OG203"]),
    ("b13_sign", "1,000원", -1000, ["OG205"]),
    ("b14_discount_attribution", "3,000원 할인", 3000, ["W2_VALUE_ATTRIBUTION"]),
    ("b15_precision", "1,333.33원", 1333, ["OG201"]),
    ("b16_decimal", "1,333.33원", Decimal("1333.33"), []),
    ("b17_decimal_math", "0.1 + 0.2 = 0.3 (부가세 계산 예시)", Decimal("0.3"), []),
    ("b18_fullwidth", "１０００원", 1000, []),
    ("b19a_space", "1 000원", 1000, ["W2_SPACE_AMBIGUOUS"]),
    ("b19b_nbsp", "1\u00a0000원", 1000, ["W2_SPACE_AMBIGUOUS"]),
    ("b20_two_numbers", "12 34", 1234, ["OG201"]),
    ("b21_digit_off", "1,000,000원", 1000000000, ["OG201"]),
    ("b22_phone_inner", "010-8051-7360", 8051, ["OG201"]),
    ("b23_prefix", "2026001234", 2026001, ["OG201"]),
    ("b24_claim_string", "1,000원", "1,000원", []),
    ("b27_float", "1,000원", Decimal("1000.0"), []),
    ("b28_hedged", "최대 1억원", 100000000, ["OG215"]),
    ("bizno_inner", "사업자 123-45-67890", 45678, ["OG201"]),
    ("card_inner", "카드 1234-5678-9012-3456", 5678, ["OG201"]),
    ("account_inner", "계좌 123-45-678901", 45678901, ["OG201"]),
    ("bad_commas", "1,00원", 100, ["W2_COMMAS_MALFORMED"]),
]


def _trap_runner(self, row):
    label, source, value, expected = row
    if label == "b11_currency":
        got = value_codes(source, {"amount": value},
                          [Claim(pointer="/amount", kind="amount", currency="KRW")])[0]
    else:
        got = amount(source, value)
    if expected:
        for code in expected:
            self.assertIn(code, got, f"{label}: 기대 {expected}, 실제 {got}")
    else:
        self.assertEqual(got, [], label)


class AmountTrapTests(unittest.TestCase):
    pass


add_table(AmountTrapTests, "trap", TRAPS, _trap_runner)


class AmountCurrencyTests(unittest.TestCase):
    def test_currency_declared_matches(self):
        got = value_codes("1,000원", {"amount": 1000},
                          [Claim(pointer="/amount", kind="amount", currency="KRW")])[0]
        self.assertEqual(got, [])

    def test_currency_declared_mismatch(self):
        got = value_codes("100달러", {"amount": 100},
                          [Claim(pointer="/amount", kind="amount", currency="KRW")])[0]
        self.assertIn("OG203", got)

    def test_impossible_magnitude(self):
        got = value_codes("1,000원", {"amount": 10 ** 17},
                          [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("OG216", got)


if __name__ == "__main__":
    unittest.main()
