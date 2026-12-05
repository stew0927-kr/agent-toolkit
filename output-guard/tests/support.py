"""Test helpers shared by the suite."""

from __future__ import annotations

import unittest

from output_guard.claims import Claim
from output_guard.crosscheck import build_sources, crosscheck_document
from output_guard.errors import Severity
from output_guard.options import normalize
from output_guard.schema import validate
from output_guard.schemacompile import compile_schema


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


def errors(issues) -> list[str]:
    return [issue.code for issue in issues if issue.severity is Severity.ERROR]


def reviews(issues) -> list[str]:
    return [issue.code for issue in issues if issue.severity is Severity.REVIEW]


def schema_codes(schema, document, **options) -> list[str]:
    return codes(validate(document=document, schema=schema, options=options))


def schema_errors(schema, document, **options) -> list[str]:
    return errors(validate(document=document, schema=schema, options=options))


class SchemaCase(unittest.TestCase):
    def assert_schema_pass(self, schema, document, **options):
        got = schema_errors(schema, document, **options)
        self.assertEqual(got, [], f"기대: 통과, 실제 오류: {got}")

    def assert_schema_code(self, schema, document, code, **options):
        got = schema_codes(schema, document, **options)
        self.assertIn(code, got, f"{code} 기대, 실제: {got}")

    def assert_no_code(self, schema, document, code, **options):
        got = schema_codes(schema, document, **options)
        self.assertNotIn(code, got, f"{code} 없어야 함, 실제: {got}")


def value_codes(source, document, claims, **options):
    opts = normalize(options)
    sources = build_sources(source, opts)
    result = crosscheck_document(document, claims, sources, opts)
    return [i.code for i in result.issues], result


def add_table(cls, prefix: str, table, runner):
    """Turn a table of cases into individual test methods (one per row)."""
    for index, row in enumerate(table):
        label = row[0]
        method_name = f"test_{prefix}_{index:02d}_{label}"

        def make(row=row):
            def test(self):
                runner(self, row)
            return test

        setattr(cls, method_name, make())
