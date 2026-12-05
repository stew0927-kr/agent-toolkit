"""P4 — entities, URLs, identifiers, token consumption, evidence spans, symmetry."""

from __future__ import annotations

import unittest

from output_guard import entities, textnorm
from output_guard.claims import Claim
from support import value_codes


def entity(source, value, **options):
    return value_codes(source, {"name": value}, [Claim(pointer="/name", kind="entity")], **options)[0]


class EntityMatchTests(unittest.TestCase):
    def test_josa(self):
        self.assertEqual(entity("삼성전자가 발표했다", "삼성전자"), [])

    def test_josa_other(self):
        self.assertEqual(entity("부산에서 열렸다", "부산"), [])

    def test_partial_syllable_fails(self):
        self.assertIn("OG209", entity("삼성전자우", "삼성전자"))

    def test_corp_symbol(self):
        self.assertEqual(entity("㈜한양", "(주)한양"), [])

    def test_space_variant(self):
        self.assertEqual(entity("삼성 전자", "삼성전자"), [])

    def test_nfd_claim(self):
        import unicodedata
        self.assertEqual(entity("삼성전자", unicodedata.normalize("NFD", "삼성전자")), [])

    def test_middle_dot(self):
        self.assertEqual(entity("A·B", "A·B"), [])

    def test_partial_corp_review(self):
        got = entity("행복 유한회사", "행복")
        self.assertIn("W2_NAME_PARTIAL", got)

    def test_abbreviation_review(self):
        got = entity("서울특별시 강남구", "서울시 강남구")
        self.assertIn("W2_NAME_ABBREV", got)

    def test_missing(self):
        self.assertIn("OG209", entity("다른 회사 이름", "없는회사"))

    def test_not_inside_word(self):
        self.assertIn("OG209", entity("삼성전자우", "전자"))

    def test_quotes_stripped(self):
        self.assertEqual(entity('"한양대학교"', "한양대학교"), [])

    def test_two_char_name(self):
        self.assertEqual(entity("현대 계약", "현대"), [])


class UrlIdentifierTests(unittest.TestCase):
    def url(self, source, value, **options):
        return value_codes(source, {"url": value}, [Claim(pointer="/url", kind="url")], **options)[0]

    def test_www_and_slash(self):
        self.assertEqual(self.url("https://www.a.com/x/", "https://a.com/x"), [])

    def test_query_order(self):
        self.assertEqual(self.url("https://a.com/x?b=2&a=1", "https://a.com/x?a=1&b=2"), [])

    def test_scheme_review(self):
        self.assertIn("W2_URL_SCHEME", self.url("https://a.com/x", "http://a.com/x"))

    def test_path_case_fails(self):
        self.assertIn("OG210", self.url("https://a.com/x", "https://a.com/X"))

    def test_host_fails(self):
        self.assertIn("OG210", self.url("https://a.com/x", "https://b.com/x"))

    def test_bare_host_review(self):
        self.assertIn("W2_URL_SCHEME", self.url("a.com/x", "https://a.com/x"))

    def test_missing(self):
        self.assertIn("OG210", self.url("다른 문장", "https://a.com/x"))

    def test_identifier_present(self):
        got = value_codes("청구번호 A-1024", {"id": "A-1024"},
                          [Claim(pointer="/id", kind="identifier")])[0]
        self.assertEqual(got, [])

    def test_identifier_missing(self):
        got = value_codes("청구번호 A-1024", {"id": "A-9999"},
                          [Claim(pointer="/id", kind="identifier")])[0]
        self.assertIn("OG211", got)

    def test_email(self):
        got = value_codes("문의 a@Example.com", {"email": "a@example.com"},
                          [Claim(pointer="/email", kind="email")])[0]
        self.assertEqual(got, [])


class TokenConsumptionTests(unittest.TestCase):
    """C4 — digits inside identifiers/dates must never satisfy amount/number claims."""

    def amount(self, source, value):
        return value_codes(source, {"amount": value}, [Claim(pointer="/amount", kind="amount")])[0]

    def number(self, source, value, pointer="/v"):
        return value_codes(source, {pointer.strip("/"): value}, [Claim(pointer=pointer, kind="number")])[0]

    def test_phone_inner_digits(self):
        self.assertIn("OG201", self.amount("010-8051-7360", 8051))

    def test_bizno_inner_digits(self):
        self.assertIn("OG201", self.amount("사업자 123-45-67890", 45678))

    def test_prefix_number(self):
        self.assertIn("OG201", self.amount("2026001234", 2026001))

    def test_date_month_not_day(self):
        got = value_codes("12/5", {"day": 12}, [Claim(pointer="/day", kind="number")])[0]
        self.assertIn("OG206", got)

    def test_date_year_component_allowed(self):
        got = value_codes("2026-12-05", {"year": 2026}, [Claim(pointer="/year", kind="number")])[0]
        self.assertEqual(got, [])

    def test_date_month_component(self):
        got = value_codes("2026-12-05", {"month": 12}, [Claim(pointer="/month", kind="number")])[0]
        self.assertEqual(got, [])

    def test_phone_full_not_amount(self):
        self.assertIn("OG201", self.amount("010-8051-7360", 1080517360))


class EvidenceSpanTests(unittest.TestCase):
    """M9 — a raw slice at evidence.span must equal the evidence token."""

    def test_fullwidth(self):
        source = "금액은 １０００원 입니다"
        _codes, result = value_codes(source, {"amount": 1000},
                                     [Claim(pointer="/amount", kind="amount")])
        self.assertEqual(result.issues, [])
        bad = value_codes(source, {"amount": 999}, [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("OG201", bad)

    def test_span_slices_raw(self):
        source = "<p>총액 1,000원</p>"
        _codes, result = value_codes(source, {"amount": 1000},
                                     [Claim(pointer="/amount", kind="amount")],
                                     source_format="html")
        self.assertEqual(result.issues, [])

    def test_hedge_evidence_span(self):
        source = "최대 1억원까지"
        _codes, result = value_codes(source, {"amount": 100000000},
                                     [Claim(pointer="/amount", kind="amount")])
        issue = next(i for i in result.issues if i.code == "OG215")
        raw = source[issue.evidence["span"][0]:issue.evidence["span"][1]]
        self.assertEqual(raw, issue.evidence["raw_token"])
        self.assertEqual(raw, "1억원")

    def test_zero_width(self):
        source = "1,\u200b000원"
        got = value_codes(source, {"amount": 1000}, [Claim(pointer="/amount", kind="amount")])[0]
        self.assertEqual(got, [])

    def test_normalize_span_identity(self):
        norm = textnorm.normalize("가나다")
        self.assertEqual(norm.span(0, 3), (0, 3))
        self.assertEqual(norm.raw_slice(0, 3), "가나다")

    def test_offset_after_nfkc(self):
        norm = textnorm.normalize("㈜한양")
        self.assertEqual(norm.raw_slice(0, 3), "㈜")


class NormalizeSymmetryTests(unittest.TestCase):
    """M8 — source and claim values go through the same normalizer."""

    def test_nfc_source_nfd_claim(self):
        import unicodedata
        claim = unicodedata.normalize("NFD", "삼성전자")
        self.assertEqual(value_codes("삼성전자", {"name": claim},
                                     [Claim(pointer="/name", kind="entity")])[0], [])

    def test_nfd_source_nfc_claim(self):
        import unicodedata
        source = unicodedata.normalize("NFD", "삼성전자")
        self.assertEqual(value_codes(source, {"name": "삼성전자"},
                                     [Claim(pointer="/name", kind="entity")])[0], [])

    def test_fullwidth_claim(self):
        self.assertEqual(value_codes("1,000원", {"amount": "１０００원"},
                                     [Claim(pointer="/amount", kind="amount")])[0], [])

    def test_normalize_for_match_is_idempotent(self):
        for text in ("삼성 전자", "㈜한양", "ＡＢＣ", "삼성·전자"):
            once = textnorm.normalize_for_match(text)
            self.assertEqual(textnorm.normalize_for_match(once), once)


if __name__ == "__main__":
    unittest.main()
