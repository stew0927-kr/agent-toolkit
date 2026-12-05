"""P2 — strict JSON IO (PLAN §11.1 test_jsonio, §18.15 B1/B4/B15)."""

import os
import tempfile
import unittest
from decimal import Decimal

from output_guard import jsonio
from output_guard.errors import OutputGuardError


class JsonioTests(unittest.TestCase):
    def test_duplicate_key_rejected(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict('{"amount": 1, "amount": 2}')
        self.assertEqual(ctx.exception.code, "OG126")

    def test_nan_rejected(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict('{"a": NaN}')
        self.assertEqual(ctx.exception.code, "OG402")

    def test_infinity_rejected(self):
        for literal in ("Infinity", "-Infinity"):
            with self.assertRaises(OutputGuardError) as ctx:
                jsonio.loads_strict('{"a": %s}' % literal)
            self.assertEqual(ctx.exception.code, "OG402")

    def test_float_is_decimal(self):
        value = jsonio.loads_strict('{"a": 0.1, "b": 0.2}')
        self.assertIsInstance(value["a"], Decimal)
        self.assertEqual(value["a"] + value["b"], Decimal("0.3"))

    def test_integer_stays_int(self):
        self.assertIsInstance(jsonio.loads_strict('{"a": 1}')["a"], int)

    def test_bom_stripped(self):
        self.assertEqual(jsonio.loads_strict('\ufeff{"a": 1}'), {"a": 1})

    def test_empty_document(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict("   ")
        self.assertEqual(ctx.exception.code, "OG402")

    def test_broken_json(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict('{"a": ')
        self.assertEqual(ctx.exception.code, "OG402")

    def test_recursion_maps_to_og124(self):
        deep = "[" * 4000 + "1" + "]" * 4000
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict(deep)
        self.assertEqual(ctx.exception.code, "OG124")

    def test_depth_budget(self):
        deep = "[" * 250 + "1" + "]" * 250
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict(deep)
        self.assertEqual(ctx.exception.code, "OG124")

    def test_huge_exponent_rejected(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict('{"a": 1e400}')
        self.assertEqual(ctx.exception.code, "OG125")

    def test_size_limit(self):
        big = '{"a": "' + "x" * (jsonio.MAX_INPUT_BYTES + 10) + '"}'
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.loads_strict(big)
        self.assertEqual(ctx.exception.code, "OG406")

    def test_decode_cp949(self):
        text, used = jsonio.decode_bytes("금액 1,000원".encode("cp949"))
        self.assertEqual(text, "금액 1,000원")
        self.assertEqual(used, "cp949")

    def test_decode_utf8_sig(self):
        text, used = jsonio.decode_bytes("\ufeff금액".encode("utf-8"))
        self.assertEqual(text, "금액")
        self.assertEqual(used, "utf-8-sig")

    def test_decode_bad_bytes(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.decode_bytes(b"\xff\xfe\x00\x00")
        self.assertEqual(ctx.exception.code, "OG401")

    def test_missing_file(self):
        with self.assertRaises(OutputGuardError) as ctx:
            jsonio.load_json_file("/nonexistent/og.json")
        self.assertEqual(ctx.exception.code, "OG401")

    def test_file_roundtrip(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"a": 1000}')
            self.assertEqual(jsonio.load_json_file(path), {"a": 1000})
        finally:
            os.unlink(path)

    def test_dumps_decimal(self):
        text = jsonio.dumps({"a": Decimal("1000"), "b": Decimal("1.5")})
        self.assertIn("1000", text)
        self.assertIn("1.5", text)
        self.assertNotIn("NaN", text)

    def test_sha256(self):
        self.assertEqual(len(jsonio.sha256_text("abc")), 64)
        self.assertEqual(jsonio.sha256_text("abc"), jsonio.sha256_bytes(b"abc"))


if __name__ == "__main__":
    unittest.main()
