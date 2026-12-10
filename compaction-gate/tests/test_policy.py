"""기본·덮기·깊은 병합·리스트 교체·YAML 부분집합·해시·모르는 키 (16)."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDir, run_cli, write

from compaction_gate import rules
from compaction_gate.models import PolicyError


class PolicyTests(TempDir):
    # T-POL-01
    def test_T_POL_01_default(self):
        policy = rules.load_policy()
        self.assertEqual(len(rules.CATALOG), 24)
        self.assertEqual(len(policy.sha256), 64)
        self.assertEqual(policy.name, "default")
        self.assertEqual(policy.source, "default")

    # T-POL-02
    def test_T_POL_02_set_override(self):
        base = rules.load_policy()
        tuned = rules.load_policy(overrides=["loss.protect_tail_chars=0"])
        self.assertEqual(tuned.loss.protect_tail_chars, 0)
        self.assertNotEqual(base.sha256, tuned.sha256)
        self.assertEqual(base.loss.protect_tail_chars, 8000)

    # T-POL-03
    def test_T_POL_03_hash_ignores_key_order(self):
        data = rules.default_policy_data()
        reordered = dict(reversed(list(data.items())))
        self.assertEqual(rules.policy_hash(data), rules.policy_hash(reordered))
        self.assertEqual(rules.policy_hash(rules.validate_policy(data, source="a")),
                         rules.policy_hash(rules.validate_policy(reordered, source="b")))

    # T-POL-04
    def test_T_POL_04_deep_merge(self):
        path = write(self.root / "partial.json",
                     json.dumps({"loss": {"protect_tail_chars": 100}}))
        policy = rules.load_policy(path)
        self.assertEqual(policy.loss.protect_tail_chars, 100)
        self.assertEqual(policy.loss.protect_head_chars, 2000)
        self.assertEqual(policy.name, "partial")

    # T-POL-05
    def test_T_POL_05_list_replaced(self):
        path = write(self.root / "slots3.json",
                     json.dumps({"privacy": {"store_text_slots": ["DECISIONS"]}}))
        policy = rules.load_policy(path)
        self.assertEqual([str(s) for s in policy.privacy.store_text_slots], ["DECISIONS"])

    # T-POL-06
    def test_T_POL_06_unknown_key(self):
        path = support.fixture("policies", "broken-unknown-key.json")
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P002")
        self.assertIn("protect_tail_char", ctx.exception.message)
        self.assertIn("줄 4", ctx.exception.hint)

    # T-POL-07
    def test_T_POL_07_type_error(self):
        path = write(self.root / "type.json",
                     json.dumps({"limits": {"max_source_bytes": "8000"}}))
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P002")

    # T-POL-08
    def test_T_POL_08_range_error(self):
        path = write(self.root / "range.json",
                     json.dumps({"budget": {"max_consecutive": 0}}))
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P002")

    # T-POL-09
    def test_T_POL_09_store_source_text_forbidden(self):
        path = write(self.root / "src.json",
                     json.dumps({"privacy": {"store_source_text": True}}))
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P002")

    # T-POL-10
    def test_T_POL_10_yaml_subset(self):
        path = support.fixture("policies", "yaml-subset.yaml")
        policy = rules.load_policy(path)
        self.assertEqual(policy.loss.protect_tail_chars, 1234)
        self.assertEqual(policy.loss.critical_patterns, ("마감", "기한"))
        self.assertFalse(policy.privacy.store_text)
        self.assertEqual(policy.name, "yaml-subset")

    # T-POL-11
    def test_T_POL_11_yaml_anchor_rejected(self):
        path = write(self.root / "anchor.yaml", "name: &a x\n")
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P003")
        self.assertTrue(ctx.exception.hint.endswith(":1"), ctx.exception.hint)
        path2 = write(self.root / "block.yaml", "name: |\n  x\n")
        with self.assertRaises(PolicyError) as ctx2:
            rules.load_policy(path2)
        self.assertEqual(ctx2.exception.code, "CG-P003")

    # T-POL-12
    def test_T_POL_12_yaml_tab_rejected(self):
        path = write(self.root / "tab.yaml", "loss:\n\tprotect_tail_chars: 1\n")
        with self.assertRaises(PolicyError) as ctx:
            rules.load_policy(path)
        self.assertEqual(ctx.exception.code, "CG-P003")

    # T-POL-13
    def test_T_POL_13_yaml_roundtrip(self):
        result = run_cli("policy", "show", "--format", "yaml")
        self.assertEqual(result.code, 0, result.err)
        path = write(self.root / "round.yaml", result.out)
        self.assertEqual(rules.load_policy(path).sha256, rules.load_policy().sha256)

    # T-POL-14
    def test_T_POL_14_expect_policy_sha(self):
        src, summ, _ = self.files()
        result = run_cli("--root", self.root, "check", "--source", src,
                         "--summary", summ, "--no-record",
                         "--expect-policy-sha", "0" * 64)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-P004", result.err)

    # T-POL-15
    def test_T_POL_15_store_text_slots(self):
        policy = rules.load_policy()
        self.assertEqual([str(s) for s in policy.privacy.store_text_slots],
                         ["CONSTRAINTS", "DECISIONS", "OPEN"])
        src, summ, _ = self.files()
        run_cli("--root", self.root, "check", "--source", src, "--summary", summ,
                "--session", "s-text")
        with support.L.connect(self.root / ".compaction-gate" / "ledger.db",
                              mode="ro") as con:
            rows = {r["slot"]: r["text_stored"] for r in con.execute(
                "SELECT slot, text_stored FROM compaction_slots")}
        for slot in ("CONSTRAINTS", "DECISIONS", "OPEN"):
            self.assertEqual(rows.get(slot), 1)
        self.assertEqual(rows.get("NEXT"), 0)

    # T-POL-16
    def test_T_POL_16_new_keys_loaded(self):
        overrides = [
            "limits.max_pairs=500",
            "evidence.term_min_coverage=0.2",
            "evidence.goal_scan_chars=1500",
            "evidence.goal_min_overlap=0.2",
            "evidence.goal_min_tokens=4",
            "evidence.min_content_tokens=4",
            "evidence.conflict_min_shared=3",
            "evidence.next_goal_similarity=0.8",
            "merge.same_item_jaccard=0.5",
            "merge.short_summary_chars=100",
            "prohibition.min_core_tokens=3",
            "prohibition.strict=true",
            "loss.approx_downgrade=false",
        ]
        policy = rules.load_policy(overrides=overrides)
        self.assertEqual(policy.limits.max_pairs, 500)
        self.assertEqual(policy.evidence.term_min_coverage, 0.2)
        self.assertEqual(policy.evidence.goal_scan_chars, 1500)
        self.assertEqual(policy.evidence.conflict_min_shared, 3)
        self.assertEqual(policy.merge.same_item_jaccard, 0.5)
        self.assertEqual(policy.prohibition.min_core_tokens, 3)
        self.assertTrue(policy.prohibition.strict)
        self.assertFalse(policy.loss.approx_downgrade)


if __name__ == "__main__":
    unittest.main()
