"""Regression tests for the 2차 교차검증 audit (E1, B 5-1)."""

from __future__ import annotations

import os
import unittest

import support
from py_codegraph.status import status
from py_codegraph.util import _drive_roots, is_unsafe_root


def _codes(report: dict) -> set:
    """Return the status problem codes."""
    return {item["code"] for item in report["problems"]}


class LargeFileFreshnessTests(unittest.TestCase):
    """E1: files above ``max_file_bytes`` are hashed, not judged by stat alone."""

    def test_oversized_file_still_gets_a_content_digest(self):
        from py_codegraph.scanner import scan

        with support.temp_dir() as root:
            support.write(root, "big.py", "x = 1\n" * 200)
            files, _ = scan(root, max_file_bytes=50)
            self.assertEqual(1, len(files))
            self.assertEqual("W_FILE_TOO_LARGE", files[0].warning)
            self.assertIsNone(files[0].content, "oversized file must not be read into memory")
            self.assertTrue(files[0].sha256, "oversized file must still be hashed")

    def test_same_size_mtime_restored_edit_of_large_file_is_detected(self):
        line = "# " + "x" * 78 + "\n"          # 80 bytes
        content = line * 27_000                # ~2.16 MB, just over the 2 MiB default
        self.assertGreater(len(content), 2 * 1024 * 1024)
        with support.project({"big.py": content}) as root:
            path = os.path.join(root, "big.py")
            stat = os.stat(path)
            data = content.encode("utf-8")
            with open(path, "wb") as handle:
                handle.write(b";" + data[1:])   # same length, different content
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            report = status(root=root)
            self.assertEqual(1, report["freshness"]["changed"], report["freshness"])
            self.assertIn("S_STALE_FILES", _codes(report))


class UnsafeRootDriveTests(unittest.TestCase):
    """B 5-1: every Windows drive root is a sensitive root, not just the current one."""

    def test_drive_roots_are_sensitive(self):
        for path in ("D:\\", "D:/", "d:\\", "Z:\\"):
            with self.subTest(path=path):
                self.assertTrue(is_unsafe_root(path))

    def test_project_inside_a_drive_is_fine(self):
        for path in ("D:\\proj", "D:/work/repo"):
            with self.subTest(path=path):
                self.assertFalse(is_unsafe_root(path))

    @unittest.skipUnless(os.name != "nt", "POSIX-only")
    def test_posix_sensitive_roots_unchanged(self):
        self.assertTrue(is_unsafe_root("/"))
        self.assertEqual([os.sep], _drive_roots())


if __name__ == "__main__":
    unittest.main()
