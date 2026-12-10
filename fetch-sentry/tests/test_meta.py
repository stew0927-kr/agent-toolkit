"""og·product·itemprop·리프레시·charset (T-META-01..12)."""
from __future__ import annotations

import unittest

import support
from fetch_sentry import detector as D
from fetch_sentry import extractor as E


def single_contract(field_payload=None):
    payload = {
        "name": "meta", "kind": "html-single",
        "fields": {"title": {"type": "text", "required": True, "meta_key": "og:title"},
                   "price": {"type": "money", "required": False, "currency": "KRW",
                             "meta_key": "product:price:amount"}},
    }
    if field_payload:
        payload["fields"].update(field_payload)
    return support.load_contract(payload)


def extract_values(html: str, contract=None):
    contract = contract or single_contract()
    dom = support.parse(html)
    result = E.extract(support.raw_doc(html), dom, contract, support.limits(),
                       support.policy_obj())
    return dom, result


class MetaTests(unittest.TestCase):
    def test_meta01_og_title(self):
        dom, _ = extract_values('<meta property="og:title" content="Hello"><p>x</p>')
        self.assertEqual(dom.meta["og:title"], "Hello")

    def test_meta02_product_price_amount(self):
        _dom, result = extract_values(
            '<meta property="product:price:amount" content="189000"><p>x</p>')
        self.assertEqual(result.items[0].values["price"].norm, "KRW:189000")

    def test_meta03_og_price_amount(self):
        contract = single_contract({"price": {"type": "money", "required": False,
                                              "currency": "KRW",
                                              "meta_key": "og:price:amount"}})
        _dom, result = extract_values(
            '<meta property="og:price:amount" content="12,300"><p>x</p>', contract)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:12300")

    def test_meta04_itemprop_content(self):
        contract = single_contract({"price": {"type": "money", "required": False,
                                              "currency": "KRW",
                                              "meta_key": "price"}})
        _dom, result = extract_values(
            '<span itemprop="price" content="7700">7,700원</span>', contract)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:7700")

    def test_meta05_description_fallback(self):
        contract = single_contract({"title": {"type": "text", "required": True,
                                              "meta_key": "description"}})
        _dom, result = extract_values(
            '<meta property="og:description" content="OG text">'
            '<meta property="og:title" content="T"><p>x</p>', contract)
        self.assertEqual(result.items[0].values["title"].raw, "OG text")

    def test_meta06_missing_content_is_empty(self):
        dom, _ = extract_values('<meta name="x"><p>body text</p>')
        self.assertEqual(dom.meta["x"], "")

    def test_meta07_first_key_wins(self):
        dom, _ = extract_values('<meta name="x" content="a"><meta name="x" content="b">')
        self.assertEqual(dom.meta["x"], "a")

    def test_meta08_uppercase_property(self):
        dom, _ = extract_values('<meta PROPERTY="OG:TITLE" content="X">')
        self.assertEqual(dom.meta["og:title"], "X")

    def test_meta09_refresh_to_login(self):
        html = '<meta http-equiv="refresh" content="0;url=/login"><p>x</p>'
        dom, _ = extract_values(html)
        self.assertEqual(dom.meta["refresh"], "0;url=/login")
        report = support.judge_html(html, contract=single_contract())
        self.assertIn("F005", support.codes(report))
        self.assertIn("login_meta", support.sub_codes(report))

    def test_meta10_meta_charset_used(self):
        body = '<meta charset="cp949"><p>가격</p>'.encode("cp949")
        text, encoding, _warnings = E.decode_body(body, None, allow_cp949=True)
        self.assertEqual(encoding, "cp949")
        self.assertIn("가격", text)

    def test_meta11_product_currency(self):
        dom, _ = extract_values(
            '<meta property="product:price:currency" content="KRW">')
        self.assertEqual(dom.meta["product:price:currency"], "KRW")

    def test_meta12_meta_in_body(self):
        dom, _ = extract_values('<body><meta name="description" content="D"></body>')
        self.assertEqual(dom.meta["description"], "D")


if __name__ == "__main__":
    unittest.main()
