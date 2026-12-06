"""globs.py 테스트 — Windows 경로, `**`, 중괄호, 앵커."""

from __future__ import annotations

import unittest

from agent_hooks.globs import any_match, match_glob, normalize_path


class NormalizeCase(unittest.TestCase):
    def test_windows_backslashes(self):
        # 구분자 변환만 보는 테스트다. Windows 기본값은 대소문자도 접지만(casefold)
        # 그건 test_windows_casefold가 따로 본다.
        self.assertEqual(
            normalize_path(r"C:\work\proj\src\app.py", casefold=False),
            "C:/work/proj/src/app.py",
        )

    def test_windows_dotdot(self):
        self.assertEqual(
            normalize_path(r"C:\work\proj\..\proj\.\a.py", casefold=False),
            "C:/work/proj/a.py",
        )

    def test_windows_casefold(self):
        self.assertEqual(normalize_path(r"C:\Work\App.PY", casefold=True), "c:/work/app.py")

    def test_windows_no_casefold_by_default_on_posix(self):
        if __import__("os").name != "nt":
            self.assertEqual(normalize_path(r"C:\Work\App.PY"), "C:/Work/App.PY")

    def test_relative_with_cwd(self):
        self.assertEqual(normalize_path("src/app.py", cwd="/work/proj"), "/work/proj/src/app.py")

    def test_relative_dotdot(self):
        self.assertEqual(normalize_path("../other/a.py", cwd="/work/proj/src"), "/work/proj/other/a.py")

    def test_posix_absolute(self):
        self.assertEqual(normalize_path("/a//b/./c/../d"), "/a/b/d")

    def test_tilde_expands(self):
        # 홈이 어디든(POSIX /, Windows C:/...) 절대 경로가 되어야 한다.
        normalized = normalize_path("~/x", casefold=False)
        self.assertRegex(normalized, r"^(/|[A-Za-z]:/)")

    def test_unc(self):
        self.assertEqual(normalize_path(r"\\server\share\dir\a.py"), "//server/share/dir/a.py")

    def test_drive_root(self):
        self.assertEqual(normalize_path("C:/", casefold=False), "C:/")


class MatchCase(unittest.TestCase):
    def test_double_star_py(self):
        self.assertTrue(match_glob("**/*.py", "/work/proj/a.py"))
        self.assertTrue(match_glob("**/*.py", "/work/proj/src/deep/a.py"))
        self.assertFalse(match_glob("**/*.py", "/work/proj/a.pyc"))

    def test_basename_pattern_any_depth(self):
        self.assertTrue(match_glob(".env", "/work/proj/.env"))
        self.assertTrue(match_glob(".env", "/work/.env"))
        self.assertFalse(match_glob(".env", "/work/proj/.env.local"))

    def test_dotenv_wildcard(self):
        self.assertTrue(match_glob(".env.*", "/work/proj/.env.production"))

    def test_relative_dir_pattern_any_depth(self):
        self.assertTrue(match_glob("src/**", "/work/proj/src/a/b.py"))
        self.assertFalse(match_glob("src/**", "/work/proj/lib/a.py"))

    def test_ssh_pattern(self):
        self.assertTrue(match_glob("**/.ssh/**", "/home/me/.ssh/id_rsa"))

    def test_git_dir(self):
        self.assertTrue(match_glob("**/.git/**", "/work/proj/.git/config"))

    def test_braces(self):
        self.assertTrue(match_glob("**/*.{py,pyi}", "/p/a.pyi"))
        self.assertFalse(match_glob("**/*.{py,pyi}", "/p/a.js"))

    def test_question_and_class(self):
        self.assertTrue(match_glob("file?.txt", "/p/file1.txt"))
        self.assertFalse(match_glob("file?.txt", "/p/file10.txt"))
        self.assertTrue(match_glob("file[0-9].txt", "/p/file7.txt"))

    def test_absolute_anchor(self):
        self.assertFalse(match_glob("/etc/**", "/work/proj/etc/x"))
        self.assertTrue(match_glob("/etc/**", "/etc/x"))

    def test_casefold(self):
        self.assertFalse(match_glob("**/*.PY", "/p/a.py"))
        self.assertTrue(match_glob("**/*.PY", "/p/a.py", casefold=True))

    def test_empty_pattern(self):
        self.assertFalse(match_glob("", "/p/a.py"))

    def test_trailing_slash_means_dir(self):
        self.assertTrue(match_glob("build/", "/p/build/x"))

    def test_windows_path(self):
        self.assertTrue(match_glob("**/.ssh/**", r"C:\Users\me\.ssh\id_rsa".replace("\\", "/")))

    def test_any_match_returns_pattern(self):
        patterns = ["**/*.pem", "**/*.key"]
        self.assertEqual(any_match(patterns, "/p/a.key"), "**/*.key")
        self.assertIsNone(any_match(patterns, "/p/a.txt"))
        self.assertIsNone(any_match([], "/p/a.txt"))


if __name__ == "__main__":
    unittest.main()
