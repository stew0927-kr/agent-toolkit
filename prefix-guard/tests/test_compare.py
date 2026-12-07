"""비교·분류 (§7) 테스트."""
from __future__ import annotations

import random
import unittest

from prefix_guard.compare import compare_pair, locate, message_kind, reconcile
from prefix_guard.canon import fingerprints, render
from prefix_guard.models import Cause, Policy, Reconciliation, Severity
from prefix_guard.snapshot import parse_ts
from support import (GREP, MSGS4, READ_FILE, SYS_STATIC, TS1, TS2, WRITE_FILE,
                     pair, record, snapshot, usage_record)

POLICY = Policy()


def _with_messages(messages):
    return record(ts=TS2, messages=messages)


class TestCompare(unittest.TestCase):
    def test_identical_is_ok(self) -> None:
        verdict, prev, cur, *_ = pair(record(ts=TS1), record(ts=TS2))
        self.assertIs(verdict.cause, Cause.OK)
        self.assertEqual(verdict.kind, "identical")
        self.assertEqual(verdict.lost_tokens, 0)
        self.assertEqual(verdict.matched_tokens, verdict.prev_prefix_tokens)

    def test_append_only_is_ok(self) -> None:
        verdict, *_ = pair(record(ts=TS1),
                           _with_messages(MSGS4 + [{"role": "user", "content": "u3"}]))
        self.assertIs(verdict.cause, Cause.OK)
        self.assertEqual(verdict.kind, "append")
        self.assertEqual(verdict.lost_tokens, 0)
        self.assertIsNone(verdict.divergence.msg_index)

    def test_tail_extend_is_ok(self) -> None:
        longer = [dict(MSGS4[0]), dict(MSGS4[1]),
                  dict(MSGS4[2]), {"role": "assistant", "content": "a2 " + "더 긴 답변 " * 5}]
        verdict, prev, cur, prev_r, cur_r, prev_fp, cur_fp = pair(
            _with_messages(MSGS4), _with_messages(longer))
        self.assertIs(verdict.cause, Cause.OK)
        self.assertEqual(verdict.kind, "tail-extend")
        self.assertEqual(verdict.lost_tokens, 0)
        self.assertTrue(verdict.evidence.get("extended"))
        self.assertNotEqual(prev_fp.messages, cur_fp.messages)

    def test_tools_reorder(self) -> None:
        reordered = [WRITE_FILE, READ_FILE, GREP]
        verdict, *_ = pair(record(ts=TS1),
                           record(ts=TS2, tools=reordered))
        self.assertIs(verdict.cause, Cause.TOOLS_ORDER)
        self.assertEqual(verdict.kind, "reorder")
        self.assertEqual(verdict.block, "tools")
        self.assertEqual(verdict.divergence.offset, 20)
        self.assertEqual(verdict.matched_tokens, 6)

    def test_tools_definition(self) -> None:
        changed = [READ_FILE, dict(GREP, description="검색 v2"), WRITE_FILE]
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, tools=changed))
        self.assertIs(verdict.cause, Cause.TOOLS_ORDER)
        self.assertEqual(verdict.kind, "definition")
        self.assertEqual(verdict.evidence.get("changed"), ["grep"])

    def test_tools_add(self) -> None:
        extra = {"name": "zzz", "description": "추가"}
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, tools=[READ_FILE, GREP,
                                                                 WRITE_FILE, extra]))
        self.assertIs(verdict.cause, Cause.TOOLS_ORDER)
        self.assertEqual(verdict.kind, "add")
        self.assertEqual(verdict.evidence.get("added"), ["zzz"])

    def test_tools_remove(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, tools=[READ_FILE, GREP]))
        self.assertIs(verdict.cause, Cause.TOOLS_ORDER)
        self.assertEqual(verdict.kind, "remove")
        self.assertEqual(verdict.evidence.get("removed"), ["write_file"])

    def test_tools_add_remove(self) -> None:
        extra = {"name": "zzz", "description": "추가"}
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, tools=[READ_FILE, GREP, extra]))
        self.assertIs(verdict.cause, Cause.TOOLS_ORDER)
        self.assertEqual(verdict.kind, "add+remove")

    def test_system_append(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, system=SYS_STATIC + "추가 지시\n"))
        self.assertIs(verdict.cause, Cause.SYSTEM_EDIT)
        self.assertEqual(verdict.kind, "append")
        self.assertEqual(verdict.block, "system")
        self.assertLess(verdict.lost_tokens, 40)

    def test_system_edit(self) -> None:
        edited = SYS_STATIC.replace("repository rules", "repository RULES", 1)
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, system=edited))
        self.assertIs(verdict.cause, Cause.SYSTEM_EDIT)
        self.assertEqual(verdict.kind, "edit")
        self.assertIn("offset_ratio", verdict.evidence)

    def test_system_dynamic_offset(self) -> None:
        early = "2026-12-08T02:27:57Z\n" + SYS_STATIC
        late = SYS_STATIC + "\n2026-12-08T02:27:57Z"
        early_v, *_ = pair(record(ts=TS1, system=early),
                           record(ts=TS2, system=early.replace("2026-12-08", "2026-12-09")))
        late_v, *_ = pair(record(ts=TS1, system=late),
                          record(ts=TS2, system=late.replace("2026-12-08", "2026-12-09")))
        self.assertLess(early_v.matched_tokens, late_v.matched_tokens)
        self.assertGreater(late_v.matched_tokens, early_v.matched_tokens)

    def test_mid_insert_insert(self) -> None:
        inserted = [MSGS4[0], {"role": "system", "content": "추가 지시"},
                    MSGS4[1], MSGS4[2], MSGS4[3]]
        verdict, prev, *_rest = pair(_with_messages(MSGS4), _with_messages(inserted))
        self.assertIs(verdict.cause, Cause.MID_INSERT)
        self.assertEqual(verdict.kind, "insert")
        self.assertEqual(verdict.divergence.msg_index, 1)
        self.assertIn("msg_count_prev", verdict.evidence)

    def test_mid_insert_edit(self) -> None:
        edited = [dict(MSGS4[0]), {"role": "assistant", "content": "a1 다르게"},
                  MSGS4[2], MSGS4[3]]
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages(edited))
        self.assertIs(verdict.cause, Cause.MID_INSERT)
        self.assertEqual(verdict.kind, "edit")
        self.assertEqual(verdict.divergence.msg_index, 1)

    def test_compaction_truncate(self) -> None:
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages(MSGS4[:2]))
        self.assertIs(verdict.cause, Cause.COMPACTION)
        self.assertEqual(verdict.kind, "truncate")
        self.assertEqual(verdict.divergence.msg_index, 2)

    def test_compaction_truncate_empty_cur(self) -> None:
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages([]))
        self.assertIs(verdict.cause, Cause.COMPACTION)
        self.assertEqual(verdict.kind, "truncate")
        self.assertEqual(verdict.divergence.msg_index, 0)

    def test_compaction_drop(self) -> None:
        dropped = [MSGS4[0], MSGS4[2], MSGS4[3]]
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages(dropped))
        self.assertIs(verdict.cause, Cause.COMPACTION)
        self.assertEqual(verdict.kind, "drop")
        self.assertEqual(verdict.divergence.msg_index, 1)

    def test_compaction_summary_marker(self) -> None:
        summary = [MSGS4[0], {"role": "system", "content": "요약: 나머지 대화"}]
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages(summary))
        self.assertIs(verdict.cause, Cause.COMPACTION)
        self.assertEqual(verdict.kind, "summary")
        self.assertTrue(verdict.evidence.get("marker"))

    def test_compaction_summary_size(self) -> None:
        summary = [dict(MSGS4[0]), dict(MSGS4[1]),
                   {"role": "system", "content": "x"}]
        verdict, *_ = pair(_with_messages(MSGS4), _with_messages(summary))
        self.assertIs(verdict.cause, Cause.COMPACTION)
        self.assertEqual(verdict.kind, "summary")
        self.assertLess(verdict.evidence.get("shrink_ratio"), 0.85)

    def test_model_switch(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, model="claude-opus-4-6"))
        self.assertIs(verdict.cause, Cause.MODEL_SWITCH)
        self.assertEqual(verdict.matched_tokens, 0)
        self.assertEqual(verdict.lost_tokens, verdict.prev_prefix_tokens)
        self.assertEqual(verdict.divergence.offset, 0)

    def test_settings_mutation(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, settings={"effort": "low"}))
        self.assertIs(verdict.cause, Cause.SETTINGS_MUTATION)
        self.assertEqual(verdict.matched_tokens, 0)
        self.assertEqual(verdict.evidence.get("settings_keys"), ["effort"])

    def test_settings_change_alongside_append(self) -> None:
        cur = _with_messages(MSGS4 + [{"role": "user", "content": "u3"}])
        cur["settings"] = {"effort": "low"}
        verdict, *_ = pair(record(ts=TS1), cur)
        self.assertIs(verdict.cause, Cause.SETTINGS_MUTATION)

    def test_settings_ignored_no_change(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, settings={
            "effort": "high", "stream": True, "timeout": 5}))
        self.assertIs(verdict.cause, Cause.OK)

    def test_below_min_override(self) -> None:
        short = "짧은 시스템\n"
        verdict, *_ = pair(record(ts=TS1, system=short, tools=[]),
                           record(ts=TS2, system=short + "추가\n", tools=[]))
        self.assertIs(verdict.cause, Cause.BELOW_MIN_TOKENS)
        self.assertEqual(verdict.evidence.get("prior_cause"), "system-edit")
        self.assertEqual(verdict.lost_tokens, 0)
        self.assertGreater(int(verdict.evidence["never_formed_tokens"]), 0)

    def test_below_min_indeterminate(self) -> None:
        mid = "가" * 1500
        verdict, *_ = pair(record(ts=TS1, system=mid, tools=[]),
                           record(ts=TS2, system=mid + "추가", tools=[]))
        self.assertEqual(verdict.evidence.get("min_token_state"), "indeterminate")
        self.assertIs(verdict.cause, Cause.SYSTEM_EDIT)

    def test_ttl_end_to_end(self) -> None:
        prev = record(ts="2026-12-08T02:20:00Z", usage=usage_record(500, base_tokens=10))
        cur = record(ts="2026-12-08T02:26:40Z", usage=usage_record(0, base_tokens=10))
        verdict, *_ = pair(prev, cur, ttl_sec=300)
        self.assertIs(verdict.cause, Cause.TTL_EXPIRY)
        self.assertIs(verdict.reconciliation, Reconciliation.TTL)
        self.assertEqual(verdict.matched_tokens, 0)
        self.assertEqual(verdict.lost_tokens, verdict.prev_prefix_tokens)
        self.assertEqual(verdict.confidence, "medium")

    def test_unexplained_miss(self) -> None:
        prev = record(ts="2026-12-08T02:27:57Z", usage=usage_record(500, base_tokens=10))
        cur = record(ts="2026-12-08T02:28:07Z", usage=usage_record(0, base_tokens=10))
        verdict, *_ = pair(prev, cur, ttl_sec=300)
        self.assertIs(verdict.cause, Cause.OK)
        self.assertIs(verdict.reconciliation, Reconciliation.UNEXPLAINED_MISS)

    def test_partial_hit(self) -> None:
        expected = 1000
        observed = 200
        self.assertIs(reconcile(Cause.MID_INSERT, expected, observed, 10, 300, 0.5),
                      Reconciliation.PARTIAL_HIT)
        self.assertIs(reconcile(Cause.MID_INSERT, expected, 600, 10, 300, 0.5),
                      Reconciliation.CONSISTENT)

    def test_partial_hit_boundary(self) -> None:
        self.assertIs(reconcile(Cause.MID_INSERT, 1000, 500, 10, 300, 0.5),
                      Reconciliation.CONSISTENT)
        self.assertIs(reconcile(Cause.MID_INSERT, 1000, 490, 10, 300, 0.5),
                      Reconciliation.PARTIAL_HIT)

    def test_usage_missing(self) -> None:
        verdict, *_ = pair(record(ts=TS1, usage=None), record(ts=TS2, usage=None))
        self.assertIsNone(verdict.observed_read)
        self.assertIs(verdict.reconciliation, Reconciliation.UNKNOWN)
        self.assertEqual(verdict.expected_read, verdict.matched_tokens)

    def test_matched_plus_lost(self) -> None:
        cases = [
            (record(ts=TS1), record(ts=TS2)),
            (record(ts=TS1), record(ts=TS2, tools=[WRITE_FILE, READ_FILE, GREP])),
            (record(ts=TS1), record(ts=TS2, system=SYS_STATIC + "x\n")),
            (record(ts=TS1), record(ts=TS2, messages=MSGS4[:2])),
            (record(ts=TS1), record(ts=TS2, model="gpt-5.6")),
        ]
        for prev_record, cur_record in cases:
            verdict, *_ = pair(prev_record, cur_record)
            self.assertEqual(verdict.matched_tokens + verdict.lost_tokens,
                             verdict.prev_prefix_tokens)

    def test_offset_bounds(self) -> None:
        cases = [
            (record(ts=TS1), record(ts=TS2)),
            (record(ts=TS1), record(ts=TS2, tools=[])),
            (record(ts=TS1), record(ts=TS2, messages=[])),
        ]
        for prev_record, cur_record in cases:
            verdict, prev, cur, prev_r, *_ = pair(prev_record, cur_record)
            self.assertGreaterEqual(verdict.divergence.offset, 0)
            self.assertLessEqual(verdict.divergence.offset, len(prev_r.aligned))

    def test_msg_index_none_for_append(self) -> None:
        verdict, *_ = pair(record(ts=TS1),
                           _with_messages(MSGS4 + [{"role": "user", "content": "u3"}]))
        self.assertIsNone(verdict.divergence.msg_index)

    def test_ladder_total(self) -> None:
        rng = random.Random(20261208)
        tools_pool = [READ_FILE, GREP, WRITE_FILE]
        causes = set()
        for index in range(200):
            prev_tools = rng.sample(tools_pool, rng.randint(0, 3))
            cur_tools = rng.sample(tools_pool, rng.randint(0, 3))
            prev_messages = MSGS4[:rng.randint(0, 4)]
            cur_messages = MSGS4[:rng.randint(0, 4)]
            if rng.random() < 0.3:
                cur_messages = list(cur_messages) + [{"role": "user", "content": "extra"}]
            prev_record = record(ts=TS1, tools=prev_tools, messages=prev_messages,
                                 system="가" * rng.randint(0, 2000))
            cur_record = record(ts=TS2, tools=cur_tools, messages=cur_messages,
                                system=prev_record["system"] + ("x" if rng.random() < 0.2 else ""),
                                settings={"effort": rng.choice(["high", "low"])})
            verdict, *_ = pair(prev_record, cur_record)
            causes.add(verdict.cause)
            self.assertEqual(verdict.matched_tokens + verdict.lost_tokens,
                             verdict.prev_prefix_tokens)
            self.assertGreaterEqual(verdict.divergence.offset, 0)
        self.assertLessEqual(len(causes), len(Cause))

    def test_canonical_only_message(self) -> None:
        prev_messages = [dict(MSGS4[0]), {"role": "assistant", "content": "a1",
                                          "tool_call_id": "call-1"},
                         MSGS4[2], MSGS4[3]]
        cur_messages = [dict(MSGS4[0]), {"role": "assistant", "content": "a1",
                                         "tool_call_id": "call-2"},
                        MSGS4[2], MSGS4[3]]
        verdict, *_ = pair(_with_messages(prev_messages), _with_messages(cur_messages))
        self.assertIs(verdict.cause, Cause.MID_INSERT)
        self.assertEqual(verdict.kind, "edit")
        self.assertTrue(verdict.evidence.get("canonical_only"))
        self.assertEqual(verdict.confidence, "low")
        self.assertLess(verdict.matched_tokens, verdict.prev_prefix_tokens)

    def test_canonical_only_tail_extend_distinction(self) -> None:
        prev_messages = [dict(MSGS4[0]), {"role": "assistant", "content": "a1",
                                          "tool_call_id": "call-1"}]
        cur_messages = [dict(MSGS4[0]), {"role": "assistant", "content": "a1",
                                         "tool_call_id": "call-1", "extra": "x"}]
        verdict, *_ = pair(_with_messages(prev_messages), _with_messages(cur_messages))
        self.assertIs(verdict.cause, Cause.MID_INSERT)
        self.assertTrue(verdict.evidence.get("canonical_only"))
        longer = [dict(MSGS4[0]), {"role": "assistant", "content": "a1 더 길게"}]
        verdict2, *_ = pair(_with_messages(prev_messages), _with_messages(longer))
        self.assertEqual(verdict2.kind, "tail-extend")

    def test_aligned_escape_no_boundary_injection(self) -> None:
        injected = [{"role": "user", "content": "x\x04assistant\x00z"}]
        split = [{"role": "user", "content": "x"},
                 {"role": "assistant", "content": "z"}]
        verdict, *_ = pair(_with_messages(injected), _with_messages(split))
        self.assertIsNot(verdict.cause, Cause.OK)
        prev_r = render(snapshot(messages=injected))
        self.assertIn("\x7f04", prev_r.aligned)

    def test_ladder_order_settings_before_messages(self) -> None:
        cur = _with_messages(MSGS4 + [{"role": "user", "content": "u3"}])
        cur["settings"] = {"effort": "low"}
        verdict, *_ = pair(record(ts=TS1), cur)
        self.assertIs(verdict.cause, Cause.SETTINGS_MUTATION)
        self.assertNotEqual(verdict.cause, Cause.OK)

    def test_locate_line_and_opcode(self) -> None:
        div = locate("a\nb", "a\nb", policy=POLICY)
        self.assertEqual((div.offset, div.line, div.opcode), (3, 3, "identical"))
        inserted = locate("ABCDEF", "ABCqrsDEF", policy=POLICY)
        self.assertEqual((inserted.offset, inserted.opcode, inserted.op_size),
                         (3, "insert", 3))
        deleted = locate("ABCqrsDEF", "ABCDEF", policy=POLICY)
        self.assertEqual((deleted.offset, deleted.opcode, deleted.op_size),
                         (3, "delete", 3))
        replaced = locate("abcdef", "abcXYZ", policy=POLICY)
        self.assertEqual(replaced.opcode, "replace")
        self.assertTrue(replaced.approximate_opcode)


if __name__ == "__main__":
    unittest.main()
