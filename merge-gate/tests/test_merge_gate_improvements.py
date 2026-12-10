"""merge-gate 개선 회귀 테스트.

- 훤크 안에서 내용이 `+++`/`---`로 시작하는 추가·삭제 줄을 파일 헤더로 오인하지 않는다.
- 설정의 잘못된 glob 문자 범위가 게이트를 예외로 죽이지 않는다.
"""

from __future__ import annotations

import unittest

from merge_gate.diff_guard import parse_unified_diff
from merge_gate.globmatch import match_any, matches


class HunkContentLooksLikeHeaderTests(unittest.TestCase):
    DIFF = b"""diff --git a/docs/guide.md b/docs/guide.md
index 1111111..2222222 100644
--- a/docs/guide.md
+++ b/docs/guide.md
@@ -1,3 +1,5 @@
 line1
+++ added text that starts with plus
+normal added
+--- added text that starts with dash
--- deleted text
 line3
diff --git a/src/app.py b/src/app.py
index 3333333..4444444 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,2 +1,2 @@
-old
+new
 keep
"""

    def test_file_path_is_not_rewritten_by_content(self) -> None:
        changes = parse_unified_diff(self.DIFF)
        self.assertEqual([c.path for c in changes], ["docs/guide.md", "src/app.py"])
        self.assertNotIn("added text that starts with plus", " ".join(c.path for c in changes))

    def test_counts_include_every_added_and_deleted_line(self) -> None:
        guide, app = parse_unified_diff(self.DIFF)
        self.assertEqual(guide.added, 3)
        self.assertEqual(guide.deleted, 1)
        self.assertEqual(app.added, 1)
        self.assertEqual(app.deleted, 1)

    def test_added_line_text_is_preserved(self) -> None:
        guide = parse_unified_diff(self.DIFF)[0]
        texts = [text for _, text in guide.added_lines]
        self.assertIn("++ added text that starts with plus", texts)
        self.assertIn("--- added text that starts with dash", texts)

    def test_secret_after_header_like_line_is_still_scanned(self) -> None:
        # +++ 로 시작하는 줄 뒤에 온 키도 같은 파일의 추가 줄로 남아야 스캔된다.
        diff = (
            b"diff --git a/src/config.py b/src/config.py\n"
            b"--- a/src/config.py\n"
            b"+++ b/src/config.py\n"
            b"@@ -1,1 +1,3 @@\n"
            b" x = 1\n"
            b"+++ not a header\n"
            b"+KEY = 'sk-1234567890abcdefghij'\n"
        )
        change = parse_unified_diff(diff)[0]
        self.assertEqual(change.path, "src/config.py")
        self.assertEqual(change.added, 2)

    def test_plain_patch_without_git_header_still_splits_files(self) -> None:
        diff = (
            b"--- a/one.py\n"
            b"+++ b/one.py\n"
            b"@@ -1,1 +1,1 @@\n"
            b"-a = 1\n"
            b"+a = 2\n"
            b"--- a/two.py\n"
            b"+++ b/two.py\n"
            b"@@ -1,1 +1,1 @@\n"
            b"-b = 1\n"
            b"+b = 2\n"
        )
        changes = parse_unified_diff(diff)
        self.assertEqual([c.path for c in changes], ["one.py", "two.py"])


class GlobPatternTests(unittest.TestCase):
    def test_bad_character_range_does_not_raise(self) -> None:
        self.assertFalse(matches("src/x.py", "[z-a].py"))
        self.assertIsNone(match_any("src/x.py", ["[z-a].py"]))

    def test_bad_pattern_does_not_hide_later_patterns(self) -> None:
        self.assertEqual(match_any("src/x.py", ["[z-a].py", "src/**"]), "src/**")

    def test_double_star_semantics_unchanged(self) -> None:
        self.assertTrue(matches("src/deep/x.py", "src/**"))
        self.assertTrue(matches("x.py", "**/*.py"))
        self.assertFalse(matches("src/deep/x.py", "*.py"))


if __name__ == "__main__":
    unittest.main()
