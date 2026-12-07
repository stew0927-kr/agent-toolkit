"""tests.test_schema — 스키마 제약·트리거 18건."""

from __future__ import annotations

import sqlite3
import unittest

from bridge_mem.ids import build_ulid
from bridge_mem.store import (CORE_STATEMENTS, FTS_TABLE, FTS_TRIGGERS, NOTES_COLUMNS,
                              init_db, open_db, schema_statements, table_columns)
from bridge_mem.text import content_hash
from bridge_mem.timeutil import ManualClock
from tests.helpers import BASE_MS, TempDirTest

CLOCK = ManualClock(BASE_MS)


def _id(n: int) -> str:
    return build_ulid(BASE_MS, n)


class TestSchema(TempDirTest):
    def setUp(self) -> None:
        super().setUp()
        init_db(self.db_path, clock=CLOCK)
        self.con = sqlite3.connect(self.db_path, isolation_level=None)
        self.con.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.con.close)

    def insert(self, note_id: str, *, prev: str | None = None, summary: str = "s",
               kind: str = "observation", ts: int = BASE_MS,
               detail: str | None = None, rule_source: str = "user",
               rule_topic: str | None = None, blob: bytes | None = None,
               dim: int | None = None, vec_norm: float | None = None,
               digest: str | None = None) -> None:
        digest = digest or content_hash(kind=kind, ts=ts, session_id=None,
                                        summary=summary, detail=detail,
                                        source_ref=None, rule_source=rule_source,
                                        rule_topic=rule_topic)
        self.con.execute(
            "INSERT INTO notes(id, prev_id, session_id, ts, kind, summary, detail, "
            "source_ref, rule_source, rule_topic, vector_blob, vector_dim, vector_norm, "
            "content_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (note_id, prev, None, ts, kind, summary, detail, None, rule_source,
             rule_topic, blob, dim, vec_norm, digest, ts))

    def test_notes_columns(self):
        ro = open_db(self.db_path, mode="ro")
        try:
            columns = table_columns(ro, "notes")
        finally:
            ro.close()
        self.assertEqual(columns, NOTES_COLUMNS)
        self.assertEqual(len(columns), 15)

    def test_indexes_exist(self):
        names = {row[0] for row in self.con.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        for index in ("uq_notes_prev", "idx_notes_ts", "idx_notes_kind_ts",
                      "idx_notes_session", "idx_notes_hash"):
            self.assertIn(index, names)

    def test_unique_prev_rejects_fork(self):
        self.insert(_id(1))
        self.insert(_id(2), prev=_id(1))
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(3), prev=_id(1))

    def test_check_prev_lt_id(self):
        self.insert(_id(500))
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(400), prev=_id(500))

    def test_check_prev_self(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), prev=_id(1))

    def test_check_vector_triplet(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), blob=b"\x00\x00\x80?")

    def test_check_vector_length(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), blob=b"\x00\x00\x80?", dim=2, vec_norm=1.0)

    def test_check_kind(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), kind="other")

    def test_check_ts_range(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), ts=-1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(2), ts=4102444800000)

    def test_check_summary_len(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), summary="a" * 2001)

    def test_check_hash_format(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(_id(1), digest="sha256:abc")

    def test_trigger_insert_sync(self):
        self.insert(_id(1), summary="indexed immediately")
        count = self.con.execute(
            "SELECT COUNT(*) FROM notes_fts WHERE notes_fts MATCH '\"indexed\"'"
        ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_trigger_update_sync(self):
        self.insert(_id(1), summary="oldword here")
        self.con.execute("UPDATE notes SET summary='newword here' WHERE id=?", (_id(1),))
        old = self.con.execute(
            "SELECT COUNT(*) FROM notes_fts WHERE notes_fts MATCH '\"oldword\"'"
        ).fetchone()[0]
        new = self.con.execute(
            "SELECT COUNT(*) FROM notes_fts WHERE notes_fts MATCH '\"newword\"'"
        ).fetchone()[0]
        self.assertEqual((old, new), (0, 1))

    def test_trigger_delete_sync(self):
        self.insert(_id(1), summary="deleteword")
        self.con.execute("DELETE FROM notes WHERE id=?", (_id(1),))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0], 0)

    def test_view_tail(self):
        self.insert(_id(1))
        self.insert(_id(2), prev=_id(1))
        self.insert(_id(3), prev=_id(2))
        self.assertEqual(self.con.execute("SELECT id FROM v_tail").fetchone()[0], _id(3))

    def test_ddl_template_matches_statements(self):
        self.assertEqual(len(CORE_STATEMENTS), 8)
        self.assertEqual(len(FTS_TABLE), 1)
        self.assertEqual(len(FTS_TRIGGERS), 3)
        statements = schema_statements("trigram", with_fts=True)
        self.assertEqual(statements,
                         CORE_STATEMENTS + tuple(s.replace("{tokenizer}", "trigram")
                                                 for s in FTS_TABLE) + FTS_TRIGGERS)

    def test_check_id_alphabet(self):
        for bad in ("01ARZ3NDEKTSV4RRFFQ69G5FAI", "01ARZ3NDEKTSV4RRFFQ69G5FAl",
                    "01ARZ3NDEKTSV4RRFFQ69G5FAL", "01ARZ3NDEKTSV4RRFFQ69G5FAU"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.insert(bad)

    def test_fts_split_statements_no_orphan_triggers(self):
        without = schema_statements("unicode61", with_fts=False)
        self.assertFalse(any("CREATE TRIGGER" in stmt for stmt in without))
        self.assertFalse(any("notes_fts" in stmt for stmt in without))
