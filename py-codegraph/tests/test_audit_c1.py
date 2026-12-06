"""Regression tests for the 1차 교차검증 audit (P-1, P-2, P-5, PC-01~06)."""

from __future__ import annotations

import json
import os
import unittest

import support
from py_codegraph import db
from py_codegraph.status import status


def _codes(report: dict) -> set:
    """Return the status problem codes."""
    return {item["code"] for item in report["problems"]}


class TestOrphanIndex(unittest.TestCase):
    """PC-01: bindings(target_node_id) is indexed and migrated onto old DBs."""

    def test_index_present_after_init(self):
        with support.project({"pkg/mod.py": "def f():\n    return 1\n"}) as root:
            con = support.connect(root, readonly=False)
            try:
                names = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            finally:
                con.close()
            self.assertIn("bindings_target", names)

    def test_orphan_query_uses_index(self):
        files = {"pkg/mod.py": "def f():\n    return 1\n",
                 "pkg/use.py": "from pkg.mod import f\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                plan = " ".join(
                    str(row[3]) for row in con.execute(
                        "EXPLAIN QUERY PLAN SELECT n.id FROM nodes n"
                        " WHERE NOT EXISTS (SELECT 1 FROM bindings b"
                        " WHERE b.target_node_id=n.id AND b.kind='def')"))
            finally:
                con.close()
            self.assertNotIn("SCAN b", plan)
            self.assertIn("bindings_target", plan)

    def test_legacy_db_warns_and_repair_adds_index(self):
        """A DB built before the index is flagged and repaired in place."""
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            try:
                con.execute("DROP INDEX IF EXISTS bindings_target")
            finally:
                con.close()
            report = status(root=root)
            self.assertIn("W_INDEX_MISSING", _codes(report))
            repaired = status(root=root, repair=True)
            self.assertNotIn("W_INDEX_MISSING", _codes(repaired))
            con = support.connect(root)
            try:
                names = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            finally:
                con.close()
            self.assertIn("bindings_target", names)

    def test_update_adds_index(self):
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            try:
                con.execute("DROP INDEX IF EXISTS bindings_target")
            finally:
                con.close()
            code, _out, _err = support.run_main(["update", "--root", root])
            self.assertEqual(0, code)
            con = support.connect(root)
            try:
                names = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            finally:
                con.close()
            self.assertIn("bindings_target", names)

    def test_missing_indexes_helper_is_empty_after_init(self):
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            try:
                self.assertEqual([], db.missing_indexes(con))
                con.execute("DROP INDEX bindings_target")
                self.assertEqual(["bindings_target"], db.missing_indexes(con))
            finally:
                con.close()


class TestSymlinkFiles(unittest.TestCase):
    """P-2: a file symlink inside the root is not indexed twice."""

    def test_inner_file_symlink_skipped_with_warning(self):
        with support.temp_dir() as root:
            support.write(root, "pkg/__init__.py", "")
            support.write(root, "pkg/mod.py", "def f():\n    return 1\n")
            if not hasattr(os, "symlink"):  # pragma: no cover - Windows fallback
                self.skipTest("symlink not supported")
            try:
                os.symlink(os.path.join(root, "pkg", "mod.py"),
                           os.path.join(root, "alias.py"))
            except (OSError, NotImplementedError):  # pragma: no cover
                self.skipTest("symlink not permitted")
            from py_codegraph.indexer import init_index
            from py_codegraph.scanner import scan
            files, warnings = scan(root)
            self.assertNotIn("alias.py", [item.relpath for item in files])
            self.assertIn("W_SYMLINK_FILE", [code for code, _detail in warnings])
            init_index(root)
            con = support.connect(root)
            try:
                relpaths = {row[0] for row in con.execute("SELECT relpath FROM files")}
            finally:
                con.close()
            self.assertEqual({"pkg/__init__.py", "pkg/mod.py"}, relpaths)

    def test_symlink_escape_still_reported(self):
        with support.temp_dir() as root:
            support.write(root, "a.py", "x = 1\n")
            outside = os.path.join(os.path.dirname(root), "audit-outside.py")
            with open(outside, "w", encoding="utf-8") as handle:
                handle.write("y = 2\n")
            try:
                os.symlink(outside, os.path.join(root, "esc.py"))
            except (OSError, NotImplementedError):  # pragma: no cover
                self.skipTest("symlink not permitted")
            from py_codegraph.scanner import scan
            files, warnings = scan(root)
            self.assertEqual(["a.py"], [item.relpath for item in files])
            self.assertIn("W_SYMLINK_ESCAPE", [code for code, _ in warnings])


class TestFreshnessHash(unittest.TestCase):
    """P-1: content hashing is the default freshness check."""

    def test_same_size_mtime_restored_is_detected_without_deep(self):
        with support.project({"app/core.py": "def f():\n    return 1\n"}) as root:
            path = os.path.join(root, "app", "core.py")
            stat = os.stat(path)
            with open(path, "wb") as handle:
                handle.write(b"def f():\n    return 2\n")
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            report = status(root=root)
            self.assertEqual(1, report["freshness"]["changed"])
            self.assertIn("S_STALE_FILES", _codes(report))


class TestArgumentBoundaries(unittest.TestCase):
    """PC-02/03/04: zero and negative limits are usage errors (exit 2)."""

    def test_max_results_zero_and_negative(self):
        with support.project({"a.py": "x = 1\n"}) as root:
            for value in ("0", "-1"):
                code, _out, err = support.run_main(
                    ["affected", "a.py", "--root", root, "--max-results", value])
                self.assertEqual(2, code, value)
                self.assertIn("must be >= 1", err)

    def test_depth_zero_is_rejected(self):
        with support.project({"a.py": "x = 1\n"}) as root:
            code, _out, err = support.run_main(
                ["affected", "a.py", "--root", root, "--depth", "0"])
            self.assertEqual(2, code)
            self.assertIn("must be >= 1", err)

    def test_max_file_bytes_zero_is_rejected(self):
        with support.temp_dir() as root:
            support.write(root, "a.py", "x = 1\n")
            code, _out, err = support.run_main(
                ["init", root, "--max-file-bytes", "0"])
            self.assertEqual(2, code)
            self.assertIn("must be >= 1", err)

    def test_explore_limit_zero_is_rejected(self):
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            code, _out, err = support.run_main(
                ["explore", "f", "--root", root, "--limit", "0"])
            self.assertEqual(2, code)
            self.assertIn("must be >= 1", err)


class TestStrictAffected(unittest.TestCase):
    """P-5 / PC-02: --strict makes a truncated result a failure."""

    def test_truncated_result_exits_1_with_strict(self):
        files = {"core.py": "def f():\n    return 1\n"}
        for index in range(3):
            files["m%d.py" % index] = "import core\n"
        with support.project(files) as root:
            plain = support.run_main(["affected", "core.py", "--root", root,
                                      "--max-results", "1", "--json"])
            self.assertEqual(0, plain[0])
            self.assertTrue(json.loads(plain[1])["truncated"])
            strict = support.run_main(["affected", "core.py", "--root", root,
                                       "--max-results", "1", "--strict"])
            self.assertEqual(1, strict[0])

    def test_degraded_index_exits_1_with_strict(self):
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            try:
                db.write_meta(con, "resolve_degraded", 1)
            finally:
                con.close()
            plain = support.run_main(["affected", "a.py", "--root", root])
            self.assertEqual(0, plain[0])
            strict = support.run_main(["affected", "a.py", "--root", root,
                                       "--strict"])
            self.assertEqual(1, strict[0])


class TestExploreDisplay(unittest.TestCase):
    """PC-06: a huge query does not flood the text header."""

    def test_long_query_truncated_in_text(self):
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            query = "a" * 100000
            code, out, _err = support.run_main(
                ["explore", query, "--root", root])
            self.assertEqual(0, code)
            header = out.splitlines()[0]
            self.assertLess(len(header), 512)
            self.assertIn("…", header)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
