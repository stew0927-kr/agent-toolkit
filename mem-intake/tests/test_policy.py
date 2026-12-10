"""test_policy — 로더·병합·--set·YAML 부분집합·해시·보호 코드 (16)."""
from __future__ import annotations

import json
import unittest

from tests.support import ROOT, default_policy, make_root, write

from mem_intake import gate
from mem_intake.models import PolicyError, UsageError


def _traverse(data, path):
    cur = data
    for part in path.split("."):
        cur = cur[part]
    return cur


class TestPolicy(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)

    def test_T_POL_01_default_loads(self):
        pol = default_policy(self.root)
        self.assertEqual(len(pol.sha256), 64)
        self.assertEqual(len(gate.CATALOG), 45)
        for code, spec in gate.CATALOG.items():
            self.assertIn(str(spec.severity), ("INFO", "WARN", "BLOCK"))
            self.assertIn(code, gate.CATALOG)

    def test_T_POL_02_all_policy_keys_exist(self):
        pol = default_policy(self.root)
        missing = []
        for spec in gate.CATALOG.values():
            for key in spec.policy_keys:
                try:
                    _traverse(pol.raw, key)
                except (KeyError, TypeError):
                    missing.append(key)
        self.assertEqual(missing, [])

    def test_T_POL_03_custom_file_overrides(self):
        write(self.root, "custom.json", json.dumps({"gate": {"conflict_mode": "reject"}}))
        pol = gate.load_policy(path=self.root / "custom.json", root=self.root)
        self.assertEqual(pol.gate.conflict_mode, "reject")

    def test_T_POL_04_deep_merge_keeps_siblings(self):
        write(self.root, "custom.json", json.dumps({"gate": {"copy_ratio": 0.5}}))
        pol = gate.load_policy(path=self.root / "custom.json", root=self.root)
        self.assertAlmostEqual(pol.gate.copy_ratio, 0.5)
        self.assertEqual(pol.gate.max_claim_chars, 2000)

    def test_T_POL_05_list_replaced(self):
        write(self.root, "custom.json", json.dumps({"export": {"kinds": ["rule"]}}))
        pol = gate.load_policy(path=self.root / "custom.json", root=self.root)
        self.assertEqual(tuple(pol.export.kinds), ("rule",))

    def test_T_POL_06_set_scalar_changes_hash(self):
        base = default_policy(self.root)
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("gate.copy_ratio=0.5",))
        self.assertAlmostEqual(pol.gate.copy_ratio, 0.5)
        self.assertNotEqual(pol.sha256, base.sha256)

    def test_T_POL_07_set_nested(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("ttl.default_days.fact=30",))
        self.assertEqual(int(pol.ttl.default_days["fact"]), 30)

    def test_T_POL_08_unknown_key(self):
        write(self.root, "bad.json", json.dumps({"gate": {"copyratio": 0.5}}))
        with self.assertRaises(PolicyError) as ctx:
            gate.load_policy(path=self.root / "bad.json", root=self.root)
        self.assertEqual(ctx.exception.code, "MI-P002")
        self.assertIn("copyratio", ctx.exception.message)

    def test_T_POL_09_type_error(self):
        write(self.root, "bad.json", json.dumps({"gate": {"copy_ratio": "높음"}}))
        with self.assertRaises(PolicyError) as ctx:
            gate.load_policy(path=self.root / "bad.json", root=self.root)
        self.assertEqual(ctx.exception.code, "MI-P002")

    def test_T_POL_10_yaml_mapping(self):
        data = gate.parse_yaml_subset("gate:\n  copy_ratio: 0.5\n", source="x.yaml")
        self.assertEqual(data, {"gate": {"copy_ratio": 0.5}})

    def test_T_POL_11_yaml_scalar_list(self):
        data = gate.parse_yaml_subset(
            "export:\n  kinds:\n    - rule\n    - fact\n", source="x.yaml")
        self.assertEqual(data["export"]["kinds"], ["rule", "fact"])

    def test_T_POL_12_yaml_list_of_mappings(self):
        with self.assertRaises(PolicyError) as ctx:
            gate.parse_yaml_subset("items:\n  - a: 1\n", source="x.yaml")
        self.assertEqual(ctx.exception.code, "MI-P003")
        self.assertIn(":2", ctx.exception.message)

    def test_T_POL_13_yaml_tab_indent(self):
        with self.assertRaises(PolicyError) as ctx:
            gate.parse_yaml_subset("gate:\n\tcopy_ratio: 0.5\n", source="x.yaml")
        self.assertEqual(ctx.exception.code, "MI-P003")

    def test_T_POL_14_hash_is_key_order_insensitive(self):
        a = {"gate": {"copy_ratio": 0.5, "min_claim_chars": 8}, "meta": {"name": "x"}}
        b = {"meta": {"name": "x"}, "gate": {"min_claim_chars": 8, "copy_ratio": 0.5}}
        self.assertEqual(gate.policy_hash(a), gate.policy_hash(b))

    def test_T_POL_15_severity_override(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=('severity_overrides={"C504":"BLOCK"}',))
        self.assertEqual(str(pol.severity("C504", gate.Severity.WARN)), "BLOCK")

    def test_T_POL_16_protected_code(self):
        with self.assertRaises(PolicyError) as ctx:
            gate.load_policy(path=None, root=self.root,
                             set_items=('severity_overrides={"X402":"WARN"}',))
        self.assertEqual(ctx.exception.code, "MI-P002")

    def test_T_POL_17_quote_scan_lines_validated(self):
        pol = gate.load_policy(path=None, root=self.root)
        self.assertGreaterEqual(pol.drift.max_quote_scan_lines, 1)
        with self.assertRaises(PolicyError) as ctx:
            gate.load_policy(path=None, root=self.root,
                             set_items=("drift.max_quote_scan_lines=0",))
        self.assertEqual(ctx.exception.code, "MI-P002")


if __name__ == "__main__":
    unittest.main()
