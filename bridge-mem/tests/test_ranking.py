"""tests.test_ranking — RRF·슬롯·규칙 22건."""

from __future__ import annotations

import unittest

from bridge_mem.errors import UsageError
from bridge_mem.models import Hit
from bridge_mem.ranking import (fuse, plan_rules, rrf_score, select_raw_slots,
                                sort_selected)
from tests.helpers import BASE_MS, TempDirTest, add_note, make_db, make_note


def hit(note_id: str, rank: int, score: float = 1.0) -> Hit:
    return Hit(note_id=note_id, rank=rank, score=score)


class TestRanking(TempDirTest):
    def test_rrf_two_channels(self):
        notes = {"a": make_note("a", ts=BASE_MS + 3)}
        ranked = fuse({"bm25": [hit("a", 1)], "cosine": [hit("a", 3)]},
                      k=60, limit=10, notes=notes)
        self.assertAlmostEqual(ranked[0].rrf, round(1 / 61 + 1 / 63, 12))
        self.assertEqual(ranked[0].channel_ranks, {"bm25": 1, "cosine": 3})

    def test_rrf_single_channel(self):
        notes = {"a": make_note("a")}
        ranked = fuse({"bm25": [hit("a", 1)]}, k=60, limit=10, notes=notes)
        self.assertEqual(ranked[0].rrf, round(1 / 61, 12))

    def test_rrf_missing_channel_zero(self):
        notes = {"a": make_note("a")}
        ranked = fuse({"bm25": [hit("a", 5)]}, k=60, limit=10, notes=notes)
        self.assertEqual(ranked[0].channel_ranks, {"bm25": 5})
        self.assertEqual(ranked[0].rrf, round(1 / 65, 12))

    def test_rrf_k_validation(self):
        with self.assertRaises(UsageError) as ctx:
            fuse({}, k=0, limit=10, notes={})
        self.assertEqual(ctx.exception.code, "BM-U009")
        with self.assertRaises(UsageError):
            rrf_score([1], k=0)

    def test_rrf_tie_break_ts(self):
        notes = {"old": make_note("old", ts=BASE_MS), "new": make_note("new", ts=BASE_MS + 1)}
        ranked = fuse({"bm25": [hit("old", 2), hit("new", 2)]}, k=60, limit=10,
                      notes=notes)
        self.assertEqual([item.note.id for item in ranked], ["new", "old"])

    def test_rrf_tie_break_id(self):
        notes = {"a": make_note("a"), "b": make_note("b")}
        ranked = fuse({"bm25": [hit("b", 2), hit("a", 2)]}, k=60, limit=10, notes=notes)
        self.assertEqual([item.note.id for item in ranked], ["a", "b"])

    def test_rrf_rounding(self):
        notes = {"a": make_note("a")}
        ranked = fuse({"bm25": [hit("a", 3)]}, k=60, limit=10, notes=notes)
        self.assertEqual(ranked[0].rrf, round(1 / 63, 12))
        self.assertEqual(len(str(ranked[0].rrf).split(".")[1]), 12)

    def test_fuse_limit(self):
        notes = {name: make_note(name) for name in ("a", "b", "c")}
        ranked = fuse({"bm25": [hit("a", 1), hit("b", 2), hit("c", 3)]},
                      k=60, limit=2, notes=notes)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0].note.id, "a")

    def test_fuse_preserves_notes(self):
        note = make_note("a")
        ranked = fuse({"bm25": [hit("a", 1)]}, k=60, limit=10, notes={"a": note})
        self.assertIs(ranked[0].note, note)

    def test_raw_slots_cosine_order(self):
        notes = {"a": make_note("a", detail="d"), "b": make_note("b", detail="d")}
        ranked = fuse({"bm25": [hit("a", 1), hit("b", 2)],
                       "cosine": [hit("b", 1), hit("a", 2)]}, k=60, limit=10,
                      notes=notes)
        self.assertEqual(select_raw_slots(ranked, r=1, notes=notes), ("b",))

    def test_raw_slots_without_vectors(self):
        notes = {"a": make_note("a", detail="d"), "b": make_note("b", detail="d")}
        ranked = fuse({"bm25": [hit("a", 1), hit("b", 2)]}, k=60, limit=10, notes=notes)
        self.assertEqual(select_raw_slots(ranked, r=1, notes=notes), ("a",))

    def test_raw_slots_skips_no_detail(self):
        notes = {"a": make_note("a"), "b": make_note("b", detail="d")}
        ranked = fuse({"bm25": [hit("a", 1), hit("b", 2)]}, k=60, limit=10, notes=notes)
        self.assertEqual(select_raw_slots(ranked, r=1, notes=notes), ("b",))

    def test_raw_slots_zero(self):
        notes = {"a": make_note("a", detail="d")}
        ranked = fuse({"bm25": [hit("a", 1)]}, k=60, limit=10, notes=notes)
        self.assertEqual(select_raw_slots(ranked, r=0, notes=notes), ())

    def test_sort_desc(self):
        notes = {"old": make_note("old", ts=BASE_MS), "new": make_note("new", ts=BASE_MS + 1)}
        ranked = fuse({"bm25": [hit("old", 1), hit("new", 2)]}, k=60, limit=10,
                      notes=notes)
        self.assertEqual([item.note.id for item in sort_selected(ranked, order="desc")],
                         ["new", "old"])

    def test_sort_asc(self):
        notes = {"old": make_note("old", ts=BASE_MS), "new": make_note("new", ts=BASE_MS + 1)}
        ranked = fuse({"bm25": [hit("old", 1), hit("new", 2)]}, k=60, limit=10,
                      notes=notes)
        self.assertEqual([item.note.id for item in sort_selected(ranked, order="asc")],
                         ["old", "new"])

    def test_plan_rules_collapse(self):
        first = make_note("a", kind="rule", summary="Always  run tests", ts=BASE_MS + 1)
        second = make_note("b", kind="rule", summary="always run tests", ts=BASE_MS)
        plan = plan_rules([], [first, second], max_rules=20)
        self.assertEqual([rule.note.id for rule in plan.user], ["a"])
        self.assertEqual(plan.duplicates, 1)

    def test_plan_rules_newest_kept(self):
        older = make_note("a", kind="rule", summary="same", ts=BASE_MS)
        newer = make_note("b", kind="rule", summary="same", ts=BASE_MS + 10)
        plan = plan_rules([], [older, newer], max_rules=20)
        self.assertEqual(plan.user[0].note.id, "b")

    def test_plan_rules_duplicates_count(self):
        notes = [make_note(name, kind="rule", summary="dup rule", ts=BASE_MS + i)
                 for i, name in enumerate(("a", "b", "c"))]
        plan = plan_rules(notes, [], max_rules=20)
        self.assertEqual(plan.duplicates, 2)

    def test_plan_rules_cap(self):
        notes = [make_note(f"{i:02d}", kind="rule", summary=f"rule {i}", ts=BASE_MS + i)
                 for i in range(25)]
        plan = plan_rules([], notes, max_rules=20)
        self.assertEqual(len(plan.user), 20)
        self.assertEqual(len(plan.truncated), 5)

    def test_ranked_order_matches_limit(self):
        notes = {name: make_note(name) for name in ("a", "b", "c")}
        hits = [hit("a", 1), hit("b", 2), hit("c", 3)]
        ranked = fuse({"bm25": hits}, k=60, limit=3, notes=notes)
        self.assertEqual(len(ranked), 3)
        self.assertEqual(len({item.note.id for item in ranked}), 3)

    def test_fuse_uses_note_ts(self):
        notes = {"old": make_note("old", ts=BASE_MS), "new": make_note("new", ts=BASE_MS + 5)}
        ranked = fuse({"bm25": [hit("old", 2)], "cosine": [hit("new", 2)]},
                      k=60, limit=10, notes=notes)
        self.assertEqual(ranked[0].note.id, "new")

    def test_cosine_cut_tie_break(self):
        with make_db(self.tmp) as mem:
            first = add_note(mem, "vector one", vector=(1.0, 0.0))
            mem.clock.advance(10_000)
            second = add_note(mem, "vector two", vector=(1.0, 0.0))
            result = mem.search("vector", vector=(1.0, 0.0))
            self.assertEqual([item.note.id for item in result.ranked][:2],
                             [second, first])


if __name__ == "__main__":
    unittest.main()
