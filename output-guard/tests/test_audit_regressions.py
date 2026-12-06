"""Regression tests from the 1st cross-audit (output-guard)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

from output_guard.claims import Claim
from output_guard.cli import main
from output_guard.errors import OutputGuardError
from output_guard.gate import CheckRequest, check
from output_guard.jsonio import read_text
from output_guard.options import normalize
from output_guard.schema import validate
from output_guard.schemacompile import compile_schema, pattern_is_safe

AMOUNT_SCHEMA = {
    "type": "object",
    "required": ["total"],
    "additionalProperties": False,
    "properties": {"total": {"type": "number"}},
}
AMOUNT = [Claim("/total", "amount", currency="KRW")]


def run(document, source, claims=None, **options):
    return check(
        CheckRequest(
            schema=AMOUNT_SCHEMA,
            document=document,
            source_text=source,
            claims=AMOUNT if claims is None else claims,
            options=options,
        )
    )


class NoClaimsTests(unittest.TestCase):
    def test_empty_claims_cannot_pass(self):
        verdict = check(
            CheckRequest(
                schema=AMOUNT_SCHEMA,
                document={"total": 999999},
                source_text="합계 1,000원",
                claims=[],
            )
        )
        self.assertEqual(verdict.decision, "REVIEW")
        self.assertNotEqual(verdict.exit_code, 0)
        self.assertIn("W2_NOTHING_CHECKED", verdict.codes())

    def test_claims_none_cannot_pass(self):
        verdict = check(
            CheckRequest(
                schema=AMOUNT_SCHEMA,
                document={"total": 999999},
                source_text="합계 1,000원",
                claims=None,
                options={"claims": "none"},
            )
        )
        self.assertEqual(verdict.decision, "REVIEW")
        self.assertIn("W2_NOTHING_CHECKED", verdict.codes())


class RedosTests(unittest.TestCase):
    def test_optional_chain_rejected(self):
        pattern = "^" + "a?" * 34 + "a{34}$"
        safe, reason = pattern_is_safe(pattern)
        self.assertFalse(safe)
        self.assertIn("선택적 반복", reason)

    def test_schema_compile_blocks_it(self):
        schema = {"type": "string", "pattern": "^" + "a?" * 34 + "a{34}$"}
        compiled = compile_schema(schema, normalize({}))
        self.assertIn("OG141", [issue.code for issue in compiled.issues])

    def test_normal_patterns_still_pass(self):
        for pattern in ("^[0-9]{3}$", "^\\d{3}-\\d{4}$", "^[가-힣]+$", "^(0|[1-9][0-9]*)$"):
            with self.subTest(pattern):
                safe, reason = pattern_is_safe(pattern)
                self.assertTrue(safe, reason)


class PatternEndTests(unittest.TestCase):
    def test_trailing_newline_does_not_satisfy_dollar(self):
        schema = {"type": "object", "properties": {"code": {"type": "string", "pattern": "^[0-9]{3}$"}}}
        issues = validate(document={"code": "123\n"}, schema=schema, options=normalize({}))
        self.assertIn("OG106", [issue.code for issue in issues])

    def test_plain_value_still_passes(self):
        schema = {"type": "object", "properties": {"code": {"type": "string", "pattern": "^[0-9]{3}$"}}}
        issues = validate(document={"code": "123"}, schema=schema, options=normalize({}))
        self.assertNotIn("OG106", [issue.code for issue in issues])


class GraphemeTests(unittest.TestCase):
    def test_combining_marks_count_as_one_character(self):
        schema = {"type": "object", "properties": {"s": {"type": "string", "maxLength": 2}}}
        # "é" as e + combining acute, then "x" -> 2 graphemes, 3 code points.
        value = {"s": "e\u0301x"}
        with_mode = validate(
            document=value, schema=schema, options=normalize({"length_mode": "grapheme"})
        )
        self.assertNotIn("OG108", [issue.code for issue in with_mode])
        by_codepoint = validate(document=value, schema=schema, options=normalize({}))
        self.assertIn("OG108", [issue.code for issue in by_codepoint])


class EncodingFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.schema = self._write("schema.json", json.dumps(AMOUNT_SCHEMA))
        self.input = self._write("input.json", json.dumps({"total": 1000}))
        self.source = os.path.join(self.dir, "source.txt")
        with open(self.source, "wb") as fh:
            fh.write("금액 1,000원".encode("cp949"))
        self.claims = self._write(
            "claims.json",
            json.dumps({"version": 1, "claims": [{"pointer": "/total", "kind": "amount", "currency": "KRW"}]}),
        )

    def _write(self, name: str, text: str) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_auto_fallback_is_review(self):
        code, out, _ = self.call(
            "check", "--schema", self.schema, "--input", self.input,
            "--source", self.source, "--claims", self.claims,
        )
        self.assertEqual(code, 11, out)
        self.assertIn("W_ENCODING_FALLBACK", out)

    def test_explicit_encoding_is_not_flagged(self):
        code, out, _ = self.call(
            "check", "--schema", self.schema, "--input", self.input,
            "--source", self.source, "--claims", self.claims, "--encoding", "cp949",
        )
        self.assertEqual(code, 0, out)
        self.assertNotIn("W_ENCODING_FALLBACK", out)


class MaxIssuesTests(unittest.TestCase):
    def test_zero_and_negative_rejected(self):
        for value in ("0", "-5"):
            with self.subTest(value=value):
                with self.assertRaises(OutputGuardError) as caught:
                    normalize({"max_issues": value})
                self.assertEqual(caught.exception.code, "OG407")

    def test_negative_does_not_become_schema_failure(self):
        # values failure must stay a values failure (exit 10), not exit 20.
        verdict = run({"total": 999}, "합계 1,000원")
        self.assertEqual(verdict.decision, "BLOCKED")
        self.assertEqual(verdict.exit_code, 10)


class ReportPathTests(unittest.TestCase):
    def test_unwritable_json_path_keeps_verdict_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            schema = os.path.join(tmp, "schema.json")
            document = os.path.join(tmp, "doc.json")
            source = os.path.join(tmp, "src.txt")
            with open(schema, "w", encoding="utf-8") as fh:
                json.dump(AMOUNT_SCHEMA, fh)
            with open(document, "w", encoding="utf-8") as fh:
                json.dump({"total": 999}, fh)
            with open(source, "w", encoding="utf-8") as fh:
                fh.write("합계 1,000원")
            claims = os.path.join(tmp, "claims.json")
            with open(claims, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "claims": [{"pointer": "/total", "kind": "amount", "currency": "KRW"}]}, fh)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(
                    [
                        "check", "--schema", schema, "--input", document, "--source", source,
                        "--claims", claims, "--json", os.path.join(tmp, "missing", "out.json"),
                    ]
                )
            self.assertEqual(code, 10, out.getvalue())
            self.assertIn("리포트를 저장하지 못했습니다", err.getvalue())


class ReadLimitTests(unittest.TestCase):
    def test_size_is_checked_before_reading(self):
        from output_guard import jsonio

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.json")
            with open(path, "wb") as fh:
                fh.write(b"{}")
            original = jsonio.MAX_INPUT_BYTES
            jsonio.MAX_INPUT_BYTES = 1
            try:
                with self.assertRaises(OutputGuardError) as caught:
                    read_text(path)
            finally:
                jsonio.MAX_INPUT_BYTES = original
            self.assertEqual(caught.exception.code, "OG406")


if __name__ == "__main__":
    unittest.main()
