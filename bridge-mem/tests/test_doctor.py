"""tests.test_doctor — 진단 17건."""

from __future__ import annotations

import sqlite3
import unittest

from bridge_mem.doctor import run_doctor
from bridge_mem.ids import build_ulid
from bridge_mem.store import init_db
from bridge_mem.text import content_hash
from bridge_mem.timeutil import ManualClock
from tests.helpers import BASE_MS, TempDirTest, add_note, make_db

CLOCK = ManualClock(BASE_MS)


def _raw(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    return con


def _insert(con, note_id: str, prev: str | None = None, *, kind="observation",
            summary="x", ts=BASE_MS, blob=None, dim=None, norm=None) -> None:
    digest = content_hash(kind=kind, ts=ts, session_id=None, summary=summary,
                          detail=None, source_ref=None)
    con.execute(
        "INSERT INTO notes(id, prev_id, ts, kind, summary, content_hash, created_at, "
        "rule_source, vector_blob, vector_dim, vector_norm) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (note_id, prev, ts, kind, summary, digest, ts, "user", blob, dim, norm))


def _check(report, check_id):
    return next(check for check in report.checks if check.id == check_id)


class TestDoctor(TempDirTest):
    def test_d01_pass(self):
        init_db(self.db_path, clock=CLOCK)
        report = run_doctor(self.db_path)
        self.assertTrue(report.ok)
        self.assertEqual(_check(report, "D01").severity, "pass")

    def test_d03_future_version_fail(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA user_version=2")
        con.close()
        report = run_doctor(self.db_path)
        self.assertFalse(report.ok)
        self.assertEqual(_check(report, "D03").severity, "fail")

    def test_d06_drift_fix(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
        con = _raw(self.db_path)
        con.execute("DELETE FROM notes_fts")
        con.close()
        report = run_doctor(self.db_path, fix=True)
        self.assertEqual(_check(report, "D06").severity, "fixed")
        self.assertGreaterEqual(report.fixed, 1)
        self.assertTrue(run_doctor(self.db_path).ok)

    def test_d07_missing_trigger_fix(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("DROP TRIGGER notes_ai")
        con.close()
        report = run_doctor(self.db_path, fix=True)
        self.assertEqual(_check(report, "D07").severity, "fixed")
        con = sqlite3.connect(self.db_path)
        try:
            trigger = con.execute(
                "SELECT name FROM sqlite_master WHERE name='notes_ai'").fetchone()
        finally:
            con.close()
        self.assertIsNotNone(trigger)

    def test_d09_missing_index_fix(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("DROP INDEX idx_notes_ts")
        con.close()
        report = run_doctor(self.db_path, fix=True)
        self.assertEqual(_check(report, "D09").severity, "fixed")

    def test_d10_multi_head_warn(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA ignore_check_constraints=ON")
        _insert(con, build_ulid(BASE_MS, 1), None)
        _insert(con, build_ulid(BASE_MS, 2), None)
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D10").severity, "warn")
        self.assertTrue(report.ok)

    def test_d11_cycle_fail(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA ignore_check_constraints=ON")
        ids = [build_ulid(BASE_MS, n) for n in (1, 2, 3)]
        _insert(con, ids[0], ids[2])
        _insert(con, ids[1], ids[0])
        _insert(con, ids[2], ids[1])
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D11").severity, "fail")
        self.assertFalse(report.ok)

    def test_d12_vector_null_mix_fail(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA ignore_check_constraints=ON")
        _insert(con, build_ulid(BASE_MS, 1), None, blob=b"\x00\x00\x80?")
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D12").severity, "fail")

    def test_d13_dim_mismatch_fail(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("UPDATE meta SET value='4' WHERE key='embedding_dim'")
        _insert(con, build_ulid(BASE_MS, 1), None, blob=b"\x00\x00\x80?" * 3,
                dim=3, norm=1.0)
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D13").severity, "fail")

    def test_d15_wal_fix(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA journal_mode=DELETE")
        con.close()
        report = run_doctor(self.db_path, fix=True)
        self.assertIn(_check(report, "D15").severity, ("fixed", "pass"))
        con = _raw(self.db_path)
        try:
            self.assertEqual(str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower(),
                             "wal")
        finally:
            con.close()

    def test_d17_integrity(self):
        init_db(self.db_path, clock=CLOCK)
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D17").severity, "pass")

    def test_d20_tokenizer_mismatch(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("UPDATE meta SET value='porter' WHERE key='fts_tokenizer'")
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D20").severity, "fail")

    def test_deep_hash_sample(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            for index in range(150):
                add_note(mem, f"note {index}")
        con = _raw(self.db_path)
        con.execute("UPDATE notes SET content_hash=? WHERE id=(SELECT id FROM notes "
                    "ORDER BY id LIMIT 1)", ("sha256:" + "a" * 64,))
        con.close()
        report = run_doctor(self.db_path, deep=True)
        self.assertEqual(_check(report, "D21").severity, "fail")

    def test_fix_is_idempotent(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
        first = run_doctor(self.db_path, fix=True)
        second = run_doctor(self.db_path, fix=True)
        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertEqual(second.fixed, 0)

    def test_d06_mapping_mismatch(self):
        init_db(self.db_path, clock=CLOCK)
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
        con = _raw(self.db_path)
        con.execute("UPDATE notes_fts SET note_id='X'")
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D06").severity, "fail")
        fixed = run_doctor(self.db_path, fix=True)
        self.assertEqual(_check(fixed, "D06").severity, "fixed")

    def test_d11_max_depth_exceeded(self):
        init_db(self.db_path, clock=CLOCK)
        con = _raw(self.db_path)
        con.execute("PRAGMA ignore_check_constraints=ON")
        head = build_ulid(BASE_MS, 1)
        ids = [build_ulid(BASE_MS, n) for n in (2, 3, 4)]
        _insert(con, head, None)
        _insert(con, ids[0], head)
        _insert(con, ids[1], ids[0])
        _insert(con, ids[2], ids[1])
        con.execute("UPDATE notes SET prev_id=? WHERE id=?", (ids[2], ids[0]))
        con.close()
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D11").severity, "fail")

    def test_d05_no_fts_intentional_warn(self):
        init_db(self.db_path, allow_no_fts=True, clock=CLOCK)
        report = run_doctor(self.db_path)
        self.assertEqual(_check(report, "D05").severity, "warn")
        self.assertTrue(report.ok)


if __name__ == "__main__":
    unittest.main()
