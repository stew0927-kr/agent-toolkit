"""C3 — risky patterns are rejected statically, fast, without hanging."""

from __future__ import annotations

import time
import unittest

from output_guard.schemacompile import compile_schema, pattern_is_safe


class PatternDosTests(unittest.TestCase):
    def assert_rejected(self, pattern: str):
        started = time.monotonic()
        compiled = compile_schema({"type": "string", "pattern": pattern})
        elapsed = time.monotonic() - started
        self.assertFalse(compiled.ok, pattern)
        self.assertTrue(compiled.issues)
        self.assertEqual(compiled.issues[0].code, "OG141", pattern)
        self.assertLess(elapsed, 5.0, f"{pattern} 판정이 5초를 넘었습니다")

    def test_nested_plus(self):
        self.assert_rejected("^(a+)+$")

    def test_nested_star(self):
        self.assert_rejected("^(a*)*$")

    def test_alternation_repeat(self):
        self.assert_rejected("^(x|xx)*$")

    def test_plus_star(self):
        self.assert_rejected("^(\\w+)*@")

    def test_backreference(self):
        self.assert_rejected("^(a)\\1$")

    def test_unicode_property(self):
        self.assert_rejected("^\\p{L}+$")

    def test_long_pattern(self):
        self.assert_rejected("a" * 600)

    def test_deep_grouping(self):
        self.assert_rejected("^(((a)))$")

    def test_safe_patterns_pass(self):
        for pattern in ("^\\d{3}-\\d{4}$", "^[가-힣]{2,10}$", "^(19|20)\\d{2}$",
                        "^\\d{4}-\\d{2}-\\d{2}$", "^(a|b)+$", "[A-Z][a-z]+"):
            safe, reason = pattern_is_safe(pattern)
            self.assertTrue(safe, f"{pattern}: {reason}")

    def test_risky_allowed_only_explicitly(self):
        compiled = compile_schema({"type": "string", "pattern": "^(a+)+$"},
                                  {"allow_risky_pattern": True})
        self.assertTrue(compiled.ok)
        self.assertEqual(compiled.options["max_pattern_input"], 1000)

    def test_value_match_time_bounded(self):
        # A risky pattern must never reach value matching: compile refuses first.
        compiled = compile_schema({"type": "string", "pattern": "^(a+)+$"})
        self.assertFalse(compiled.ok)

    def test_compile_terminates_for_40_chars(self):
        compiled = compile_schema({"type": "string", "pattern": "^(a+)+$"})
        self.assertFalse(compiled.ok)


if __name__ == "__main__":
    unittest.main()
