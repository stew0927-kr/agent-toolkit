import os
import unittest

from exec_critic import canon, paths
from exec_critic.errors import ECError

import helpers


class PathsTest(unittest.TestCase):
    def test_validate_relative_rejects_escapes(self):
        for bad in ("../x", "/abs/x", "C:/x", "~/x", "", "a/../../b"):
            with self.assertRaises(ECError):
                paths.validate_relative(bad)

    def test_validate_relative_normalizes(self):
        self.assertEqual(paths.validate_relative("a/./b"), "a/b")

    def test_glob_match(self):
        self.assertTrue(paths.glob_match("src/shop/orders.py", "src/**"))
        self.assertTrue(paths.glob_match("src/shop/orders.py", "**/*.py"))
        self.assertTrue(paths.glob_match("tests/test_a.py", "**/test_*.py"))
        self.assertFalse(paths.glob_match("tests/test_a.py", "src/**"))
        self.assertTrue(paths.glob_match("shop/orders.py", "shop/*.py"))

    def test_is_test_path(self):
        self.assertTrue(paths.is_test_path("tests/test_orders.py"))
        self.assertTrue(paths.is_test_path("a/test_x.py"))
        self.assertTrue(paths.is_test_path("a/x_test.py"))
        self.assertTrue(paths.is_test_path("tests/conftest.py"))
        self.assertFalse(paths.is_test_path("src/shop/orders.py"))

    def test_case_collisions(self):
        groups = paths.case_collisions(["tests/a.py", "Tests/a.py", "b.py"])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)

    def test_nfc_normalization(self):
        decomposed = "tests/e\u0301.py"
        self.assertEqual(paths.validate_relative(decomposed), "tests/\u00e9.py")

    def test_crlf_hash_is_raw_bytes(self):
        root = helpers.RepoTestCase.temp_dir(self)
        path = os.path.join(root, "x.py")
        with open(path, "wb") as handle:
            handle.write(b"a\r\nb\n")
        self.assertNotEqual(canon.file_sha256(path),
                            canon.sha256_hex(b"a\nb\n"))

    def test_walk_rel_skips_dirs(self):
        root = helpers.RepoTestCase.temp_dir(self)
        helpers.write(root, "a.py", "x")
        helpers.write(root, "__pycache__/a.pyc", "x")
        found = list(paths.walk_rel(root, skip_dirs=("__pycache__",),
                                    skip_suffixes=(".pyc",)))
        self.assertEqual(found, ["a.py"])


if __name__ == "__main__":
    unittest.main()
