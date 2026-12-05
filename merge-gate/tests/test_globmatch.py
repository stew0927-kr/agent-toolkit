import unittest

from merge_gate.globmatch import match_any, matches, normalize_path, translate


class GlobMatchTests(unittest.TestCase):
    def test_star_does_not_cross_slash(self):
        self.assertTrue(matches("app.py", "*.py"))
        self.assertFalse(matches("src/app.py", "*.py"))

    def test_double_star_matches_zero_or_more_dirs(self):
        self.assertTrue(matches("app.py", "**/*.py"))
        self.assertTrue(matches("src/app.py", "**/*.py"))
        self.assertTrue(matches("src/deep/app.py", "**/*.py"))

    def test_double_star_suffix(self):
        self.assertTrue(matches("src/a.py", "src/**"))
        self.assertTrue(matches("src/deep/a.py", "src/**"))
        self.assertFalse(matches("tests/a.py", "src/**"))

    def test_trailing_slash_matches_children(self):
        self.assertTrue(matches("docs/guide/a.md", "docs/"))
        self.assertTrue(matches("docs/a.md", "docs/"))
        self.assertFalse(matches("docsx/a.md", "docs/"))

    def test_double_star_all(self):
        self.assertTrue(matches("anything/at/all.txt", "**"))

    def test_question_and_class(self):
        self.assertTrue(matches("a1.txt", "a?.txt"))
        self.assertFalse(matches("a12.txt", "a?.txt"))
        self.assertTrue(matches("ab.txt", "a[ab].txt"))
        self.assertFalse(matches("ac.txt", "a[ab].txt"))

    def test_exact_path(self):
        self.assertTrue(matches("DONE.md", "DONE.md"))
        self.assertFalse(matches("DONE.md", "DONE.MD"))

    def test_active_env_nested(self):
        self.assertTrue(matches(".env", "**/.env"))
        self.assertTrue(matches("config/.env", "**/.env"))

    def test_normalize_backslash_and_dot(self):
        self.assertEqual(normalize_path(".\\src\\a.py"), "src/a.py")
        self.assertEqual(normalize_path("./src//a.py"), "src/a.py")

    def test_match_any_returns_pattern(self):
        self.assertEqual(match_any("src/a.py", ["tests/**", "src/**"]), "src/**")
        self.assertIsNone(match_any("other/a.py", ["tests/**", "src/**"]))

    def test_translate_handles_unclosed_class(self):
        self.assertIsNotNone(translate("a[b"))

    def test_deep_star_in_middle(self):
        self.assertTrue(matches("src/a/b.py", "src/**/b.py"))
        self.assertTrue(matches("src/b.py", "src/**/b.py"))
