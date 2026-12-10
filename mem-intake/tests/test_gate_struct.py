"""test_gate_struct — 구조·층·주어·TTL·품질 경고·카탈로그 (28)."""
from __future__ import annotations

import unittest

from tests.support import candidate, default_policy, make_root, parse

from mem_intake import gate
from mem_intake.models import Severity


class TestGateStruct(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.policy = default_policy(self.root)

    def _c(self, **kw):
        return parse(candidate(**kw), policy=self.policy)

    def _codes(self, **kw):
        return [f.code for f in gate.check_structure(self._c(**kw), self.policy)]

    def _ttl(self, **kw):
        findings: list = []
        ttl = gate.resolve_ttl(self._c(**kw), self.policy, findings)
        return ttl, [f.code for f in findings]

    # --- 구조
    def test_T_STR_01_newline(self):
        self.assertIn("X401", self._codes(claim="배포는\n화요일이다"))

    def test_T_STR_02_claim_too_short(self):
        self.assertIn("X402", self._codes(claim="일곱글자짜리"))

    def test_T_STR_03_claim_too_long(self):
        self.assertIn("X402", self._codes(claim="가" * 2001))

    def test_T_STR_04_claim_boundary(self):
        self.assertNotIn("X402", self._codes(claim="가" * 2000))

    def test_T_STR_05_rule_l0(self):
        self.assertIn("X403", self._codes(kind="rule", layer="L0",
                                          claim="force push를 쓰지 않는다"))

    def test_T_STR_06_state_l1(self):
        self.assertIn("X403", self._codes(kind="state", layer="L1"))

    def test_T_STR_07_plan_l1(self):
        self.assertIn("X403", self._codes(kind="plan", layer="L1"))

    def test_T_STR_08_trap_l3(self):
        self.assertNotIn("X403", self._codes(kind="trap", layer="L3"))

    def test_T_STR_09_empty_segment(self):
        self.assertIn("X404", self._codes(subject="a..b"))

    def test_T_STR_10_seven_segments(self):
        self.assertIn("X404", self._codes(subject="a.b.c.d.e.f.g"))

    def test_T_STR_11_subject_too_long(self):
        self.assertIn("X404", self._codes(subject="a" * 201))

    def test_T_STR_12_uppercase_normalized(self):
        self.assertNotIn("X404", self._codes(subject="Deploy.Rule.X"))

    def test_T_STR_13_korean_subject(self):
        self.assertNotIn("X404", self._codes(subject="배포.규칙"))

    def test_T_STR_14_space_in_subject(self):
        self.assertIn("X404", self._codes(subject="deploy rule"))

    def test_T_STR_15_slash_in_subject(self):
        self.assertIn("X404", self._codes(subject="deploy/rule"))

    # --- TTL
    def test_T_STR_16_ttl_zero(self):
        ttl, codes = self._ttl(ttl_days=0)
        self.assertIn("T601", codes)
        self.assertIsNone(ttl)

    def test_T_STR_17_ttl_negative(self):
        ttl, codes = self._ttl(ttl_days=-1)
        self.assertIn("X405", codes)
        self.assertIsNone(ttl)

    def test_T_STR_18_rule_ttl_ignored(self):
        ttl, codes = self._ttl(kind="rule", layer="L3",
                               claim="force push를 쓰지 않는다", ttl_days=10)
        self.assertIn("T602", codes)
        self.assertIsNone(ttl)

    def test_T_STR_19_state_ttl_clamped(self):
        ttl, codes = self._ttl(kind="state", layer="L0", ttl_days=30)
        self.assertIn("T603", codes)
        self.assertEqual(ttl, 1)

    def test_T_STR_20_fact_ttl_over_cap(self):
        ttl, codes = self._ttl(ttl_days=400)
        self.assertIn("X405", codes)
        self.assertIsNone(ttl)

    def test_T_STR_21_fact_l0_ttl_over_cap(self):
        ttl, codes = self._ttl(layer="L0", ttl_days=30)
        self.assertIn("X405", codes)

    def test_T_STR_22_inferred_fact_capped(self):
        ttl, codes = self._ttl(confidence="inferred", ttl_days=90)
        self.assertIn("T604", codes)
        self.assertEqual(ttl, 30)

    # --- 품질 경고
    def test_T_STR_23_question_claim(self):
        self.assertIn("W801", self._codes(claim="이 사실을 확인했나?"))

    def test_T_STR_24_fact_present_tense(self):
        self.assertIn("W805", self._codes(claim="현재 배포 중이다"))

    def test_T_STR_25_catalog_self_check(self):
        self.assertEqual(len(gate.CATALOG), 45)
        for code, spec in gate.CATALOG.items():
            self.assertEqual(code, spec.code)
            self.assertIn(str(spec.severity), ("INFO", "WARN", "BLOCK"))
            self.assertIn(str(spec.family), ("Q1", "Q2", "Q3", "X", "C", "T", "DR", "I"))
            self.assertTrue(spec.title)
            for key in spec.policy_keys:
                cur = self.policy.raw
                for part in key.split("."):
                    self.assertIn(part, cur)
                    cur = cur[part]

    def test_T_STR_26_plan_unverified(self):
        codes = self._codes(kind="plan", confidence="unverified")
        self.assertIn("X406", codes)

    def test_T_STR_27_fact_unverified_l1(self):
        codes = self._codes(kind="fact", layer="L1", confidence="unverified")
        self.assertIn("X406", codes)

    def test_T_STR_28_fact_unverified_l0_allowed(self):
        codes = self._codes(kind="fact", layer="L0", confidence="unverified")
        self.assertNotIn("X406", codes)
        ttl, _ = self._ttl(kind="fact", layer="L0", confidence="unverified")
        self.assertEqual(ttl, 7)


if __name__ == "__main__":
    unittest.main()
