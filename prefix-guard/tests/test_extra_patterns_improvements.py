"""prefix-guard 개선 회귀 테스트.

- 사용자 정규식(`--rules-file`)은 한 번만 컴파일된다(메시지·레코드마다 재컴파일 제거).
- 규칙 수·정규식 길이에 상한이 생겼다(한 파일로 스캔 비용을 통제 불가능하게 만들지 못한다).
- ReDoS 노출면 64 KiB 슬라이스는 그대로다.
"""

from __future__ import annotations

import unittest

from prefix_guard.lint import (MAX_EXTRA_PATTERN_CHARS, MAX_EXTRA_PATTERNS,
                               _compiled_extra, compile_extra_patterns, scan_patterns)
from prefix_guard.errors import UsageError


class ExtraPatternTests(unittest.TestCase):
    def test_valid_specs_compile(self):
        patterns = compile_extra_patterns([{"id": "X1", "regex": r"요청\s*\d+", "weight": "high"}])
        self.assertEqual(patterns, (("X1", r"요청\s*\d+", "high"),))

    def test_invalid_regex_is_usage_error(self):
        with self.assertRaises(UsageError):
            compile_extra_patterns([{"id": "X1", "regex": "(", "weight": "high"}])

    def test_missing_id_or_regex_is_usage_error(self):
        with self.assertRaises(UsageError):
            compile_extra_patterns([{"regex": "x"}])
        with self.assertRaises(UsageError):
            compile_extra_patterns([{"id": "X1"}])

    def test_pattern_count_is_capped(self):
        specs = [{"id": "X%d" % i, "regex": "x%d" % i} for i in range(MAX_EXTRA_PATTERNS + 1)]
        with self.assertRaises(UsageError) as ctx:
            compile_extra_patterns(specs)
        self.assertIn("너무 많습니다", str(ctx.exception.message))

    def test_pattern_length_is_capped(self):
        specs = [{"id": "X1", "regex": "a" * (MAX_EXTRA_PATTERN_CHARS + 1)}]
        with self.assertRaises(UsageError) as ctx:
            compile_extra_patterns(specs)
        self.assertIn("너무 깁니다", str(ctx.exception.message))

    def test_patterns_are_compiled_once(self):
        _compiled_extra.cache_clear()
        extra = (("X1", r"요청\s*\d+", "high"),)
        scan_patterns("요청 1번", extra)
        scan_patterns("요청 2번", extra)
        info = _compiled_extra.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertEqual(info.hits, 1)

    def test_user_pattern_matches_and_reports_position(self):
        found = scan_patterns("앞 요청 7번 뒤", (("X1", r"요청\s*7", "high"),))
        by_id = {pid: pos for pid, pos, _w in found}
        self.assertIn("X1", by_id)
        self.assertEqual(by_id["X1"], 2)

    def test_user_pattern_is_limited_to_64k(self):
        pad = "a" * 70_000
        found = scan_patterns(pad + "요청 9", (("X1", r"요청\s*9", "high"),))
        self.assertNotIn("X1", {pid for pid, _pos, _w in found})

    def test_broken_cached_regex_is_skipped(self):
        _compiled_extra.cache_clear()
        found = scan_patterns("요청 1", (("BAD", "(", "high"),))
        self.assertNotIn("BAD", {pid for pid, _pos, _w in found})


if __name__ == "__main__":
    unittest.main()
