"""규칙 팩 — 스키마·해시·ReDoS·id·사다리 (§15.1.1 RP01~RP19)."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

import support
from duet_skill_sync import linter
from duet_skill_sync.errors import DssError

CANONICAL_HASH = "de28a64e1d92185608b542191a3974f71dbec7810e89a3232e2e6dd0c33b173c"
IDS = [f"DSS-L{i:03d}" for i in range(1, 19)]


def raw_pack() -> dict:
    return json.loads(linter.default_pack_path().read_text(encoding="utf-8"))


class RulepackTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def _write(self, data: dict) -> Path:
        path = support.temp_root() / "pack.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8",
                        newline="\n")
        return path

    def test_rp01_ids(self):
        pack = linter.load_rulepack()
        self.assertEqual([r.id for r in pack.rules], IDS)

    def test_rp02_schema_version(self):
        pack = linter.load_rulepack()
        self.assertEqual(pack.schema, "dss-rulepack/1")
        self.assertEqual(pack.version, "1.0.0")

    def test_rp03_missing_key(self):
        data = raw_pack()
        del data["rules"][0]["title"]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp04_id_format(self):
        data = raw_pack()
        data["rules"][0]["id"] = "DSS-X001"
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V002")

    def test_rp05_signal_duplicate(self):
        data = raw_pack()
        data["rules"][1]["signals"][0]["id"] = data["rules"][0]["signals"][0]["id"]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V002")

    def test_rp06_detector(self):
        data = raw_pack()
        data["rules"][0]["detector"] = "nope"
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp07_units(self):
        data = raw_pack()
        data["rules"][0]["units"] = ["nope"]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp08_guards(self):
        self.assertEqual(len(linter.GUARD_IDS), 13)
        data = raw_pack()
        data["rules"][0]["guards"] = ["nope"]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp09_ladder(self):
        data = raw_pack()
        data["rules"][0]["severity_ladder"] = [{"when": "count>>=3", "severity": "error"}]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp10_regex_compile(self):
        data = raw_pack()
        data["rules"][0]["signals"][0]["regex"] = "("
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp11_redos(self):
        data = raw_pack()
        data["rules"][0]["signals"][0]["regex"] = "(a+)+$"
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V003")

    def test_rp12_other_file(self):
        root = support.temp_root()
        src = support.case_root("rp12", {"rules/x.md": "# t\nMUST a. MUST b. MUST c.\n"})
        custom = copy.deepcopy(raw_pack())
        custom["rules"] = [r for r in custom["rules"] if r["id"] == "DSS-L001"]
        path = root / "custom.json"
        path.write_text(json.dumps(custom, ensure_ascii=False), encoding="utf-8")
        pack = linter.load_rulepack(path)
        self.assertEqual([r.id for r in pack.rules], ["DSS-L001"])
        surf = support.surface_of(src)
        result = linter.lint_surface(surf, pack, policy=support.policy(), now=support.NOW)
        self.assertTrue(any(f.rule_id == "DSS-L001" for f in result.findings))

    def test_rp13_hash_change(self):
        data = raw_pack()
        data["rules"][0]["fix"] = data["rules"][0]["fix"] + " 추가."
        other = linter.load_rulepack(self._write(data))
        self.assertNotEqual(other.sha256, CANONICAL_HASH)

    def test_rp14_order(self):
        pack = linter.load_rulepack()
        self.assertEqual(pack.rules[0].id, "DSS-L001")
        self.assertEqual(pack.rules[-1].id, "DSS-L018")

    def test_rp15_threshold_keys(self):
        data = raw_pack()
        data["rules"][0]["threshold"]["bogus_key"] = 1
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp16_fix_refs(self):
        data = raw_pack()
        del data["rules"][0]["refs"]
        with self.assertRaises(DssError) as ctx:
            linter.load_rulepack(self._write(data))
        self.assertEqual(ctx.exception.code, "DSS-V001")

    def test_rp17_no_missing(self):
        pack = linter.load_rulepack()
        self.assertEqual(len(pack.rules), 18)
        self.assertEqual(set(pack.by_id), set(IDS))
        for rule in pack.rules:
            self.assertTrue(rule.fix)
            self.assertTrue(rule.refs)

    def test_rp18_canonical_hash(self):
        self.assertEqual(linter.load_rulepack().sha256, CANONICAL_HASH)

    def test_rp19_all_signals_safe(self):
        pack = linter.load_rulepack()
        checked = 0
        for rule in pack.rules:
            for sig in rule.signals:
                ok, reason = linter.check_pattern_safety(str(sig["regex"]))
                self.assertTrue(ok, f"{sig['id']}: {reason}")
                checked += 1
        self.assertEqual(checked, 46)


if __name__ == "__main__":
    unittest.main()
