"""F011~F016 판정(26) + 값 정규화(17) — T-VAL-01..43."""
from __future__ import annotations

import datetime as _dt
import unittest

import support
from fetch_sentry import detector as D
from fetch_sentry import extractor as E
from fetch_sentry.models import (Anchors, BaselineState, ExtractResult, FieldValue,
                                 Item, Method, Severity)


def money_icon(*items):
    """(raw, unit) 목록으로 ExtractResult를 만든다(필드는 price·title)."""
    return None


def make_extract(rows, *, contract=None, keys=None):
    contract = contract or _contract()
    built = []
    for index, row in enumerate(rows):
        values = {}
        for name, spec in contract.fields.items():
            raw = row.get(name)
            values[name] = E.build_field_value(spec, raw, method=Method.SELECTOR) \
                if raw is not None else FieldValue(name, None, None, None,
                                                   Method.NONE, absent=True)
        built.append(Item(index=index, key=(keys[index] if keys else f"k{index}"),
                          values=values))
    anchors = Anchors(selector="li", matched=len(built), filled=len(built),
                      item_keys=tuple(i.key for i in built), tags=("li",),
                      classes=("product",))
    return ExtractResult(items=tuple(built), anchors=anchors, methods={"price": len(built)},
                         structure_sha256="0" * 64, anchor_hash="0" * 64)


def _contract(**overrides):
    payload = support.contract_dict()
    payload["fields"]["price"].update(overrides.pop("price", {}))
    payload.update(overrides)
    return support.load_contract(payload)


def findings(rows, *, contract=None, baseline=None, previous=(), policy=None,
             signals=None) -> list:
    contract = contract or _contract()
    ctx = D.RunContext(baseline=baseline or BaselineState.empty(),
                       previous_runs=tuple(previous), now=support.fixed_now())
    return D.check_values(make_extract(rows, contract=contract), contract, ctx,
                          policy or support.policy_obj(),
                          signals or support.signals())


def codes(found) -> list[str]:
    return [f.code for f in found]


def subs(found) -> list[str]:
    return [f.sub_code for f in found]


class ValueRuleTests(unittest.TestCase):
    def test_val01_zero_with_reject(self):
        found = findings([{"title": "a", "price": "0원"}])
        self.assertIn("F011", codes(found))
        self.assertIn("zero", subs(found))

    def test_val02_free_word(self):
        found = findings([{"title": "a", "price": "무료"}])
        self.assertIn("zero", subs(found))
        self.assertIn("무료", [f.detail for f in found if f.code == "F011"][0])

    def test_val03_negative(self):
        found = findings([{"title": "a", "price": "-100"}])
        self.assertIn("negative", subs(found))

    def test_val04_sentinel(self):
        found = findings([{"title": "a", "price": "999999999"}])
        self.assertIn("sentinel", subs(found))

    def test_val05_zero_without_reject(self):
        contract = _contract(price={"reject_zero": False})
        found = findings([{"title": "a", "price": "0원"}], contract=contract)
        self.assertNotIn("F011", codes(found))

    def test_val06_number_zero_is_fine(self):
        contract = support.load_contract({
            "name": "n", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True},
                       "stock": {"type": "number", "required": False}}})
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        values = {"title": FieldValue("title", "a", "text:abc", None, Method.SELECTOR),
                  "stock": FieldValue("stock", "0", "number:0", None, Method.SELECTOR)}
        extract = ExtractResult(items=(Item(0, "k0", values),),
                                anchors=Anchors("d", 1, 1, ("k0",), ("d",), ()),
                                methods={}, structure_sha256="0" * 64,
                                anchor_hash="0" * 64)
        self.assertEqual(D.check_values(extract, contract, ctx, support.policy_obj()), [])

    def test_val07_currency_marker_disappeared(self):
        baseline = BaselineState(present=True, item_count=1,
                                 value_stats={"price": {"unit": "KRW", "distinct": 2,
                                                        "last": 1000}})
        found = findings([{"title": "a", "price": "189,000"}], baseline=baseline)
        self.assertIn("missing", subs(found))

    def test_val08_currency_mismatch(self):
        found = findings([{"title": "a", "price": "$4.50"}])
        self.assertIn("mismatch", subs(found))

    def test_val09_three_digit_separator_is_thousands(self):
        contract = _contract(price={"currency": "EUR"})
        found = findings([{"title": "a", "price": "1.230"}], contract=contract)
        value = make_extract([{"title": "a", "price": "1.230"}],
                             contract=contract).items[0].values["price"]
        self.assertEqual(value.norm, "EUR:1230")
        self.assertNotIn("F012", codes(found))

    def test_val10_two_fields_two_findings(self):
        contract = support.load_contract({
            "name": "n", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True},
                       "price": {"type": "money", "required": False, "currency": "KRW"},
                       "ship": {"type": "money", "required": False, "currency": "KRW"}}})
        rows = [{"title": "a", "price": "$4.50", "ship": "$1.00"}]
        found = findings(rows, contract=contract)
        self.assertEqual(sum(1 for f in found if f.code == "F012"), 2)

    def test_val11_contract_usd_matches(self):
        contract = _contract(price={"currency": "USD"})
        found = findings([{"title": "a", "price": "$4.50"}], contract=contract)
        self.assertNotIn("F012", codes(found))

    def test_val12_zero_is_not_currency_problem(self):
        found = findings([{"title": "a", "price": "0원"}])
        self.assertIn("F011", codes(found))
        self.assertNotIn("F012", codes(found))

    def test_val13_range_tolerance(self):
        contract = _contract(price={"min": 1000, "reject_zero": False})
        found = findings([{"title": "a", "price": "980"}], contract=contract)
        self.assertNotIn("F013", codes(found))

    def test_val14_below_min(self):
        contract = _contract(price={"min": 1000, "reject_zero": False})
        found = findings([{"title": "a", "price": "900"}], contract=contract)
        self.assertIn("below_min", subs(found))

    def test_val15_above_max(self):
        contract = _contract(price={"max": 10000, "reject_zero": False})
        found = findings([{"title": "a", "price": "20000"}], contract=contract)
        self.assertIn("above_max", subs(found))

    def test_val16_price_jump(self):
        baseline = BaselineState(present=True, item_count=1,
                                 value_stats={"price": {"last": 1000, "distinct": 3}})
        found = findings([{"title": "a", "price": "12000"}], baseline=baseline)
        self.assertIn("jump", subs(found))

    def test_val17_eight_times_is_fine(self):
        baseline = BaselineState(present=True, item_count=1,
                                 value_stats={"price": {"last": 1000, "distinct": 3}})
        found = findings([{"title": "a", "price": "8000"}], baseline=baseline)
        self.assertNotIn("F013", codes(found))

    def test_val18_no_baseline_no_jump(self):
        found = findings([{"title": "a", "price": "12000"}])
        self.assertNotIn("F013", codes(found))

    def test_val19_duplicate_keys(self):
        rows = [{"title": "a", "price": "1000"}] * 8 + [
            {"title": f"b{i}", "price": "1000"} for i in range(4)]
        keys = ["dup"] * 8 + [f"k{i}" for i in range(4)]
        contract = _contract()
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        found = D.check_values(make_extract(rows, contract=contract, keys=keys), contract,
                               ctx, support.policy_obj(), support.signals())
        self.assertIn("duplicate_key", subs(found))

    def test_val20_few_duplicates_ok(self):
        rows = [{"title": f"t{i}", "price": "1000"} for i in range(9)] + [
            {"title": "same", "price": "1000"}] * 3
        keys = [f"k{i}" for i in range(9)] + ["dup"] * 3
        contract = _contract()
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        found = D.check_values(make_extract(rows, contract=contract, keys=keys), contract,
                               ctx, support.policy_obj(), support.signals())
        self.assertNotIn("duplicate_key", subs(found))

    def test_val21_identical_items(self):
        rows = [{"title": "same", "price": "1000"} for _ in range(3)]
        found = findings(rows)
        self.assertIn("identical_items", subs(found))

    def test_val22_record_key_disables_identical(self):
        contract = _contract(record_key="title")
        rows = [{"title": "same", "price": "1000"}, {"title": "same", "price": "1000"}]
        found = findings(rows, contract=contract)
        self.assertNotIn("identical_items", subs(found))

    def test_val23_placeholder_na(self):
        found = findings([{"title": "N/A", "price": "1000"}])
        self.assertIn("placeholder", subs(found))

    def test_val24_placeholder_dash(self):
        contract = _contract()
        contract = support.load_contract({
            "name": "p", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True},
                       "note": {"type": "text", "required": False}}})
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        values = {"title": FieldValue("title", "a", "text:abc", None, Method.SELECTOR),
                  "note": FieldValue("note", "-", "text:def", None, Method.SELECTOR)}
        extract = ExtractResult(items=(Item(0, "k0", values),),
                                anchors=Anchors("d", 1, 1, ("k0",), ("d",), ()),
                                methods={}, structure_sha256="0" * 64,
                                anchor_hash="0" * 64)
        found = D.check_values(extract, contract, ctx, support.policy_obj(),
                               support.signals())
        self.assertIn("placeholder", subs(found))

    def test_val25_price_on_request_is_partial(self):
        contract = _contract()
        extract = make_extract([{"title": "a", "price": "가격문의"}], contract=contract)
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        found = D.check_fields(extract, contract, ctx, support.policy_obj())
        found += D.check_values(extract, contract, ctx, support.policy_obj(),
                                support.signals())
        self.assertIn("F002", codes(found))
        self.assertEqual(sum(1 for f in found if f.code == "F016"), 1)

    def test_val26_normal_text(self):
        found = findings([{"title": "가격", "price": "1000"}])
        self.assertNotIn("F016", codes(found))

    def test_val27_won_symbol(self):
        norm, unit, invalid = E.normalize_money("₩189,000", "KRW")
        self.assertEqual((norm, unit, invalid), ("KRW:189000", "KRW", None))

    def test_val28_won_suffix(self):
        self.assertEqual(E.normalize_money("189,000원", "KRW")[0], "KRW:189000")

    def test_val29_korean_units(self):
        self.assertEqual(E.normalize_money("1억 2,300만", "KRW")[0], "KRW:123000000")

    def test_val30_man_decimal(self):
        self.assertEqual(E.normalize_money("18.9만", "KRW")[0], "KRW:189000")

    def test_val31_dot_separator(self):
        self.assertEqual(E.normalize_money("1.230", "KRW")[0], "KRW:1230")
        self.assertEqual(E.normalize_money("1.230", "EUR")[0], "EUR:1230")

    def test_val32_range(self):
        self.assertEqual(E.normalize_money("1,000~2,000", "KRW")[2], "range")

    def test_val33_percent(self):
        self.assertEqual(E.normalize_number("85%"), ("number:85", "%", None))

    def test_val34_abbreviated_number(self):
        self.assertEqual(E.normalize_number("1.2k")[2], "not_number")

    def test_val35_date_formats(self):
        for raw in ("2026-12-11", "2026/12/11", "2026년 12월 11일"):
            self.assertEqual(E.normalize_date(raw)[0], "2026-12-11")

    def test_val36_month_day_inferred(self):
        norm, unit, _invalid = E.normalize_date("12/11", _dt.date(2026, 12, 11))
        self.assertEqual(norm, "2026-12-11")
        self.assertEqual(unit, "year=2026(inferred)")

    def test_val37_d_day(self):
        self.assertEqual(E.normalize_date("D-4", _dt.date(2026, 12, 11))[0],
                         "2026-12-07")

    def test_val38_relative_date(self):
        self.assertEqual(E.normalize_date("어제")[2], "relative")

    def test_val39_bad_date(self):
        self.assertEqual(E.normalize_date("2026-02-30")[2], "bad_date")

    def test_val40_boolean_and_enum(self):
        contract = support.load_contract({
            "name": "b", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True},
                       "stock": {"type": "boolean", "required": False},
                       "state": {"type": "enum", "required": False,
                                 "enum_values": ["NEW", "USED"]}}})
        stock = E.build_field_value(contract.field("stock"), "재고있음",
                                    method=Method.SELECTOR)
        self.assertEqual(stock.norm, "true")
        state = E.build_field_value(contract.field("state"), "new",
                                    method=Method.SELECTOR)
        self.assertEqual(state.norm, "enum:new")

    def test_val41_number_negative_is_not_f011(self):
        contract = support.load_contract({
            "name": "n", "kind": "html-single",
            "fields": {"title": {"type": "text", "required": True},
                       "delta": {"type": "number", "required": False}}})
        values = {"title": FieldValue("title", "a", "text:abc", None, Method.SELECTOR),
                  "delta": FieldValue("delta", "-1", "number:-1", None, Method.SELECTOR)}
        extract = ExtractResult(items=(Item(0, "k0", values),),
                                anchors=Anchors("d", 1, 1, ("k0",), ("d",), ()),
                                methods={}, structure_sha256="0" * 64,
                                anchor_hash="0" * 64)
        ctx = D.RunContext(baseline=BaselineState.empty(), now=support.fixed_now())
        self.assertNotIn("F011", [f.code for f in D.check_values(
            extract, contract, ctx, support.policy_obj(), support.signals())])

    def test_val42_inferred_decimal(self):
        contract = _contract(price={"currency": "EUR"})
        found = findings([{"title": "a", "price": "1,23"}], contract=contract)
        value = make_extract([{"title": "a", "price": "1,23"}],
                             contract=contract).items[0].values["price"]
        self.assertEqual(value.norm, "EUR:1.23")
        self.assertEqual(value.unit, "EUR(sep-inferred)")
        self.assertIn("inferred", subs(found))

    def test_val43_assumed_currency_is_quiet(self):
        found = findings([{"title": "a", "price": "189,000"}])
        value = make_extract([{"title": "a", "price": "189,000"}]).items[0].values["price"]
        self.assertEqual(value.unit, "KRW(assumed)")
        self.assertNotIn("F012", codes(found))


if __name__ == "__main__":
    unittest.main()
