"""tests.test_store — 저장소 40건."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from bridge_mem import store
from bridge_mem.constants import APPLICATION_ID, BUSY_TIMEOUT_MS
from bridge_mem.errors import IntegrityFailure, StoreError
from bridge_mem.models import NoteInput
from bridge_mem.store import (CORE_STATEMENTS, FTS_TABLE, FTS_TRIGGERS, init_db,
                              identify, index_names, open_db, require_ours,
                              schema_fingerprint, schema_statements, table_columns,
                              transaction)
from bridge_mem.timeutil import ManualClock
from tests.helpers import BASE_MS, TempDirTest, add_note, make_db

CLOCK = ManualClock(BASE_MS)


def _sha(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _raw(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    return con


class TestStore(TempDirTest):
    def test_open_ro_missing_no_file(self):
        missing = os.path.join(self.tmp, "missing.db")
        with self.assertRaises(StoreError) as ctx:
            open_db(missing, mode="ro")
        self.assertEqual(ctx.exception.code, "BM-S403")
        self.assertFalse(os.path.exists(missing))

    def test_open_ro_existing(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            self.assertEqual(con.execute("PRAGMA application_id").fetchone()[0],
                             APPLICATION_ID)
        finally:
            con.close()

    def test_open_rw_create(self):
        new_path = os.path.join(self.tmp, "new.db")
        con = open_db(new_path, mode="rw", create=True)
        con.close()
        self.assertTrue(os.path.exists(new_path))

    def test_open_dir_error(self):
        with self.assertRaises(StoreError) as ctx:
            open_db(self.tmp, mode="ro")
        self.assertEqual(ctx.exception.code, "BM-S410")

    def test_open_junk_database(self):
        junk = os.path.join(self.tmp, "junk.db")
        with open(junk, "wb") as handle:
            handle.write(b"this is not a sqlite database at all")
        with self.assertRaises(StoreError) as ctx:
            open_db(junk, mode="ro")
        self.assertEqual(ctx.exception.code, "BM-S406")

    def test_identity_empty_file(self):
        empty = os.path.join(self.tmp, "empty.db")
        open(empty, "wb").close()
        con = open_db(empty, mode="ro")
        try:
            self.assertEqual(identify(con).state, "empty")
        finally:
            con.close()

    def test_identity_zero_byte(self):
        con = sqlite3.connect(os.path.join(self.tmp, "zero.db"))
        con.close()
        path = os.path.join(self.tmp, "zero.db")
        ro = open_db(path, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "empty")
        finally:
            ro.close()

    def test_identity_ours(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            ident = identify(con)
            self.assertEqual(ident.state, "ours")
            self.assertTrue(ident.fts_enabled)
        finally:
            con.close()

    def test_identity_foreign_appid(self):
        path = os.path.join(self.tmp, "other.db")
        con = _raw(path)
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("PRAGMA application_id=12345")
        con.execute("PRAGMA user_version=1")
        con.close()
        ro = open_db(path, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "foreign")
        finally:
            ro.close()

    def test_identity_zero_appid_user_version_1(self):
        path = os.path.join(self.tmp, "other.db")
        con = _raw(path)
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("PRAGMA user_version=1")
        con.close()
        ro = open_db(path, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "foreign")
        finally:
            ro.close()

    def test_identity_future_version(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA user_version=2")
        con.close()
        ro = open_db(self.db_path, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "future")
        finally:
            ro.close()

    def test_identity_fingerprint_mismatch(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("UPDATE meta SET value='bad' WHERE key='schema_fingerprint'")
        con.close()
        ro = open_db(self.db_path, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "corrupt")
        finally:
            ro.close()

    def test_identity_missing_table(self):
        path = os.path.join(self.tmp, "half.db")
        con = _raw(path)
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
                    "updated_at INTEGER NOT NULL)")
        con.execute("INSERT INTO meta VALUES ('schema_fingerprint', ?, 0)",
                    (schema_fingerprint(),))
        con.execute("INSERT INTO meta VALUES ('fts_enabled', '1', 0)")
        con.execute(f"PRAGMA application_id={APPLICATION_ID}")
        con.execute("PRAGMA user_version=1")
        con.close()
        ro = open_db(path, mode="ro")
        try:
            ident = identify(ro)
            self.assertEqual(ident.state, "corrupt")
            self.assertIn("notes", ident.missing)
        finally:
            ro.close()

    def test_require_ours_raises(self):
        empty = os.path.join(self.tmp, "empty.db")
        open(empty, "wb").close()
        con = open_db(empty, mode="ro")
        try:
            with self.assertRaises(StoreError) as ctx:
                require_ours(con)
            self.assertEqual(ctx.exception.code, "BM-S404")
        finally:
            con.close()

    def test_init_creates_schema(self):
        result = init_db(self.db_path, clock=CLOCK)
        self.assertTrue(result.created)
        con = open_db(self.db_path, mode="ro")
        try:
            names = {row[0] for row in con.execute("SELECT name FROM sqlite_master")}
        finally:
            con.close()
        for required in ("meta", "notes", "v_tail", "notes_fts", "notes_ai",
                         "uq_notes_prev", "idx_notes_hash"):
            self.assertIn(required, names)

    def test_init_idempotent(self):
        first = init_db(self.db_path, clock=CLOCK)
        second = init_db(self.db_path, clock=CLOCK)
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual(second.reason, "already initialized")

    def test_init_foreign_refused(self):
        path = os.path.join(self.tmp, "foreign.db")
        con = _raw(path)
        con.execute("CREATE TABLE other (x INTEGER)")
        con.execute("PRAGMA user_version=1")
        con.close()
        before = _sha(path)
        with self.assertRaises(StoreError) as ctx:
            init_db(path, clock=CLOCK)
        self.assertEqual(ctx.exception.code, "BM-S404")
        self.assertEqual(_sha(path), before)

    def test_init_corrupt_refused(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("DROP TABLE notes_fts")
        con.close()
        before = _sha(self.db_path)
        with self.assertRaises(StoreError) as ctx:
            init_db(self.db_path, clock=CLOCK)
        self.assertEqual(ctx.exception.code, "BM-S406")
        self.assertEqual(_sha(self.db_path), before)

    def test_init_atomic_on_error(self):
        with mock.patch.object(store, "schema_statements",
                               return_value=("CREATE TABLE broken (",)):
            with self.assertRaises(sqlite3.OperationalError):
                init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        try:
            names = {row[0] for row in con.execute("SELECT name FROM sqlite_master")}
        finally:
            con.close()
        self.assertNotIn("notes", names)

    def test_init_no_fts(self):
        result = init_db(self.db_path, allow_no_fts=True, clock=CLOCK)
        self.assertFalse(result.fts_enabled)
        con = open_db(self.db_path, mode="ro")
        try:
            row = con.execute("SELECT value FROM meta WHERE key='fts_enabled'").fetchone()
        finally:
            con.close()
        self.assertEqual(row[0], "0")

    def test_init_testing_clock(self):
        init_db(self.db_path, testing_clock=True, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            row = con.execute("SELECT value FROM meta WHERE key='testing_clock'").fetchone()
        finally:
            con.close()
        self.assertEqual(row[0], "manual")

    def test_init_reset_requires_yes(self):
        import io
        from contextlib import redirect_stderr
        from bridge_mem import cli
        init_db(self.db_path, clock=CLOCK)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["init", "--db", self.db_path, "--reset"]), 1)

    def test_init_reset_backs_up(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "survives backup")
        result = init_db(self.db_path, reset=True, clock=CLOCK)
        self.assertEqual(result.reason, "reset")
        self.assertIsNotNone(result.backup_path)
        self.assertTrue(os.path.exists(result.backup_path))
        con = sqlite3.connect(result.backup_path)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        finally:
            con.close()

    def test_journal_mode_wal(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            mode = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        finally:
            con.close()
        self.assertEqual(mode, "wal")

    def test_busy_timeout_applied(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            self.assertEqual(con.execute("PRAGMA busy_timeout").fetchone()[0],
                             BUSY_TIMEOUT_MS)
        finally:
            con.close()

    def test_transaction_rollback(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="rw")
        try:
            with self.assertRaises(RuntimeError):
                with transaction(con):
                    con.execute("CREATE TABLE temp_table (x INTEGER)")
                    raise RuntimeError("boom")
            names = {row[0] for row in con.execute("SELECT name FROM sqlite_master")}
        finally:
            con.close()
        self.assertNotIn("temp_table", names)

    def test_transaction_retry_busy(self):
        init_db(self.db_path, clock=CLOCK)
        blocker = open_db(self.db_path, mode="rw")
        blocker.execute("BEGIN IMMEDIATE")
        con = open_db(self.db_path, mode="rw", timeout_ms=10)
        try:
            with mock.patch.object(store, "BUSY_BACKOFF_MS", (1, 1, 1)):
                with self.assertRaises(StoreError) as ctx:
                    with transaction(con):
                        con.execute("CREATE TABLE nope (x INTEGER)")
            self.assertEqual(ctx.exception.code, "BM-S501")
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()
            con.close()

    def test_schema_statements_match_template(self):
        statements = schema_statements("unicode61", with_fts=True)
        self.assertEqual(statements[:len(CORE_STATEMENTS)], CORE_STATEMENTS)
        self.assertEqual(len(statements), len(CORE_STATEMENTS) + len(FTS_TABLE)
                         + len(FTS_TRIGGERS))
        self.assertIn("unicode61", statements[len(CORE_STATEMENTS)])

    def test_fingerprint_stable(self):
        self.assertEqual(schema_fingerprint(), schema_fingerprint())
        self.assertEqual(len(schema_fingerprint()), 64)

    def test_fingerprint_independent_of_tokenizer(self):
        first = schema_fingerprint()
        init_db(self.db_path, tokenizer="trigram", clock=CLOCK)
        second = schema_fingerprint()
        self.assertEqual(first, second)

    def test_backup_roundtrip(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "backup me")
        con = open_db(self.db_path, mode="rw")
        target = os.path.join(self.tmp, "backup.db")
        try:
            store.backup_to(con, target)
        finally:
            con.close()
        ro = open_db(target, mode="ro")
        try:
            self.assertEqual(identify(ro).state, "ours")
            self.assertEqual(ro.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        finally:
            ro.close()

    def test_query_only_blocks_write(self):
        init_db(self.db_path, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("CREATE TABLE nope (x INTEGER)")
        finally:
            con.close()

    def test_identity_no_fts_is_ours(self):
        init_db(self.db_path, allow_no_fts=True, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            ident = identify(con)
            self.assertEqual(ident.state, "ours")
            self.assertFalse(ident.fts_enabled)
        finally:
            con.close()

    def test_identity_requires_fts_objects_when_enabled(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("DROP TRIGGER notes_ai")
        con.close()
        ro = open_db(self.db_path, mode="ro")
        try:
            ident = identify(ro)
            self.assertEqual(ident.state, "corrupt")
            self.assertIn("notes_ai", ident.missing)
        finally:
            ro.close()

    def test_init_no_fts_creates_no_fts_objects(self):
        init_db(self.db_path, allow_no_fts=True, clock=CLOCK)
        con = open_db(self.db_path, mode="ro")
        try:
            names = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
        finally:
            con.close()
        self.assertNotIn("notes_fts", names)
        self.assertNotIn("notes_ai", names)

    def test_schema_statements_with_fts_flag(self):
        with_fts = schema_statements("unicode61", with_fts=True)
        without = schema_statements("unicode61", with_fts=False)
        self.assertEqual(len(with_fts) - len(without), 4)
        self.assertEqual(without, CORE_STATEMENTS)
        self.assertFalse(any("notes_fts" in stmt for stmt in without))

    def test_fk_enabled_on_every_connection(self):
        init_db(self.db_path, clock=CLOCK)
        for mode in ("ro", "rw"):
            con = open_db(self.db_path, mode=mode)
            try:
                self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            finally:
                con.close()

    def test_identify_ro_leaves_wal_bytes(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "wal content")
        source_db = self.db_path
        target_dir = os.path.join(self.tmp, "copy")
        os.makedirs(target_dir)
        for suffix in ("", "-wal"):
            if os.path.exists(source_db + suffix):
                shutil.copy2(source_db + suffix, os.path.join(
                    target_dir, "copy.db" + suffix))
        copy_path = os.path.join(target_dir, "copy.db")
        db_before = _sha(copy_path)
        wal_path = copy_path + "-wal"
        wal_before = _sha(wal_path) if os.path.exists(wal_path) else None
        con = open_db(copy_path, mode="ro")
        try:
            identify(con)
        finally:
            con.close()
        self.assertEqual(_sha(copy_path), db_before)
        if wal_before is not None:
            self.assertEqual(_sha(wal_path), wal_before)

    def test_init_reset_removes_wal_shm(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "wal content")
        result = init_db(self.db_path, reset=True, clock=CLOCK)
        self.assertTrue(result.created)
        self.assertFalse(os.path.exists(self.db_path + "-wal"))
        self.assertFalse(os.path.exists(self.db_path + "-shm"))

    def test_open_db_isolation_level_none(self):
        init_db(self.db_path, clock=CLOCK)
        for mode in ("ro", "rw"):
            con = open_db(self.db_path, mode=mode)
            try:
                self.assertIsNone(con.isolation_level)
            finally:
                con.close()



if __name__ == "__main__":
    unittest.main()
