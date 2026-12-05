"""P6 — gate decisions and exit codes (PLAN §7, §11.6)."""

from __future__ import annotations

import unittest
from unittest import mock

from output_guard import gate
from output_guard.claims import Claim
from output_guard.errors import OutputGuardError, Severity
from output_guard.gate import CheckRequest, check

SCHEMA = {"type": "object", "required": ["amount"], "additionalProperties": False,
          "properties": {"amount": {"type": "integer"}}}


def run(document, source="1,000원", claims=None, schema=SCHEMA, contract=None, **options):
    if claims is None:
        claims = [Claim(pointer="/amount", kind="amount")]
    return check(CheckRequest(schema=schema, document=document, source_text=source,
                              claims=claims, contract=contract, options=options))


class ExitCodeTests(unittest.TestCase):
    def test_pass(self):
        verdict = run({"amount": 1000})
        self.assertEqual((verdict.decision, verdict.exit_code), ("PASS", 0))
        self.assertTrue(verdict.ok)

    def test_blocked_content(self):
        verdict = run({"amount": 100})
        self.assertEqual((verdict.decision, verdict.exit_code), ("BLOCKED", 10))
        self.assertIn("values", verdict.blocked_by)

    def test_blocked_format(self):
        verdict = run({"amount": "1000"})
        self.assertEqual((verdict.decision, verdict.exit_code), ("BLOCKED", 20))

    def test_blocked_schema_unsupported_keyword(self):
        schema = dict(SCHEMA)
        schema["unevaluatedProperties"] = False
        verdict = run({"amount": 1000}, schema=schema)
        self.assertEqual((verdict.decision, verdict.exit_code), ("BLOCKED", 30))

    def test_review(self):
        verdict = run({"amount": 100000000}, source="최대 1억원")
        self.assertEqual((verdict.decision, verdict.exit_code), ("REVIEW", 11))
        self.assertTrue(verdict.review["required"])
        self.assertIn("OG215", verdict.review["reasons"])

    def test_usage_missing_source(self):
        with self.assertRaises(OutputGuardError) as ctx:
            check(CheckRequest(schema=SCHEMA, document={"amount": 1000},
                               claims=[Claim(pointer="/amount", kind="amount")]))
        self.assertEqual(ctx.exception.code, "OG404")
        self.assertEqual(ctx.exception.exit_code, 40)

    def test_internal_error_is_error_verdict(self):
        with mock.patch.object(gate, "crosscheck_document", side_effect=RuntimeError("boom")):
            verdict = check(CheckRequest(schema=SCHEMA, document={"amount": 1000},
                                         source_text="1,000원",
                                         claims=[Claim(pointer="/amount", kind="amount")]))
        self.assertEqual((verdict.decision, verdict.exit_code), ("ERROR", 50))
        self.assertIn("OG501", [i.code for i in verdict.issues])


class PriorityTests(unittest.TestCase):
    def test_format_beats_content(self):
        verdict = run({"amount": "1000"}, source="다른 문장")
        self.assertEqual(verdict.exit_code, 20)

    def test_schema_beats_format(self):
        schema = {"type": "object", "unknownKeyword": 1, "required": ["a"]}
        verdict = run({"b": 1}, schema=schema)
        self.assertEqual(verdict.exit_code, 30)

    def test_error_beats_schema(self):
        with mock.patch.object(gate, "crosscheck_document", side_effect=RuntimeError("x")):
            verdict = check(CheckRequest(schema={"unknownKeyword": 1}, document={},
                                         source_text="x", claims=[]))
        self.assertEqual(verdict.exit_code, 50)


class FlagTests(unittest.TestCase):
    def test_fail_on_warn(self):
        verdict = run({"amount": 1000}, source="1,000원 1,000원", fail_on="warn")
        self.assertEqual((verdict.decision, verdict.exit_code), ("BLOCKED", 10))

    def test_default_fail_on_error(self):
        verdict = run({"amount": 1000}, source="1,000원 1,000원")
        self.assertEqual(verdict.decision, "PASS")

    def test_no_crosscheck_requires_allow_incomplete(self):
        with self.assertRaises(OutputGuardError) as ctx:
            run({"amount": 1000}, no_crosscheck=True)
        self.assertEqual(ctx.exception.code, "OG405")

    def test_no_crosscheck_is_review(self):
        verdict = run({"amount": 1000}, no_crosscheck=True, allow_incomplete=True)
        self.assertEqual((verdict.decision, verdict.exit_code), ("REVIEW", 11))
        self.assertEqual(verdict.stages[gate.Stage.VALUES].status, "skipped")
        self.assertIn("W2_SKIPPED_BY_FLAG", verdict.review["reasons"])

    def test_no_contract_skips(self):
        verdict = run({"amount": 1000}, no_contract=True)
        self.assertEqual(verdict.decision, "PASS")
        self.assertEqual(verdict.stages[gate.Stage.CONTRACT].status, "skipped")

    def test_require_contract_without_contract(self):
        with self.assertRaises(OutputGuardError):
            run({"amount": 1000}, require_contract=True)

    def test_require_claims_without_claims(self):
        with self.assertRaises(OutputGuardError) as ctx:
            check(CheckRequest(schema=SCHEMA, document={"amount": 1000},
                               source_text="1,000원", options={"require_claims": True}))
        self.assertEqual(ctx.exception.code, "OG404")

    def test_auto_claims_when_not_required(self):
        verdict = check(CheckRequest(schema=SCHEMA, document={"amount": 1000},
                                     source_text="1,000원",
                                     options={"claims": "auto", "require_claims": False}))
        self.assertEqual(verdict.decision, "PASS")
        self.assertEqual(verdict.stages[gate.Stage.VALUES].stats["claims_source"], "auto")

    def test_strict_implies_fail_on_warn(self):
        verdict = run({"amount": 1000}, source="1,000원 1,000원", strict=True)
        self.assertEqual(verdict.exit_code, 10)

    def test_contract_fail(self):
        contract = {"version": 1, "rules": [{"id": "s", "type": "sum", "sum_of": "/amount",
                                             "equals": 2000}]}
        verdict = run({"amount": 1000}, contract=contract)
        self.assertEqual(verdict.exit_code, 10)
        self.assertIn("contract", verdict.blocked_by)


class ReviewReasonsTests(unittest.TestCase):
    def test_multiple_review_codes(self):
        verdict = run({"amount": 1000}, source="최대 1,000원")
        self.assertEqual(verdict.decision, "REVIEW")
        self.assertTrue(all(isinstance(code, str) for code in verdict.review["reasons"]))

    def test_review_not_bypassable_by_fail_on(self):
        verdict = run({"amount": 100000000}, source="최대 1억원", fail_on="error")
        self.assertEqual(verdict.exit_code, 11)

    def test_month_granularity_review(self):
        verdict = run({"amount": 1000}, source="1,000원 1,000원", date_granularity="month")
        self.assertEqual(verdict.decision, "PASS")


if __name__ == "__main__":
    unittest.main()
