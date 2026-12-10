"""7종 추출·단위 환산·날짜 연도·날짜+시간 결합·겹침 우선순위·상한·결정성 (26)."""
from __future__ import annotations

import unittest

import support
from support import TempDir

from compaction_gate import extractor as ex


class TermTests(TempDir):
    def terms(self, text: str, **kw):
        norm = ex.normalize(text)
        idx = ex.extract_terms(norm, self.policy.terms, limits=self.policy.limits,
                               loss=self.policy.loss, **kw)
        return idx

    def pairs(self, text: str, **kw):
        return [(t.kind.value, t.value) for t in self.terms(text, **kw).all_terms]

    # T-TERM-01
    def test_T_TERM_01_won_symbol(self):
        self.assertEqual(self.pairs("₩1,230,000"), [("money", "KRW:1230000")])

    # T-TERM-02
    def test_T_TERM_02_manwon(self):
        self.assertEqual(self.pairs("123만원"), [("money", "KRW:1230000")])

    # T-TERM-03
    def test_T_TERM_03_composite_amount(self):
        self.assertEqual(self.pairs("1억 2,300만"),
                         [("money", "KRW:100000000"), ("money", "KRW:23000000")])

    # T-TERM-04
    def test_T_TERM_04_usd(self):
        self.assertEqual(self.pairs("$4.50"), [("money", "USD:4.5")])
        self.assertEqual(self.pairs("4.5 USD"), [("money", "USD:4.5")])

    # T-TERM-05
    def test_T_TERM_05_percent_and_decimal(self):
        self.assertEqual(self.pairs("85% 와 0.962"), [("number", "85"), ("number", "0.962")])

    # T-TERM-06
    def test_T_TERM_06_list_number_ignored(self):
        self.assertEqual(self.pairs("1. 항목"), [])
        self.assertEqual(self.pairs("2) 항목"), [])

    # T-TERM-07
    def test_T_TERM_07_date_forms(self):
        for text in ("2026-12-11", "2026/12/11", "2026년 12월 11일"):
            self.assertEqual(self.pairs(text), [("date", "date:2026-12-11")], text)

    # T-TERM-08
    def test_T_TERM_08_short_date_year_estimate(self):
        idx = self.terms("12/11", reference_year=2026)
        term = idx.all_terms[0]
        self.assertEqual(term.value, "date:2026-12-11")
        self.assertIn("추정", term.raw)

    # T-TERM-09
    def test_T_TERM_09_invalid_date_is_numbers(self):
        self.assertEqual(self.pairs("13/45"), [("number", "13"), ("number", "45")])

    # T-TERM-10
    def test_T_TERM_10_date_with_time(self):
        self.assertEqual(self.pairs("마감 12/11 23:59", reference_year=2026),
                         [("date", "date:2026-12-11T23:59")])

    # T-TERM-11
    def test_T_TERM_11_dday(self):
        self.assertEqual(self.pairs("D-4", reference_date="2026-12-11"),
                         [("date", "date:D-4@2026-12-11")])

    # T-TERM-12
    def test_T_TERM_12_date_range(self):
        self.assertEqual(self.pairs("12/11~12/13", reference_year=2026),
                         [("date", "date:2026-12-11"), ("date", "date:2026-12-13")])

    # T-TERM-13
    def test_T_TERM_13_windows_path(self):
        self.assertEqual(self.pairs(r"repos\a\b.py"), [("path", "path:repos/a/b.py")])

    # T-TERM-14
    def test_T_TERM_14_relative_path(self):
        self.assertEqual(self.pairs("docs/PLAN.md"), [("path", "path:docs/PLAN.md")])

    # T-TERM-15
    def test_T_TERM_15_decimal_not_path(self):
        self.assertEqual(self.pairs("3.14"), [("number", "3.14")])

    # T-TERM-16
    def test_T_TERM_16_url_normalized(self):
        self.assertEqual(self.pairs("https://Example.com:443/a?b=1#x"),
                         [("url", "url:https://example.com/a?b=1")])

    # T-TERM-17
    def test_T_TERM_17_bare_domain_not_url(self):
        self.assertNotIn("url", [k for k, _ in self.pairs("example.com에서 확인")])

    # T-TERM-18
    def test_T_TERM_18_backtick_command(self):
        self.assertIn(("command", "cmd:pytest -q"), self.pairs("`pytest -q` 실행"))

    # T-TERM-19
    def test_T_TERM_19_shell_prompt_command(self):
        self.assertIn(("command", "cmd:git push origin main"),
                      self.pairs("$ git push origin main"))

    # T-TERM-20
    def test_T_TERM_20_ids(self):
        pairs = self.pairs("PR #12 와 ABC-123 그리고 v2.1.334")
        self.assertIn(("id", "id:PR12"), pairs)
        self.assertIn(("id", "id:ABC-123"), pairs)
        self.assertIn(("id", "id:v2.1.334"), pairs)

    # T-TERM-21
    def test_T_TERM_21_hex_commit_and_sha(self):
        commit = "a1b2c3d4" * 5
        sha = "b" * 64
        pairs = self.pairs(f"{commit} 그리고 {sha}")
        self.assertIn(("id", f"id:commit:{commit}"), pairs)
        self.assertFalse(any(value.endswith(sha) for _, value in pairs))
        self.assertEqual(len(pairs), 1)

    # T-TERM-22
    def test_T_TERM_22_url_path_not_double_counted(self):
        pairs = self.pairs("https://example.com/a/b.py")
        self.assertEqual([k for k, _ in pairs], ["url"])

    # T-TERM-23
    def test_T_TERM_23_term_cap(self):
        text = " ".join(f"{i}원" for i in range(1, 5002))
        idx = self.terms(text)
        self.assertIn("money", idx.truncated)
        self.assertEqual(idx.count(support.TermKind.MONEY), 5000)

    # T-TERM-24
    def test_T_TERM_24_deterministic(self):
        text = "마감 12/15 23:59, 예산 ₩1,230,000, docs/PLAN.md"
        first = self.pairs(text)
        second = self.pairs(text)
        self.assertEqual(first, second)

    # T-TERM-25
    def test_T_TERM_25_iso_with_time(self):
        self.assertEqual(self.pairs("2026-12-15 23:59"),
                         [("date", "date:2026-12-15T23:59")])

    # T-TERM-26
    def test_T_TERM_26_lone_time(self):
        self.assertEqual(self.pairs("23:59"), [("date", "date:T23:59")])


if __name__ == "__main__":
    unittest.main()
