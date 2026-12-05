"""P6 — report schema, determinism, truncation, library API, examples e2e."""

from __future__ import annotations

import json
import os
import unittest
from decimal import Decimal

import output_guard
from output_guard import Claim, check, contract_check, crosscheck, validate
from output_guard.errors import OutputGuardError, Severity, Stage, StageResult
from output_guard.gate import CheckRequest
from output_guard.report import build_report, render_markdown, render_table


SCHEMA = {"type": "object", "required": ["amount"], "properties": {"amount": {"type": "integer"}},
          "additionalProperties": False}
def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "invoice.schema.json")
INPUT_PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "invoice.json")
SOURCE_PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "quote.txt")
CLAIMS_PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "claims.json")
CONTRACT_PATH = os.path.join(os.path.dirname(__file__), "..", "examples", "contract.json")


def verdict_amount(document, source="1,000원", **options):
    return check(CheckRequest(schema=SCHEMA, document=document, source_text=source,
                              claims=[Claim(pointer="/amount", kind="amount")], options=options))


class ReportTests(unittest.TestCase):
    def test_json_keys(self):
        report = build_report(verdict_amount({"amount": 1000}))
        for key in ("tool", "version", "decision", "exit_code", "blocked_by", "review",
                    "inputs", "options", "claims_source", "stages", "stats"):
            self.assertIn(key, report)
        self.assertIn("prose_skipped", report["stats"])
        self.assertEqual(set(report["stages"]), {"schema", "values", "contract"})

    def test_deterministic_order(self):
        first = build_report(verdict_amount({"amount": 1}), options={"no_timestamp": True})
        second = build_report(verdict_amount({"amount": 1}), options={"no_timestamp": True})
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))

    def test_no_timestamp(self):
        report = build_report(verdict_amount({"amount": 1000}), options={"no_timestamp": True})
        self.assertNotIn("generated_at", report)

    def test_review_field(self):
        report = build_report(verdict_amount({"amount": 100000000}, source="최대 1억원"))
        self.assertTrue(report["review"]["required"])
        self.assertIn("OG215", report["review"]["reasons"])

    def test_claims_source(self):
        report = build_report(verdict_amount({"amount": 1000}), claims_source="auto")
        self.assertEqual(report["claims_source"], "auto")

    def test_truncation_keeps_one_per_code(self):
        issues = [output_guard.Issue(code=f"OG20{i % 3}", stage=Stage.VALUES,
                                     severity=Severity.ERROR, pointer=f"/{i}",
                                     message=f"m{i}") for i in range(50)]
        result = StageResult.make(Stage.VALUES, issues, {})
        verdict = output_guard.Verdict(decision="BLOCKED", exit_code=10,
                                       stages={Stage.SCHEMA: StageResult.skipped(Stage.SCHEMA, "x"),
                                               Stage.VALUES: result,
                                               Stage.CONTRACT: StageResult.skipped(Stage.CONTRACT, "x")})
        report = build_report(verdict, options={"no_timestamp": True, "max_issues": 30})
        codes = [issue["code"] for issue in report["stages"]["values"]["issues"]]
        self.assertTrue(report["issues_truncated"])
        self.assertEqual(len(report["stages"]["values"]["issues"]), 30)
        for code in ("OG200", "OG201", "OG202"):
            self.assertIn(code, codes)

    def test_table_and_markdown(self):
        verdict = verdict_amount({"amount": 100})
        table = render_table(verdict, meta={"inputs": {"schema": {"path": "s.json"}}})
        self.assertIn("verdict", table)
        self.assertIn("BLOCKED", table)
        markdown = render_markdown(verdict)
        self.assertIn("| 단계 | 상태 | 건수 |", markdown)

    def test_issue_to_dict(self):
        verdict = verdict_amount({"amount": 100})
        issue = verdict.issues[0]
        payload = issue.to_dict()
        self.assertEqual(payload["stage"], "values")
        self.assertIn("evidence", payload)


class LibraryApiTests(unittest.TestCase):
    def test_check_with_dict(self):
        verdict = check(schema=SCHEMA, document={"amount": 1000}, source_text="1,000원",
                        claims=[Claim(pointer="/amount", kind="amount")])
        self.assertTrue(verdict.ok)

    def test_check_with_json_string(self):
        verdict = check(schema=json.dumps(SCHEMA), document='{"amount": 1000}',
                        source_text="1,000원",
                        claims=[Claim(pointer="/amount", kind="amount")])
        self.assertTrue(verdict.ok)

    def test_check_with_path(self):
        verdict = check(schema=SCHEMA_PATH, document=INPUT_PATH,
                        source_text=read_text(SOURCE_PATH),
                        claims=read_json(CLAIMS_PATH),
                        contract=read_json(CONTRACT_PATH))
        self.assertEqual(verdict.decision, "PASS")

    def test_validate_returns_issues(self):
        issues = validate(document={"amount": "x"}, schema=SCHEMA)
        self.assertTrue(any(i.code == "OG101" for i in issues))

    def test_crosscheck_returns_stage_result(self):
        result = crosscheck(document={"amount": 1000}, claims=[Claim(pointer="/amount", kind="amount")],
                            source_text="1,000원")
        self.assertEqual(result.status, "pass")

    def test_contract_check_returns_stage_result(self):
        result = contract_check(document={"amount": 5},
                                contract={"version": 1, "rules": [
                                    {"id": "r", "type": "range", "path": "/amount", "min": 0}]})
        self.assertEqual(result.status, "pass")

    def test_missing_source_raises(self):
        with self.assertRaises(OutputGuardError):
            check(schema=SCHEMA, document={"amount": 1000},
                  claims=[Claim(pointer="/amount", kind="amount")])

    def test_check_never_raises_on_failure(self):
        verdict = check(schema=SCHEMA, document={"amount": 100}, source_text="1,000원",
                        claims=[Claim(pointer="/amount", kind="amount")])
        self.assertFalse(verdict.ok)

    def test_public_exports(self):
        for name in ("check", "validate", "crosscheck", "contract_check", "Claim", "Verdict",
                     "Issue", "OutputGuardError", "infer_claims", "parse_amount", "parse_date"):
            self.assertTrue(hasattr(output_guard, name), name)

    def test_parse_amount_api(self):
        amounts = output_guard.parse_amount("1,000원과 2,000원")
        self.assertEqual([str(a.value) for a in amounts], ["1000", "2000"])

    def test_explain(self):
        self.assertEqual(output_guard.explain("OG204")["code"], "OG204")


class FixturesE2ETests(unittest.TestCase):
    def _run(self, input_name, **options):
        sources = read_text(SOURCE_PATH)
        verdict = check(schema=SCHEMA_PATH,
                        document=os.path.join(os.path.dirname(INPUT_PATH), input_name),
                        source_text=sources,
                        claims=read_json(CLAIMS_PATH),
                        contract=read_json(CONTRACT_PATH),
                        options=options)
        return verdict

    def test_good_passes(self):
        verdict = self._run("invoice.json")
        self.assertEqual(verdict.decision, "PASS", [i.code for i in verdict.issues])

    def test_bad_amount(self):
        verdict = self._run("invoice.bad-amount.json")
        self.assertEqual(verdict.exit_code, 10)
        self.assertIn("OG204", [i.code for i in verdict.issues])

    def test_bad_parts(self):
        verdict = self._run("invoice.bad-parts.json")
        self.assertIn("OG301", [i.code for i in verdict.issues])
        self.assertIn("parts_sum", [i.rule_id for i in verdict.issues])

    def test_markdown_renders(self):
        verdict = self._run("invoice.bad-amount.json")
        self.assertIn("OG204", render_markdown(verdict))


if __name__ == "__main__":
    unittest.main()
