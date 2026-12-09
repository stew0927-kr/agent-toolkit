"""P01~P13: 정본 팩 스키마·해시·안전 검사·id 정본."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

import support
from hobble_audit.errors import ValidationError
from hobble_audit.models import Confidence, FileKind
from hobble_audit.rules import (
    KNOWN_RULES, STRUCTURAL_PLACEHOLDER, load_rules, validate_pattern_safety,
)

PLAN = Path(__file__).resolve().parent.parent / "docs" / "PLAN.md"

# §5.7 표에만 있던 별칭(폐기). 팩에 있으면 드리프트다.
ALIAS_IDS = {
    "vr-twice", "vr-en-again2", "bs-small", "bs-small-ko", "bs-small-en",
    "bs-no-clock", "fp-always", "rs-first", "bo-caps-ratio",
}
CANON_IDS = {
    "vr-ko-again", "vr-ko-after", "vr-ko-twice", "vr-en-recheck", "vr-en-double",
    "vr-en-again", "vr-en-lookup", "vr-cross",
    "pcr-ko-every", "pcr-ko-stage", "pcr-ko-reviewer", "pcr-en-every",
    "pcr-en-inter", "pcr-en-reviewer", "pcr-hook-wild", "pcr-hook-reviewer",
    "fp-steps", "fp-ordered-ko", "fp-ordered-en", "fp-always-ko", "fp-always-en",
    "fp-must-order",
    "fd-ko-must", "fd-ko-verb", "fd-ko-noself", "fd-en-must", "fd-en-role",
    "fd-en-handoff", "fd-en-spawn",
    "bs-json-token", "bs-json-budget", "bs-ko-budget", "bs-en-budget",
    "bs-en-budget2", "bs-ko-countdown", "bs-en-countdown", "bs-json-timeout",
    "bs-ko-timeout",
    "rs-tag", "rs-step-en", "rs-step-ko", "rs-first-ko", "rs-first-en", "rs-cot",
    "rs-show-work", "rs-brainstorm",
    "bo-en-cap", "bo-ko-strong", "bo-meta-ko", "bo-meta-en", "bo-exclaim",
    "bo-emoji", "bo-caps-word", "bo-caps-phrase", "bo-consequence",
    "no-tools", "no-functions",
}


def _clone_pack(mutate) -> dict:
    data = json.loads((Path(support.PACK.path)).read_text(encoding="utf-8"))
    mutate(data)
    return data


class PackSchemaTest(support.TempCase):
    def _load_variant(self, data: dict):
        path = support.write(self.tmp / "patterns.json",
                             json.dumps(data, ensure_ascii=False))
        return load_rules(path)

    def test_p01_pack_loads_eight_rules(self):
        pack = support.PACK
        self.assertEqual(pack.version, "2026-12-10.2")
        self.assertEqual(sorted(pack.rules), sorted(KNOWN_RULES))
        self.assertEqual(len(pack.rules), 8)
        total_patterns = sum(len(r.patterns) for r in pack.rules.values())
        total_guards = sum(len(r.guards) for r in pack.rules.values())
        self.assertEqual(total_patterns, 57)
        self.assertEqual(total_guards, 38)

    def test_p02_pack_hash_is_file_bytes(self):
        import hashlib
        raw = Path(support.PACK.path).read_bytes()
        self.assertEqual(support.PACK.sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(support.PACK.sha256), 64)

    def test_p03_unknown_key_rejected(self):
        data = _clone_pack(lambda d: d["rules"][0].__setitem__("extra", 1))
        with self.assertRaises(ValidationError) as ctx:
            self._load_variant(data)
        self.assertEqual(ctx.exception.code, "HA-V001")

    def test_p04_unknown_rule_id_rejected(self):
        data = _clone_pack(lambda d: d["rules"][0].__setitem__("rule_id", "made-up"))
        with self.assertRaises(ValidationError) as ctx:
            self._load_variant(data)
        self.assertIn(ctx.exception.code, ("HA-V001", "HA-V003"))

    def test_p05_bad_flag_rejected(self):
        def mutate(d):
            d["rules"][0]["patterns"][0]["flags"] = ["x"]
        with self.assertRaises(ValidationError) as ctx:
            self._load_variant(_clone_pack(mutate))
        self.assertEqual(ctx.exception.code, "HA-V002")

    def test_p06_regex_compile_error_rejected(self):
        def mutate(d):
            d["rules"][0]["patterns"][0]["regex"] = "([unclosed"
        with self.assertRaises(ValidationError) as ctx:
            self._load_variant(_clone_pack(mutate))
        self.assertEqual(ctx.exception.code, "HA-V002")

    def test_p07_safety_rejections(self):
        bad = {
            "S1": r"(a)\1",
            "S2": "(?=abc)",
            "S3": "a**",
            "S4": r"(a+)+",
            "S5": "(a|aa)+",
            "S6": ".*a.*b.*",
            "S7": "(" * 6 + "a" + ")" * 6,
            "S8": "a{1,3000}b{1,3000}",
        }
        for code, pattern in bad.items():
            with self.subTest(code=code):
                problems = validate_pattern_safety(pattern)
                self.assertIn(code, problems, f"{pattern} → {problems}")
        for pattern in (r"\b(다시|재)\s*확인", "(foo|bar)?", r"[^\n]{0,80}",
                        r"(?:x{1,5}){1,3}"):
            with self.subTest(ok=pattern):
                self.assertEqual(validate_pattern_safety(pattern), [])

    def test_p08_pack_matches_plan_appendix(self):
        text = PLAN.read_text(encoding="utf-8")
        start = text.index("## 부록 B.")
        block_start = text.index("```json", start)
        block_end = text.index("```", block_start + 7)
        plan_pack = json.loads(text[block_start + 7:block_end])
        file_pack = json.loads(Path(support.PACK.path).read_text(encoding="utf-8"))
        self.assertEqual(plan_pack, file_pack)
        self.assertEqual(plan_pack["version"], "2026-12-10.2")

    def test_p09_rules_override(self):
        data = _clone_pack(lambda d: None)
        data["version"] = "2026-12-11.1"
        path = support.write(self.tmp / "own.json",
                             json.dumps(data, ensure_ascii=False))
        pack = load_rules(path)
        self.assertEqual(pack.version, "2026-12-11.1")
        self.assertNotEqual(pack.sha256, support.PACK.sha256)
        root = self.tmp / "proj"
        support.write(root / "rules" / "patterns.json",
                      json.dumps(data, ensure_ascii=False))
        from_root = load_rules(None, root=root)
        self.assertEqual(from_root.version, "2026-12-11.1")

    def test_p10_missing_rule_detected(self):
        def mutate(d):
            d["rules"] = [r for r in d["rules"] if r["rule_id"] != "booster"]
        with self.assertRaises(ValidationError) as ctx:
            self._load_variant(_clone_pack(mutate))
        self.assertEqual(ctx.exception.code, "HA-V003")

    def test_p11_confidence_ceiling_is_a_ceiling(self):
        def mutate(d):
            for rule in d["rules"]:
                if rule["rule_id"] == "booster":
                    rule["confidence_ceiling"] = "medium"
        pack = self._load_variant(_clone_pack(mutate))
        findings, _ = support.scan_file(
            "IMPORTANT: 이 파일을 절대 확인해야 한다!!!\n", pack=pack)
        self.assertTrue(findings)
        self.assertTrue(all(f.confidence is not Confidence.HIGH for f in findings))
        self.assertEqual(pack.rules["booster"].confidence_ceiling, Confidence.MEDIUM)

    def test_p12_canonical_ids_present_aliases_absent(self):
        pack_ids = {p.id for r in support.PACK.rules.values() for p in r.patterns}
        missing = CANON_IDS - pack_ids
        self.assertEqual(missing, set(), f"정본 id 누락: {missing}")
        present_aliases = ALIAS_IDS & pack_ids
        self.assertEqual(present_aliases, set(), f"별칭이 팩에 남음: {present_aliases}")

    def test_p13_guard_schema(self):
        def mutate(d):
            d["rules"][3]["guards"][2]["all_of"] = ["(?m)^name\\s*:", "(?m)^tools\\s*:"]
        pack = self._load_variant(_clone_pack(mutate))
        guard = pack.rules["forced-delegation"].guards[2]
        self.assertEqual(len(guard.all_of), 2)
        self.assertEqual(guard.scope, "file")
        structural = [g for r in support.PACK.rules.values() for g in r.guards
                      if g.structural]
        self.assertEqual({g.id for g in structural},
                         {"fp-guard-checklist", "no-guard-distinct-io"})
        after = [g for r in support.PACK.rules.values() for g in r.guards
                 if g.scope == "after"]
        self.assertEqual(after, [])
        from hobble_audit.rules import compile_rule
        compiled = compile_rule(support.PACK.rules["narrow-overlap"])
        placeholders = [c for c in compiled.patterns if c.structural]
        self.assertEqual({c.pattern.id for c in placeholders},
                         {"no-tools", "no-functions"})
        for item in placeholders:
            self.assertIsNone(item.regex)
            self.assertEqual(item.pattern.regex, STRUCTURAL_PLACEHOLDER)


if __name__ == "__main__":
    unittest.main()
