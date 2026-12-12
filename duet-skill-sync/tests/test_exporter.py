"""exporter.py — 템플릿·예산·리다크션·결정성·게이트 (§15.8 EX01~EX24)."""
from __future__ import annotations

import json
import unittest

import support
from duet_skill_sync import exporter, parser
from duet_skill_sync.errors import DssError
from duet_skill_sync.models import (ExportFormat, ExportOptions, GateMode, Severity,
                                    Target)

NOW = support.NOW


def options(**kwargs) -> ExportOptions:
    base = dict(target=Target.CLAUDE_AI, lint_gate=GateMode.OFF, no_timestamp=True)
    base.update(kwargs)
    return ExportOptions(**base)


class ExporterTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def _good(self):
        root = support.good_root()
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        return surf, lint

    def test_ex01_deterministic(self):
        surf, lint = self._good()
        a = exporter.export(surf, options(), policy=support.policy(), lint=lint, now=NOW,
                            run_id="run-a")
        b = exporter.export(surf, options(), policy=support.policy(), lint=lint, now=NOW,
                            run_id="run-b")
        self.assertEqual(a.text, b.text)
        self.assertEqual(a.text_sha256, b.text_sha256)

    def test_ex02_unit_order(self):
        surf, lint = self._good()
        result = exporter.export(surf, options(), policy=support.policy(), lint=lint, now=NOW)
        self.assertEqual([u.unit_key for u in result.units], ["ops-status", "weekly-digest"])

    def test_ex03_section_order(self):
        surf, lint = self._good()
        result = exporter.export(surf, options(skills=("ops-status",)), policy=support.policy(),
                                 lint=lint, now=NOW)
        text = result.text
        order = ["## 언제 쓰나", "## 입력 범위", "## 하는 일", "## 산출물", "## 완료 기준",
                 "## 하지 않는 일", "## 보고"]
        positions = [text.index(head) for head in order]
        self.assertEqual(positions, sorted(positions))

    def test_ex04_frontmatter_order(self):
        surf, lint = self._good()
        result = exporter.export(surf, options(skills=("ops-status",)), policy=support.policy(),
                                 lint=lint, now=NOW)
        keys = [line.split(":")[0].strip() for line in result.text.split("\n")
                if line.startswith("  ") and ":" in line]
        self.assertEqual(keys, ["duet_ready", "default_action", "requires_approval",
                                "cite_sources", "brief_length", "cadence",
                                "source_of_truth"])

    def test_ex05_memory_budget(self):
        surf, _lint = self._good()
        block = exporter.render_memory_block(surf, Target.PICKLE, policy=support.policy())
        self.assertLessEqual(len(block.splitlines()), 12)
        self.assertLessEqual(len(block), 1200)
        self.assertTrue(block.strip())

    def test_ex06_budget_p002(self):
        surf, lint = self._good()
        with self.assertRaises(DssError) as ctx:
            exporter.export(surf, options(max_chars=50), policy=support.policy(),
                            lint=lint, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-P002")

    def test_ex07_pickle_no_cadence(self):
        surf, _lint = self._good()
        block = exporter.render_memory_block(surf, Target.PICKLE, policy=support.policy())
        for token in ("매일", "매주", "매시간", "08:00"):
            self.assertNotIn(token, block)
        pickle_text = exporter.render_ruleblock(surf, Target.PICKLE, policy=support.policy())
        self.assertNotIn("매일", pickle_text)

    def test_ex08_muse_first_line(self):
        surf, _lint = self._good()
        text = exporter.render_ruleblock(surf, Target.MUSE, policy=support.policy())
        self.assertEqual(text.split("\n")[1], "사거나 보내기 전에 나에게 물어봐.")

    def test_ex09_channel_template(self):
        surf, lint = self._good()
        result = exporter.export(surf, options(target=Target.DUET_CHANNEL), policy=support.policy(),
                                 lint=lint, now=NOW)
        self.assertIn("이 채널은", result.text)
        self.assertIn("하지 않는 일:", result.text)
        self.assertIn("승인:" , result.text)

    def test_ex10_no_refusal_p001(self):
        files = {".claude/skills/x/SKILL.md": support.skill_md("x", "## 하는 일\n- 정리한다.\n"),
                 "CLAUDE.md": "# c\n\n## 규칙\n- 정리한다.\n"}
        root = support.case_root("ex10", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        with self.assertRaises(DssError) as ctx:
            exporter.export(surf, options(), policy=support.policy(), lint=lint, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-P001")

    def test_ex11_no_duet_e013(self):
        root = support.case_root("ex11", {"CLAUDE.md": "# c\n", "rules/refusals.md":
                                          support.BASE_REFUSALS}, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        with self.assertRaises(DssError) as ctx:
            exporter.export(surf, options(target=Target.DUET_CHANNEL), policy=support.policy(),
                            lint=lint, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-E013")

    def test_ex12_local_step_removed(self):
        files = {".claude/skills/loc/SKILL.md": support.skill_md(
            "loc", "## 하는 일\n- 정리한다.\n- Bash: git status 실행\n- 보고한다.\n"),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex12", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(skills=("loc",), allow_local_only=True),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertIn(exporter.LOCAL_STEP_MARKER, result.text)
        self.assertNotIn("Bash:", result.text)

    def test_ex13_allow_local_only(self):
        files = {".claude/skills/loc/SKILL.md": support.skill_md(
            "loc", "## 하는 일\n- Bash: git status 실행\n"),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex13", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(skills=("loc",), allow_local_only=True,
                                               lint_gate=GateMode.OFF),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertFalse(result.blocked)

    def test_ex14_target_budgets(self):
        surf, lint = self._good()
        pol = support.policy(budget__skill_max_chars=40)
        with self.assertRaises(DssError) as ctx:
            exporter.export(surf, options(), policy=pol, lint=lint, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-P002")

    def test_ex15_controls_p004(self):
        files = {".claude/skills/ctl/SKILL.md": support.skill_md(
            "ctl", "## 하는 일\n- 정리한다.\x07\n"),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex15", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        with self.assertRaises(DssError) as ctx:
            exporter.export(surf, options(skills=("ctl",)), policy=support.policy(),
                            lint=lint, now=NOW)
        self.assertEqual(ctx.exception.code, "DSS-P004")

    def test_ex16_strip_controls(self):
        files = {".claude/skills/ctl/SKILL.md": support.skill_md(
            "ctl", "## 하는 일\n- 정리한다.\x07\n"),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex16", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(skills=("ctl",), strip_controls=True),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertGreaterEqual(result.controls_removed, 1)
        self.assertNotIn("\x07", result.text)

    def test_ex17_secondary_redaction(self):
        secret = "sk-" + "q" * 32
        files = {".claude/skills/sec/SKILL.md": support.skill_md(
            "sec", "## 하는 일\n- api_key: " + secret + "\n"),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex17", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(skills=("sec",)), policy=support.policy(),
                                 lint=lint, now=NOW)
        self.assertNotIn(secret, result.text)
        self.assertGreaterEqual(result.redactions, 1)

    def test_ex18_gate_error_blocks(self):
        files = {"rules/a.md": "# t\n매시간 확인한다.\n", "CLAUDE.md": support.BASE_CLAUDE,
                 "rules/r.md": support.BASE_REFUSALS}
        root = support.case_root("ex18", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(lint_gate=GateMode.ERROR),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertTrue(result.blocked)
        self.assertEqual(result.units, ())
        self.assertEqual(result.text, "")

    def test_ex19_gate_off_allows(self):
        files = {"rules/a.md": "# t\n매시간 확인한다.\n", "CLAUDE.md": support.BASE_CLAUDE,
                 "rules/r.md": support.BASE_REFUSALS,
                 ".claude/skills/ok/SKILL.md": support.skill_md("ok", "## 하는 일\n- 정리한다.\n")}
        root = support.case_root("ex19", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(lint_gate=GateMode.OFF),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertFalse(result.blocked)

    def test_ex20_clipboard_single(self):
        surf, _lint = self._good()
        units = exporter.build_units(surf, Target.CLAUDE_AI,
                                     options=options(skills=("ops-status",)),
                                     policy=support.policy())
        self.assertEqual(len(units), 1)

    def test_ex21_clipboard_multi_u002(self):
        root = support.good_root()
        code, out, err = support.run_cli(["--root", str(root), "--db",
                                          str(root / ".duet-skill-sync" / "ledger.db"),
                                          "--now", str(NOW), "export", "--target",
                                          "claude-ai", "--clipboard-text"])
        self.assertEqual(code, 3)
        self.assertEqual(support.run_cli(["--root", str(root), "export", "--target",
                                          "claude-ai", "--clipboard-text",
                                          "--format", "md"])[0], 3)

    def test_ex22_json_text_toggle(self):
        surf, lint = self._good()
        result = exporter.export(surf, options(skills=("ops-status",)), policy=support.policy(),
                                 lint=lint, now=NOW)
        without = exporter.compose_json(result, include_text=False)
        with_text = exporter.compose_json(result, include_text=True)
        self.assertNotIn("text", without["units"][0])
        self.assertIn("text", with_text["units"][0])
        self.assertEqual(without["schema"], "dss-export/1")

    def test_ex23_braces_safe(self):
        body = "## 하는 일\n- JSON {} 와 {name} 를 쓴다.\n"
        files = {".claude/skills/braces/SKILL.md": support.skill_md("braces", body),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("ex23", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        result = exporter.export(surf, options(skills=("braces",), lint_gate=GateMode.OFF),
                                 policy=support.policy(), lint=lint, now=NOW)
        self.assertIn("{name}", result.text)

    def test_ex24_no_timestamp(self):
        surf, lint = self._good()
        a = exporter.export(surf, options(no_timestamp=True), policy=support.policy(),
                            lint=lint, now=NOW, run_id="r1")
        b = exporter.export(surf, options(no_timestamp=True), policy=support.policy(),
                            lint=lint, now=NOW + 99999, run_id="r2")
        self.assertEqual(a.text_sha256, b.text_sha256)
        c = exporter.export(surf, options(no_timestamp=False, fmt=ExportFormat.JSON),
                            policy=support.policy(), lint=lint, now=NOW)
        self.assertNotIn(str(NOW), c.text)


if __name__ == "__main__":
    unittest.main()
