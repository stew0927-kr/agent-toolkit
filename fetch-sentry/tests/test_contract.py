"""계약 스키마·기본값·셀렉터·정규식 거부·해시 결정성 (T-CON-01..25)."""
from __future__ import annotations

import json
import unittest

import support
from fetch_sentry import policy as P
from fetch_sentry.models import ContractError


def _load(payload, **kwargs):
    return P.load_contract_text(json.dumps(payload, ensure_ascii=False), **kwargs)


def _payload(**overrides):
    return support.contract_dict(**overrides)


class ContractTests(unittest.TestCase):
    def test_con01_minimal_contract(self):
        contract = _load(_payload())
        self.assertEqual(contract.name, "price-watch")
        self.assertEqual(len(contract.sha256), 64)
        self.assertEqual(contract.min_items, 1)

    def test_con02_hash_is_deterministic(self):
        first = _load(_payload())
        second = _load(_payload())
        self.assertEqual(first.sha256, second.sha256)

    def test_con03_unknown_key(self):
        payload = _payload(blocks_markers=["x"])
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")
        self.assertEqual(ctx.exception.where, "$.blocks_markers")

    def test_con04_fields_missing(self):
        payload = _payload()
        del payload["fields"]
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C002")

    def test_con05_kind_typo(self):
        with self.assertRaises(ContractError) as ctx:
            _load(_payload(kind="html"))
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con06_html_list_needs_anchor(self):
        payload = _payload()
        del payload["item_anchor"]
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C002")
        self.assertEqual(ctx.exception.where, "$.item_anchor")

    def test_con07_anchor_broken_bracket(self):
        with self.assertRaises(ContractError) as ctx:
            _load(_payload(item_anchor="li["))
        self.assertEqual(ctx.exception.code, "FS-C005")

    def test_con08_selector_pseudo(self):
        payload = _payload()
        payload["fields"]["title"]["selector"] = "li:nth-child(2)"
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C005")

    def test_con09_selector_list(self):
        payload = _payload()
        payload["fields"]["title"]["selector"] = "li,a"
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C005")

    def test_con10_selector_attribute_path_value(self):
        payload = _payload()
        payload["fields"]["url"] = {"type": "url", "required": False,
                                    "selector": "a[href^=/p]", "attr": "href"}
        contract = _load(payload)
        self.assertEqual(contract.field("url").selector, "a[href^=/p]")

    def test_con11_required_with_default(self):
        payload = _payload()
        payload["fields"]["title"]["default"] = "n/a"
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con12_money_needs_currency(self):
        payload = _payload()
        payload["fields"]["price"].pop("currency")
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con13_min_greater_than_max(self):
        payload = _payload()
        payload["fields"]["price"]["min"] = 100
        payload["fields"]["price"]["max"] = 10
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con14_extraction_order_missing_method(self):
        payload = _payload(extraction_order=["jsonld", "meta", "selector"])
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con15_extraction_order_duplicate(self):
        payload = _payload(extraction_order=["jsonld", "jsonld", "meta", "selector",
                                             "regex"])
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con16_allow_empty_without_reason(self):
        with self.assertRaises(ContractError) as ctx:
            _load(_payload(allow_empty=True))
        self.assertEqual(ctx.exception.code, "FS-C004")
        self.assertEqual(ctx.exception.where, "$.empty_reason")

    def test_con17_regex_without_group_warns(self):
        payload = _payload()
        payload["fields"]["title"]["regex"] = r"\d+"
        contract = _load(payload)
        self.assertIn("regex_no_group", contract.warnings)

    def test_con18_regex_redos(self):
        payload = _payload()
        payload["fields"]["title"]["regex"] = "(a+)+$"
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C006")

    def test_con19_regex_too_long(self):
        payload = _payload()
        payload["fields"]["title"]["regex"] = "a" * 401
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C006")

    def test_con20_too_many_regexes(self):
        payload = _payload(kind="html-single", item_anchor=None)
        fields = {}
        for index in range(33):
            fields[f"f{index}"] = {"type": "text", "required": index == 0,
                                   "regex": r"(?P<v>\d+)",
                                   "pattern": r"(?P<q>\d+)"}
        payload["fields"] = fields
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C006")

    def test_con21_contract_file_too_large(self):
        with support.temp_dir() as tmp:
            path = tmp / "big.json"
            payload = _payload()
            payload["name"] = "x" * 64
            path.write_text(json.dumps(payload) + " " * (300 * 1024), encoding="utf-8")
            with self.assertRaises(ContractError) as ctx:
                P.load_contract(path, root=tmp)
            self.assertEqual(ctx.exception.code, "FS-C007")

    def test_con22_json_syntax_error(self):
        with self.assertRaises(ContractError) as ctx:
            P.load_contract_text('{"name": "x", "kind": "html-list"')
        self.assertEqual(ctx.exception.code, "FS-C003")
        self.assertIn("line", str(ctx.exception.where))

    def test_con23_item_path_on_wrong_kind(self):
        with self.assertRaises(ContractError) as ctx:
            _load(_payload(item_path="items"))
        self.assertEqual(ctx.exception.code, "FS-C004")

    def test_con24_allow_empty_with_reason(self):
        payload = _payload(allow_empty=True,
                           empty_reason="검색 결과가 원래 비어 있을 수 있는 공지 목록이며 빈 결과가 정상 동작입니다.")
        contract = _load(payload)
        self.assertTrue(contract.allow_empty)

    def test_con25_pattern_redos(self):
        payload = _payload()
        payload["fields"]["title"]["pattern"] = r"(a+)+$"
        with self.assertRaises(ContractError) as ctx:
            _load(payload)
        self.assertEqual(ctx.exception.code, "FS-C006")


if __name__ == "__main__":
    unittest.main()
