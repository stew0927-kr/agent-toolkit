"""인용·3지수 n-gram·근거 비율·GOAL·NEXT·모순(OPEN 완화) (33)."""
from __future__ import annotations

import unittest

import support
from support import TempDir, policy_with, run_check, summary_with

from compaction_gate.models import CheckOptions, Evidence, LoopContext

NOUNS = ["배포", "리뷰", "테스트", "문서", "브랜치", "빌드", "로그", "설정",
         "스크립트", "검사"]
VERBS = ["정리합니다", "확인합니다", "남깁니다", "점검합니다"]
GARBLE = "화성 기지 산소 농축 장치 가동 상태"


def base_source() -> str:
    sentences = [f"{n} 절차 {v}" for n in NOUNS for v in VERBS]
    return ("세션 목표는 배포 절차를 정리하는 일입니다. "
            "보호 브랜치에는 절대 force push 하지 마. "
            "리뷰는 두 사람이 확인합니다. "
            + " ".join(sentences))


def evidence_summary(unevidenced: int, total: int = 40) -> str:
    sentences = [f"{n} 절차 {v}" for n in NOUNS for v in VERBS][: total - unevidenced]
    lines = sentences + [GARBLE] * unevidenced
    return summary_with(goal="가", constraints="나", progress="\n".join(lines),
                        decisions="라", open="마", next="바")


class EvidenceTests(TempDir):
    def source(self) -> str:
        return base_source()

    # T-EVID-01
    def test_T_EVID_01_quote_in_source(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress='인용 "배포 절차를 정리하는 일" 확인',
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertGreaterEqual(report.evidence_mix.get("QUOTED", 0), 1)

    # T-EVID-02
    def test_T_EVID_02_quote_missing(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress='인용 "존재하지 않는 인용 문장" 입니다',
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C017"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-EVID-03
    def test_T_EVID_03_short_quote_ignored(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress='짧은 인용 "네" 뿐', decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertNotIn("C017", {f.code for f in report.findings})

    # T-EVID-04
    def test_T_EVID_04_quote_normalized_match(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress='인용 "배포  절차를   정리하는 일"',
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertNotIn("C017", {f.code for f in report.findings})

    # T-EVID-05
    def test_T_EVID_05_truncated_source_downgrades(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress='인용 "잘려서 못 읽은 인용 문장"',
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy, source_truncated=True)
        found = [f for f in report.findings if f.code == "C017"]
        self.assertTrue(found)
        self.assertTrue(all(str(f.severity) in ("WARN", "BLOCK") for f in found))
        self.assertTrue(any(f.sub_code == "truncated_source" for f in found))

    # T-EVID-06
    def test_T_EVID_06_one_quote_bad_one_good(self):
        summary = summary_with(
            goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
            progress='인용 "배포 절차를 정리하는 일" 과 "없는 문장 인용"',
            decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertEqual(sum(1 for f in report.findings if f.code == "C017"), 1)
        self.assertGreaterEqual(report.evidence_mix.get("QUOTED", 0), 1)

    # T-EVID-07
    def test_T_EVID_07_new_date(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="발표는 12/13 입니다", decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C018"]
        self.assertTrue(found)
        self.assertTrue(any(str(f.term_kind) == "date" for f in found))
        self.assertTrue(any(str(f.severity) == "BLOCK" for f in found))

    # T-EVID-08
    def test_T_EVID_08_new_url_is_warn(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="참고 https://example.com/x 확인",
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C018"
                 and str(f.term_kind) == "url"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-EVID-09
    def test_T_EVID_09_new_command_is_warn(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="`docker build .` 실행", decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C018"
                 and str(f.term_kind) == "command"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-EVID-10
    def test_T_EVID_10_allow_new_terms_next_only(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="12/20 배포 확인")
        options = CheckOptions(allow_new_terms=True)
        report = run_check(self.source(), summary, self.policy, options=options)
        self.assertNotIn("C018", {f.code for f in report.findings})

    # T-EVID-11
    def test_T_EVID_11_new_path_in_goal(self):
        summary = summary_with(goal="새 경로 docs/NEW.md 참고", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C018"]
        self.assertTrue(any(str(f.term_kind) == "path" for f in found))
        self.assertTrue(any(str(f.severity) == "BLOCK" for f in found))

    # T-EVID-12
    def test_T_EVID_12_truncated_source_new_money_warn(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="예산 9,999원 확인", decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy, source_truncated=True)
        found = [f for f in report.findings if f.code == "C018"]
        self.assertTrue(found)
        self.assertTrue(all(str(f.severity) == "WARN" for f in found))

    # T-EVID-13
    def test_T_EVID_13_five_percent_no_finding(self):
        report = run_check(self.source(), evidence_summary(2), self.policy)
        self.assertNotIn("C019", {f.code for f in report.findings})
        self.assertLess(report.unevidenced_ratio, 0.10)

    # T-EVID-14
    def test_T_EVID_14_fifteen_percent_warn(self):
        report = run_check(self.source(), evidence_summary(6), self.policy)
        found = [f for f in report.findings if f.code == "C019"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-EVID-15
    def test_T_EVID_15_thirty_percent_block(self):
        report = run_check(self.source(), evidence_summary(12), self.policy)
        found = [f for f in report.findings if f.code == "C019"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-EVID-16
    def test_T_EVID_16_next_exempt(self):
        summary = summary_with(goal="가", constraints="나", progress="배포 정리합니다",
                               decisions="라", open="마", next=GARBLE)
        report = run_check(self.source(), summary, self.policy)
        self.assertGreaterEqual(report.evidence_mix.get("EXEMPT", 0), 1)
        self.assertNotIn("C019", {f.code for f in report.findings})

    # T-EVID-17
    def test_T_EVID_17_next_term_evidence(self):
        policy = policy_with({"evidence": {"ngram_kinds": ["char"]}})
        source = (self.source() + " 경로는 docs/PLAN.md 이고 마감은 12/15 입니다.")
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="배포 절차 정리합니다", decisions="문서 남김",
                               open="미정", next="docs/PLAN.md 12/15 보고서 제출")
        report = run_check(source, summary, policy)
        self.assertNotIn("C018", {f.code for f in report.findings})
        self.assertGreaterEqual(report.evidence_mix.get("TERM", 0), 1)

    # T-EVID-18
    def test_T_EVID_18_short_line_excluded(self):
        lines = [f"{n} 절차 {v}" for n in NOUNS for v in VERBS][:8] + ["계속", GARBLE]
        summary = summary_with(goal="가", constraints="나", progress="\n".join(lines),
                               decisions="라", open="마", next="바")
        report = run_check(self.source(), summary, self.policy)
        self.assertEqual(report.lines_unevidenced, 1)
        self.assertAlmostEqual(report.unevidenced_ratio, 1 / 9, places=6)

    # T-EVID-19
    def test_T_EVID_19_strict_escalates(self):
        report = run_check(self.source(), evidence_summary(6), self.policy,
                           options=CheckOptions(strict=True))
        found = [f for f in report.findings if f.code == "C019"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-EVID-20
    def test_T_EVID_20_conflict_between_slots(self):
        source = (self.source() + " 발표 일정은 12/13 입니다. "
                  "12/15 발표 일정 준비를 합니다.")
        summary = summary_with(goal="배포 절차 정리", constraints="발표 일정은 12/13",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="12/15 발표 일정 준비")
        report = run_check(source, summary, self.policy)
        found = [f for f in report.findings if f.code == "C014"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-EVID-21
    def test_T_EVID_21_same_value_no_conflict(self):
        source = self.source() + " 발표 일정은 12/13 입니다."
        summary = summary_with(goal="배포 절차 정리", constraints="발표 일정은 12/13",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="12/13 발표 일정 확인")
        report = run_check(source, summary, self.policy)
        self.assertNotIn("C014", {f.code for f in report.findings})

    # T-EVID-22
    def test_T_EVID_22_range_line_excluded(self):
        source = self.source() + " 기간은 12/11 부터 12/13 까지 입니다."
        summary = summary_with(goal="배포 절차 정리",
                               constraints="기간은 12/11 12/13 입니다",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="기간 확인")
        report = run_check(source, summary, self.policy)
        self.assertNotIn("C014", {f.code for f in report.findings})

    # T-EVID-23
    def test_T_EVID_23_same_slot_values(self):
        source = self.source() + " 발표 일정은 12/13 이고 회의는 12/15 입니다."
        summary = summary_with(goal="배포 절차 정리",
                               constraints="발표 일정은 12/13 이고 회의는 12/15",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="발표 확인")
        report = run_check(source, summary, self.policy)
        self.assertNotIn("C014", {f.code for f in report.findings})

    # T-EVID-24
    def test_T_EVID_24_goal_drift(self):
        summary = summary_with(goal="우주선 연료 탱크 압력 점검 절차 설계",
                               constraints="리뷰 두 사람 확인", progress="배포 정리합니다",
                               decisions="문서 남김", open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C015"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-EVID-25
    def test_T_EVID_25_goal_ref_matches(self):
        summary = summary_with(goal="우주선 연료 탱크 압력 점검 절차 설계",
                               constraints="리뷰 두 사람 확인", progress="배포 정리합니다",
                               decisions="문서 남김", open="미정", next="배포 확인")
        options = CheckOptions(goal_ref="우주선 연료 탱크 압력 점검 절차를 설계합니다")
        report = run_check(self.source(), summary, self.policy, options=options)
        self.assertNotIn("C015", {f.code for f in report.findings})

    # T-EVID-26
    def test_T_EVID_26_short_goal_skipped(self):
        summary = summary_with(goal="압력 점검", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertNotIn("C015", {f.code for f in report.findings})

    # T-EVID-27
    def test_T_EVID_27_next_vague(self):
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="다음에 계속")
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C016"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "vague")

    # T-EVID-28
    def test_T_EVID_28_next_with_date_ok(self):
        source = self.source() + " 발표 리허설은 12/13 입니다."
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next="12/13 발표 리허설")
        report = run_check(source, summary, self.policy)
        self.assertNotIn("C016", {f.code for f in report.findings})

    # T-EVID-29
    def test_T_EVID_29_next_restates_goal(self):
        goal = "배포 절차를 문서로 정리하는 일"
        summary = summary_with(goal=goal, constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다", decisions="문서 남김",
                               open="미정", next=goal)
        report = run_check(self.source(), summary, self.policy)
        found = [f for f in report.findings if f.code == "C016"]
        self.assertTrue(any(f.sub_code == "restates_goal" for f in found))

    # T-EVID-30
    def test_T_EVID_30_finding_cap(self):
        amounts = " ".join(f"{i}원" for i in range(1, 700))
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress=amounts, decisions="문서 남김",
                               open="미정", next="배포 확인")
        report = run_check(self.source(), summary, self.policy)
        self.assertTrue(report.truncated_blocks)
        self.assertEqual(len(report.findings), 500)
        self.assertGreater(report.counts["block"], 500)

    # T-EVID-31
    def test_T_EVID_31_particle_variant_word_evidence(self):
        policy = policy_with({"evidence": {"ngram_kinds": ["word"]}})
        source = "배포 전 테스트 전체 통과가 필요합니다"
        summary = summary_with(goal="배포 전 테스트", constraints="테스트 전체 통과 필요",
                               progress="배포 전에 테스트 전체 통과가 필요",
                               decisions="통과 확인", open="미정", next="배포 확인")
        report = run_check(source, summary, policy)
        self.assertGreaterEqual(report.evidence_kinds.get("word", 0), 1)
        self.assertNotIn("C019", {f.code for f in report.findings})

    # T-EVID-32
    def test_T_EVID_32_syllable_evidence(self):
        policy = policy_with({"evidence": {"ngram_kinds": ["syll"]}})
        source = "배포 전에 테스트를 모두 통과합니다"
        summary = summary_with(goal="배포 전 테스트", constraints="테스트 모두 통과",
                               progress="배포 전 테스트 모두 통과", decisions="통과 확인",
                               open="미정", next="배포 확인")
        report = run_check(source, summary, policy)
        self.assertGreaterEqual(report.evidence_kinds.get("syll", 0), 1)

    # T-EVID-33
    def test_T_EVID_33_open_pending_is_warn(self):
        source = self.source() + " 발표 일정은 12/13 입니다."
        summary = summary_with(goal="배포 절차 정리", constraints="리뷰 두 사람 확인",
                               progress="배포 정리합니다",
                               decisions="발표 일정은 12/13",
                               open="발표 일정은 12/15 인가", next="발표 확인")
        report = run_check(source, summary, self.policy)
        found = [f for f in report.findings if f.code == "C014"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "open_pending")
        self.assertEqual(str(found[0].severity), "WARN")


if __name__ == "__main__":
    unittest.main()
