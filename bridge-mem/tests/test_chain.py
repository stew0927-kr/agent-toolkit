"""tests.test_chain — 체인 25건."""

from __future__ import annotations

import io
import os
import sqlite3
import unittest
from contextlib import redirect_stdout

from bridge_mem import chain as chainmod
from bridge_mem import cli
from bridge_mem.errors import IntegrityFailure, NotFoundError
from bridge_mem.store import init_db, tail_id
from bridge_mem.text import content_hash
from bridge_mem.timeutil import ManualClock
from tests.helpers import BASE_MS, TempDirTest, add_note, fill_chain, make_db

CLOCK = ManualClock(BASE_MS)


def _raw(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    return con


def _insert(con: sqlite3.Connection, note_id: str, prev: str | None) -> None:
    digest = content_hash(kind="observation", ts=BASE_MS, session_id=None,
                          summary="x", detail=None, source_ref=None)
    con.execute(
        "INSERT INTO notes(id, prev_id, ts, kind, summary, content_hash, created_at, "
        "rule_source) VALUES (?,?,?,?,?,?,?,?)",
        (note_id, prev, BASE_MS, "observation", "x", digest, BASE_MS, "user"))


class TestChain(TempDirTest):
    def test_tail_none_empty(self):
        with make_db(self.tmp) as mem:
            self.assertIsNone(tail_id(mem._ro))

    def test_tail_after_append(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            self.assertEqual(tail_id(mem._ro), ids[-1])

    def test_prev_window_depth(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            self.assertEqual(chainmod.prev_window(mem._ro, ids[2], depth=2),
                             [ids[1], ids[0]])

    def test_next_window_depth(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            self.assertEqual(chainmod.next_window(mem._ro, ids[0], depth=2),
                             [ids[1], ids[2]])

    def test_window_center_only(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            window = chainmod.window(mem._ro, ids[1], before=0, after=0)
            self.assertEqual(window.center.id, ids[1])
            self.assertEqual(window.before, ())
            self.assertEqual(window.after, ())
            self.assertEqual([e.distance for e in window.entries], [0])

    def test_expand_multiple_hits(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 5)
            entries = chainmod.expand(mem._ro, [ids[1], ids[3]], depth=1)
            self.assertEqual(set(entries), {ids[0], ids[1], ids[2], ids[3], ids[4]})

    def test_expand_dedupes(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            entries = chainmod.expand(mem._ro, [ids[0], ids[1]], depth=1)
            self.assertEqual(entries[ids[1]].distance, 0)

    def test_expand_depth_zero(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            self.assertEqual(chainmod.expand(mem._ro, [ids[1]], depth=0), {})

    def test_cycle_cannot_be_created(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            con = _raw(mem.path)
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    con.execute("UPDATE notes SET prev_id=? WHERE id=?",
                                (ids[2], ids[0]))
            finally:
                con.close()

    def test_audit_clean(self):
        with make_db(self.tmp) as mem:
            fill_chain(mem, 4)
            report = chainmod.audit(mem._ro)
            self.assertTrue(report.ok)
            self.assertEqual(report.violations, ())

    def test_audit_multi_head(self):
        with make_db(self.tmp) as mem:
            con = _raw(mem.path)
            try:
                _insert(con, "00000000000000000000000001", None)
                _insert(con, "00000000000000000000000002", None)
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertEqual(report.heads, 2)
            self.assertIn("multi_head", report.violations)

    def test_audit_fork(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 2)
            con = _raw(mem.path)
            try:
                con.execute("DROP INDEX uq_notes_prev")
                con.execute("PRAGMA ignore_check_constraints=ON")
                _insert(con, ids[1][:-1] + "Z", ids[0])
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertGreaterEqual(report.forks, 1)
            self.assertIn("fork", report.violations)

    def test_audit_backwards(self):
        with make_db(self.tmp) as mem:
            fill_chain(mem, 1)
            con = _raw(mem.path)
            try:
                con.execute("PRAGMA ignore_check_constraints=ON")
                _insert(con, "00000000000000000000000001", "00000000000000000000000002")
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertGreaterEqual(report.backwards, 1)
            self.assertIn("backwards", report.violations)

    def test_audit_broken_link(self):
        with make_db(self.tmp) as mem:
            con = _raw(mem.path)
            try:
                con.execute("PRAGMA ignore_check_constraints=ON")
                _insert(con, "00000000000000000000000002",
                        "00000000000000000000000001")
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertGreaterEqual(report.breaks, 1)
            self.assertIn("broken_link", report.violations)

    def test_audit_terminates_on_cycle(self):
        with make_db(self.tmp) as mem:
            con = _raw(mem.path)
            try:
                con.execute("PRAGMA ignore_check_constraints=ON")
                _insert(con, "00000000000000000000000001", "00000000000000000000000003")
                _insert(con, "00000000000000000000000002", "00000000000000000000000001")
                _insert(con, "00000000000000000000000003", "00000000000000000000000002")
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertFalse(report.ok)

    def test_load_notes_missing(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 2)
            loaded = chainmod.load_notes(mem._ro, [ids[0], "0" * 26])
            self.assertEqual(list(loaded), [ids[0]])

    def test_load_notes_order(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 3)
            loaded = chainmod.load_notes(mem._ro, [ids[2], ids[0], ids[1]])
            self.assertEqual(list(loaded), [ids[2], ids[0], ids[1]])

    def test_chain_prompt_format(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "첫 번째 관찰", session_id="s09")
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cli.main(["chain", "--db", mem.path, "--tail", "--format", "prompt"])
            self.assertEqual(code, 0)
            self.assertIn("[1]", buffer.getvalue())
            self.assertIn("obs s:s09:", buffer.getvalue())

    def test_depth_limit_respected(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 10)
            window = chainmod.window(mem._ro, ids[-1], before=5, after=0)
            self.assertEqual(len(window.before), 5)

    def test_window_zero_zero(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 5)
            window = chainmod.window(mem._ro, ids[2], before=0, after=0)
            self.assertEqual(window.entries[0].note.id, ids[2])

    def test_entries_sorted(self):
        with make_db(self.tmp) as mem:
            ids = fill_chain(mem, 5)
            window = chainmod.window(mem._ro, ids[2], before=2, after=2)
            self.assertEqual([e.distance for e in window.entries], [-2, -1, 0, 1, 2])
            self.assertEqual([e.note.id for e in window.entries], ids)

    def test_expand_missing_id(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(NotFoundError) as ctx:
                chainmod.expand(mem._ro, ["0" * 26], depth=1)
            self.assertEqual(ctx.exception.code, "BM-E201")

    def test_audit_detects_cycle(self):
        with make_db(self.tmp) as mem:
            con = _raw(mem.path)
            try:
                con.execute("PRAGMA ignore_check_constraints=ON")
                _insert(con, "00000000000000000000000001", "00000000000000000000000003")
                _insert(con, "00000000000000000000000002", "00000000000000000000000001")
                _insert(con, "00000000000000000000000003", "00000000000000000000000002")
            finally:
                con.close()
            report = chainmod.audit(mem._ro)
            self.assertEqual(report.cycles, 3)
            self.assertEqual(report.unreachable, 3)
            self.assertEqual(report.heads, 0)

    def test_audit_cycle_bounded_at_n(self):
        with make_db(self.tmp) as mem:
            fill_chain(mem, 5)
            report = chainmod.audit(mem._ro)
            self.assertEqual(report.max_depth, 4)

    def test_audit_no_cycle_linear_max_depth(self):
        with make_db(self.tmp) as mem:
            self.assertTrue(chainmod.audit(mem._ro).ok)
            fill_chain(mem, 3)
            report = chainmod.audit(mem._ro)
            self.assertTrue(report.ok)
            self.assertEqual(report.max_depth, 2)


if __name__ == "__main__":
    unittest.main()
