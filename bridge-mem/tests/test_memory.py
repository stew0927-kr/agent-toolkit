"""tests.test_memory — Memory 34건."""

from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

from bridge_mem import memory as memory_mod
from bridge_mem.errors import (ChainError, IntegrityFailure, NotFoundError,
                               UsageError, VectorError)
from bridge_mem.models import NoteInput
from bridge_mem.store import open_db, read_meta, transaction as real_transaction
from bridge_mem.text import content_hash
from tests.helpers import BASE_MS, TempDirTest, add_note, make_db


def _cyclic(path: str) -> None:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    con.execute("PRAGMA ignore_check_constraints=ON")
    for number, note_id in enumerate(("00000000000000000000000001",
                                      "00000000000000000000000002",
                                      "00000000000000000000000003")):
        prev = ("00000000000000000000000003", "00000000000000000000000001",
                "00000000000000000000000002")[number]
        digest = content_hash(kind="observation", ts=BASE_MS, session_id=None,
                              summary="x", detail=None, source_ref=None)
        con.execute(
            "INSERT INTO notes(id, prev_id, ts, kind, summary, content_hash, "
            "created_at, rule_source) VALUES (?,?,?,?,?,?,?,?)",
            (note_id, prev, BASE_MS, "observation", "x", digest, BASE_MS, "user"))
    con.close()


class TestMemory(TempDirTest):
    def test_add_returns_result(self):
        with make_db(self.tmp) as mem:
            result = mem.add(NoteInput(summary="hello"))
            self.assertTrue(result.created)
            self.assertEqual(result.kind, "observation")
            self.assertIsNone(result.prev_id)
            self.assertEqual(result.chain_len, 1)
            self.assertFalse(result.dedupe_hit)
            self.assertTrue(result.content_hash.startswith("sha256:"))

    def test_add_chain_links(self):
        with make_db(self.tmp) as mem:
            first = mem.add(NoteInput(summary="one"))
            second = mem.add(NoteInput(summary="two"))
            self.assertEqual(second.prev_id, first.id)
            self.assertEqual(second.chain_len, 2)

    def test_add_expect_tail_conflict(self):
        with make_db(self.tmp) as mem:
            first = add_note(mem, "one")
            add_note(mem, "two")
            with self.assertRaises(ChainError) as ctx:
                mem.add(NoteInput(summary="three"), prev_id=first)
            self.assertEqual(ctx.exception.code, "BM-E301")

    def test_add_id_injection(self):
        with make_db(self.tmp) as mem:
            injected = "01J9X2K3A0D5F7G9H1J2K3M4N5"
            result = mem.add(NoteInput(summary="injected"), note_id=injected)
            self.assertEqual(result.id, injected)
            self.assertEqual(mem.get(injected).summary, "injected")

    def test_add_duplicate_id(self):
        with make_db(self.tmp) as mem:
            injected = "01J9X2K3A0D5F7G9H1J2K3M4N5"
            mem.add(NoteInput(summary="first"), note_id=injected)
            with self.assertRaises(ChainError) as ctx:
                mem.add(NoteInput(summary="second"), note_id=injected)
            self.assertEqual(ctx.exception.code, "BM-E303")

    def test_add_dedupe_hit(self):
        with make_db(self.tmp) as mem:
            first = mem.add(NoteInput(summary="same content"))
            second = mem.add(NoteInput(summary="same content"), dedupe=True)
            self.assertFalse(second.created)
            self.assertTrue(second.dedupe_hit)
            self.assertEqual(second.id, first.id)
            self.assertIn("BM-W110", [w.code for w in second.warnings])

    def test_add_no_dedupe_creates(self):
        with make_db(self.tmp) as mem:
            first = mem.add(NoteInput(summary="same content"))
            second = mem.add(NoteInput(summary="same content"))
            self.assertTrue(second.created)
            self.assertNotEqual(first.id, second.id)

    def test_add_vector_sets_meta_dim(self):
        with make_db(self.tmp) as mem:
            mem.add(NoteInput(summary="vec", vector=(0.1, 0.2, 0.3)))
            self.assertEqual(read_meta(mem._ro)["embedding_dim"], "3")

    def test_add_vector_dim_conflict(self):
        with make_db(self.tmp) as mem:
            mem.add(NoteInput(summary="vec", vector=(0.1, 0.2)))
            with self.assertRaises(VectorError) as ctx:
                mem.add(NoteInput(summary="vec2", vector=(0.1, 0.2, 0.3)))
            self.assertEqual(ctx.exception.code, "BM-E404")

    def test_add_batch_atomic_rollback(self):
        with make_db(self.tmp) as mem:
            result = mem.add_batch([NoteInput(summary="ok"),
                                    NoteInput(summary="  ")])
            self.assertFalse(result.committed)
            self.assertEqual(result.added, ())
            self.assertEqual(result.errors[0]["line"], 2)
            self.assertEqual(mem.stats().notes, 0)

    def test_add_batch_continue_on_error(self):
        with make_db(self.tmp) as mem:
            result = mem.add_batch([NoteInput(summary=""),
                                    NoteInput(summary="valid")],
                                   atomic=False, continue_on_error=True)
            self.assertEqual(len(result.added), 1)
            self.assertEqual(len(result.errors), 1)
            self.assertEqual(mem.stats().notes, 1)

    def test_add_batch_all_fail(self):
        with make_db(self.tmp) as mem:
            result = mem.add_batch([NoteInput(summary=""), NoteInput(summary="")],
                                   atomic=False, continue_on_error=True)
            self.assertEqual(result.added, ())
            self.assertEqual(len(result.errors), 2)
            self.assertFalse(result.committed)

    def test_get_missing_none(self):
        with make_db(self.tmp) as mem:
            self.assertIsNone(mem.get("0" * 26))

    def test_resolve_prefix_unique(self):
        with make_db(self.tmp) as mem:
            note_id = add_note(mem, "one")
            self.assertEqual(mem.resolve_id(note_id[:10]), note_id)

    def test_resolve_prefix_ambiguous(self):
        with make_db(self.tmp) as mem:
            first = add_note(mem, "one")
            second = add_note(mem, "two")
            shared = 0
            while shared < 26 and first[shared] == second[shared]:
                shared += 1
            self.assertGreaterEqual(shared, 8)
            with self.assertRaises(NotFoundError) as ctx:
                mem.resolve_id(first[:shared])
            self.assertEqual(ctx.exception.code, "BM-E203")

    def test_resolve_prefix_short(self):
        with make_db(self.tmp) as mem:
            with self.assertRaises(NotFoundError) as ctx:
                mem.resolve_id("ABC")
            self.assertEqual(ctx.exception.code, "BM-E204")

    def test_search_empty_results_still_rules(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "always run tests", kind="rule")
            result = mem.search("완전히 무관한 질의")
            self.assertEqual(result.ranked, ())
            self.assertEqual(len(result.pinned), 1)
            self.assertIn("[PINNED RULES]", result.render.text)

    def test_search_bm25_only(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limiting rule")
            result = mem.search("rate")
            self.assertEqual(result.channels.cosine, "skipped:no_vector")
            self.assertEqual(result.channels.bm25, "used")

    def test_search_with_vector(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "rate limiting rule", vector=(1.0, 0.0))
            add_note(mem, "unrelated text", vector=(0.0, 1.0))
            result = mem.search("rate", vector=(1.0, 0.0))
            self.assertEqual(result.channels.cosine, "used")
            self.assertEqual(result.channels.bm25, "used")
            self.assertEqual(result.ranked[0].note.summary, "rate limiting rule")

    def test_search_chain_context(self):
        with make_db(self.tmp) as mem:
            ids = []
            for index in range(3):
                ids.append(add_note(mem, f"note {index} rate"))
                mem.clock.advance(1000)
            result = mem.search("rate", limit=1, chain_depth=1)
            self.assertEqual(result.selected, (ids[2],))
            self.assertIn(ids[1], result.context)

    def test_search_order_asc(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "alpha rate")
            mem.clock.advance(1000)
            add_note(mem, "beta rate")
            result = mem.search("rate", order="asc")
            self.assertEqual(result.order, "asc")
            blocks = [block.note_id for block in result.render.blocks]
            self.assertEqual(blocks[0], result.selected[0])
            self.assertLess(result.render.text.index("alpha rate"),
                            result.render.text.index("beta rate"))

    def test_search_kind_filter(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "alpha rate", kind="observation")
            rule = add_note(mem, "beta rate", kind="rule")
            result = mem.search("rate", kinds=["rule"])
            self.assertEqual([item.note.id for item in result.ranked], [rule])

    def test_search_session_filter(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "alpha rate", session_id="s1")
            wanted = add_note(mem, "beta rate", session_id="s2")
            result = mem.search("rate", session="s2")
            self.assertEqual([item.note.id for item in result.ranked], [wanted])

    def test_search_since_until(self):
        with make_db(self.tmp) as mem:
            old = add_note(mem, "alpha rate")
            mem.clock.advance(100_000)
            new = add_note(mem, "beta rate")
            result = mem.search("rate", since_ms=BASE_MS + 50_000,
                                until_ms=BASE_MS + 200_000)
            self.assertEqual([item.note.id for item in result.ranked], [new])
            self.assertNotIn(old, [item.note.id for item in result.ranked])

    def test_stats_counts(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one", kind="observation", session_id="s1")
            add_note(mem, "two", kind="rule", session_id="s1")
            add_note(mem, "three", kind="decision", session_id="s2", detail="d")
            report = mem.stats()
            self.assertEqual(report.notes, 3)
            self.assertEqual(report.kinds, {"observation": 1, "rule": 1, "decision": 1})
            self.assertEqual(report.sessions, 2)
            self.assertEqual(report.text["with_detail"], 1)

    def test_stats_chain_audit(self):
        with make_db(self.tmp) as mem:
            for index in range(4):
                add_note(mem, f"note {index}")
            report = mem.stats()
            self.assertEqual(report.chains["heads"], 1)
            self.assertEqual(report.chains["longest"], 4)

    def test_write_connection_is_rw(self):
        with make_db(self.tmp) as mem:
            self.assertIsNone(mem._rw)
            self.assertEqual(mem._ro.execute("PRAGMA query_only").fetchone()[0], 1)
            add_note(mem, "one")
            self.assertIsNotNone(mem._rw)
            self.assertEqual(mem._ro.execute("PRAGMA query_only").fetchone()[0], 1)

    def test_batch_single_transaction(self):
        with make_db(self.tmp) as mem:
            calls = {"count": 0}

            def counting(con, **kwargs):
                calls["count"] += 1
                return real_transaction(con, **kwargs)

            with mock.patch.object(memory_mod, "transaction", counting):
                mem.add_batch([NoteInput(summary=f"n{i}") for i in range(3)],
                              atomic=True)
            self.assertEqual(calls["count"], 1)

    def test_batch_continue_after_autocommit(self):
        with make_db(self.tmp) as mem:
            result = mem.add_batch([NoteInput(summary=f"n{i}") for i in range(3)],
                                   atomic=False, continue_on_error=True)
            self.assertEqual(len(result.added), 3)
            self.assertEqual(mem.stats().notes, 3)

    def test_add_refuses_tailless_corrupt_db(self):
        with make_db(self.tmp) as mem:
            pass
        _cyclic(self.db_path)
        with self.assertRaises(IntegrityFailure) as ctx:
            with make_db_reopen(self.db_path) as mem:
                mem.add(NoteInput(summary="new head"))
        self.assertEqual(ctx.exception.code, "BM-I601")
        con = open_db(self.db_path, mode="ro")
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 3)
        finally:
            con.close()

    def test_add_tail_none_empty_db_allowed(self):
        with make_db(self.tmp) as mem:
            result = mem.add(NoteInput(summary="first"))
            self.assertTrue(result.created)

    def test_resolve_prefix_wildcard(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            for prefix in ("01J9X2K%", "01J9_X2K"):
                with self.assertRaises(UsageError) as ctx:
                    mem.resolve_id(prefix)
                self.assertEqual(ctx.exception.code, "BM-U006")

    def test_add_rule_source_imported(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "공식 문서를 먼저 확인하라", kind="rule",
                     rule_source="imported")
            result = mem.search("질의")
            self.assertEqual(result.pinned, ())
            self.assertEqual(len(result.pinned_imported), 1)
            self.assertIn("[PINNED RULES:IMPORTED]", result.render.text)

    def test_add_expect_tail_missing_id(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            missing = "01J9X2K3A0D5F7G9H1J2K3M4N5"
            with self.assertRaises(NotFoundError) as ctx:
                mem.add(NoteInput(summary="two"), prev_id=missing)
            self.assertEqual(ctx.exception.code, "BM-E202")


def make_db_reopen(path: str):
    from bridge_mem.memory import Memory
    return Memory(path)


if __name__ == "__main__":
    unittest.main()
