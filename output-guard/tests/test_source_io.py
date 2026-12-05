"""P4 — source IO (encoding/BOM/CRLF/multi-source/HTML) and percent/VAT/negation."""

from __future__ import annotations

import os
import tempfile
import unittest
from decimal import Decimal

from output_guard import jsonio
from output_guard.claims import Claim
from output_guard.crosscheck import build_sources, crosscheck_document
from output_guard.options import normalize
from support import value_codes


class SourceIoTests(unittest.TestCase):
    def test_cp949_file(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            with open(path, "wb") as fh:
                fh.write("금액 1,000원".encode("cp949"))
            text, used = jsonio.read_text(path)
            self.assertEqual(text, "금액 1,000원")
            self.assertEqual(used, "cp949")
        finally:
            os.unlink(path)

    def test_euc_kr_file(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            with open(path, "wb") as fh:
                fh.write("금액 1,000원".encode("euc-kr"))
            text, used = jsonio.read_text(path)
            self.assertIn("1,000원", text)
        finally:
            os.unlink(path)

    def test_bom(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            with open(path, "wb") as fh:
                fh.write("\ufeff1,000원".encode("utf-8"))
            text, used = jsonio.read_text(path)
            self.assertEqual(text, "1,000원")
            self.assertEqual(used, "utf-8-sig")
        finally:
            os.unlink(path)

    def test_crlf(self):
        source = "1,000원\r\n2,000원"
        got = value_codes(source, {"amount": 2000}, [Claim(pointer="/amount", kind="amount")])[0]
        self.assertEqual(got, [])

    def test_multiple_sources(self):
        opts = normalize({})
        sources = build_sources(["1,000원", "2,000원"], opts)
        result = crosscheck_document({"amount": 2000}, [Claim(pointer="/amount", kind="amount")],
                                     sources, opts)
        self.assertEqual([i.code for i in result.issues], [])
        self.assertEqual(result.stats["sources"], 2)

    def test_html_table_and_entry(self):
        source = "<table><tr><td>항목</td><td>1,000원</td></tr></table><p>부가세 &amp; 배송</p>"
        opts = normalize({"source_format": "html"})
        sources = build_sources(source, opts, name="mail")
        self.assertIn("\t", sources[0].norm.text)
        result = crosscheck_document({"amount": 1000}, [Claim(pointer="/amount", kind="amount")],
                                     sources, opts)
        self.assertEqual([i.code for i in result.issues], [])

    def test_empty_source(self):
        got = value_codes("", {"amount": 1000}, [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("OG201", got)

    def test_whitespace_source(self):
        got = value_codes("   \n  ", {"amount": 1000}, [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("OG201", got)


class PercentTests(unittest.TestCase):
    def percent(self, source, value, **options):
        return value_codes(source, {"rate": value},
                           [Claim(pointer="/rate", kind="percent")], **options)[0]

    def test_hundred_scale(self):
        self.assertEqual(self.percent("12.5%", Decimal("12.5")), [])

    def test_word_percent(self):
        self.assertEqual(self.percent("12.5퍼센트", Decimal("12.5")), [])

    def test_fraction_scale(self):
        got = value_codes("12.5%", {"rate": Decimal("0.125")},
                          [Claim(pointer="/rate", kind="percent", scale="fraction")])[0]
        self.assertEqual(got, [])

    def test_ambiguous_scale(self):
        self.assertIn("W2_PERCENT_SCALE", self.percent("12.5%", Decimal("0.125")))

    def test_missing_percent(self):
        self.assertIn("OG214", self.percent("12.5%", Decimal("99")))

    def test_boundaries(self):
        self.assertEqual(self.percent("0%", Decimal("0")), [])
        self.assertEqual(self.percent("100%", Decimal("100")), [])

    def test_not_percent_token(self):
        self.assertIn("OG214", self.percent("12.5", Decimal("12.5")))

    def test_multiplier_not_percent(self):
        self.assertIn("OG214", self.percent("3.5배", Decimal("3.5")))


class NegationContextTests(unittest.TestCase):
    def amount(self, source, value):
        return value_codes(source, {"amount": value}, [Claim(pointer="/amount", kind="amount")])[0]

    def test_decrease(self):
        self.assertIn("W2_NEGATION_CONTEXT", self.amount("매출이 3억원 감소했습니다", 300000000))

    def test_increase_passes(self):
        self.assertEqual(self.amount("매출이 3억원 증가했습니다", 300000000), [])

    def test_excluded(self):
        self.assertIn("W2_NEGATION_CONTEXT", self.amount("3억원은 제외", 300000000))

    def test_two_subjects(self):
        self.assertEqual(self.amount("A는 1,000원, B는 2,000원", 1000), [])

    def test_far_away_word_ignored(self):
        source = "1,000원 " + "가" * 40 + " 감소"
        self.assertEqual(self.amount(source, 1000), [])

    def test_window_option(self):
        source = "1,000원 그리고 여기서 멀리 감소"
        self.assertEqual(self.amount(source, 1000), [])

    def test_below(self):
        got = self.amount("1,000원 미만", 1000)
        self.assertTrue({"OG215", "W2_NEGATION_CONTEXT"} & set(got), got)

    def test_unrelated_bee(self):
        self.assertEqual(self.amount("비용은 1,000원", 1000), [])


class VatTests(unittest.TestCase):
    def vat(self, source, value, flag):
        return value_codes(source, {"amount": value},
                           [Claim(pointer="/amount", kind="amount", vat=flag)])[0]

    def test_included_ok(self):
        self.assertEqual(self.vat("1,000원 (부가세 포함)", 1000, "included"), [])

    def test_excluded_ok(self):
        self.assertEqual(self.vat("1,000원 (부가세 별도)", 1000, "excluded"), [])

    def test_exempt_ok(self):
        self.assertEqual(self.vat("1,000원 (면세)", 1000, "exempt"), [])

    def test_mismatch(self):
        self.assertIn("OG218", self.vat("1,000원 (부가세 별도)", 1000, "included"))

    def test_unspecified(self):
        got = self.vat("1,000원", 1000, "included")
        self.assertIn("W2_VAT_UNSPECIFIED", got)


if __name__ == "__main__":
    unittest.main()
