import time
import unittest
import warnings

from merge_gate.globmatch import GlobError, match_any, matches, normalize_path, translate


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

    def test_invalid_character_class_is_a_value_error_not_a_regex_error(self):
        # A typo in merge-gate.json used to escape as re.error and kill the CLI
        # with a traceback (no verdict at all). It must surface as a plain
        # ValueError so config loading can report exit 2.
        for bad in ("[z-a]", "secrets/[z-a]", "*[9-1]*"):
            with self.assertRaises(GlobError):
                translate(bad)
        self.assertTrue(issubclass(GlobError, ValueError))

    def test_bracket_literal_class_is_supported_and_quiet(self):
        # `[[]` is how a glob spells a literal "[". Passed straight into a regex
        # class it becomes a nested set: Python warns (FutureWarning, to become
        # an error) on every compile, so the gate printed warnings to stderr on
        # every run for such a config.
        with warnings.catch_warnings():
            warnings.simplefilter("error", FutureWarning)
            self.assertTrue(matches("a[b.py", "*[[]*"))
            self.assertFalse(matches("ab.py", "*[[]*"))
            self.assertTrue(matches("[]", "[[]]"))  # `[[]` = 리터럴 "["

    def test_regex_set_operators_are_rejected_not_translated(self):
        # `[a&&b]`·`[a~~b]`·`[a||b]` are regex set operations, not glob classes.
        # Treating them as literal sets would silently match the wrong files.
        for bad in ("[a&&b]", "[a~~b]", "[a||b]"):
            with self.subTest(pattern=bad):
                with self.assertRaises(GlobError):
                    translate(bad)

    def test_repeated_double_star_is_collapsed(self):
        # `**/**/x` and `**/x` are the same language. Keeping both tokens made
        # matching exponential in the number of `**` (backtracking explosion).
        self.assertEqual(translate("**/**/x").pattern, translate("**/x").pattern)
        self.assertEqual(translate("**/**").pattern, translate("**").pattern)
        self.assertEqual(translate("a**/**/b").pattern, translate("a**/b").pattern)
        # the collapsed form still matches exactly what the glob means
        self.assertTrue(matches("src/a/b/c.py", "src/**/**/**/*.py"))
        self.assertFalse(matches("src/a/b/c.txt", "src/**/**/**/*.py"))

    def test_double_star_heavy_pattern_is_not_exponential(self):
        # 14 `**/` used to take longer than the heat death of the run (measured
        # >60s on a 159-char path). The collapsed translation is ~1ms.
        path = "/".join(["a"] * 80)
        started = time.monotonic()
        self.assertFalse(matches(path, "**/" * 14 + "x"))
        self.assertLess(time.monotonic() - started, 2.0)


        # `[]]`, `[!]` and an unclosed `[` are what people type by mistake; they
        # must degrade to something that compiles and matches nothing surprising.
        for quiet in ("[]]", "[!]", "a[b"):
            self.assertIsNotNone(translate(quiet))
        self.assertTrue(matches("]", "[]]"))
        self.assertFalse(matches("x", "[!]"))
