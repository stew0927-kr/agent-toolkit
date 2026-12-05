"""P4 — Korean amount tokenizer (PLAN §5.4.2 표 11행 + 함정 · [v2] C4)."""

from __future__ import annotations

import unittest
from decimal import Decimal

from output_guard import korenum
from output_guard.textnorm import normalize
from support import add_table


def amount_of(text: str):
    parsed = korenum.parse_number_at(text, 0)
    return None if parsed is None else parsed[0]


AMOUNT_TABLE = [
    ("1,200만3천", Decimal("12003000")),
    ("3억 5천만", Decimal("350000000")),
    ("삼억오천만", Decimal("350000000")),
    ("2조 3,456억 7,890만", Decimal("2345678900000")),
    ("천만", Decimal("10000000")),
    ("1.5만", Decimal("15000")),
    ("5천만원", Decimal("50000000")),
    ("삼천5백만", Decimal("35000000")),
    ("일억이천", Decimal("100002000")),
    ("(1,000)", Decimal("-1000")),
    ("△250", Decimal("-250")),
    ("1억 2,000만원", Decimal("120000000")),
    ("1억2천3백만원", Decimal("123000000")),
    ("삼천오백원", Decimal("3500")),
    ("3천원", Decimal("3000")),
    ("100만원", Decimal("1000000")),
    ("만원", Decimal("10000")),
    ("십오", Decimal("15")),
    ("삼십만", Decimal("300000")),
    ("0원", Decimal("0")),
    ("-.5만", Decimal("-5000")),
    ("1.234", Decimal("1.234")),
    ("1,000", Decimal("1000")),
    ("29,900원", Decimal("29900")),
    ("1,2,3원", Decimal("123")),
    ("백만원", Decimal("1000000")),
    ("이천이십육", Decimal("2026")),
    ("오만", Decimal("50000")),
]


def _amount_runner(self, row):
    text, expected = row
    token = amount_of(text)
    self.assertIsNotNone(token, text)
    self.assertEqual(token.value, expected, f"{text}: {token.value} != {expected}")


class AmountTokenizerTests(unittest.TestCase):
    pass


add_table(AmountTokenizerTests, "amount", AMOUNT_TABLE, _amount_runner)


class AmountTokenDetailTests(unittest.TestCase):
    def test_multiplier_and_mantissa(self):
        token = amount_of("100만원")
        self.assertEqual(token.multiplier, 10000)
        self.assertEqual(token.mantissa, Decimal("100"))

    def test_currency_suffix(self):
        self.assertEqual(amount_of("1,000원").currency, "KRW")
        self.assertEqual(amount_of("100달러").currency, "USD")
        self.assertEqual(amount_of("100엔").currency, "JPY")
        self.assertEqual(amount_of("100유로").currency, "EUR")

    def test_percent(self):
        token = amount_of("12.5%")
        self.assertTrue(token.is_percent)
        self.assertEqual(token.value, Decimal("12.5"))
        self.assertTrue(amount_of("12.5퍼센트").is_percent)
        self.assertTrue(amount_of("12.5%p").is_percent)

    def test_bad_commas_flagged(self):
        self.assertTrue(amount_of("1,00원").bad_commas)

    def test_fullwidth_via_normalize(self):
        norm = normalize("１０００원")
        token = korenum.parse_number_at(norm.text, 0)
        self.assertEqual(token[0].value, Decimal("1000"))

    def test_nbsp_via_normalize(self):
        norm = normalize("1\u00a0000원")
        self.assertIn("1 000", norm.text)

    def test_space_is_not_thousands_separator(self):
        token = amount_of("1 000원")
        self.assertEqual(token.value, Decimal("1"))
        self.assertIsNone(token.currency)

    def test_two_numbers_with_space(self):
        token = amount_of("12 34")
        self.assertEqual(token.value, Decimal("12"))

    def test_claim_string_value(self):
        token = korenum.parse_claim_amount("130만원")
        self.assertEqual(token.value, Decimal("1300000"))
        self.assertEqual(korenum.parse_claim_amount("1,000원").value, Decimal("1000"))

    def test_claim_numeric_value(self):
        self.assertEqual(korenum.parse_claim_amount(1000).value, Decimal("1000"))
        self.assertEqual(korenum.parse_claim_amount(Decimal("1333.33")).value, Decimal("1333.33"))

    def test_claim_bool_rejected(self):
        self.assertIsNone(korenum.parse_claim_amount(True))

    def test_qualifiers(self):
        self.assertIn("최대", korenum.qualifiers_in("최대 1억원"))
        self.assertIn("약", korenum.qualifiers_in("약 3만원"))

    def test_percent_boundaries(self):
        self.assertEqual(amount_of("0%").value, Decimal("0"))
        self.assertEqual(amount_of("100%").value, Decimal("100"))


if __name__ == "__main__":
    unittest.main()
