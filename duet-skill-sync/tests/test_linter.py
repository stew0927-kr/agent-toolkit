"""린터 — id 결정성·묶기·유예·정렬·예산·exit (§15.4 LN01~LN23)."""
from __future__ import annotations

import time
import unittest

import support
from duet_skill_sync import linter, models, parser
from duet_skill_sync.errors import DssError

BODY = "## 하는 일\nMUST a. MUST b. MUST c.\n"


class LinterTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def _lint(self, files, *, baseline=True, pol=None, name="case"):
        root = support.case_root(name, files, baseline)
        surf = parser.parse_surface(root, policy=pol or support.policy())
        result = linter.lint_surface(surf, support.pack(), policy=pol or support.policy(),
                                     now=support.NOW)
        return surf, result

    def test_ln01_id_deterministic(self):
        _, first = self._lint({"rules/a.md": "# t\n" + BODY}, name="ln01")
        _, second = self._lint({"rules/a.md": "# t\n" + BODY}, name="ln01")
        ids1 = [f.finding_id for f in first.findings]
        ids2 = [f.finding_id for f in second.findings]
        self.assertEqual(ids1, ids2)
        self.assertTrue(ids1)

    def test_ln02_sentence_change_new_id(self):
        _, a = self._lint({"rules/a.md": "# t\nMUST one. MUST two. MUST three.\n"}, name="ln02a")
        _, b = self._lint({"rules/a.md": "# t\nMUST four. MUST five. MUST six.\n"}, name="ln02b")
        self.assertNotEqual([f.finding_id for f in a.findings],
                            [f.finding_id for f in b.findings])

    def test_ln03_unit_kind_matters(self):
        one = linter.finding_id("DSS-L001", "skill", "x", "abc")
        two = linter.finding_id("DSS-L001", "memory", "x", "abc")
        self.assertNotEqual(one, two)
        self.assertEqual(len(one), 16)

    def test_ln04_occurrences(self):
        _, result = self._lint({"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"}, name="ln04")
        hit = support.rules_hit(result, "DSS-L001")[0]
        self.assertEqual(hit.occurrences, 3)
        surf, secret = self._lint({"rules/s.md": "# t\ntoken: ghp_" + "a" * 20
                                                     + " password= hunter2!\n"}, name="ln04b")
        secret_hit = support.rules_hit(secret, "DSS-L016")[0]
        self.assertEqual(secret_hit.occurrences, 2)

    def test_ln05_count_ladder(self):
        body = " ".join(["MUST x."] * 8)
        _, result = self._lint({"rules/a.md": "# t\n" + body + "\n"}, name="ln05")
        hit = support.rules_hit(result, "DSS-L001")[0]
        self.assertEqual(str(hit.severity), "error")

    def test_ln06_density_ladder(self):
        body = " ".join(["MUST x."] * 6)
        _, result = self._lint({"rules/a.md": "# t\n" + body + "\n"}, name="ln06")
        hit = support.rules_hit(result, "DSS-L001")[0]
        self.assertEqual(str(hit.severity), "error")

    def test_ln07_cap_missing(self):
        _, result = self._lint({"rules/a.md": "# t\n중요한 거 다 알려줘.\n"}, name="ln07")
        hit = support.rules_hit(result, "DSS-L004")[0]
        self.assertEqual(str(hit.severity), "error")

    def test_ln08_cap_present(self):
        _, result = self._lint({"rules/a.md": "# t\n중요한 거 다 알려줘. 항목은 5개까지.\n"},
                               name="ln08")
        hit = support.rules_hit(result, "DSS-L004")[0]
        self.assertEqual(str(hit.severity), "warn")

    def test_ln09_waiver(self):
        files = {"rules/a.md": "# t\n" + BODY,
                 "duet.yaml": 'version: 1\n\nlint:\n  waivers:\n    - rule: DSS-L001\n'
                              '      file: rules/a.md\n      reason: 강조어는 의도된 것이다\n'
                              '      expires: 2030-03-01\n'}
        surf = parser.parse_surface(support.case_root("ln09", files), policy=support.policy())
        result = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                     now=support.NOW, waivers=surf.duet.waivers)
        self.assertEqual(result.summary.waived, 1)
        self.assertEqual(result.summary.warnings, 0)

    def test_ln10_expired_waiver(self):
        files = {"rules/a.md": "# t\n" + BODY,
                 "duet.yaml": 'version: 1\n\nlint:\n  waivers:\n    - rule: DSS-L001\n'
                              '      file: rules/a.md\n      reason: 강조어는 의도된 것이다\n'
                              '      expires: 2020-03-01\n'}
        surf = parser.parse_surface(support.case_root("ln10", files), policy=support.policy())
        active = [w for w in surf.duet.waivers
                  if w.expires_at is None or w.expires_at > support.NOW]
        result = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                     now=support.NOW, waivers=surf.duet.waivers)
        self.assertEqual(active, [])
        self.assertFalse(any(f.waived for f in result.findings))
        self.assertEqual(linter.waiver_warnings(surf.duet.waivers, now=support.NOW),
                         ("DSS-W005",))

    def test_ln11_unwaivable(self):
        files = {"rules/a.md": "# t\n" + BODY,
                 "duet.yaml": 'version: 1\n\nlint:\n  waivers:\n    - rule: DSS-L016\n'
                              '      file: rules/a.md\n      reason: 비밀값을 면제하려는 시도\n'}
        surf = parser.parse_surface(support.case_root("ln11", files), policy=support.policy())
        with self.assertRaises(DssError) as ctx:
            linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                now=support.NOW, waivers=surf.duet.waivers)
        self.assertEqual(ctx.exception.code, "DSS-P003")

    def test_ln12_sort(self):
        _, result = self._lint({"rules/a.md": "# t\n매시간 확인한다. MUST a. MUST b. MUST c.\n"},
                               name="ln12")
        ranks = [support.severity_rank(f) for f in result.findings]
        self.assertEqual(ranks, sorted(ranks, reverse=True))

    def test_ln13_suppressed(self):
        _, result = self._lint({"rules/a.md": "# t\n- 반드시 보내지 않는다.\n"}, name="ln13")
        self.assertGreater(result.summary.guards_suppressed, 0)

    def test_ln14_show_guards_array(self):
        surf, result = self._lint({"rules/a.md": "# t\n- 반드시 보내지 않는다.\n"}, name="ln14")
        self.assertTrue(result.guards)
        self.assertTrue(all(isinstance(g, models.GuardHit) for g in result.guards))
        self.assertTrue(any(g.effect == "suppress" for g in result.guards))

    def test_ln15_skipped_sorted(self):
        root = support.case_root("ln15", {"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"})
        (root / "rules" / "big.md").write_text("x" * 900000, encoding="utf-8")
        surf = parser.parse_surface(root, policy=support.policy())
        result = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                     now=support.NOW)
        self.assertTrue(result.partial)
        reasons = [str(s.reason) for s in result.summary.skipped]
        self.assertEqual(reasons, sorted(reasons))

    def test_ln16_partial_propagation(self):
        root = support.case_root("ln16", {"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"})
        (root / "rules" / "big.md").write_text("x" * 900000, encoding="utf-8")
        surf = parser.parse_surface(root, policy=support.policy())
        result = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                     now=support.NOW)
        self.assertTrue(result.partial)
        self.assertTrue(result.summary.partial)

    def test_ln17_scan_budget(self):
        surf, _ = self._lint({"rules/a.md": "# t\nMUST a. MUST b. MUST c.\n"}, name="ln17")
        units = parser.unit_texts(surf)
        rule = support.pack().by_id["DSS-L001"]
        budget = linter.ScanBudget(limit_ms=-1, started=time.perf_counter())
        with self.assertRaises(DssError) as ctx:
            linter.detect(rule, [u for u in units if u.kind in rule.units],
                          compiled=linter.compile_patterns(support.pack()),
                          scan_budget=budget, policy=support.policy(), surface=surf)
        self.assertEqual(ctx.exception.code, "DSS-P005")

    def test_ln18_exit_modes(self):
        summary = linter.summarize([], surface=models.Surface(
            root=support.temp_root(), root_id="0" * 16, sources=(), skills=(), rules=(),
            channels=(), memory_config=models.MemoryConfig(), main_files=(),
            tree_hash="0" * 64, skipped=(), partial=False, duet=None,
            policy=support.policy()), guards_suppressed=0, units=0)
        self.assertEqual(linter.exit_for_lint(summary, fail_on=models.Severity.WARN), 0)
        warn = models.LintSummary(0, 1, 0, 0, 0, 1, 1, 1, False, ())
        self.assertEqual(linter.exit_for_lint(warn, fail_on=models.Severity.ERROR), 0)
        self.assertEqual(linter.exit_for_lint(warn, fail_on=models.Severity.WARN), 1)
        err = models.LintSummary(1, 0, 0, 0, 0, 1, 1, 1, False, ())
        self.assertEqual(linter.exit_for_lint(err, fail_on=models.Severity.ERROR), 2)
        info = models.LintSummary(0, 0, 1, 0, 0, 1, 1, 1, False, ())
        self.assertEqual(linter.exit_for_lint(info, fail_on=models.Severity.INFO), 1)

    def test_ln19_representative_first(self):
        _, result = self._lint({"rules/a.md": "# t\nMUST a.\nMUST b.\nMUST c.\n"}, name="ln19")
        hit = support.rules_hit(result, "DSS-L001")[0]
        self.assertEqual(hit.line_start, 2)

    def test_ln20_two_runs_identical(self):
        root = support.case_root("ln20", {"rules/a.md": "# t\n" + BODY})
        surf = parser.parse_surface(root, policy=support.policy())
        first = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                    now=support.NOW)
        second = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                     now=support.NOW)
        self.assertEqual([f.finding_id for f in first.findings],
                         [f.finding_id for f in second.findings])
        self.assertEqual(first.snapshot_id, second.snapshot_id)

    def test_ln21_l007_id_stable(self):
        files = {"rules/a.md": "# t\n- 정리한다.\n"}
        root = support.case_root("ln21a", dict(files, **{"CLAUDE.md": "# c\n\n## 규칙\n- 정리한다.\n"}), False)
        surf = parser.parse_surface(root, policy=support.policy())
        first = linter.lint_surface(surf, support.pack(), policy=support.policy(),
                                    now=support.NOW)
        anchor1 = support.rules_hit(first, "DSS-L007")[0]
        root2 = support.case_root("ln21b", dict(files, **{"AGENTS.md": "# c\n\n## 규칙\n- 정리한다.\n"}), False)
        surf2 = parser.parse_surface(root2, policy=support.policy())
        second = linter.lint_surface(surf2, support.pack(), policy=support.policy(),
                                     now=support.NOW)
        anchor2 = support.rules_hit(second, "DSS-L007")[0]
        self.assertEqual(anchor1.file_path, "CLAUDE.md")
        self.assertEqual(anchor2.file_path, "AGENTS.md")
        self.assertEqual(anchor1.finding_id, anchor2.finding_id)

    def test_ln22_downgrade_info(self):
        files = {".claude/skills/lo/SKILL.md": support.skill_md(
            "lo", "## 하는 일\n- Bash: git status 실행\n", extra="local-only: true")}
        surf, result = self._lint(files, name="ln22")
        hit = support.rules_hit(result, "DSS-L015")[0]
        self.assertEqual(str(hit.severity), "info")
        self.assertTrue(any(g.effect == "downgrade:info" for g in result.guards))

    def test_ln23_l003_regression(self):
        _, result = self._lint({"rules/a.md": "# t\n1시간 걸린다.\n매 시간이 아깝다.\n"},
                               name="ln23")
        self.assertFalse(support.rules_hit(result, "DSS-L003"))


if __name__ == "__main__":
    unittest.main()
