import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cc_fire_bridge import tomlsubset
from cc_fire_bridge.errors import CfbError


def parse_ok(text):
    return tomlsubset.parse(text).data


def parse_err(text):
    try:
        tomlsubset.parse(text)
    except CfbError as exc:
        return exc
    raise AssertionError(f"실패해야 합니다: {text!r}")


class TomlsubsetTests(unittest.TestCase):
    def test_tm01_tables_and_keys(self):
        data = parse_ok('a = 1\n[b]\nc = "x"\nd = true\n')
        self.assertEqual(data, {"a": 1, "b": {"c": "x", "d": True}})

    def test_tm02_hash_inside_string(self):
        self.assertEqual(parse_ok('a = "x#y"'), {"a": "x#y"})

    def test_tm03_comment_after_value(self):
        self.assertEqual(parse_ok('a = "x" # comment'), {"a": "x"})

    def test_tm04_duplicate_table(self):
        exc = parse_err("[a]\nx = 1\n[a]\ny = 2\n")
        self.assertEqual(exc.code, "CFB-E102")

    def test_tm05_child_then_parent(self):
        self.assertEqual(parse_ok("[a.b]\nx = 1\n[a]\ny = 2\n"),
                         {"a": {"b": {"x": 1}, "y": 2}})

    def test_tm06_duplicate_key_line(self):
        exc = parse_err("[a]\nx = 1\nx = 2\n")
        self.assertEqual(exc.code, "CFB-E102")
        self.assertIn("줄 3", exc.message)

    def test_tm07_dotted_key(self):
        self.assertEqual(parse_err("a.b = 1").code, "CFB-E102")

    def test_tm08_float(self):
        self.assertEqual(parse_err("a = 1.5").code, "CFB-E102")

    def test_tm09_date(self):
        self.assertEqual(parse_err("a = 2026-12-12").code, "CFB-E102")

    def test_tm10_literal_string(self):
        self.assertEqual(parse_ok("a = 'C:\\x'"), {"a": "C:\\x"})

    def test_tm11_triple_quote(self):
        self.assertEqual(parse_err('a = """x"""').code, "CFB-E102")

    def test_tm12_trailing_comma(self):
        self.assertEqual(parse_ok("a = [1, 2,]"), {"a": [1, 2]})

    def test_tm13_empty_array(self):
        self.assertEqual(parse_ok("a = []"), {"a": []})

    def test_tm14_mixed_array(self):
        self.assertEqual(parse_err('a = ["x", 1]').code, "CFB-E102")

    def test_tm15_bad_boolean(self):
        self.assertEqual(parse_err("a = truee").code, "CFB-E102")

    def test_tm16_negative_zero(self):
        self.assertEqual(parse_ok("a = -0"), {"a": 0})

    def test_tm17_int_overflow(self):
        self.assertEqual(parse_err("a = 9223372036854775808").code, "CFB-E102")

    def test_tm18_korean_bare_key(self):
        self.assertEqual(parse_err('한글키 = "값"').code, "CFB-E102")

    def test_tm19_quoted_key(self):
        self.assertEqual(parse_ok('"한글키" = 1'), {"한글키": 1})

    def test_tm20_line_continuation(self):
        self.assertEqual(parse_err('a = "x" \\').code, "CFB-E102")

    def test_tm21_empty_and_comment_only(self):
        self.assertEqual(parse_ok(""), {})
        self.assertEqual(parse_ok("# only\n\n"), {})

    def test_tm22_bom_crlf(self):
        doc = tomlsubset.parse_bytes(b"\xef\xbb\xbfa = 1\r\nb = 2\r\n")
        self.assertEqual(doc.data, {"a": 1, "b": 2})

    def test_tm23_too_large(self):
        raw = b"a = 1\n" + b"# " + b"x" * 60 + b"\n"
        raw = raw * 2000
        with self.assertRaises(CfbError) as ctx:
            tomlsubset.parse_bytes(raw)
        self.assertEqual(ctx.exception.code, "CFB-E102")

    def test_tm24_surrogate(self):
        self.assertEqual(parse_err('a = "\\uD800"').code, "CFB-E102")

    def test_tm25_underscore_and_leading_zero(self):
        for source in ("a = 1_", "a = 1__2", "a = 007"):
            self.assertEqual(parse_err(source).code, "CFB-E102", source)

    def test_tm26_quoted_header_with_dot(self):
        self.assertEqual(parse_ok('["a.b"]\nx = 1'), {"a.b": {"x": 1}})

    def test_tm27_unicode_range_and_control(self):
        self.assertEqual(parse_err('a = "\\U00110000"').code, "CFB-E102")
        self.assertEqual(parse_err('a = "x\x01y"').code, "CFB-E102")


if __name__ == "__main__":
    unittest.main()
