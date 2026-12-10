"""Schema, trigger and FTS behaviour tests (T-DB-01~06)."""

from __future__ import annotations

import os
import sqlite3
import unittest
from unittest import mock

import support
from py_codegraph import db
from py_codegraph.errors import FTS5Unavailable


def _new_db(path):
    """Create a schema-complete database and write required meta rows."""
    con = db.connect(path)
    db.create_schema(con)
    db.write_meta(con, "schema_version", db.SCHEMA_VERSION)
    db.write_meta(con, "engine_version", db.ENGINE_VERSION)
    return con


def _insert_file(con, relpath="a.py", module="a"):
    """Insert one files row and return its id."""
    cur = con.execute(
        "INSERT INTO files(relpath, abspath, sha256, size, mtime_ns, encoding,"
        " module, package, is_package, is_test, parse_ok, indexed_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (relpath, relpath, "0" * 64, 1, 1, "utf-8", module, "", 0, 0, 1,
         "2026-01-01T00:00:00Z"))
    return int(cur.lastrowid)


def _insert_node(con, file_id, key, name="f", kind="function"):
    """Insert one nodes row and return its id."""
    cur = con.execute(
        "INSERT INTO nodes(file_id, key, kind, name, qualname, dotted, module,"
        " lineno) VALUES (?,?,?,?,?,?,?,?)",
        (file_id, key, kind, name, name, "a." + name, "a", 1))
    return int(cur.lastrowid)


class TestSchema(unittest.TestCase):
    """T-DB-01~06: schema objects, triggers and FTS synchronisation."""

    def test_schema_objects_exist(self):
        """T-DB-01: tables, triggers, indexes and meta version are present."""
        with support.temp_dir() as root:
            con = _new_db(os.path.join(root, "i.db"))
            names = db.table_names(con)
            for table in ("meta", "files", "nodes", "imports", "bindings",
                          "refs", "edges", "unresolved"):
                self.assertIn(table, names)
            triggers = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'")}
            for trigger in ("nodes_ai", "nodes_ad", "nodes_au"):
                self.assertIn(trigger, triggers)
            indexes = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")}
            for index in ("nodes_name", "edges_dst", "bindings_lookup"):
                self.assertIn(index, indexes)
            self.assertEqual(1, db.meta_int(con, "schema_version"))
            con.close()

    def test_schema_missing_version_raises(self):
        """A database without meta.schema_version is rejected."""
        with support.temp_dir() as root:
            con = db.connect(os.path.join(root, "i.db"))
            db.create_schema(con)
            with self.assertRaises(Exception):
                db.check_schema(con)
            con.close()

    def test_rejected_schema_closes_the_connection(self):
        """connect(check=True) must not leak the handle when the index is rejected.

        An unclosed connection keeps the .db/.wal open; on Windows the next
        open then fails with a sharing violation.
        """
        with support.temp_dir() as root:
            path = os.path.join(root, "i.db")
            con = db.connect(path)
            db.create_schema(con)
            con.close()
            opened = []
            real = db._open_uri

            def spy(uri, readonly, timeout_ms):
                handle = real(uri, readonly, timeout_ms)
                opened.append(handle)
                return handle

            with mock.patch.object(db, "_open_uri", spy):
                with self.assertRaises(Exception):
                    db.connect(path, check=True)
            self.assertEqual(1, len(opened))
            with self.assertRaises(sqlite3.ProgrammingError):
                opened[0].execute("SELECT 1")

    def test_fts5_unavailable_maps_to_exit_5(self):
        """T-DB-03: an FTS5-less build becomes E_FTS5_UNAVAILABLE."""
        class FakeCon:
            def execute(self, *_args, **_kwargs):
                raise sqlite3.OperationalError("no such module: fts5")
        with self.assertRaises(FTS5Unavailable) as caught:
            db.probe_fts5(FakeCon())
        self.assertEqual(5, caught.exception.exit_code)

    def test_readonly_connection_rejects_writes(self):
        """T-DB-04: mode=ro connections raise OperationalError on writes."""
        with support.temp_dir() as root:
            path = os.path.join(root, "i.db")
            con = _new_db(path)
            con.close()
            ro = db.connect(path, readonly=True)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO meta(key, value) VALUES ('x','y')")
            ro.close()

    def test_trigger_keeps_fts_in_sync(self):
        """T-DB-05: insert/update/delete keep nodes_fts equal to nodes."""
        with support.temp_dir() as root:
            con = _new_db(os.path.join(root, "i.db"))
            fid = _insert_file(con)
            nid = _insert_node(con, fid, "a.py::f", "load_config")
            self.assertEqual(1, db.count(con, "nodes_fts"))
            hit = con.execute(
                "SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH ?",
                ('"load_config"',)).fetchall()
            self.assertEqual([nid], [int(r[0]) for r in hit])
            con.execute("UPDATE nodes SET name='other' WHERE id=?", (nid,))
            other = con.execute(
                "SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH ?",
                ('"other"',)).fetchall()
            self.assertEqual([nid], [int(r[0]) for r in other])
            con.execute("DELETE FROM nodes WHERE id=?", (nid,))
            self.assertEqual(0, db.count(con, "nodes_fts"))
            self.assertTrue(db.fts_integrity_check(con))
            con.close()

    def test_delete_order_leaves_no_fts_orphans(self):
        """T-DB-06: deleting nodes before files keeps FTS consistent."""
        with support.temp_dir() as root:
            con = _new_db(os.path.join(root, "i.db"))
            fid = _insert_file(con)
            _insert_node(con, fid, "a.py::f", "alpha")
            con.execute("DELETE FROM nodes WHERE file_id=?", (fid,))
            con.execute("DELETE FROM files WHERE id=?", (fid,))
            self.assertEqual(0, db.count(con, "nodes"))
            self.assertEqual(0, db.count(con, "nodes_fts"))
            self.assertTrue(db.fts_integrity_check(con))
            con.close()

    def test_fts_rebuild_repairs_mismatch(self):
        """--repair path: rebuild restores FTS agreement."""
        with support.temp_dir() as root:
            con = _new_db(os.path.join(root, "i.db"))
            fid = _insert_file(con)
            _insert_node(con, fid, "a.py::f", "beta")
            con.execute("DROP TABLE nodes_fts")
            con.execute("CREATE VIRTUAL TABLE nodes_fts USING fts5("
                        "name, qualname, keywords, content='nodes', content_rowid='id')")
            self.assertFalse(db.fts_integrity_check(con))
            db.fts_rebuild(con)
            self.assertTrue(db.fts_integrity_check(con))
            hit = con.execute(
                "SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH ?", ('"beta"',)).fetchall()
            self.assertEqual(1, len(hit))
            con.close()


if __name__ == "__main__":
    unittest.main()
