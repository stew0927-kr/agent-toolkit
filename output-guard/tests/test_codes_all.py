"""Every catalog code is exercised at least once (PLAN §11 `test_codes_covered`)."""

from __future__ import annotations

import unittest
from decimal import Decimal

from output_guard.claims import Claim
from output_guard.errors import OutputGuardError
from output_guard.gate import CheckRequest, check
from output_guard.schema import validate
from output_guard.schemacompile import compile_schema
from support import value_codes


def codes(schema, document, **options):
    return [i.code for i in validate(document=document, schema=schema, options=options)]


class SchemaCodesTests(unittest.TestCase):
    def test_og105_const(self):
        self.assertIn("OG105", codes({"const": 1}, 2))

    def test_og123_depth(self):
        schema = {"type": "integer"}
        for _ in range(70):
            schema = {"type": "object", "properties": {"v": schema}}
        compiled = compile_schema(schema)
        self.assertIn("OG123", [i.code for i in compiled.issues])

    def test_og142_size(self):
        schema = {"type": "object", "properties": {},
                  "description": "x" * 2_100_000}
        compiled = compile_schema(schema)
        self.assertIn("OG142", [i.code for i in compiled.issues])

    def test_w1_big_integer(self):
        self.assertIn("W1_BIG_INTEGER", codes({"type": "integer"}, 2 ** 53 + 1))

    def test_w1_format_ignored(self):
        self.assertIn("W1_FORMAT_IGNORED", codes({"type": "string", "format": "date"}, "x"))

    def test_w1_strict_integer(self):
        got = codes({"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "integer"},
                    Decimal("1.0"))
        self.assertIn("W1_STRICT_INTEGER", got)

    def test_w1_ref_siblings(self):
        compiled = compile_schema({"$schema": "draft-07", "$defs": {"A": {"type": "integer"}},
                                   "$ref": "#/$defs/A", "minimum": 0})
        self.assertIn("W1_REF_SIBLINGS", [i.code for i in compiled.issues])


class ValueCodesTests(unittest.TestCase):
    def test_og212_bad_claim_value(self):
        got = value_codes("1,000원", {"amount": "abc"},
                          [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("OG212", got)

    def test_og217_unused(self):
        got = value_codes("1,000원 그리고 2,000원", {"amount": 1000},
                          [Claim(pointer="/amount", kind="amount")], report_unused=True)[0]
        self.assertIn("OG217", got)

    def test_w2_multiple_matches(self):
        got = value_codes("1,000원 그리고 다시 1,000원", {"amount": 1000},
                          [Claim(pointer="/amount", kind="amount")])[0]
        self.assertIn("W2_MULTIPLE_MATCHES", got)

    def test_w2_nothing_checked(self):
        got = value_codes("1,000원", {}, [])[0]
        self.assertIn("W2_NOTHING_CHECKED", got)

    def test_w2_rounded(self):
        got = value_codes("1,234,567원", {"amount": 1235000},
                          [Claim(pointer="/amount", kind="amount")],
                          rounding="half-up", precision=3)[0]
        self.assertIn("W2_ROUNDED", got)

    def test_i2_prose_skipped(self):
        got = value_codes("아무 문장", {"memo": "긴 설명 " * 20},
                          [Claim(pointer="/memo", kind="prose", skip=True)])[0]
        self.assertIn("I2_PROSE_SKIPPED", got)

    def test_og403_bad_document_type(self):
        with self.assertRaises(OutputGuardError) as ctx:
            check(CheckRequest(schema={"type": "object"}, document=object(),
                               source_text="x", claims=[]))
        self.assertEqual(ctx.exception.code, "OG403")


if __name__ == "__main__":
    unittest.main()
