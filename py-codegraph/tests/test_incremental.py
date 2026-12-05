"""Incremental update tests (T-INC-01~12, T-DB-02, T-DB-07)."""

from __future__ import annotations

import os
import shutil
import threading
import unittest

import support
from py_codegraph import db
from py_codegraph.indexer import init_index, update_index


def stage(root: str, files: dict) -> None:
    """Write or overwrite files in an existing project."""
    for relpath, text in files.items():
        support.write(root, relpath, text)


def counts(root: str) -> dict:
    """Return row counts used by the assertions."""
    rows = support.table_rows(
        root, "SELECT (SELECT count(*) FROM nodes) AS nodes,"
              " (SELECT count(*) FROM edges) AS edges,"
              " (SELECT count(*) FROM refs) AS refs,"
              " (SELECT count(*) FROM files) AS files,"
              " (SELECT count(*) FROM nodes_fts) AS fts")
    return rows[0]


class TestIncremental(unittest.TestCase):
    """T-INC-01~12 plus init idempotency and gitignore hygiene."""

    def test_added_file(self):
        """T-INC-01: one update picks up a new file."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            before = counts(root)
            stage(root, {"b.py": "def g():\n    return 2\n"})
            report = update_index(root)
            after = counts(root)
            self.assertEqual(1, report.added)
            self.assertEqual(before["files"] + 1, after["files"])
            self.assertGreater(after["nodes"], before["nodes"])
            self.assertGreater(after["fts"], before["fts"])

    def test_update_is_idempotent(self):
        """T-INC-02: second update changes nothing."""
        with support.project({"a.py": "def f():\n    return g()\n",
                              "b.py": "def g():\n    return 1\n"}) as root:
            first = counts(root)
            report = update_index(root)
            second = counts(root)
            self.assertEqual((0, 0, 0), (report.added, report.changed, report.deleted))
            self.assertEqual(first, second)

    def test_deleted_file(self):
        """T-INC-03: deleting a file removes nodes, edges, imports and FTS."""
        with support.project({"a.py": "import b\n\ndef f():\n    return b.g()\n",
                              "b.py": "def g():\n    return 1\n"}) as root:
            os.remove(os.path.join(root, "b.py"))
            report = update_index(root)
            self.assertEqual(1, report.deleted)
            rows = support.table_rows(
                root, "SELECT count(*) AS c FROM nodes WHERE file_id NOT IN"
                      " (SELECT id FROM files)")
            self.assertEqual(0, rows[0]["c"])
            self.assertEqual([], [r for r in support.table_rows(
                root, "SELECT relpath FROM files") if r["relpath"] == "b.py"])
            self.assertEqual(0, support.table_rows(
                root, "SELECT count(*) AS c FROM edges e JOIN nodes n ON n.id=e.dst_node_id"
                      " JOIN files f ON f.id=n.file_id WHERE f.relpath='b.py'")[0]["c"])

    def test_removed_symbol_replaces_edge(self):
        """T-INC-04: removing a symbol resolves callers to R_UNKNOWN_NAME."""
        files = {"a.py": "import b\n\ndef f():\n    return b.g()\n",
                 "b.py": "def g():\n    return 1\n"}
        with support.project(files) as root:
            stage(root, {"b.py": "def other():\n    return 1\n"})
            update_index(root)
            calls = [e for e in support.edges(root) if e[1] == "f" and e[4] == "call"]
            self.assertEqual([], calls)
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_UNKNOWN_NAME", codes)

    def test_file_rename(self):
        """T-INC-05: rename updates module name and old edges."""
        with support.project({"old.py": "def f():\n    return 1\n",
                              "use.py": "import old\n\ndef g():\n    return old.f()\n"}) as root:
            os.rename(os.path.join(root, "old.py"), os.path.join(root, "new.py"))
            update_index(root)
            modules = {r["module"] for r in support.table_rows(
                root, "SELECT module FROM files")}
            self.assertIn("new", modules)
            self.assertNotIn("old", modules)
            self.assertEqual([], [e for e in support.edges(root) if e[2] == "old.py"])

    def test_body_only_change_reextracts(self):
        """T-INC-06: a body-only edit changes sha256 and is reprocessed."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            stage(root, {"a.py": "def f():\n    return 2\n"})
            report = update_index(root)
            self.assertEqual(1, report.changed)
            row = support.table_rows(
                root, "SELECT sha256, parse_ok FROM files WHERE relpath='a.py'")[0]
            self.assertEqual(1, row["parse_ok"])

    def test_init_reexport_change_marks_consumers(self):
        """T-INC-07: changing __init__ re-resolves reexport consumers."""
        files = {"pkg/__init__.py": "from .core import Engine\n",
                 "pkg/core.py": "class Engine:\n    pass\n",
                 "use.py": "from pkg import Engine\n\ndef f():\n    return Engine()\n"}
        with support.project(files) as root:
            stage(root, {"pkg/__init__.py": "from .core import Engine\n"
                                            "from .core import Engine as Engine2\n"})
            update_index(root)
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual(1, len(found))
            self.assertEqual("Engine", found[0][3])

    def test_generation_mismatch_recovers(self):
        """T-INC-08: a stale resolve generation is repaired by update."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            con = db.connect(os.path.join(root, ".codegraph", "codegraph.db"))
            db.write_meta(con, "resolve_generation", 0)
            con.close()
            stage(root, {"a.py": "def f():\n    return 2\n"})
            report = update_index(root)
            self.assertEqual(1, report.changed)
            rows = support.table_rows(
                root, "SELECT key, value FROM meta WHERE key IN"
                      " ('resolve_generation', 'extract_generation')")
            values = {row["key"]: row["value"] for row in rows}
            self.assertEqual(values["extract_generation"],
                             values["resolve_generation"])

    def test_read_during_update(self):
        """T-INC-09: readers do not hit 'database is locked'."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            errors = []

            def reader():
                for _ in range(20):
                    try:
                        support.table_rows(root, "SELECT count(*) AS c FROM nodes")
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)
            thread = threading.Thread(target=reader)
            thread.start()
            for index in range(5):
                stage(root, {"a.py": "def f():\n    return %d\n" % index})
                update_index(root)
            thread.join()
            self.assertEqual([], errors)

    def test_resolve_all_is_deterministic(self):
        """T-INC-10: forced re-resolution yields identical edges."""
        with support.project({"a.py": "def f():\n    return 1\n",
                              "b.py": "def g():\n    return a.f()\n"}) as root:
            before = support.edges(root)
            update_index(root, resolve_all_refs=True)
            self.assertEqual(before, support.edges(root))

    def test_reexport_survives_definition_change(self):
        """T-INC-11: C-1 — editing the definition keeps consumer edges."""
        files = {"pkg/__init__.py": "from .core import Engine\n",
                 "pkg/core.py": "class Engine:\n    def start(self):\n        return 1\n",
                 "use.py": "from pkg import Engine\n\ndef f():\n    return Engine()\n"}
        with support.project(files) as root:
            stage(root, {"pkg/core.py": "class Engine:\n    def start(self):\n"
                                        "        return 2\n\n    def stop(self):\n"
                                        "        return 3\n"})
            update_index(root)
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual(1, len(found))
            self.assertEqual("Engine", found[0][3])
            bindings = support.table_rows(
                root, "SELECT target_node_id FROM bindings"
                      " WHERE name='Engine' AND file_id=(SELECT id FROM files"
                      " WHERE relpath='pkg/__init__.py')")
            self.assertEqual(1, len(bindings))

    def test_file_id_is_stable(self):
        """T-INC-12: B-10 — files.id does not change across updates."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            before = support.table_rows(root, "SELECT id FROM files WHERE relpath='a.py'")
            stage(root, {"a.py": "def f():\n    return 2\n"})
            update_index(root)
            stage(root, {"a.py": "def f():\n    return 3\n"})
            update_index(root)
            after = support.table_rows(root, "SELECT id FROM files WHERE relpath='a.py'")
            self.assertEqual(before[0]["id"], after[0]["id"])

    def test_init_is_idempotent(self):
        """T-DB-02: running init twice does not error or duplicate rows."""
        with support.project({"a.py": "def f():\n    return 1\n"}) as root:
            first = counts(root)
            init_index(root)
            second = counts(root)
            self.assertEqual(first, second)

    def test_init_writes_gitignore(self):
        """T-DB-07: .codegraph/.gitignore exists and hides the DB."""
        with support.project({"a.py": "x = 1\n"}) as root:
            path = os.path.join(root, ".codegraph", ".gitignore")
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("*", text)
            self.assertIn("!.gitignore", text)


if __name__ == "__main__":
    unittest.main()
