"""Scanner and path rules tests (T-SCAN-01~09)."""

from __future__ import annotations

import os
import unittest

import support
from py_codegraph import scanner
from py_codegraph.errors import PathOutsideRoot, UsageError
from py_codegraph.util import module_info, normalize_path, quote_posix


class TestScanner(unittest.TestCase):
    """T-SCAN-01~08: exclusion, ignore, symlinks, encoding, size limits."""

    def test_excluded_directories_are_skipped(self):
        """T-SCAN-01: .git/__pycache__/.venv never contribute files."""
        with support.temp_dir() as root:
            support.write(root, "a.py", "x = 1\n")
            support.write(root, ".git/hooks/b.py", "x = 1\n")
            support.write(root, "__pycache__/c.py", "x = 1\n")
            support.write(root, ".venv/lib/d.py", "x = 1\n")
            files, _ = scanner.scan(root)
            self.assertEqual(["a.py"], [f.relpath for f in files])

    def test_codegraphignore_patterns(self):
        """T-SCAN-02: dir/, glob and comments in .codegraphignore."""
        with support.temp_dir() as root:
            support.write(root, ".codegraphignore",
                          "# comment\nvendor/\n*_gen.py\n")
            support.write(root, "keep.py", "x = 1\n")
            support.write(root, "skip_gen.py", "x = 1\n")
            support.write(root, "vendor/lib/z.py", "x = 1\n")
            files, _ = scanner.scan(root)
            self.assertEqual(["keep.py"], [f.relpath for f in files])

    def test_ignore_pattern_escape_is_rejected(self):
        """T-SCAN-03: a '..' pattern is dropped with a warning."""
        with support.temp_dir() as root:
            support.write(root, ".codegraphignore", "../outside/*.py\n")
            support.write(root, "a.py", "x = 1\n")
            files, warnings = scanner.scan(root)
            self.assertEqual(["a.py"], [f.relpath for f in files])
            self.assertIn("W_IGNORED_PATH", [w[0] for w in warnings])

    def test_symlinks_are_not_followed(self):
        """T-SCAN-04: directory links are skipped, outside file links warned."""
        with support.temp_dir() as root:
            outside = os.path.join(root, "..", "outside-target")
            os.makedirs(outside, exist_ok=True)
            support.write(root, "a.py", "x = 1\n")
            os.symlink(root, os.path.join(root, "loop"))
            os.symlink(os.path.join(outside, "x.py"), os.path.join(root, "esc.py"))
            files, warnings = scanner.scan(root)
            self.assertEqual(["a.py"], [f.relpath for f in files])
            self.assertIn("W_SYMLINK_ESCAPE", [w[0] for w in warnings])

    def test_windows_style_path_input(self):
        """T-SCAN-05: backslash input normalises to a POSIX relpath."""
        with support.temp_dir() as root:
            support.write(root, "pkg/mod.py", "x = 1\n")
            self.assertEqual("pkg/mod.py", normalize_path(root, "pkg\\mod.py"))
            self.assertEqual("pkg/mod.py", normalize_path(root, "./pkg/mod.py"))

    def test_path_outside_root_is_rejected(self):
        """normalize_path refuses escapes and the root itself."""
        with support.temp_dir() as root:
            with self.assertRaises(PathOutsideRoot):
                normalize_path(root, "../x.py")
            with self.assertRaises(UsageError):
                normalize_path(root, ".")

    def test_module_name_table(self):
        """T-SCAN-06: the five rows of PLAN §5.2."""
        rows = {
            "pkg/__init__.py": ("pkg", "pkg", 1),
            "pkg/mod.py": ("pkg.mod", "pkg", 0),
            "pkg/sub/__init__.py": ("pkg.sub", "pkg", 1),
            "script.py": ("script", "", 0),
            "pkg/sub/x.py": ("pkg.sub.x", "pkg.sub", 0),
        }
        for relpath, expected in rows.items():
            info = module_info(relpath)
            self.assertEqual(expected, (info.module, info.package, info.is_package),
                             msg=relpath)
        self.assertTrue(module_info("my-script.py").synthetic)
        self.assertFalse(module_info("한글디렉토리/모듈.py").synthetic)

    def test_encoding_detection(self):
        """T-SCAN-07: cp949 cookie and UTF-8 BOM are detected."""
        cp949 = "# -*- coding: cp949 -*-\nname = '한글'\n".encode("cp949")
        encoding, warning = scanner.detect_encoding(cp949)
        self.assertEqual("cp949", encoding)
        self.assertEqual("W_ENCODING", warning)
        bom = "\ufeffx = 1\n".encode("utf-8-sig")
        encoding, _ = scanner.detect_encoding(bom)
        self.assertEqual("utf-8-sig", encoding)

    def test_max_file_bytes_marks_too_large(self):
        """T-SCAN-08: oversized files are flagged, not read into memory."""
        with support.temp_dir() as root:
            support.write(root, "big.py", "x = 1\n" * 200)
            files, _ = scanner.scan(root, max_file_bytes=50)
            self.assertEqual(1, len(files))
            self.assertEqual("W_FILE_TOO_LARGE", files[0].warning)

    def test_quote_posix_spec(self):
        """T-SCAN-09: only ?, # and % are encoded; drive colon survives."""
        self.assertEqual("C:/repo/100%25%23/a.db",
                         quote_posix("C:\\repo\\100%#\\a.db"))
        self.assertEqual("C:/repo/dir with space/한글.db",
                         quote_posix("C:/repo/dir with space/한글.db"))
        self.assertEqual("a%3Fb%23c%25", quote_posix("a?b#c%"))


if __name__ == "__main__":
    unittest.main()
