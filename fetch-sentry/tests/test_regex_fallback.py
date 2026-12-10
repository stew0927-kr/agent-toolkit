"""그룹·플래그·다중 매치·예산·스코프 슬라이스 (T-RX-01..13)."""
from __future__ import annotations

import unittest

import support
from fetch_sentry import extractor as E
from fetch_sentry.models import ContractError


class RegexTests(unittest.TestCase):
    def test_rx01_basic_group(self):
        value, warnings = E.apply_regex(r"(?P<v>[\d,]+)\s*원", "가격 189,000원 입니다")
        self.assertEqual(value, "189,000")
        self.assertNotIn("regex_no_group", warnings)

    def test_rx02_no_group_warns(self):
        value, warnings = E.apply_regex(r"\d+", "abc 123")
        self.assertEqual(value, "123")
        self.assertIn("regex_no_group", warnings)

    def test_rx03_multiple_matches_uses_first(self):
        value, warnings = E.apply_regex(r"(?P<v>\d+)", "111 then 222")
        self.assertEqual(value, "111")
        self.assertIn("regex_multi", warnings)

    def test_rx04_dotall_flag(self):
        value, _warnings = E.apply_regex(r"(?P<v>a.b)", "a\nb", flags="s")
        self.assertEqual(value, "a\nb")

    def test_rx05_ignorecase_flag(self):
        value, _warnings = E.apply_regex(r"(?P<v>price)", "PRICE", flags="i")
        self.assertEqual(value, "PRICE")

    def test_rx06_unsupported_construct(self):
        with self.assertRaises(ContractError) as ctx:
            E.apply_regex(r"(?P<v>\p{Hangul}+)", "가격")
        self.assertEqual(ctx.exception.code, "FS-C006")

    def test_rx07_input_sliced(self):
        value, warnings = E.apply_regex(r"(?P<v>\d+)", "x" * 5000 + "777", limit=4096)
        self.assertIsNone(value)
        self.assertIn("regex_input_sliced", warnings)

    def test_rx08_budget_exhausted(self):
        budget = E.RegexBudget(budget_ms=0)
        budget.spent_ms = 5000.0
        budget.exhausted = True
        value, warnings = E.apply_regex(r"(?P<v>\d+)", "123", budget=budget)
        self.assertIsNone(value)
        self.assertIn("regex_budget", warnings)

    def test_rx09_named_group(self):
        value, _warnings = E.apply_regex(r"(?P<amount>\d+)", "42", group="amount")
        self.assertEqual(value, "42")

    def test_rx10_numeric_group(self):
        value, _warnings = E.apply_regex(r"(\d+)-(\d+)", "12-34", group="2")
        self.assertEqual(value, "34")

    def test_rx11_empty_match_is_invalid(self):
        spec = support.load_contract(support.contract_dict()).field("title")
        value = E.build_field_value(spec, "", method=E.Method.REGEX)
        self.assertTrue(value.absent)
        self.assertEqual(value.invalid, "empty")

    def test_rx12_item_scope(self):
        contract = support.load_contract({
            "name": "rx", "kind": "html-list", "item_anchor": "li.product",
            "min_items": 1,
            "fields": {"title": {"type": "text", "required": True,
                                 "selector": ".title"},
                       "price": {"type": "money", "required": True, "currency": "KRW",
                                 "regex": r"(?P<v>[\d,]+)\s*원"}}})
        html = support.build_html([
            '<li class="product"><span class="title">a</span>1,000원</li>',
            '<li class="product"><span class="title">b</span>2,000원</li>',
        ])
        result = support.extract_items(html, contract)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:1000")
        self.assertEqual(result.items[1].values["price"].norm, "KRW:2000")

    def test_rx13_document_scope_slice(self):
        value, warnings = E.apply_regex(r"(?P<v>\d+)", "a" * 10000 + "5",
                                        limit=65536)
        self.assertEqual(value, "5")
        self.assertNotIn("regex_input_sliced", warnings)
        _value2, warnings2 = E.apply_regex(r"(?P<v>\d+)", "a" * 70000 + "5",
                                           limit=65536)
        self.assertIn("regex_input_sliced", warnings2)


if __name__ == "__main__":
    unittest.main()
