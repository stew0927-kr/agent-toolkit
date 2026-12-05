"""P6 — CLI subcommands, exit codes, stdin, reports (PLAN §8)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

from output_guard.cli import main

SCHEMA = {"type": "object", "required": ["amount"], "properties": {"amount": {"type": "integer"}},
          "additionalProperties": False}
CLAIMS = {"version": 1, "claims": [{"pointer": "/amount", "kind": "amount"}]}
CONTRACT = {"version": 1, "rules": [{"id": "r", "type": "range", "path": "/amount", "min": 0}]}


class CliBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.schema = self.write("schema.json", SCHEMA)
        self.good = self.write("good.json", {"amount": 1000})
        self.bad = self.write("bad.json", {"amount": 100})
        self.source = self.write_text("source.txt", "1,000원")
        self.claims = self.write("claims.json", CLAIMS)
        self.contract = self.write("contract.json", CONTRACT)

    def write(self, name, value):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False)
        return path

    def write_text(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def call(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = None
        if stdin is not None:
            old_stdin = os.sys.stdin
            os.sys.stdin = type("FakeStdin", (), {"buffer": io.BytesIO(stdin.encode("utf-8"))})()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(list(argv))
        finally:
            if old_stdin is not None:
                os.sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()


class CliTests(CliBase):
    def test_version(self):
        code, out, _ = self.call("version")
        self.assertEqual(code, 0)
        self.assertIn("1.0.0", out)

    def test_check_pass(self):
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                 "--source", self.source, "--claims", self.claims)
        self.assertEqual(code, 0)
        self.assertIn("verdict  PASS", out)

    def test_check_blocked(self):
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.bad,
                                 "--source", self.source, "--claims", self.claims)
        self.assertEqual(code, 10)
        self.assertIn("BLOCKED", out)

    def test_check_json_format(self):
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                 "--source", self.source, "--claims", self.claims,
                                 "--format", "json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["decision"], "PASS")
        self.assertIn("review", payload)
        self.assertIn("claims_source", payload)

    def test_json_report_file(self):
        target = os.path.join(self.dir, "report.json")
        code, _out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                  "--source", self.source, "--claims", self.claims,
                                  "--json", target, "--no-timestamp")
        self.assertEqual(code, 0)
        with open(target, encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertNotIn("generated_at", payload)

    def test_markdown_report(self):
        target = os.path.join(self.dir, "report.md")
        self.call("check", "--schema", self.schema, "--input", self.good,
                  "--source", self.source, "--claims", self.claims, "--markdown", target)
        with open(target, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("# output-guard 리포트", text)

    def test_missing_file(self):
        code, _out, err = self.call("check", "--schema", "/nope.json", "--input", self.good,
                                    "--source", self.source, "--claims", self.claims)
        self.assertEqual(code, 40)
        self.assertIn("OG401", err)

    def test_stdin_input(self):
        code, out, _ = self.call("check", "--schema", self.schema, "--input", "-",
                                 "--source", self.source, "--claims", self.claims,
                                 stdin='{"amount": 1000}')
        self.assertEqual(code, 0)
        self.assertIn("PASS", out)

    def test_conflicting_flags(self):
        code, _out, err = self.call("check", "--schema", self.schema, "--input", self.good,
                                    "--source", self.source, "--claims", self.claims,
                                    "--no-crosscheck")
        self.assertEqual(code, 40)
        self.assertIn("OG405", err)

    def test_no_crosscheck_with_allow(self):
        code, out, _ = self.call("check", "--schema", self.schema, "--input", self.good,
                                 "--source", self.source, "--claims", self.claims,
                                 "--no-crosscheck", "--allow-incomplete")
        self.assertEqual(code, 11)
        self.assertIn("REVIEW", out)

    def test_validate(self):
        code, out, _ = self.call("validate", "--schema", self.schema, "--input", self.good)
        self.assertEqual(code, 0)
        self.assertIn("format", out)

    def test_validate_bad(self):
        code, _out, _ = self.call("validate", "--schema", self.schema, "--input",
                                  self.write("badtype.json", {"amount": "x"}))
        self.assertEqual(code, 20)

    def test_crosscheck(self):
        code, out, _ = self.call("crosscheck", "--source", self.source, "--input", self.good,
                                 "--schema", self.schema, "--claims", self.claims)
        self.assertEqual(code, 0)
        self.assertIn("values", out)

    def test_crosscheck_auto(self):
        code, _out, _ = self.call("crosscheck", "--source", self.source, "--input", self.good)
        self.assertEqual(code, 0)

    def test_contract(self):
        code, _out, _ = self.call("contract", "--contract", self.contract, "--input", self.good)
        self.assertEqual(code, 0)

    def test_contract_fail(self):
        code, _out, _ = self.call("contract", "--contract", self.contract, "--input",
                                  self.write("neg.json", {"amount": -5}))
        self.assertEqual(code, 10)

    def test_schema_audit(self):
        code, out, _ = self.call("schema-audit", "--schema", self.schema, "--provider", "gemini")
        self.assertEqual(code, 0)
        self.assertIn("gemini", out)

    def test_schema_audit_bad_schema(self):
        path = self.write("bad-schema.json", {"unknownKeyword": 1})
        code, _out, _ = self.call("schema-audit", "--schema", path)
        self.assertEqual(code, 30)

    def test_explain(self):
        code, out, _ = self.call("explain", "OG204")
        self.assertEqual(code, 0)
        self.assertIn("배수", out)

    def test_explain_unknown(self):
        code, _out, err = self.call("explain", "OG999")
        self.assertEqual(code, 40)
        self.assertIn("등록되지 않은", err)

    def test_schema_audit_json(self):
        code, out, _ = self.call("schema-audit", "--schema", self.schema,
                                 "--provider", "gemini", "--format", "json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["provider"], "gemini")

    def test_help(self):
        code, out, _ = self.call("--help")
        self.assertEqual(code, 0)
        self.assertIn("output-guard", out)


if __name__ == "__main__":
    unittest.main()
