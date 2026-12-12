"""text.py — 정규화·새니타이즈·해시·원자성 (§15.7)."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

import support
from duet_skill_sync import text as t


class TextTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def test_tx01_crlf(self):
        self.assertEqual(t.normalize_text("a\r\nb\rc"), "a\nb\nc\n")

    def test_tx02_bom(self):
        text, enc, had = t.decode_bytes(b"\xef\xbb\xbf# t\n")
        self.assertTrue(had)
        self.assertEqual(enc, "utf-8-sig")
        self.assertEqual(text, "# t\n")
        self.assertNotIn("\ufeff", t.normalize_text("\ufeff# t"))

    def test_tx03_nfc(self):
        nfd = "한글".encode("utf-8").decode("utf-8")
        import unicodedata
        decomposed = unicodedata.normalize("NFD", nfd)
        self.assertEqual(t.normalize_text(decomposed), t.normalize_text(nfd))

    def test_tx04_trailing_spaces(self):
        self.assertEqual(t.normalize_text("a   \nb\t\n"), "a\nb\n")

    def test_tx05_blank_collapse(self):
        self.assertEqual(t.normalize_text("a\n\n\n\n\nb"), "a\n\n\nb\n")
        self.assertEqual(t.normalize_text("\n\n a \n\n"), " a\n")

    def test_tx06_eol(self):
        self.assertEqual(t.detect_eol("a\nb\n"), "lf")
        self.assertEqual(t.detect_eol("a\r\nb\r\n"), "crlf")
        self.assertEqual(t.detect_eol("a\r\nb\n"), "mixed")
        self.assertEqual(t.detect_eol("a\rb"), "crlf")

    def test_tx07_controls(self):
        out, n = t.strip_controls("a\x07b\x1bc")
        self.assertEqual(n, 2)
        self.assertIn("\\u0007", out)
        self.assertIn("\\u001b", out)

    def test_tx08_idempotent(self):
        raw = "`x` | y\x07\u2028 z  w" * 30
        once = t.sanitize_preview(raw)
        self.assertEqual(once, t.sanitize_preview(once))

    def test_tx09_max_120(self):
        out = t.sanitize_preview("가" * 400)
        self.assertLessEqual(len(out), 120)
        self.assertTrue(out.endswith("…"))

    def test_tx10_pipe(self):
        out = t.sanitize_preview("a|b")
        self.assertEqual(out, "a\\|b")
        self.assertEqual(t.sanitize_preview(out), "a\\|b")

    def test_tx11_backtick(self):
        self.assertNotIn("`", t.sanitize_preview("a`b"))

    def test_tx12_redaction_count(self):
        out, n = t.redact_secrets("a sk-" + "b" * 20 + " c sk-" + "d" * 20,
                                  (("api_key", r"sk-[A-Za-z0-9]{16,}"),))
        self.assertEqual(n, 2)
        self.assertIn("[redacted:api_key]", out)
        self.assertNotIn("sk-", out)

    def test_tx13_tokens(self):
        self.assertEqual(t.estimate_tokens("가나다"), 3)
        self.assertEqual(t.estimate_tokens("abcd"), 1)
        self.assertEqual(t.estimate_tokens("abcdefgh"), 2)
        self.assertEqual(t.estimate_tokens(""), 0)

    def test_tx14_hash_order(self):
        a = t.hash_sources([("a", "1"), ("b", "2")])
        b = t.hash_sources([("b", "2"), ("a", "1")])
        self.assertEqual(a, b)
        self.assertNotEqual(a, t.hash_sources([("a", "1")]))

    def test_tx15_atomic_preserve(self):
        root = support.temp_root()
        target = root / "keep.txt"
        target.write_text("original", encoding="utf-8")
        with self.assertRaises(Exception):
            t.atomic_write_text(root, "x")  # 디렉터리에 쓰기
        self.assertEqual(target.read_text(encoding="utf-8"), "original")

    def test_tx16_cell(self):
        self.assertEqual(t.escape_cell("a|b\nc"), "a\\|b c")

    def test_tx17_line_separators(self):
        out = t.sanitize_preview("a\u2028b\u2029c")
        self.assertNotIn("\u2028", out)
        self.assertNotIn("\u2029", out)
        self.assertEqual(out, "a b c")


if __name__ == "__main__":
    unittest.main()
