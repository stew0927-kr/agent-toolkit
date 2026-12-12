import os
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cc_fire_bridge import text
from cc_fire_bridge.errors import CfbError


class TextTests(unittest.TestCase):
    def test_tx01_normalize_eol_and_trailing(self):
        self.assertEqual(text.normalize_text("a\r\nb\rc\r\n"), "a\nb\nc\n")

    def test_tx02_bom_stripped(self):
        self.assertEqual(text.normalize_text("\ufeffa\n"), "a\n")

    def test_tx03_nfd_nfc(self):
        nfd = unicodedata.normalize("NFD", "한글")
        self.assertEqual(text.normalize_text(nfd),
                         unicodedata.normalize("NFC", "한글") + "\n")

    def test_tx04_strip_line_end_spaces(self):
        self.assertEqual(text.normalize_text("a  \t\nb\t \n"), "a\nb\n")

    def test_tx05_collapse_blank_lines(self):
        self.assertEqual(text.normalize_text("a\n\n\n\n\n\nb\n"), "a\n\n\nb\n")

    def test_tx06_detect_eol(self):
        self.assertEqual(text.detect_eol("a\nb\n"), "lf")
        self.assertEqual(text.detect_eol("a\r\nb\r\n"), "crlf")
        self.assertEqual(text.detect_eol("a\r\nb\n"), "mixed")

    def test_tx07_remove_c0_del(self):
        cleaned, count = text.sanitize_controls("a\x00b\x07c\x7fd")
        self.assertEqual(cleaned, "abcd")
        self.assertEqual(count, 3)

    def test_tx08_remove_bidi_zero_width(self):
        cleaned, count = text.sanitize_controls("\u200b\u202eX\ufeffY")
        self.assertEqual(cleaned, "XY")
        self.assertEqual(count, 3)

    def test_tx09_osc52(self):
        cleaned, count = text.neutralize_escapes("\x1b]52;c;xyz\x07hi")
        self.assertEqual(cleaned, "[OSC52]hi")
        self.assertEqual(count, 1)

    def test_tx10_csi(self):
        cleaned, count = text.neutralize_escapes("\x1b[31mX\x1b[0m")
        self.assertEqual(cleaned, "[ESC]X[ESC]")
        self.assertEqual(count, 2)

    def test_tx11_dcs_apc(self):
        cleaned, count = text.neutralize_escapes("\x1bP1;2q\x1b\\A\x1b_Gx\x1b\\B")
        self.assertEqual(cleaned, "[ESC-SEQ]A[ESC-SEQ]B")
        self.assertEqual(count, 2)

    def test_tx12_openai_key(self):
        redacted, count = text.redact("key sk-" + "a" * 20, text.SECRET_PATTERNS)
        self.assertIn("[REDACTED:openai_key]", redacted)
        self.assertEqual(count, 1)

    def test_tx13_bearer(self):
        redacted, _ = text.redact("Authorization: Bearer ABCDEFGHIJKLMN",
                                  text.SECRET_PATTERNS)
        self.assertIn("[REDACTED:bearer]", redacted)

    def test_tx14_env_value(self):
        redacted, count = text.redact_env("x=SECRETVALUE9 y", ["SECRETVALUE9"])
        self.assertEqual(redacted, "x=[REDACTED:env] y")
        self.assertEqual(count, 1)

    def test_tx15_env_too_short(self):
        _redacted, count = text.redact_env("abcdefg", ["abcdefg"])
        self.assertEqual(count, 0)

    def test_tx16_assert_redacted_secret(self):
        value = "sk-" + "b" * 24
        with self.assertRaises(CfbError) as ctx:
            text.assert_redacted({"x": value})
        self.assertEqual(ctx.exception.code, "CFB-X013")
        self.assertNotIn(value, ctx.exception.message)

    def test_tx17_assert_redacted_clean(self):
        text.assert_redacted({"a": "hello", "b": [1, 2]})

    def test_tx18_canonical_json(self):
        self.assertEqual(text.canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_tx19_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.txt"
            text.atomic_write_text(path, "one")
            text.atomic_write_text(path, "two")
            self.assertEqual(path.read_text(encoding="utf-8"), "two")
            leftovers = [p.name for p in Path(tmp).iterdir() if p.name.startswith(".tmp-")]
            self.assertEqual(leftovers, [])

    def test_tx20_read_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.txt"
            path.write_text("0123456789", encoding="utf-8")
            value, truncated = text.read_text_limited(path, max_bytes=5)
            self.assertEqual(value, "01234")
            self.assertTrue(truncated)

    def test_tx21_underscore_boundary(self):
        redacted, count = text.redact(
            "a?access_token=ZZZZZZZZZZ and MY_SECRET_TOKEN=QQQQQQQQ",
            text.SECRET_PATTERNS)
        self.assertEqual(count, 2, redacted)
        self.assertNotIn("ZZZZZZZZZZ", redacted)
        self.assertNotIn("QQQQQQQQ", redacted)

    def test_tx22_anthropic_before_openai(self):
        redacted, _ = text.redact("ANTHROPIC_API_KEY=sk-ant-" + "c" * 24,
                                  text.SECRET_PATTERNS)
        self.assertIn("[REDACTED:anthropic_key]", redacted)

    def test_tx23_sanitize_url(self):
        self.assertEqual(text.sanitize_url("https://h/p?token=x#f"), ("https://h/p", True))
        self.assertEqual(text.sanitize_url("http://h/p"), ("", True))
        self.assertEqual(text.sanitize_url("https://h/p"), ("https://h/p", False))


if __name__ == "__main__":
    unittest.main()
