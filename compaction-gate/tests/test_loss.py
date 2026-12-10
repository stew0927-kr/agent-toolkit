"""보호 구간(머리·꼬리·금지문장)·종류별 소실·비율·금액 표기·경로·식별자 (43)."""
from __future__ import annotations

import unittest

import support
from support import TempDir, policy_with, run_check, summary_with

from compaction_gate.models import CheckOptions, ProtectSpec


def prog(text: str) -> str:
    return summary_with(goal="가", constraints="나", progress=text,
                        decisions="라", open="마", next="바")


def long_with(middle: str, *, tail: str = "", prefix: str = "") -> str:
    parts = [support.INTRO.strip()]
    if prefix:
        parts.append(prefix)
    support._pad_to(parts, 2_100)
    parts.append(middle.strip())
    support._pad_to(parts, 10_600)
    if tail:
        parts.append(tail.strip())
    return "\n".join(parts)


class LossTests(TempDir):
    def rep(self, source: str, summary: str, *, policy=None, protect=None,
            tail: int | None = None):
        options = CheckOptions(reference_year=2026, protect=protect)
        return run_check(source, summary, policy or self.policy, options=options)

    def codes(self, report) -> set[str]:
        return {f.code for f in report.findings}

    # T-LOSS-01
    def test_T_LOSS_01_tail_money_lost(self):
        report = self.rep(support.long_source(), prog("배포 정리"))
        found = [f for f in report.findings if f.code == "C005"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")
        self.assertEqual(found[0].sub_code, "protected")

    # T-LOSS-02
    def test_T_LOSS_02_money_preserved_as_manwon(self):
        source = support.INTRO + " 예산은 ₩1,230,000 입니다."
        report = self.rep(source, prog("예산은 123만원"))
        self.assertNotIn("C005", self.codes(report))

    # T-LOSS-03
    def test_T_LOSS_03_approx_summary_is_loss(self):
        source = support.INTRO + " 예산은 ₩1,230,000 입니다."
        report = self.rep(source, prog("예산은 약 120만원"))
        self.assertIn("C005", self.codes(report))

    # T-LOSS-04
    def test_T_LOSS_04_approx_source_downgrades(self):
        source = support.INTRO + " 예산은 약 120만원 입니다."
        report = self.rep(source, prog("예산은 120만원"))
        found = [f for f in report.findings if f.code == "C005"]
        self.assertTrue(found)
        self.assertTrue(all(str(f.severity) == "WARN" for f in found))
        self.assertTrue(any(f.sub_code == "approx" for f in found))

    # T-LOSS-05
    def test_T_LOSS_05_critical_pattern_window(self):
        source = long_with("마감 12/15 이고 예산은 7,000원 입니다.")
        report = self.rep(source, prog("마감 확인"))
        found = [f for f in report.findings if f.code == "C005"
                 and str(f.term_value) == "KRW:7000"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-06
    def test_T_LOSS_06_unprotected_ratio_warn(self):
        source = long_with(" ".join(f"{i},000원" for i in range(1, 11)))
        kept = " ".join(f"{i},000원" for i in range(1, 8))
        report = self.rep(source, prog(kept))
        found = [f for f in report.findings if f.code == "C005"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "ratio")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-07
    def test_T_LOSS_07_unprotected_ratio_below(self):
        source = long_with(" ".join(f"{i},000원" for i in range(1, 11)))
        kept = " ".join(f"{i},000원" for i in range(1, 10))
        report = self.rep(source, prog(kept))
        self.assertNotIn("C005", self.codes(report))

    # T-LOSS-08
    def test_T_LOSS_08_protect_term(self):
        source = long_with("잔여는 1,230,000원 입니다.")
        report = self.rep(source, prog("잔여 확인"),
                          protect=ProtectSpec(terms=frozenset({"KRW:1230000"})))
        found = [f for f in report.findings if f.code == "C005"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-09
    def test_T_LOSS_09_protected_number_lost(self):
        source = support.INTRO + " 타임아웃은 30초 입니다."
        report = self.rep(source, prog("타임아웃 확인"))
        found = [f for f in report.findings if f.code == "C006"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-10
    def test_T_LOSS_10_list_numbers_are_not_numbers(self):
        source = support.INTRO + "\n1. 배포 확인\n2. 리뷰 확인"
        report = self.rep(source, prog("배포 확인"))
        self.assertNotIn("C006", self.codes(report))

    # T-LOSS-11
    def test_T_LOSS_11_version_is_id(self):
        source = support.INTRO + " 버전은 v2.1.334 입니다."
        report = self.rep(source, prog("버전 확인"))
        self.assertNotIn("C006", self.codes(report))

    # T-LOSS-12
    def test_T_LOSS_12_percent_lost(self):
        source = support.INTRO + " 실패율은 85% 입니다."
        report = self.rep(source, prog("실패율 확인"))
        found = [f for f in report.findings if f.code == "C006"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-13
    def test_T_LOSS_13_unprotected_numbers_ratio(self):
        source = long_with(" ".join(f"{i}회" for i in range(1, 11)))
        report = self.rep(source, prog(" ".join(f"{i}회" for i in range(1, 5))))
        found = [f for f in report.findings if f.code == "C006"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "ratio")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-14
    def test_T_LOSS_14_min_number_digits(self):
        policy = policy_with({"terms": {"min_number_digits": 2}})
        source = support.INTRO + " 재시도는 3회 입니다."
        report = self.rep(source, prog("재시도 확인"), policy=policy)
        self.assertNotIn("C006", self.codes(report))

    # T-LOSS-15
    def test_T_LOSS_15_protected_date_lost(self):
        source = support.INTRO + " 마감은 12/15 23:59 입니다."
        report = self.rep(source, prog("마감 확인"))
        found = [f for f in report.findings if f.code == "C007"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-16
    def test_T_LOSS_16_short_to_iso(self):
        source = support.INTRO + " 마감은 12/15 입니다."
        report = self.rep(source, prog("마감은 2026-12-15"))
        self.assertNotIn("C007", self.codes(report))

    # T-LOSS-17
    def test_T_LOSS_17_korean_date_to_short(self):
        source = support.INTRO + " 마감은 12월 15일 입니다."
        report = self.rep(source, prog("마감은 12/15"))
        self.assertNotIn("C007", self.codes(report))

    # T-LOSS-18
    def test_T_LOSS_18_different_year(self):
        source = support.INTRO + " 배포는 2025-12-11 입니다."
        report = self.rep(source, prog("배포는 2026-12-11"))
        found = [f for f in report.findings if f.code == "C007"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-19
    def test_T_LOSS_19_short_equals_iso(self):
        source = support.INTRO + " 마감은 12/11 입니다."
        report = self.rep(source, prog("마감은 2026-12-11"))
        self.assertNotIn("C007", self.codes(report))

    # T-LOSS-20
    def test_T_LOSS_20_timezone_suffix_ignored(self):
        source = support.INTRO + " 마감은 12/15 23:59 KST 입니다."
        report = self.rep(source, prog("마감은 2026-12-15 23:59"))
        self.assertNotIn("C007", self.codes(report))

    # T-LOSS-21
    def test_T_LOSS_21_range_one_side_lost(self):
        source = support.INTRO + " 행사는 12/11~12/13 입니다."
        report = self.rep(source, prog("행사는 2026-12-11"))
        found = [f for f in report.findings if f.code == "C007"]
        self.assertEqual(len(found), 1)

    # T-LOSS-22
    def test_T_LOSS_22_unprotected_date_ratio(self):
        source = long_with(" ".join(f"{m}/15" for m in range(1, 11)))
        report = self.rep(source, prog(" ".join(f"2026-{m:02d}-15" for m in range(1, 8))))
        found = [f for f in report.findings if f.code == "C007"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "ratio")

    # T-LOSS-23
    def test_T_LOSS_23_protected_path_lost(self):
        source = support.INTRO + " 문서는 docs/PLAN.md 입니다."
        report = self.rep(source, prog("문서 확인"))
        found = [f for f in report.findings if f.code == "C008"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-24
    def test_T_LOSS_24_backslash_normalized(self):
        source = support.INTRO + r" 문서는 docs\PLAN.md 입니다."
        report = self.rep(source, prog("문서는 docs/PLAN.md"))
        self.assertNotIn("C008", self.codes(report))

    # T-LOSS-25
    def test_T_LOSS_25_basename_change(self):
        source = support.INTRO + " 파일은 a/cli.py 입니다."
        report = self.rep(source, prog("파일은 b/cli.py"))
        found = [f for f in report.findings if f.code == "C008"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-26
    def test_T_LOSS_26_partial_path_is_loss(self):
        source = support.INTRO + " 파일은 repos/x/docs/PLAN.md 입니다."
        report = self.rep(source, prog("파일은 docs/PLAN.md"))
        self.assertIn("C008", self.codes(report))

    # T-LOSS-27
    def test_T_LOSS_27_directory_lost(self):
        source = support.INTRO + " 소스는 src/ 아래에 있습니다."
        report = self.rep(source, prog("소스 확인"))
        found = [f for f in report.findings if f.code == "C008"]
        self.assertTrue(found)
        self.assertIn("path:src/", [f.term_value for f in found])

    # T-LOSS-28
    def test_T_LOSS_28_makefile_not_path(self):
        source = support.INTRO + " 빌드는 Makefile 로 합니다."
        report = self.rep(source, prog("빌드 확인"))
        self.assertNotIn("C008", self.codes(report))

    # T-LOSS-29
    def test_T_LOSS_29_extension_policy(self):
        source = support.INTRO + " 결과는 report.xyz 입니다."
        plain = self.rep(source, prog("결과 확인"))
        self.assertNotIn("C008", self.codes(plain))
        policy = policy_with({"terms": {"path_extensions":
                                        list(self.policy.terms.path_extensions) + [".xyz"]}})
        tuned = self.rep(source, prog("결과 확인"), policy=policy)
        self.assertIn("C008", self.codes(tuned))

    # T-LOSS-30
    def test_T_LOSS_30_unprotected_path_ratio(self):
        names = " ".join(f"dir{i}/file{i}.py" for i in range(1, 11))
        source = long_with(names)
        kept = " ".join(f"dir{i}/file{i}.py" for i in range(1, 8))
        report = self.rep(source, prog(kept))
        found = [f for f in report.findings if f.code == "C008"]
        self.assertTrue(found)
        self.assertEqual(found[0].sub_code, "ratio")
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-31
    def test_T_LOSS_31_url_lost(self):
        source = support.INTRO + " 참고 https://example.com/a 입니다."
        report = self.rep(source, prog("참고 확인"))
        found = [f for f in report.findings if f.code == "C009"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-32
    def test_T_LOSS_32_url_fragment_ignored(self):
        source = support.INTRO + " 참고 https://example.com/a#section 입니다."
        report = self.rep(source, prog("참고 https://example.com/a"))
        self.assertNotIn("C009", self.codes(report))

    # T-LOSS-33
    def test_T_LOSS_33_url_path_differs(self):
        source = support.INTRO + " 참고 https://example.com/a 입니다."
        report = self.rep(source, prog("참고 https://example.com/b"))
        self.assertIn("C009", self.codes(report))

    # T-LOSS-34
    def test_T_LOSS_34_command_lost(self):
        source = support.INTRO + " 실행은 `pytest -q` 입니다."
        report = self.rep(source, prog("실행 확인"))
        found = [f for f in report.findings if f.code == "C010"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-35
    def test_T_LOSS_35_flag_differs(self):
        source = support.INTRO + " 실행은 `pytest -q --json` 입니다."
        report = self.rep(source, prog("실행은 `pytest -q`"))
        self.assertIn("C010", self.codes(report))

    # T-LOSS-36
    def test_T_LOSS_36_generic_word_not_command(self):
        source = support.INTRO + " 다음은 deploy 입니다."
        report = self.rep(source, prog("다음 확인"))
        self.assertNotIn("C010", self.codes(report))

    # T-LOSS-37
    def test_T_LOSS_37_ticket_lost(self):
        source = support.INTRO + " 이슈는 ABC-123 입니다."
        report = self.rep(source, prog("이슈 확인"))
        found = [f for f in report.findings if f.code == "C011"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "WARN")

    # T-LOSS-38
    def test_T_LOSS_38_long_hex_not_id(self):
        salt = "c" * 64
        source = support.INTRO + f" 해시는 {salt} 입니다."
        report = self.rep(source, prog("해시 확인"))
        self.assertNotIn("C011", self.codes(report))

    # T-LOSS-39
    def test_T_LOSS_39_hash_number_lost(self):
        source = support.INTRO + " 참고 #12 입니다."
        report = self.rep(source, prog("참고 확인"))
        self.assertIn("C011", self.codes(report))

    # T-LOSS-40
    def test_T_LOSS_40_block_term_cap(self):
        amounts = " ".join(f"{i},000원" for i in range(1, 41))
        source = support.INTRO + " 예산은 " + amounts + " 입니다."
        report = self.rep(source, prog("예산 확인"))
        found = [f for f in report.findings if f.code == "C005"]
        blocks = [f for f in found if str(f.severity) == "BLOCK"
                  and f.term_value is not None]
        self.assertLessEqual(len(blocks), 20)
        self.assertTrue(any("+20건" in f.detail for f in found))

    # T-LOSS-41
    def test_T_LOSS_41_head_protection(self):
        policy = policy_with({"loss": {"protect_tail_chars": 0}})
        source = "예산은 4,000원 입니다. " + support.FILLER * 60
        report = self.rep(source, prog("예산 확인"), policy=policy)
        found = [f for f in report.findings if f.code == "C005"]
        self.assertTrue(found)
        self.assertEqual(str(found[0].severity), "BLOCK")

    # T-LOSS-42
    def test_T_LOSS_42_prohibition_sentence_protected(self):
        policy = policy_with({"loss": {"protect_tail_chars": 0,
                                       "protect_head_chars": 0}})
        source = ("보호 브랜치에는 12/15 이전에 절대 force push 하지 마. "
                  + support.FILLER * 40)
        report = self.rep(source, prog("보호 브랜치 force push 하지 마"),
                          policy=policy)
        found = [f for f in report.findings if f.code == "C007"]
        self.assertTrue(found)
        self.assertTrue(any(str(f.severity) == "BLOCK" for f in found))

    # T-LOSS-43
    def test_T_LOSS_43_composite_amount_known_limit(self):
        source = support.INTRO + " 계약 금액은 1억 2,300만 입니다."
        report = self.rep(source, prog("계약 금액은 123,000,000원"))
        codes = self.codes(report)
        self.assertIn("C005", codes)
        self.assertIn("C018", codes)


if __name__ == "__main__":
    unittest.main()
