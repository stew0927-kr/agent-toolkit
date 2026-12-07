"""tests.test_regressions — 회귀 28건(적대적 게이트 포함)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import sqlite3
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from bridge_mem import cli
from bridge_mem import fts as ftsmod
from bridge_mem.errors import (BridgeMemError, IntegrityFailure, UsageError,
                               ValidationError, VectorError)
from bridge_mem.jsonio import dumps
from bridge_mem.memory import Memory
from bridge_mem.models import NoteInput
from bridge_mem.store import identify, init_db, open_db
from bridge_mem.text import content_hash
from bridge_mem.timeutil import ManualClock, parse_ts
from bridge_mem.vector import pack_vector, parse_vector
from tests.helpers import BASE_MS, TempDirTest, add_note, make_db

CLOCK = ManualClock(BASE_MS)


def _sha(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _run(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    old = __import__("sys").stdin
    if stdin_text is not None:
        __import__("sys").stdin = io.StringIO(stdin_text)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(argv)
            except SystemExit as exc:
                code = int(exc.code or 0)
    finally:
        __import__("sys").stdin = old
    return code, out.getvalue(), err.getvalue()


class TestRegressions(TempDirTest):
    def test_nul_in_summary(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.add(NoteInput(summary="a\x00b"))
            self.assertEqual(ctx.exception.code, "BM-U013")

    def test_crlf_detail_hash(self):
        with make_db(self.tmp) as mem:
            first = mem.add(NoteInput(summary="same", detail="line1\nline2"))
            second = mem.add(NoteInput(summary="same", detail="line1\r\nline2"),
                             dedupe=True)
            self.assertEqual(second.id, first.id)
            self.assertTrue(second.dedupe_hit)

    def test_nfd_summary_search(self):
        import unicodedata
        with make_db(self.tmp) as mem:
            add_note(mem, unicodedata.normalize("NFD", "확률과통계 기말"))
            result = mem.search("확률과통계")
            self.assertEqual(len(result.ranked), 1)

    def test_long_detail(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.add(NoteInput(summary="long", detail="d" * 100001))
            self.assertEqual(ctx.exception.code, "BM-E106")

    def test_emoji_query(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "some note")
            with self.assertRaises(ValidationError) as ctx:
                mem.search("😀😀")
            self.assertEqual(ctx.exception.code, "BM-E101")

    def test_quote_query(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limit applied")
            for query in ('"', "OR", "NEAR(", "a:b", "foo:*", "-x", 'he said "hi"'):
                try:
                    mem.search(query)
                except BridgeMemError as exc:
                    self.assertEqual(exc.code, "BM-E101")
                    self.assertNotIn("syntax error", exc.message)

    def test_huge_query(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.search("x" * 2001)
            self.assertEqual(ctx.exception.code, "BM-E102")

    def test_zero_max_chars(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            with self.assertRaises(UsageError) as ctx:
                mem.search("one", max_chars=0)
            self.assertEqual(ctx.exception.code, "BM-U009")

    def test_limit_zero(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.search("one", limit=0)
            self.assertEqual(ctx.exception.code, "BM-U009")

    def test_candidates_lt_limit(self):
        init_db(self.db_path, clock=CLOCK)
        code, _, err = _run(["search", "--db", self.db_path, "x",
                             "--limit", "60", "--candidates", "10"])
        self.assertEqual(code, 1)
        self.assertIn("BM-U009", err)

    def test_depth_negative(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.search("one", chain_depth=-1)
            self.assertEqual(ctx.exception.code, "BM-U009")

    def test_rrf_k_zero(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.search("one", rrf_k=0)
            self.assertEqual(ctx.exception.code, "BM-U009")

    def test_vector_nan_json(self):
        path = os.path.join(self.tmp, "nan.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("[NaN, 1.0]")
        with self.assertRaises(UsageError) as ctx:
            parse_vector(path)
        self.assertEqual(ctx.exception.code, "BM-U014")

    def test_vector_inf_overflow(self):
        with self.assertRaises(VectorError) as ctx:
            pack_vector((1e39, 0.0))
        self.assertEqual(ctx.exception.code, "BM-E402")

    def test_duplicate_content_dedupe(self):
        with make_db(self.tmp) as mem:
            first = mem.add(NoteInput(summary="dup", kind="decision"))
            second = mem.add(NoteInput(summary="dup", kind="decision"), dedupe=True)
            self.assertEqual(first.id, second.id)

    def test_clock_backwards(self):
        with make_db(self.tmp) as mem:
            first = add_note(mem, "one")
            mem.clock.set(BASE_MS - 100_000)
            second = add_note(mem, "two")
            self.assertGreater(second, first)

    def test_ts_2100_rejected(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(UsageError) as ctx:
                mem.add(NoteInput(summary="future", ts=4102444800000))
            self.assertEqual(ctx.exception.code, "BM-U005")
        with self.assertRaises(UsageError):
            parse_ts("2100-01-01T00:00:00+00:00", tz=__import__("datetime").timezone.utc,
                     now_ms=0)

    def test_foreign_db_untouched(self):
        path = os.path.join(self.tmp, "foreign.db")
        con = sqlite3.connect(path, isolation_level=None)
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.execute("PRAGMA user_version=1")
        con.close()
        before = _sha(path)
        code, _, _ = _run(["init", "--db", path])
        self.assertEqual(code, 6)
        self.assertEqual(_sha(path), before)

    def test_ro_no_create(self):
        missing = os.path.join(self.tmp, "missing.db")
        code, _, _ = _run(["search", "--db", missing, "x"])
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(missing))

    def test_fts_deleted_row(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            con = sqlite3.connect(self.db_path, isolation_level=None)
            try:
                con.execute("DELETE FROM notes_fts")
                self.assertNotEqual(ftsmod.drift(con)[0], ftsmod.drift(con)[1])
            finally:
                con.close()

    def test_missing_trigger_add_rolls_back(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "first")
            con = sqlite3.connect(self.db_path, isolation_level=None)
            con.execute("DROP TRIGGER notes_ai")
            con.close()
            with self.assertRaises(IntegrityFailure) as ctx:
                mem.add(NoteInput(summary="should roll back"))
            self.assertEqual(ctx.exception.code, "BM-I602")
            self.assertEqual(mem.stats().notes, 1)

    def test_truncated_detail_boundary(self):
        with make_db(self.tmp) as mem:
            note_id = add_note(mem, "summary", detail="가나다 " * 2000)
            result = mem.render([note_id], max_chars=1000, raw_chars=300)
            self.assertIn("…[+", result.text)
            encoded = result.text.encode("utf-8")
            self.assertEqual(encoded.decode("utf-8"), result.text)

    def test_many_notes_smoke(self):
        with make_db(self.tmp) as mem:
            notes = [NoteInput(summary=f"한글 문서 {index} rate limit",
                               session_id=f"s{index % 10}") for index in range(2000)]
            mem.add_batch(notes, atomic=True)
        with Memory(self.db_path, clock=CLOCK) as mem:
            started = time.perf_counter()
            result = mem.search("rate limit", limit=10)
            elapsed = time.perf_counter() - started
            self.assertGreater(len(result.ranked), 0)
            self.assertLess(elapsed, 2.0)

    def test_json_nan_rejected(self):
        with self.assertRaises(ValueError):
            dumps({"x": float("nan")})

    def test_init_foreign_wal_bytes_identical(self):
        source = os.path.join(self.tmp, "src.db")
        con = sqlite3.connect(source, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.execute("PRAGMA user_version=1")
        target = os.path.join(self.tmp, "target.db")
        shutil.copy2(source, target)
        shutil.copy2(source + "-wal", target + "-wal")
        con.close()
        db_before = _sha(target)
        wal_before = _sha(target + "-wal")
        code, _, _ = _run(["init", "--db", target])
        self.assertEqual(code, 6)
        self.assertEqual(_sha(target), db_before)
        self.assertEqual(_sha(target + "-wal"), wal_before)

    def test_add_after_foreign_scan(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            mem.search("one")
            result = mem.add(NoteInput(summary="two"))
            self.assertTrue(result.created)

    def test_no_fts_end_to_end(self):
        code, _, err = _run(["init", "--db", self.db_path, "--no-fts"])
        self.assertEqual(code, 0, err)
        self.assertEqual(_run(["add", "--db", self.db_path, "--summary", "one"])[0], 0)
        self.assertEqual(_run(["add", "--db", self.db_path, "--summary", "two"])[0], 0)
        code, out, _ = _run(["search", "--db", self.db_path, "one", "--json"])
        self.assertEqual(code, 0)
        code, _, _ = _run(["doctor", "--db", self.db_path])
        self.assertEqual(code, 0)

    def test_like_short_korean_mixed(self):
        with make_db(self.tmp) as mem:
            korean = add_note(mem, "확률과통계 기말고사 준비")
            add_note(mem, "rate limit rule")
            result = mem.search("확률 rate")
            self.assertIn(korean, [item.note.id for item in result.ranked])
            self.assertEqual(result.channels.like, "used:partial")


if __name__ == "__main__":
    unittest.main()
