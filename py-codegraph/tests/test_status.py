"""Status and invariant tests (T-ST-01~10)."""

from __future__ import annotations

import json
import os
import unittest

import support
from py_codegraph import db
from py_codegraph.status import status


def run_status(root: str, **kwargs) -> dict:
    """Run status with the project root and default db path."""
    return status(root=root, **kwargs)


def codes(report: dict) -> set:
    """Return the code set of a status report."""
    return {item["code"] for item in report["problems"]}


class TestStatus(unittest.TestCase):
    """T-ST-01~10: freshness, invariants, severity and repair."""

    def test_freshness_changes(self):
        """T-ST-01: changed and missing files are reported."""
        with support.project({"a.py": "x = 1\n", "b.py": "y = 1\n"}) as root:
            support.write(root, "a.py", "x = 2\n")
            os.remove(os.path.join(root, "b.py"))
            support.write(root, "c.py", "z = 1\n")
            report = run_status(root)
            found = codes(report)
            self.assertIn("S_STALE_FILES", found)
            self.assertIn("S_MISSING_FILES", found)
            self.assertEqual(1, report["freshness"]["added"])

    def test_orphan_rows_and_repair(self):
        """T-ST-02: injected orphans are reported and repaired."""
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            con.execute("PRAGMA foreign_keys = OFF")
            con.execute("INSERT INTO nodes(file_id, key, kind, name, qualname,"
                        " dotted, module, lineno) VALUES (9999, 'ghost.py::x',"
                        " 'function', 'x', 'x', 'x', 'x', 1)")
            con.close()
            report = run_status(root)
            self.assertIn("S_ORPHAN_ROWS", codes(report))
            repaired = run_status(root, repair=True)
            self.assertNotIn("S_ORPHAN_ROWS", codes(repaired))
            self.assertEqual(0, repaired["integrity"]["orphan_nodes"])

    def test_fts_mismatch_and_repair(self):
        """T-ST-03: a stale FTS index is detected and rebuilt."""
        with support.project({"a.py": "def visible():\n    return 1\n"}) as root:
            con = support.connect(root, readonly=False)
            con.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('delete-all')")
            con.close()
            report = run_status(root)
            self.assertIn("S_FTS_MISMATCH", codes(report))
            repaired = run_status(root, repair=True)
            self.assertNotIn("S_FTS_MISMATCH", codes(repaired))

    def test_generation_mismatch(self):
        """T-ST-04: extract/resolve generation drift is S_STALE_EDGES."""
        with support.project({"a.py": "x = 1\n"}) as root:
            con = support.connect(root, readonly=False)
            db.write_meta(con, "resolve_generation", 0)
            con.close()
            self.assertIn("S_STALE_EDGES", codes(run_status(root)))

    def test_strict_exit_and_clean(self):
        """T-ST-05: --strict exits 1 on errors, 0 when clean."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            clean = support.run_main(["status", "--strict", "--root", root])
            self.assertEqual(0, clean[0])
            support.write(root, "a.py", "def broken(:\n")
            dirty = support.run_main(["status", "--strict", "--root", root])
            self.assertEqual(1, dirty[0])
            self.assertEqual(0, support.run_main(["status", "--root", root])[0])

    def test_content_change_with_preserved_mtime_is_stale(self):
        """T-ST-06: a same-length edit with a restored mtime is still stale.

        The default check hashes file content (audit P-1): comparing only
        size+mtime let ``return 1`` -> ``return 2`` plus ``os.utime`` pass as
        fresh. ``--deep`` stays accepted for compatibility.
        """
        with support.project({"a.py": "x = 1\n"}) as root:
            path = os.path.join(root, "a.py")
            stat = os.stat(path)
            # 바이트를 그대로 써야 한다. 텍스트 모드는 Windows에서 CRLF가 되어
            # 크기가 1바이트 커진다.
            with open(path, "wb") as handle:
                handle.write(b"y = 2\n")
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            shallow = run_status(root)
            deep = run_status(root, deep=True)
            self.assertEqual(1, shallow["freshness"]["changed"])
            self.assertIn("S_STALE_FILES", codes(shallow))
            self.assertIn("S_STALE_FILES", codes(deep))

    def test_json_schema_keys(self):
        """T-ST-07: the JSON report carries the fixed key set."""
        with support.project({"a.py": "x = 1\n"}) as root:
            report = run_status(root)
            for key in ("ok", "strict", "root", "db", "schema_version",
                        "engine_version", "index", "freshness", "integrity",
                        "parse", "cycles", "orphans", "problems", "warnings"):
                self.assertIn(key, report)
            for key in ("built_at", "files", "nodes", "refs", "edges", "imports",
                        "unresolved", "fts_rows"):
                self.assertIn(key, report["index"])
            for key in ("orphan_nodes", "orphan_edges", "orphan_refs",
                        "dangling_imports", "fts_mismatch", "fk_violations"):
                self.assertIn(key, report["integrity"])

    def test_unresolved_gap(self):
        """T-ST-08: a ref with neither edge nor unresolved is a gap."""
        with support.project({"a.py": "def f():\n    return missing_name()\n"}) as root:
            con = support.connect(root, readonly=False)
            con.execute("DELETE FROM unresolved")
            con.execute("DELETE FROM edges")
            con.close()
            self.assertIn("S_UNRESOLVED_GAP", codes(run_status(root)))

    def test_orphan_symbols(self):
        """T-ST-09: unreferenced public symbols are counted, list capped."""
        with support.project({"a.py": "def unused_api():\n    return 1\n\n"
                                       "def used_api():\n    return 2\n\n"
                                       "def caller():\n    return used_api()\n"}) as root:
            report = run_status(root)
            self.assertGreaterEqual(report["orphans"]["count"], 1)
            listed = run_status(root, orphans=True)
            names = [item["name"] for item in listed["orphans"]["samples"]]
            self.assertIn("unused_api", names)
            self.assertNotIn("used_api", names)

    def test_parse_severity_switch(self):
        """T-ST-10: parse failures warn by default, fail with --strict-parse."""
        with support.project({"good.py": "x = 1\n",
                              "bad.py": "def broken(:\n"}) as root:
            code, _out, _err = support.run_main(["status", "--strict", "--root", root])
            report = run_status(root)
            self.assertEqual(0, code)
            self.assertEqual(1, report["parse"]["failed"])
            self.assertIn("S_PARSE_FAILED", codes(report))
            severity = [item["severity"] for item in report["problems"]
                        if item["code"] == "S_PARSE_FAILED"][0]
            self.assertEqual("warning", severity)
            strict = support.run_main(["status", "--strict", "--strict-parse",
                                       "--root", root])
            self.assertEqual(1, strict[0])
            _ = json.dumps(report)


if __name__ == "__main__":
    unittest.main()
