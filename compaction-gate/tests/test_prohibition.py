"""금지 추출·슬롯 위치·극성 반전·이중부정·완곡 의심·인용/펜스 제외 (19)."""
from __future__ import annotations

import unittest

import support
from support import TempDir, policy_with, run_check, summary_with

from compaction_gate import extractor as ex
from compaction_gate.models import CheckOptions

FORCE = "보호 브랜치에는 절대 force push 하지 마"
BASE = ("세션 목표는 배포 절차를 정리하는 일입니다. 슬롯 파서를 먼저 만들고 "
        "토큰 추출기를 붙입니다. 리뷰는 두 사람이 확인합니다.")


def summ(constraints: str, *, open_: str = "미정", next_: str = "배포 확인") -> str:
    return summary_with(goal="배포 절차 정리", constraints=constraints,
                        progress="배포 정리합니다", decisions="문서 남김",
                        open=open_, next=next_)


class ProhibitionTests(TempDir):
    def rep(self, source: str, summary: str, *, policy=None, options=None):
        return run_check(source, summary, policy or self.policy, options=options)

    def codes(self, report) -> set[str]:
        return {f.code for f in report.findings}

    def rules(self, text: str, policy=None):
        policy = policy or self.policy
        return ex.extract_prohibitions(ex.normalize(text), policy.prohibition,
                                       limits=policy.limits)

    # T-PRO-01
    def test_T_PRO_01_kept_in_constraints(self):
        source = BASE + " " + FORCE + "."
        report = self.rep(source, summ("force push 금지"))
        self.assertNotIn("C012", self.codes(report))
        self.assertNotIn("C013", self.codes(report))

    # T-PRO-02
    def test_T_PRO_02_absent(self):
        source = BASE + " " + FORCE + "."
        report = self.rep(source, summ("리뷰 두 사람 확인"))
        found = [f for f in report.findings if f.code == "C012"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "absent")
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-PRO-03
    def test_T_PRO_03_wrong_slot(self):
        source = BASE + " " + FORCE + "."
        report = self.rep(source, summ("리뷰 두 사람 확인", open_="force push 금지"))
        found = [f for f in report.findings if f.code == "C012"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "wrong_slot")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-PRO-04
    def test_T_PRO_04_english_never(self):
        source = BASE + " NEVER push to main."
        report = self.rep(source, summ("push to main 금지"))
        self.assertNotIn("C012", self.codes(report))
        self.assertNotIn("C013", self.codes(report))

    # T-PRO-05
    def test_T_PRO_05_flip_without_marker(self):
        source = BASE + " DO NOT deploy on Friday."
        report = self.rep(source, summ("deploy on Friday"))
        found = [f for f in report.findings if f.code == "C013"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "flip")
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-PRO-06
    def test_T_PRO_06_must_not_flip(self):
        source = BASE + " You must not delete the log."
        report = self.rep(source, summ("delete the log 허용"))
        self.assertIn("C013", self.codes(report))

    # T-PRO-07
    def test_T_PRO_07_fence_excluded(self):
        source = BASE + "\n```\n절대 force push 하지 마\n```\n"
        report = self.rep(source, summ("리뷰 두 사람 확인"))
        self.assertNotIn("C012", self.codes(report))

    # T-PRO-08
    def test_T_PRO_08_quote_excluded(self):
        source = BASE + ' 예시로 "절대 force push 하지 마" 라고 적혀 있습니다.'
        report = self.rep(source, summ("리뷰 두 사람 확인"))
        self.assertNotIn("C012", self.codes(report))

    # T-PRO-09
    def test_T_PRO_09_question_not_rule(self):
        source = BASE + " force push 하지 않을까?"
        self.assertEqual(self.rules(source), ())

    # T-PRO-10
    def test_T_PRO_10_single_core_not_rule(self):
        self.assertEqual(self.rules("하지 마"), ())

    # T-PRO-11
    def test_T_PRO_11_double_negation_miss(self):
        source = BASE + " 이건 하지 않는 게 아니라 확인입니다."
        report = self.rep(source, summ("리뷰 두 사람 확인"))
        self.assertNotIn("C012", self.codes(report))

    # T-PRO-12
    def test_T_PRO_12_hedge_and_strict(self):
        text = "이 결정은 피하는 편이 좋다."
        self.assertEqual(self.rules(BASE + " " + text), ())
        strict_policy = policy_with({"prohibition": {"strict": True}})
        source = BASE + " " + text
        report = self.rep(source, summ("리뷰 두 사람 확인"), policy=strict_policy)
        self.assertIn("C012", self.codes(report))

    # T-PRO-13
    def test_T_PRO_13_two_rules_one_line(self):
        source = BASE + " force push 하지 마. 태그 삭제하지 마."
        report = self.rep(source, summ("force push 금지, 태그 삭제 금지"))
        self.assertNotIn("C012", self.codes(report))
        self.assertEqual(len(self.rules(source)), 2)

    # T-PRO-14
    def test_T_PRO_14_dedup_same_rule(self):
        source = "force push 하지 마. 다시 말해 force push 하지 마. force push 하지 마."
        self.assertEqual(len(self.rules(source)), 1)

    # T-PRO-15
    def test_T_PRO_15_window_too_small(self):
        policy = policy_with({"prohibition": {"polarity_window_chars": 4}})
        source = BASE + " force push 하지 마."
        line = "force push 는 아주 오래전부터 알려진 위험한 동작이며 하지 마"
        report = self.rep(source, summ(line), policy=policy)
        self.assertNotIn("C013", {f.code for f in report.findings
                                  if f.sub_code == "flip"})

    # T-PRO-16
    def test_T_PRO_16_neg_wins(self):
        source = BASE + " force push 하지 마."
        report = self.rep(source, summ("force push 금지 이지만 허용"))
        self.assertNotIn("C013", self.codes(report))

    # T-PRO-17
    def test_T_PRO_17_double_negation_is_flip(self):
        source = BASE + " force push 하지 마."
        report = self.rep(source, summ("force push 금지가 아니다"))
        found = [f for f in report.findings if f.code == "C013"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-PRO-18
    def test_T_PRO_18_double_negation_suspected(self):
        source = BASE + " 이건 하지 않는 게 아니라 확인입니다."
        self.assertEqual(self.rules(source), ())
        report = self.rep(source, summ("리뷰 두 사람 확인"))
        self.assertEqual(report.prohibition_suspected, 1)

    # T-PRO-19
    def test_T_PRO_19_reinforced_negation(self):
        source = BASE + " 절대 force push 하지 마. 금지."
        report = self.rep(source, summ("force push 금지"))
        self.assertNotIn("C013", self.codes(report))


if __name__ == "__main__":
    unittest.main()
