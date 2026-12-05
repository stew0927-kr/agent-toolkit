"""P5 — 3단 계약 규칙 11종 + 조건 AST (PLAN §6.3, §11.5)."""

from __future__ import annotations

import unittest
from decimal import Decimal

from output_guard.contract import contract_check


def run(document, rules, **contract):
    options = {}
    for key in ("strict",):
        if key in contract:
            options[key] = contract.pop(key)
    body = {"version": 1, "fail_closed": True, "rules": rules}
    body.update(contract)
    result = contract_check(document=document, contract=body, options=options)
    return [i.code for i in result.issues], result


def codes(document, rules, **contract):
    return run(document, rules, **contract)[0]


class SumTests(unittest.TestCase):
    def test_sum_ok(self):
        doc = {"items": [{"amount": 1000}, {"amount": 2000}], "total": 3000}
        self.assertEqual(codes(doc, [{"id": "s", "type": "sum", "sum_of": "/items[*]/amount",
                                      "equals": "/total"}]), [])

    def test_sum_mismatch(self):
        doc = {"items": [{"amount": 1000}, {"amount": 2000}], "total": 4000}
        self.assertIn("OG301", codes(doc, [{"id": "s", "type": "sum",
                                            "sum_of": "/items[*]/amount", "equals": "/total"}]))

    def test_equals_path(self):
        doc = {"items": [{"amount": 1000}], "total": 999}
        self.assertIn("OG301", codes(doc, [{"id": "s", "type": "sum", "sum_of": "/items[*]/amount",
                                            "equals_path": "/total"}]))

    def test_scale(self):
        doc = {"items": [{"amount": 1000}], "total": 1}
        self.assertEqual(codes(doc, [{"id": "s", "type": "sum", "sum_of": "/items[*]/amount",
                                      "equals": "/total", "scale": 1000}]), [])

    def test_tolerance(self):
        doc = {"items": [{"amount": 1000}], "total": 1001}
        self.assertIn("W3_TOLERANCE_USED", codes(doc, [{"id": "s", "type": "sum",
                                                        "sum_of": "/items[*]/amount",
                                                        "equals": "/total", "tolerance": 2}]))

    def test_minus_term(self):
        doc = {"a": 1000, "b": 300, "net": 700}
        rules = [{"id": "s", "type": "sum", "sum_of": ["/a", {"path": "/b", "sign": "-"}],
                  "equals": "/net"}]
        self.assertEqual(codes(doc, rules), [])

    def test_decimal_sum(self):
        doc = {"items": [{"amount": 0.1}, {"amount": 0.2}], "total": Decimal("0.3")}
        self.assertEqual(codes(doc, [{"id": "s", "type": "sum", "sum_of": "/items[*]/amount",
                                      "equals": "/total"}]), [])

    def test_sum_of_zero(self):
        self.assertIn("OG309", codes({"total": 1}, [{"id": "s", "type": "sum",
                                                     "sum_of": "/missing[*]/amount", "equals": "/total"}]))

    def test_non_numeric(self):
        doc = {"items": [{"amount": "x"}], "total": 1}
        self.assertIn("OG312", codes(doc, [{"id": "s", "type": "sum",
                                            "sum_of": "/items[*]/amount", "equals": "/total"}]))


class PercentTotalTests(unittest.TestCase):
    def test_ok(self):
        doc = {"parts": [{"pct": 60}, {"pct": 40}]}
        self.assertEqual(codes(doc, [{"id": "p", "type": "percent_total",
                                      "parts": ["/parts[*]/pct"]}]), [])

    def test_mismatch(self):
        doc = {"parts": [{"pct": 60}, {"pct": 30}]}
        self.assertIn("OG310", codes(doc, [{"id": "p", "type": "percent_total",
                                            "parts": ["/parts[*]/pct"]}]))

    def test_default_tolerance_is_zero(self):
        doc = {"parts": [{"pct": 99.5}]}
        self.assertIn("OG310", codes(doc, [{"id": "p", "type": "percent_total",
                                            "parts": ["/parts[*]/pct"]}]))

    def test_tolerance(self):
        doc = {"parts": [{"pct": 99.5}]}
        self.assertEqual(codes(doc, [{"id": "p", "type": "percent_total",
                                      "parts": ["/parts[*]/pct"], "tolerance": 0.5}]), [])


class DateOrderTests(unittest.TestCase):
    def test_ok(self):
        doc = {"start_date": "2026-12-05", "end_date": "2026-12-07"}
        self.assertEqual(codes(doc, [{"id": "d", "type": "date_order",
                                      "start": "/start_date", "end": "/end_date"}]), [])

    def test_violation(self):
        doc = {"start_date": "2026-12-08", "end_date": "2026-12-07"}
        self.assertIn("OG302", codes(doc, [{"id": "d", "type": "date_order",
                                            "start": "/start_date", "end": "/end_date"}]))

    def test_allow_equal_false(self):
        doc = {"start_date": "2026-12-07", "end_date": "2026-12-07"}
        self.assertIn("OG302", codes(doc, [{"id": "d", "type": "date_order",
                                            "start": "/start_date", "end": "/end_date",
                                            "allow_equal": False}]))

    def test_not_a_date(self):
        doc = {"start_date": "abc", "end_date": "2026-12-07"}
        self.assertIn("OG312", codes(doc, [{"id": "d", "type": "date_order",
                                            "start": "/start_date", "end": "/end_date"}]))


class RangeTests(unittest.TestCase):
    def test_ok(self):
        doc = {"amount": 5000}
        self.assertEqual(codes(doc, [{"id": "r", "type": "range", "path": "/amount",
                                      "min": 1000, "max": 10000}]), [])

    def test_violation(self):
        doc = {"amount": 100}
        self.assertIn("OG307", codes(doc, [{"id": "r", "type": "range", "path": "/amount",
                                            "min": 1000}]))

    def test_inclusive_false(self):
        doc = {"amount": 1000}
        self.assertIn("OG307", codes(doc, [{"id": "r", "type": "range", "path": "/amount",
                                            "min": 1000, "inclusive": False}]))

    def test_wildcard(self):
        doc = {"items": [{"amount": 100}, {"amount": 5000}]}
        self.assertIn("OG307", codes(doc, [{"id": "r", "type": "range",
                                            "path": "/items[*]/amount", "max": 1000}]))


class UniqueTests(unittest.TestCase):
    def test_ok(self):
        doc = {"items": [{"id": "a"}, {"id": "b"}]}
        self.assertEqual(codes(doc, [{"id": "u", "type": "unique", "path": "/items[*]/id"}]), [])

    def test_duplicate(self):
        doc = {"items": [{"id": "a"}, {"id": "a"}]}
        self.assertIn("OG305", codes(doc, [{"id": "u", "type": "unique", "path": "/items[*]/id"}]))

    def test_key(self):
        doc = {"items": [{"id": {"k": 1}}, {"id": {"k": 1}}]}
        self.assertIn("OG305", codes(doc, [{"id": "u", "type": "unique",
                                            "path": "/items[*]/id", "key": "k"}]))


class RequiredNonEmptyTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(codes({"a": 1}, [{"id": "n", "type": "required_non_empty",
                                           "paths": ["/a"]}]), [])

    def test_null(self):
        self.assertIn("OG304", codes({"a": None}, [{"id": "n", "type": "required_non_empty",
                                                    "paths": ["/a"]}]))

    def test_empty_string(self):
        self.assertIn("OG304", codes({"a": ""}, [{"id": "n", "type": "required_non_empty",
                                                  "paths": ["/a"]}]))

    def test_empty_list(self):
        self.assertIn("OG304", codes({"a": []}, [{"id": "n", "type": "required_non_empty",
                                                  "paths": ["/a"]}]))

    def test_missing(self):
        self.assertIn("OG309", codes({}, [{"id": "n", "type": "required_non_empty",
                                           "paths": ["/a"]}]))


class FieldPolicyTests(unittest.TestCase):
    def test_null_error(self):
        self.assertIn("OG304", codes({"a": None}, [{"id": "f", "type": "field_policy",
                                                    "path": "/a", "null_policy": "error"}]))

    def test_null_allow(self):
        self.assertEqual(codes({"a": None}, [{"id": "f", "type": "field_policy",
                                              "path": "/a", "null_policy": "allow"}]), [])

    def test_null_empty_string_rule(self):
        self.assertIn("OG304", codes({"a": None}, [{"id": "f", "type": "field_policy",
                                                    "path": "/a", "null_policy": "empty_string"}]))

    def test_zero_error(self):
        self.assertIn("OG304", codes({"a": 0}, [{"id": "f", "type": "field_policy",
                                                 "path": "/a", "zero_policy": "error"}]))


class ImpliesTests(unittest.TestCase):
    def test_violation(self):
        doc = {"vat_included": False, "vat_amount": 0}
        rules = [{"id": "v", "type": "implies",
                  "if": {"path": "/vat_included", "op": "eq", "value": False},
                  "then": {"path": "/vat_amount", "op": "gt", "value": 0}}]
        self.assertIn("OG306", codes(doc, rules))

    def test_satisfied(self):
        doc = {"vat_included": False, "vat_amount": 100}
        rules = [{"id": "v", "type": "implies",
                  "if": {"path": "/vat_included", "op": "eq", "value": False},
                  "then": {"path": "/vat_amount", "op": "gt", "value": 0}}]
        self.assertEqual(codes(doc, rules), [])

    def test_condition_false_skips(self):
        doc = {"vat_included": True, "vat_amount": 0}
        rules = [{"id": "v", "type": "implies",
                  "if": {"path": "/vat_included", "op": "eq", "value": False},
                  "then": {"path": "/vat_amount", "op": "gt", "value": 0}}]
        self.assertEqual(codes(doc, rules), [])

    def test_all_any_not(self):
        doc = {"a": 1, "b": 2, "c": 3}
        rule = {"id": "v", "type": "implies",
                "if": {"all": [{"path": "/a", "op": "eq", "value": 1},
                               {"any": [{"path": "/b", "op": "eq", "value": 2},
                                        {"path": "/x", "op": "eq", "value": 9}]}]},
                "then": {"not": {"path": "/c", "op": "eq", "value": 99}}}
        self.assertEqual(codes(doc, [rule]), [])

    def test_path2(self):
        doc = {"a": 5, "b": 5}
        rule = {"id": "v", "type": "implies",
                "if": {"path": "/a", "op": "eq", "path2": "/b"},
                "then": {"path": "/a", "op": "gt", "value": 0}}
        self.assertEqual(codes(doc, [rule]), [])

    def test_ops(self):
        doc = {"s": "abc", "n": 3, "items": [1, 2]}
        rules = [
            {"id": "a", "type": "implies", "if": {"path": "/s", "op": "matches", "value": "^a"},
             "then": {"path": "/n", "op": "in", "value": [3, 4]}},
            {"id": "b", "type": "implies", "if": {"path": "/n", "op": "ge", "value": 3},
             "then": {"path": "/items", "op": "len_ge", "value": 2}},
            {"id": "c", "type": "implies", "if": {"path": "/n", "op": "le", "value": 3},
             "then": {"path": "/items", "op": "len_le", "value": 2}},
            {"id": "d", "type": "implies", "if": {"path": "/n", "op": "ne", "value": 4},
             "then": {"path": "/n", "op": "not_in", "value": [8, 9]}},
        ]
        self.assertEqual(codes(doc, rules), [])

    def test_bad_operator(self):
        rule = {"id": "v", "type": "implies",
                "if": {"path": "/a", "op": "bogus", "value": 1},
                "then": {"path": "/a", "op": "eq", "value": 1}}
        self.assertIn("OG312", codes({"a": 1}, [rule]))


class CurrencyConsistencyTests(unittest.TestCase):
    def test_single(self):
        doc = {"items": [{"currency": "KRW"}, {"currency": "KRW"}]}
        self.assertEqual(codes(doc, [{"id": "c", "type": "currency_consistency",
                                      "path": "/items[*]/currency", "expected": "KRW"}]), [])

    def test_mixed(self):
        doc = {"items": [{"currency": "KRW"}, {"currency": "USD"}]}
        self.assertIn("OG311", codes(doc, [{"id": "c", "type": "currency_consistency",
                                            "path": "/items[*]/currency", "expected": "KRW"}]))


class EqualsFieldTests(unittest.TestCase):
    def test_equal(self):
        doc = {"a": 1000, "b": 1000}
        self.assertEqual(codes(doc, [{"id": "e", "type": "equals_field",
                                      "left": "/a", "right": "/b"}]), [])

    def test_different(self):
        doc = {"a": 1000, "b": 999}
        self.assertIn("OG301", codes(doc, [{"id": "e", "type": "equals_field",
                                            "left": "/a", "right": "/b"}]))

    def test_normalize_flat(self):
        doc = {"a": "삼성 전자", "b": "삼성전자"}
        self.assertEqual(codes(doc, [{"id": "e", "type": "equals_field",
                                      "left": "/a", "right": "/b", "normalize": "flat"}]), [])


class FailClosedTests(unittest.TestCase):
    def test_unknown_type(self):
        self.assertIn("OG308", codes({}, [{"id": "x", "type": "bogus"}]))

    def test_path_zero(self):
        self.assertIn("OG309", codes({"a": 1}, [{"id": "r", "type": "range", "path": "/nope",
                                                 "min": 0}]))

    def test_allow_missing(self):
        result = codes({"a": 1}, [{"id": "r", "type": "range", "path": "/nope", "min": 0,
                                   "allow_missing": True}])
        self.assertIn("OG309", result)
        self.assertNotIn("OG307", result)

    def test_no_rules(self):
        self.assertIn("W3_NO_RULES", codes({}, []))

    def test_no_rules_strict(self):
        self.assertIn("W3_NO_RULES", codes({}, [], strict=True))
        _c, result = run({}, [], strict=True)
        self.assertEqual(result.status, "fail")

    def test_duplicate_id(self):
        rules = [{"id": "a", "type": "range", "path": "/x", "min": 0},
                 {"id": "a", "type": "range", "path": "/x", "min": 0}]
        self.assertIn("OG312", codes({"x": 1}, rules))

    def test_missing_id(self):
        self.assertIn("OG312", codes({"x": 1}, [{"type": "range", "path": "/x"}]))

    def test_bad_version(self):
        _c, result = run({}, [], version=99) if False else (None, None)
        from output_guard.errors import OutputGuardError
        with self.assertRaises(OutputGuardError):
            contract_check(document={}, contract={"version": 99, "rules": []})

    def test_fail_closed_false_warns(self):
        self.assertIn("W3_NOT_FAIL_CLOSED", codes({}, [], fail_closed=False))

    def test_unsupported_path_expression(self):
        self.assertIn("OG313", codes({"x": 1}, [{"id": "r", "type": "range",
                                                 "path": "/items[0]/x", "min": 0}]))

    def test_severity_warn(self):
        _c, result = run({"x": 1}, [{"id": "r", "type": "range", "path": "/x", "min": 10,
                                     "severity": "warn"}])
        self.assertEqual(result.status, "warn")


class ForbiddenTermsKoreanTests(unittest.TestCase):
    def test_stem_default(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["최저가"],
                  "paths": ["/description"]}]
        self.assertIn("OG303", codes({"description": "최저가격 보장"}, rules))

    def test_stem_mujeongon(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["무조건"],
                  "paths": ["/description"]}]
        self.assertIn("OG303", codes({"description": "무조건적 환불"}, rules))

    def test_guarantee(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["100% 보장"],
                  "paths": ["/description"]}]
        self.assertIn("OG303", codes({"description": "100% 보장합니다"}, rules))

    def test_token_boundary(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["보장"],
                  "paths": ["/description"], "boundary": "token"}]
        self.assertEqual(codes({"description": "보장합니다"}, rules), ["OG303"])

    def test_substring(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["보장"],
                  "paths": ["/description"], "boundary": "substring"}]
        self.assertIn("OG303", codes({"description": "보장서비스"}, rules))

    def test_not_found(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["최저가"],
                  "paths": ["/description"]}]
        self.assertEqual(codes({"description": "합리적인 가격"}, rules), [])

    def test_wildcard_paths(self):
        rules = [{"id": "f", "type": "forbidden_terms", "terms": ["무조건"],
                  "paths": ["/items[*]/name"]}]
        self.assertIn("OG303", codes({"items": [{"name": "무조건 할인"}]}, rules))


if __name__ == "__main__":
    unittest.main()
