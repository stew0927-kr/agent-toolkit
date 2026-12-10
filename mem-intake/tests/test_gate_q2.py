"""test_gate_q2 — 파생성(복사 포함률) (12)."""
from __future__ import annotations

import unittest

from tests.support import default_policy, evaluate_objs, make_root, parse

from mem_intake import gate
from mem_intake.models import Severity
from mem_intake.simhash import make_key

QUOTE = "배포 전에는 반드시 테스트를 실행하고 결과를 기록한다"


def _obj(claim, layer="L1", quote=QUOTE, kind="fact"):
    obj = {"subject": "deploy.fact.release-check", "claim": claim, "kind": kind,
           "layer": layer, "verified_at": "2026-12-10T00:00:00Z"}
    if quote is not None:
        obj["source"] = {"path": "s.md", "quote": quote}
    return obj


class TestGateQ2(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.policy = default_policy(self.root)

    def _q2(self, obj, policy=None):
        pol = policy or self.policy
        c = parse(obj, policy=pol)
        key = make_key(c, pol)
        return gate.check_q2(c, key, pol)

    def test_T_Q2_01_copy_blocks(self):
        found = self._q2(_obj(QUOTE))
        self.assertEqual([f.code for f in found], ["Q201"])
        self.assertEqual(found[0].severity, Severity.BLOCK)

    def test_T_Q2_02_l0_copy_allowed(self):
        found = self._q2(_obj(QUOTE, layer="L0"))
        self.assertEqual(found, [])

    def test_T_Q2_03_one_word_addition(self):
        found = self._q2(_obj(QUOTE + " 그리고 알린다"))
        self.assertEqual(found, [])

    def test_T_Q2_04_ninety_percent(self):
        found = self._q2(_obj(QUOTE + " 알린다"))
        self.assertEqual([f.code for f in found], ["Q201"])

    def test_T_Q2_05_l0_derived_warns(self):
        found = self._q2(_obj("검증 절차를 새로 정했다", layer="L0"))
        self.assertEqual([f.code for f in found], ["Q202"])
        self.assertEqual(found[0].severity, Severity.WARN)

    def test_T_Q2_06_no_quote_info(self):
        found = self._q2(_obj("배포 절차를 새로 정리했다", layer="L0", quote=None))
        self.assertEqual([f.code for f in found], ["Q203"])
        self.assertEqual(found[0].severity, Severity.INFO)

    def test_T_Q2_07_short_eight_chars(self):
        found = self._q2(_obj("배포 확인 완료"))
        self.assertEqual([f.code for f in found], ["Q203"])

    def test_T_Q2_08_short_eleven_chars(self):
        found = self._q2(_obj("배포 확인을 완료했다"))
        self.assertEqual([f.code for f in found], ["Q203"])

    def test_T_Q2_09_policy_copy_ratio(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("gate.copy_ratio=0.5",))
        found = self._q2(_obj(QUOTE + " 그리고 알린다"), policy=pol)
        self.assertEqual([f.code for f in found], ["Q201"])

    def test_T_Q2_10_whitespace_only(self):
        found = self._q2(_obj(QUOTE, quote="배포  전에는  반드시 테스트를 실행하고 결과를 기록한다"))
        self.assertEqual([f.code for f in found], ["Q201"])

    def test_T_Q2_11_particle_difference(self):
        found = self._q2(_obj("배포 전에 테스트를 실행한다", quote="배포 전에 테스트를"))
        self.assertEqual(found, [])

    def test_T_Q2_12_newline_blocks_before_q2(self):
        report = evaluate_objs([_obj(QUOTE.replace(" ", "\n", 1))])
        v = report.verdicts[0]
        self.assertEqual(v.decision_code, "X401")
        self.assertNotIn("Q201", [f.code for f in v.findings])


if __name__ == "__main__":
    unittest.main()
