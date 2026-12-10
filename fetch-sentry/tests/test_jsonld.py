"""Product/Offer·ItemList·@graph·경로 문법·우선순위 (T-JLD-01..24)."""
from __future__ import annotations

import json
import unittest

import support
from fetch_sentry import extractor as E
from fetch_sentry.models import Kind, Method


def jsonld_contract(**overrides):
    payload = {
        "name": "jld",
        "kind": "html-single",
        "fields": {
            "title": {"type": "text", "required": True, "jsonld_path": "name"},
            "price": {"type": "money", "required": True, "currency": "KRW",
                      "jsonld_path": "offers.price"},
        },
    }
    payload.update(overrides)
    return support.load_contract(payload)


def html_with_jsonld(*blocks: object, extra: str = "") -> str:
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(block, ensure_ascii=False)}'
        f"</script>" for block in blocks)
    return f"<html><head>{scripts}</head><body>{extra}</body></html>"


def run(html: str, contract=None, policy=None):
    contract = contract or jsonld_contract()
    policy = policy or support.policy_obj()
    dom = support.parse(html)
    return E.extract(support.raw_doc(html), dom, contract, support.limits(), policy), dom


PRODUCT = {"@context": "https://schema.org", "@type": "Product", "name": "Garmin",
           "offers": {"@type": "Offer", "price": "189000", "priceCurrency": "KRW"}}


class JsonLdTests(unittest.TestCase):
    def test_jld01_product_offer(self):
        result, _dom = run(html_with_jsonld(PRODUCT))
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:189000")

    def test_jld02_toplevel_array(self):
        result, _dom = run(html_with_jsonld([PRODUCT, PRODUCT]))
        self.assertEqual(len(result.items), 2)

    def test_jld03_graph_flatten(self):
        graph = {"@context": "https://schema.org",
                 "@graph": [PRODUCT, {"@type": "Product", "name": "B"},
                            {"@type": "ItemList", "itemListElement": []}]}
        _result, dom = run(html_with_jsonld(graph))
        flat, _warnings = E.flatten_jsonld(dom)
        self.assertEqual(len(flat), 3)

    def test_jld04_item_list(self):
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "item": dict(PRODUCT, name=f"p{i}")} for i in range(5)]}
        result, _dom = run(html_with_jsonld(listing))
        self.assertEqual(len(result.items), 5)

    def test_jld05_item_list_url_only(self):
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "url": f"https://x.test/p/{i}"} for i in range(5)]}
        result, _dom = run(html_with_jsonld(listing))
        self.assertEqual(len(result.items), 5)
        self.assertIn("x.test", result.items[0].values["title"].raw)

    def test_jld06_aggregate_offer(self):
        product = {"@type": "Product", "name": "A",
                   "offers": {"@type": "AggregateOffer", "lowPrice": "9900",
                              "priceCurrency": "KRW"}}
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].norm, "KRW:9900")
        self.assertIn("aggregate_offer", result.warnings)

    def test_jld07_price_with_comma(self):
        product = dict(PRODUCT, offers={"price": "1,230", "priceCurrency": "KRW"})
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].norm, "KRW:1230")

    def test_jld08_currency_from_jsonld(self):
        product = dict(PRODUCT, offers={"price": "4.50", "priceCurrency": "USD"})
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].unit, "USD")

    def test_jld09_offers_array_uses_first(self):
        product = {"@type": "Product", "name": "A",
                   "offers": [{"price": "1000", "priceCurrency": "KRW"},
                              {"price": "2000", "priceCurrency": "KRW"}]}
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].norm, "KRW:1000")
        self.assertIn("offers_multiple", result.warnings)

    def test_jld10_price_specification(self):
        contract = jsonld_contract()
        contract = support.load_contract({
            "name": "jld", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True,
                                 "jsonld_path": "name"},
                       "price": {"type": "money", "required": True, "currency": "KRW",
                                 "jsonld_path": "priceSpecification.price"}}})
        product = {"@type": "Product", "name": "A",
                   "priceSpecification": {"price": "5000", "priceCurrency": "KRW"}}
        result, _dom = run(html_with_jsonld(product), contract)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:5000")

    def test_jld11_value_wrapper(self):
        product = dict(PRODUCT, offers={"price": {"@value": 189000},
                                        "priceCurrency": "KRW"})
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].norm, "KRW:189000")

    def test_jld12_id_wrapper(self):
        result, _dom = run(html_with_jsonld(
            {"@type": "Product", "name": {"@id": "https://x.test/#offer"},
             "offers": {"price": "1000"}}))
        self.assertIn("#offer", result.items[0].values["title"].raw)

    def test_jld13_broken_script_ignored(self):
        html = ('<html><head><script type="application/ld+json">{broken</script>'
                f'<script type="application/ld+json">{json.dumps(PRODUCT)}</script>'
                "</head><body></body></html>")
        result, dom = run(html)
        self.assertIn("jsonld_invalid", dom.warnings)
        self.assertEqual(len(result.items), 1)

    def test_jld14_comments_are_not_parsed(self):
        html = ('<html><head><script type="application/ld+json">'
                '{"@type":"Product", // comment\n"name":"A"}</script></head></html>')
        _result, dom = run(html)
        self.assertIn("jsonld_invalid", dom.warnings)

    def test_jld15_script_type_with_charset(self):
        html = ('<html><head><script type="application/ld+json; charset=utf-8">'
                f"{json.dumps(PRODUCT)}</script></head></html>")
        result, _dom = run(html)
        self.assertEqual(len(result.items), 1)

    def test_jld16_no_jsonld(self):
        result, _dom = run("<html><body><p>x</p></body></html>")
        self.assertEqual(len(result.items), 0)

    def test_jld17_index_path(self):
        record = {"@type": "Product", "name": "A",
                  "items": [{"name": "first"}, {"name": "second"}],
                  "offers": {"price": "1000"}}
        self.assertEqual(E._jsonld_get(record, "items[1].name"), "second")

    def test_jld18_bfs_lookup(self):
        record = {"a": {"b": {"price": "777"}}}
        self.assertEqual(E._jsonld_get(record, "price"), "777")

    def test_jld19_zero_price_extracted(self):
        product = dict(PRODUCT, offers={"price": 0, "priceCurrency": "KRW"})
        result, _dom = run(html_with_jsonld(product))
        self.assertEqual(result.items[0].values["price"].norm, "KRW:0")

    def test_jld20_element_without_required_fields(self):
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "item": {"@type": "Product", "sku": "x"}},
            {"@type": "ListItem", "item": dict(PRODUCT, name="ok")}]}
        result, _dom = run(html_with_jsonld(listing))
        self.assertEqual(len(result.items), 1)

    def test_jld21_jsonld_wins(self):
        extra = "<ul>" + "".join(support.item_html(f"h{i}") for i in range(5)) + "</ul>"
        contract = support.load_contract({
            "name": "l", "kind": "html-list", "item_anchor": "li.product",
            "min_items": 1,
            "fields": {"title": {"type": "text", "required": True,
                                 "selector": ".title", "jsonld_path": "name"},
                       "price": {"type": "money", "required": True, "currency": "KRW",
                                 "selector": ".price", "jsonld_path": "offers.price"}}})
        result, _dom = run(html_with_jsonld([PRODUCT, PRODUCT], extra=extra), contract)
        self.assertEqual(len(result.items), 2)

    def test_jld22_policy_can_prefer_html(self):
        extra = "<ul>" + "".join(support.item_html(f"h{i}") for i in range(5)) + "</ul>"
        contract = support.load_contract({
            "name": "l", "kind": "html-list", "item_anchor": "li.product",
            "min_items": 1,
            "fields": {"title": {"type": "text", "required": True,
                                 "selector": ".title", "jsonld_path": "name"},
                       "price": {"type": "money", "required": True, "currency": "KRW",
                                 "selector": ".price", "jsonld_path": "offers.price"}}})
        policy = support.policy_obj({"extract": {"jsonld_items_priority": False}})
        result, _dom = run(html_with_jsonld([PRODUCT, PRODUCT], extra=extra),
                           contract, policy)
        self.assertEqual(len(result.items), 5)

    def test_jld23_nested_item_object(self):
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem",
             "item": {"@type": "Product", "name": "nested",
                      "offers": {"price": "3000"}}}]}
        result, _dom = run(html_with_jsonld(listing))
        self.assertEqual(result.items[0].values["title"].raw, "nested")

    def test_jld24_graph_and_item_list(self):
        graph = {"@context": "https://schema.org", "@graph": [
            {"@type": "Organization", "name": "shop"},
            {"@type": "ItemList", "itemListElement": [
                {"@type": "ListItem", "item": dict(PRODUCT, name=f"p{i}")}
                for i in range(5)]}]}
        result, _dom = run(html_with_jsonld(graph))
        self.assertEqual(len(result.items), 5)

    def test_jld25_bare_field_name_uses_nested_lookup(self):
        """§5.5: `jsonld_path`가 없는 필드는 `spec.name`으로 **중첩 탐색**(깊이 3)한다.

        `price` 필드를 `offers.price`에서 집지 못하면 JSON-LD 항목이 비어
        HTML 셀렉터로 조용히 되돌아간다(JSON-LD 우선 원칙이 무너진다).
        """
        contract = support.load_contract({
            "name": "jld", "kind": "html-list", "min_items": 1,
            "item_anchor": "li.product",
            "fields": {
                "title": {"type": "text", "required": True, "jsonld_path": "name"},
                "price": {"type": "money", "required": True, "currency": "KRW",
                          "reject_zero": True},
            }})
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "item": dict(PRODUCT, name=f"j{i}")}
            for i in range(2)]}
        extra = "".join(support.item_html(f"h{i}") for i in range(5))
        html = html_with_jsonld(listing, extra=f'<ul class="products">{extra}</ul>')
        result, _dom = run(html, contract=contract)
        self.assertEqual(len(result.items), 2)
        self.assertEqual(result.items[0].values["price"].norm, "KRW:189000")
        self.assertEqual(result.methods.get("_items"), 2)

    def test_jld26_method_counts_are_not_double_counted(self):
        result, _dom = run(html_with_jsonld(PRODUCT))
        self.assertEqual(result.methods.get("title"), len(result.items))
        self.assertEqual(result.methods.get("price"), len(result.items))


if __name__ == "__main__":
    unittest.main()
