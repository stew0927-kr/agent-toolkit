"""P3 — schema types, strings/numbers, arrays, objects, refs, unsupported keywords."""

from __future__ import annotations

import unittest
from decimal import Decimal

from support import SchemaCase, add_table, schema_codes, schema_errors


def _pass(self, row):
    _label, schema, document = row
    got = schema_errors(schema, document)
    self.assertEqual(got, [], f"기대: 통과, 실제: {got}")


def _fail(self, row):
    _label, schema, document, code = row
    got = schema_codes(schema, document)
    self.assertIn(code, got, f"{code} 기대, 실제: {got}")


class SchemaTypeTests(SchemaCase):
    pass


TYPE_TABLE = [
    ("string_ok", {"type": "string"}, "a", None),
    ("string_bad", {"type": "string"}, 1, "OG101"),
    ("number_ok", {"type": "number"}, 1, None),
    ("number_decimal_ok", {"type": "number"}, Decimal("1.5"), None),
    ("number_bad", {"type": "number"}, "1", "OG101"),
    ("integer_ok", {"type": "integer"}, 1, None),
    ("integer_float_literal_bad", {"type": "integer"}, Decimal("1.0"), "OG101"),
    ("integer_bool_bad", {"type": "integer"}, True, "OG101"),
    ("boolean_ok", {"type": "boolean"}, False, None),
    ("boolean_int_bad", {"type": "boolean"}, 0, "OG101"),
    ("number_bool_bad", {"type": "number"}, False, "OG101"),
    ("array_ok", {"type": "array"}, [1], None),
    ("array_bad", {"type": "array"}, {}, "OG101"),
    ("object_ok", {"type": "object"}, {}, None),
    ("object_bad", {"type": "object"}, [], "OG101"),
    ("null_ok", {"type": "null"}, None, None),
    ("null_bad", {"type": "null"}, 0, "OG101"),
    ("type_array_null_ok", {"type": ["string", "null"]}, None, None),
    ("type_array_string_ok", {"type": ["string", "null"]}, "x", None),
    ("type_array_int_bad", {"type": ["string", "null"]}, 1, "OG101"),
    ("nested_depth_30", None, None, None),
    ("string_in_korean_length_ok", {"type": "string", "maxLength": 5}, "안녕하세요", None),
    ("kwarg_exclusive", {"exclusiveMinimum": 0}, 0, "OG111"),
]


def _type_runner(self, row):
    label, schema, document, code = row
    if label == "nested_depth_30":
        schema = {"type": "object", "properties": {"v": {"type": "integer"}}}
        document = {"v": 1}
        for _ in range(30):
            schema = {"type": "object", "properties": {"v": schema}}
            document = {"v": document}
        self.assertEqual(schema_errors(schema, document), [])
        return
    if code is None:
        self.assertEqual(schema_errors(schema, document), [], label)
    else:
        self.assertIn(code, schema_codes(schema, document), label)


add_table(SchemaTypeTests, "type", TYPE_TABLE, _type_runner)


class SchemaStringNumberTests(SchemaCase):
    pass


STRING_TABLE = [
    ("minlength_korean_3byte_ok", {"minLength": 2, "maxLength": 5}, "안녕하세요", None),
    ("minlength_bad", {"minLength": 3}, "ab", "OG107"),
    ("maxlength_bad", {"maxLength": 1}, "ab", "OG108"),
    ("maxlength_zwj_family", {"maxLength": 5}, "👨‍👩‍👧", None),
    ("maxlength_emoji", {"maxLength": 1}, "😀", None),
    ("pattern_search_not_fullmatch", {"pattern": "\\d{3}"}, "abc123def", None),
    ("pattern_ascii_digit_korean", {"pattern": "^\\d+$"}, "１２３", "OG106"),
    ("pattern_bad", {"pattern": "^\\d+$"}, "12a", "OG106"),
    ("minimum_bad", {"minimum": 0}, -1, "OG109"),
    ("maximum_bad", {"maximum": 10}, 11, "OG110"),
    ("exclusive_max_bad", {"exclusiveMaximum": 10}, 10, "OG111"),
    ("multiple_of_ok", {"multipleOf": Decimal("0.1")}, Decimal("0.3"), None),
    ("multiple_of_bad", {"multipleOf": Decimal("0.1")}, Decimal("0.35"), "OG112"),
    ("multiple_of_int_ok", {"multipleOf": 3}, 9, None),
    ("format_ignored", {"format": "date"}, "2026-13-45", None),
    ("format_checked_bad", {"format": "date"}, "2026-13-45", "OG106"),
]

STRING_OPTIONS = {"format_checked_bad": {"format_check": True}}


def _string_runner(self, row):
    label, schema, document, code = row
    options = STRING_OPTIONS.get(label, {})
    got = schema_codes(schema, document, **options)
    if code is None:
        self.assertNotIn("OG106", got, label)
        self.assertEqual(schema_errors(schema, document, **options), [], label)
    else:
        self.assertIn(code, got, label)


add_table(SchemaStringNumberTests, "strnum", STRING_TABLE, _string_runner)


class SchemaObjectTests(SchemaCase):
    pass


OBJECT_TABLE = [
    ("required_ok", {"type": "object", "required": ["a"]}, {"a": 1}, None),
    ("required_missing", {"type": "object", "required": ["a"]}, {}, "OG102"),
    ("required_on_string_no_crash", {"type": "object", "required": ["a"]}, "문자열", "OG101"),
    ("additional_false", {"type": "object", "additionalProperties": False}, {"x": 1}, "OG103"),
    ("additional_schema_bad", {"type": "object", "additionalProperties": {"type": "string"}}, {"x": 1}, "OG101"),
    ("additional_schema_ok", {"type": "object", "additionalProperties": {"type": "string"}}, {"x": "y"}, None),
    ("pattern_properties", {"type": "object", "patternProperties": {"^x-": {"type": "string"}}}, {"x-a": 1}, "OG101"),
    ("property_names", {"type": "object", "propertyNames": {"pattern": "^[a-z]+$"}}, {"A": 1}, "OG120"),
    ("min_properties", {"type": "object", "minProperties": 2}, {"a": 1}, "OG117"),
    ("max_properties", {"type": "object", "maxProperties": 1}, {"a": 1, "b": 2}, "OG118"),
    ("dependent_required", {"type": "object", "dependentRequired": {"a": ["b"]}}, {"a": 1}, "OG119"),
    ("nested_boolean_false", {"type": "object", "properties": {"a": False}}, {"a": 1}, "OG127"),
    ("nested_boolean_true", {"type": "object", "properties": {"a": True}}, {"a": 1}, None),
    ("open_object_warns", {"type": "object", "properties": {"a": {"type": "integer"}}}, {"a": 1}, "W1_OPEN_OBJECT"),
]


def _object_runner(self, row):
    label, schema, document, code = row
    got = schema_codes(schema, document)
    if code is None:
        self.assertEqual(schema_errors(schema, document), [], label)
    else:
        self.assertIn(code, got, label)


add_table(SchemaObjectTests, "object", OBJECT_TABLE, _object_runner)


class SchemaArrayTests(SchemaCase):
    pass


ARRAY_TABLE = [
    ("items_ok", {"type": "array", "items": {"type": "integer"}}, [1, 2], None),
    ("items_bad", {"type": "array", "items": {"type": "integer"}}, [1, "2"], "OG101"),
    ("prefix_items", {"prefixItems": [{"type": "integer"}, {"type": "string"}], "items": {"type": "boolean"}},
     [1, "a", True], None),
    ("prefix_items_bad", {"prefixItems": [{"type": "integer"}]}, ["a"], "OG101"),
    ("min_items", {"minItems": 2}, [1], "OG113"),
    ("max_items", {"maxItems": 1}, [1, 2], "OG114"),
    ("unique_true_vs_1", {"uniqueItems": True}, [1, True], None),
    ("unique_deep_object", {"uniqueItems": True}, [{"a": 1}, {"a": 1}], "OG115"),
    ("unique_1_vs_1_0", {"uniqueItems": True}, [1, Decimal("1.0")], "OG115"),
    ("contains_ok", {"contains": {"type": "integer"}}, ["a", 1], None),
    ("contains_bad", {"contains": {"type": "integer"}}, ["a"], "OG116"),
    ("contains_min_2", {"contains": {"type": "integer"}, "minContains": 2}, [1, 2], None),
    ("items_false", {"items": False}, [1], "OG127"),
]


def _array_runner(self, row):
    label, schema, document, code = row
    got = schema_codes(schema, document)
    if code is None:
        self.assertEqual(schema_errors(schema, document), [], label)
    else:
        self.assertIn(code, got, label)


add_table(SchemaArrayTests, "array", ARRAY_TABLE, _array_runner)


class SchemaRefCombinatorTests(SchemaCase):
    def test_defs_ref(self):
        schema = {"$defs": {"A": {"type": "integer"}}, "$ref": "#/$defs/A"}
        self.assertEqual(schema_errors(schema, 1), [])
        self.assertIn("OG101", schema_codes(schema, "x"))

    def test_nested_ref(self):
        schema = {
            "$defs": {"A": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}},
                      "B": {"type": "integer"}},
            "$ref": "#/$defs/A",
        }
        self.assertEqual(schema_errors(schema, {"b": 1}), [])
        self.assertIn("OG101", schema_codes(schema, {"b": "x"}))

    def test_circular_ref_terminates(self):
        schema = {"$defs": {"node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/node"}}}},
                  "$ref": "#/$defs/node"}
        document = {"child": {"child": {}}}
        self.assertEqual(schema_errors(schema, document), [])

    def test_missing_ref(self):
        self.assertIn("OG122", schema_codes({"$ref": "#/$defs/none"}, 1))

    def test_all_of(self):
        schema = {"allOf": [{"type": "integer"}, {"minimum": 0}]}
        self.assertEqual(schema_errors(schema, 1), [])
        self.assertIn("OG109", schema_codes(schema, -1))

    def test_any_of(self):
        schema = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        self.assertEqual(schema_errors(schema, "x"), [])
        self.assertIn("OG121", schema_codes(schema, True))

    def test_one_of_exactly_one(self):
        schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
        self.assertIn("OG121", schema_codes(schema, 1))
        self.assertIn("OG121", schema_codes(schema, True))

    def test_not(self):
        self.assertIn("OG121", schema_codes({"not": {"type": "integer"}}, 1))
        self.assertEqual(schema_errors({"not": {"type": "integer"}}, "x"), [])

    def test_if_then_else(self):
        schema = {"if": {"properties": {"kind": {"const": "a"}}}, "then": {"required": ["x"]},
                  "else": {"required": ["y"]}}
        self.assertIn("OG102", schema_codes(schema, {"kind": "a"}))
        self.assertEqual(schema_errors(schema, {"kind": "a", "x": 1}), [])

    def test_ref_siblings_applied(self):
        schema = {"$defs": {"A": {"type": "integer"}}, "$ref": "#/$defs/A", "minimum": 5}
        self.assertIn("OG109", schema_codes(schema, 1))

    def test_depth_budget_terminates(self):
        schema = {"type": "object"}
        document = {}
        for _ in range(80):
            schema = {"type": "object", "properties": {"v": schema}}
            document = {"v": document}
        got = schema_codes(schema, document)
        self.assertTrue(got, "예산 초과 또는 오류가 보고되어야 합니다")


class SchemaUnsupportedTests(SchemaCase):
    def test_unknown_keyword_blocks(self):
        self.assertIn("OG140", schema_codes({"type": "object", "unevaluatedProperties": False}, {}))

    def test_lenient_downgrades(self):
        got = schema_codes({"type": "object", "unevaluatedProperties": False}, {}, lenient=True)
        self.assertIn("W1_UNKNOWN_KEYWORD", got)
        self.assertNotIn("OG140", got)

    def test_dynamic_ref(self):
        self.assertIn("OG140", schema_codes({"$dynamicRef": "#x"}, 1))

    def test_external_ref(self):
        self.assertIn("OG141", schema_codes({"$ref": "https://example.com/s.json"}, 1))

    def test_draft04_tuple_items(self):
        self.assertIn("OG140", schema_codes({"items": [{"type": "integer"}]}, [1]))
        self.assertEqual(schema_errors({"items": [{"type": "integer"}]}, [1], legacy_tuple_items=True), [])

    def test_vacuous_schema(self):
        self.assertIn("W1_VACUOUS_SCHEMA", schema_codes({}, {}))

    def test_unknown_schema_version(self):
        self.assertIn("OG408", schema_codes({"$schema": "draft-99", "type": "integer"}, 1))

    def test_root_boolean(self):
        self.assertIn("OG143", schema_codes(True, 1))

    def test_annotation_keywords_do_not_block(self):
        schema = {
            "$schema": "draft-07", "title": "t", "description": "d", "default": 1,
            "examples": [1], "deprecated": False, "readOnly": True, "$id": "x",
            "type": "integer",
        }
        self.assertNotIn("OG140", schema_codes(schema, 1))

    def test_nullable_needs_compat(self):
        self.assertIn("OG140", schema_codes({"type": "string", "nullable": True}, None))
        self.assertEqual(schema_errors({"type": "string", "nullable": True}, None, compat="openapi"), [])

    def test_openapi_meta_with_compat(self):
        schema = {"type": "string", "example": "x", "externalDocs": {"url": "u"}, "discriminator": {"propertyName": "k"}}
        self.assertNotIn("OG140", schema_codes(schema, "x", compat="openapi"))

    def test_x_og_allowed(self):
        schema = {"type": "string", "x-og": {"kind": "date"}}
        self.assertEqual(schema_errors(schema, "2026-12-05"), [])

    def test_x_og_bad_kind(self):
        self.assertIn("OG141", schema_codes({"type": "string", "x-og": {"kind": "bogus"}}, "x"))

    def test_open_object_lint(self):
        got = schema_codes({"type": "object", "properties": {"a": {"type": "integer"}}}, {"a": 1})
        self.assertIn("W1_OPEN_OBJECT", got)

    def test_no_open_object_with_additional(self):
        got = schema_codes({"type": "object", "properties": {"a": {}}, "additionalProperties": False}, {"a": 1})
        self.assertNotIn("W1_OPEN_OBJECT", got)


class SchemaInvalidSchemaTests(SchemaCase):
    """B16/A1 — keyword value type errors must be OG141, never silent."""

    def test_type_typo(self):
        self.assertIn("OG141", schema_codes({"type": "strng"}, "x"))

    def test_minimum_string(self):
        self.assertIn("OG141", schema_codes({"minimum": "0"}, 1))

    def test_required_string(self):
        self.assertIn("OG141", schema_codes({"required": "a"}, {}))

    def test_enum_not_list(self):
        self.assertIn("OG141", schema_codes({"enum": "a"}, "a"))

    def test_pattern_number(self):
        self.assertIn("OG141", schema_codes({"pattern": 123}, "a"))

    def test_broken_regex(self):
        self.assertIn("OG141", schema_codes({"pattern": "("}, "a"))

    def test_unicode_property_rejected(self):
        self.assertIn("OG141", schema_codes({"pattern": "^\\p{L}+$"}, "가"))

    def test_empty_enum(self):
        self.assertIn("OG141", schema_codes({"enum": []}, "a"))

    def test_multiple_of_zero(self):
        self.assertIn("OG141", schema_codes({"multipleOf": 0}, 1))

    def test_items_string(self):
        self.assertIn("OG141", schema_codes({"items": "x"}, [1]))

    def test_dependent_required_bad(self):
        self.assertIn("OG141", schema_codes({"dependentRequired": {"a": "b"}}, {}))

    def test_schema_not_object(self):
        self.assertIn("OG141", schema_codes({"properties": {"a": "x"}}, {"a": 1}))


class SchemaEnumTests(SchemaCase):
    def test_bool_not_in_int_enum(self):
        self.assertIn("OG104", schema_codes({"enum": [0, 1]}, True))

    def test_string_one_not_int(self):
        self.assertIn("OG104", schema_codes({"enum": ["1"]}, 1))

    def test_dict_enum(self):
        self.assertEqual(schema_errors({"enum": [{"a": 1}]}, {"a": 1}), [])

    def test_list_enum(self):
        self.assertEqual(schema_errors({"enum": [[1, 2]]}, [1, 2]), [])

    def test_empty_list_not_empty_dict(self):
        self.assertIn("OG104", schema_codes({"enum": [[]]}, {}))

    def test_int_equals_decimal(self):
        self.assertEqual(schema_errors({"enum": [1]}, Decimal("1.0")), [])


# Ensure the dynamically generated classes are picked up even though they hold no
# statically written methods beyond the tables above.
SchemaTypeTests.__module__ = __name__
SchemaStringNumberTests.__module__ = __name__
SchemaObjectTests.__module__ = __name__
SchemaArrayTests.__module__ = __name__


if __name__ == "__main__":
    unittest.main()
