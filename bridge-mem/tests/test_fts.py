"""tests.test_fts — FTS/LIKE 채널 35건."""

from __future__ import annotations

import sqlite3
import unittest

from bridge_mem import fts as ftsmod
from bridge_mem.errors import UsageError
from bridge_mem.models import Filters
from bridge_mem.text import build_match, query_terms
from tests.helpers import TempDirTest, add_note, make_db


class _BrokenConnection:
    def execute(self, *args, **kwargs):
        raise sqlite3.OperationalError("no such module: fts5")


class TestFts(TempDirTest):
    def test_probe_ok(self):
        con = sqlite3.connect(":memory:")
        try:
            probe = ftsmod.probe_fts5(con)
        finally:
            con.close()
        self.assertTrue(probe.available)
        self.assertIsNone(probe.error)

    def test_probe_missing_module(self):
        probe = ftsmod.probe_fts5(_BrokenConnection())
        self.assertFalse(probe.available)
        self.assertIn("fts5", probe.error)

    def test_match_quote_only(self):
        self.assertEqual(query_terms('"', tokenizer="unicode61"), [])
        self.assertEqual(build_match([]), "")

    def test_match_or_operator(self):
        self.assertEqual(build_match(query_terms("OR", tokenizer="unicode61")), '"OR"')

    def test_match_near(self):
        self.assertEqual(query_terms("NEAR(", tokenizer="unicode61"), ["NEAR"])

    def test_match_star(self):
        self.assertEqual(query_terms("foo:*", tokenizer="unicode61"), ["foo"])

    def test_match_colon(self):
        self.assertEqual(query_terms("a:b", tokenizer="unicode61"), ["a", "b"])

    def test_match_dash_plus(self):
        self.assertEqual(query_terms("-a +b", tokenizer="unicode61"), ["a", "b"])

    def test_tokenizer_clause_whitelist(self):
        self.assertEqual(set(ftsmod.TOKENIZERS),
                         {"unicode61 remove_diacritics 2", "unicode61", "porter",
                          "trigram"})

    def test_create_fts_and_triggers(self):
        with make_db(self.tmp) as mem:
            names = {row[0] for row in mem._ro.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'")}
            self.assertEqual(names, {"notes_ai", "notes_au", "notes_ad"})

    def test_actual_tokenizer_from_sql(self):
        with make_db(self.tmp) as mem:
            self.assertEqual(ftsmod.actual_tokenizer(mem._ro),
                             "unicode61 remove_diacritics 2")

    def test_actual_tokenizer_none(self):
        with make_db(self.tmp, no_fts=True) as mem:
            self.assertIsNone(ftsmod.actual_tokenizer(mem._ro))

    def test_count_rows(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            add_note(mem, "two")
            self.assertEqual(ftsmod.count_rows(mem._ro), 2)

    def test_bm25_rank_order(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "unrelated content")
            wanted = add_note(mem, "rate limiting is required")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["rate", "limiting"]),
                                       limit=10, filters=Filters())
            self.assertEqual(hits[0].note_id, wanted)

    def test_bm25_weights_applied(self):
        with make_db(self.tmp) as mem:
            in_summary = add_note(mem, "zebra appears in the summary")
            in_source = add_note(mem, "plain text", source_ref="zebra/path.txt")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["zebra"]), limit=10,
                                       filters=Filters())
            self.assertEqual(hits[0].note_id, in_summary)
            self.assertGreater(hits[0].score, hits[1].score)
            self.assertEqual(hits[1].note_id, in_source)

    def test_bm25_tie_break(self):
        with make_db(self.tmp) as mem:
            older = add_note(mem, "same text here")
            mem.clock.advance(10_000)
            newer = add_note(mem, "same text here")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["same"]), limit=10,
                                       filters=Filters())
            self.assertEqual([h.note_id for h in hits], [newer, older])

    def test_bm25_korean_exact(self):
        with make_db(self.tmp) as mem:
            wanted = add_note(mem, "확률과통계 기말고사는 12월 11일")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["확률과통계"]), limit=10,
                                       filters=Filters())
            self.assertEqual(hits[0].note_id, wanted)

    def test_bm25_korean_partial_zero(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "확률과통계 기말고사")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["확률"]), limit=10,
                                       filters=Filters())
            self.assertEqual(hits, [])

    def test_trigram_korean_three(self):
        with make_db(self.tmp, tokenizer="trigram") as mem:
            wanted = add_note(mem, "확률과통계 시험")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["확률과"]), limit=10,
                                       filters=Filters())
            self.assertEqual(hits[0].note_id, wanted)

    def test_trigram_korean_two_zero(self):
        with make_db(self.tmp, tokenizer="trigram") as mem:
            add_note(mem, "확률과통계 시험")
            self.assertEqual(ftsmod.bm25_channel(mem._ro, build_match(["확률"]),
                                                 limit=10, filters=Filters()), [])

    def test_like_channel_korean(self):
        with make_db(self.tmp) as mem:
            wanted = add_note(mem, "확률과통계 시험 준비")
            hits = ftsmod.like_channel(mem._ro, ["확률"], limit=10, filters=Filters())
            self.assertEqual(hits[0].note_id, wanted)

    def test_like_channel_escape_percent(self):
        with make_db(self.tmp) as mem:
            wanted = add_note(mem, "완료율 100% 달성")
            add_note(mem, "완료율 1000 건")
            hits = ftsmod.like_channel(mem._ro, ["100%"], limit=10, filters=Filters())
            self.assertEqual([h.note_id for h in hits], [wanted])

    def test_like_channel_escape_underscore(self):
        with make_db(self.tmp) as mem:
            wanted = add_note(mem, "변수 a_b 를 고쳤다")
            add_note(mem, "변수 axb 를 고쳤다")
            hits = ftsmod.like_channel(mem._ro, ["a_b"], limit=10, filters=Filters())
            self.assertEqual([h.note_id for h in hits], [wanted])

    def test_like_channel_idf_order(self):
        with make_db(self.tmp) as mem:
            rare = add_note(mem, "희귀어 하나만 있다")
            for index in range(5):
                add_note(mem, f"흔한어 문서 {index}")
            hits = ftsmod.like_channel(mem._ro, ["희귀어", "흔한어"], limit=10,
                                       filters=Filters())
            self.assertEqual(hits[0].note_id, rare)

    def test_like_channel_empty_terms(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "anything")
            self.assertEqual(ftsmod.like_channel(mem._ro, [], limit=10,
                                                 filters=Filters()), [])

    def test_reindex_restores(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            add_note(mem, "two")
            con = mem._ro
            wcon = sqlite3.connect(mem.path, isolation_level=None)
            try:
                wcon.execute("DELETE FROM notes_fts")
                self.assertEqual(ftsmod.count_rows(wcon), 0)
                ftsmod.reindex(wcon)
                self.assertEqual(ftsmod.count_rows(wcon), 2)
            finally:
                wcon.close()

    def test_rebuild_does_not_restore(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            wcon = sqlite3.connect(mem.path, isolation_level=None)
            try:
                wcon.execute("DELETE FROM notes_fts")
                wcon.execute("INSERT INTO notes_fts(notes_fts) VALUES('rebuild')")
                self.assertEqual(ftsmod.count_rows(wcon), 0)
            finally:
                wcon.close()

    def test_drift_detected(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
            wcon = sqlite3.connect(mem.path, isolation_level=None)
            try:
                wcon.execute("DELETE FROM notes_fts")
                fts_count, notes_count, missing = ftsmod.drift(wcon)
                self.assertEqual((fts_count, notes_count, missing), (0, 1, 1))
            finally:
                wcon.close()

    def test_filters_combined(self):
        with make_db(self.tmp) as mem:
            keep = add_note(mem, "target alpha", kind="rule", session_id="s1")
            add_note(mem, "target beta", kind="observation", session_id="s1")
            add_note(mem, "target gamma", kind="rule", session_id="s2")
            filters = Filters(kinds=("rule",), session="s1", since_ms=0)
            hits = ftsmod.bm25_channel(mem._ro, build_match(["target"]), limit=10,
                                       filters=filters)
            self.assertEqual([h.note_id for h in hits], [keep])

    def test_no_fts_mode_like_only(self):
        with make_db(self.tmp, no_fts=True) as mem:
            add_note(mem, "확률과통계 시험")
            hits = ftsmod.like_channel(mem._ro, ["확률"], limit=10, filters=Filters())
            self.assertEqual(len(hits), 1)

    def test_like_channel_presence_score(self):
        with make_db(self.tmp) as mem:
            once = add_note(mem, "repeatword appears once")
            many = add_note(mem, "repeatword " * 10)
            hits = ftsmod.like_channel(mem._ro, ["repeatword"], limit=10,
                                       filters=Filters())
            scores = {hit.note_id: hit.score for hit in hits}
            self.assertEqual(scores[once], scores[many])

    def test_like_fallback_partial_terms(self):
        with make_db(self.tmp) as mem:
            korean = add_note(mem, "확률과통계 시험")
            add_note(mem, "rate limit rule")
            result = mem.search("확률 rate")
            self.assertEqual(result.channels.like, "used:partial")
            self.assertIn(korean, [item.note.id for item in result.ranked])

    def test_like_channel_used_partial_report(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "확률과통계 시험")
            add_note(mem, "rate limit rule")
            result = mem.search("확률 rate")
            self.assertEqual(result.channels.like_terms, ("확률",))

    def test_bm25_join_on_note_id(self):
        with make_db(self.tmp) as mem:
            wanted = add_note(mem, "unique marker term")
            hits = ftsmod.bm25_channel(mem._ro, build_match(["marker"]), limit=10,
                                       filters=Filters())
            self.assertEqual(hits[0].note_id, wanted)
            row = mem.get(wanted)
            self.assertEqual(row.id, wanted)

    def test_no_fts_add_works(self):
        with make_db(self.tmp, no_fts=True) as mem:
            note_id = add_note(mem, "no fts note")
            tables = {row[0] for row in mem._ro.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("notes_fts", tables)
            self.assertIsNotNone(mem.get(note_id))


if __name__ == "__main__":
    unittest.main()
