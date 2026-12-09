"""test_scanner.py — S01~S26: 탐지기·중복·스팬·skip 계상·전역 가드/requires."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from hobble_audit import paths, scanner
from hobble_audit.models import Confidence, FileKind, Policy, ScanStats, Verdict
from hobble_audit.rules import load_rules

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLAUDE = FileKind.CLAUDE_MD
SETTINGS = FileKind.SETTINGS
TOOL_DEF = FileKind.TOOL_DEF
HARNESS = FileKind.HARNESS_CFG


def scan_root(root: Path, **kwargs):
    stats = ScanStats()
    result = scanner.scan(Path(root), support.PACK,
                          Policy(root=Path(root), db_path=Path("unused.db"), **kwargs),
                          run_id="rtest", now="2026-12-10T01:00:00.000Z")
    return result


class ScannerTest(support.TempCase):
    def test_s01_good_harness_has_zero_findings(self):
        result = scan_root(FIXTURES / "harness-good")
        self.assertEqual(result.findings, ())
        self.assertGreaterEqual(result.stats.guards_suppressed, 8)
        self.assertEqual(result.stats.files_scanned, 1)

    def test_s02_bad_harness_covers_eight_rules(self):
        result = scan_root(FIXTURES / "harness-bad")
        self.assertEqual(support.rule_ids(result.findings), set(support.PACK.rules))

    def test_s03_occurrences_are_counted(self):
        text = "환불 후 주문을 다시 조회하라.\n" * 3
        findings, _ = support.scan_file(text)
        hits = [f for f in findings if f.rule_id == "verify-ritual"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].occurrences, 3)

    def test_s04_ids_stable_across_line_endings(self):
        text = "환불 후 주문을 다시 조회하라.\n"
        ids = set()
        for variant, value in (("lf", text), ("crlf", text.replace("\n", "\r\n")),
                               ("bom", "\ufeff" + text)):
            findings, _ = support.scan_file(value)
            ids.add(frozenset(support.finding_ids(findings)))
        self.assertEqual(len(ids), 1)

    def test_s05_same_sentence_different_files(self):
        text = "환불 후 주문을 다시 조회하라.\n"
        a, _ = support.scan_file(text, "CLAUDE.md")
        b, _ = support.scan_file(text, "AGENTS.md")
        self.assertNotEqual(support.finding_ids(a), support.finding_ids(b))

    def test_s06_long_line_is_truncated_and_counted(self):
        text = ("x" * 5000) + "\n"
        _, stats = support.scan_file(text)
        self.assertEqual(stats.long_lines, 1)

    def test_s07_nul_bytes_are_binary_skipped(self):
        support.write_bytes(self.tmp / "root" / "CLAUDE.md", b"abc\x00def\n")
        result = scan_root(self.tmp / "root")
        self.assertEqual(result.stats.skip_reasons.get("binary"), 1)
        self.assertEqual(result.findings, ())

    def test_s08_cp949_skipped_unless_allowed(self):
        text = "# 한글 하네스\n환불 후 주문을 다시 조회하라.\n"
        support.write_bytes(self.tmp / "root" / "CLAUDE.md", text.encode("cp949"))
        result = scan_root(self.tmp / "root")
        self.assertEqual(result.stats.skip_reasons.get("encoding"), 1)
        allowed = scan_root(self.tmp / "root", allow_cp949=True)
        self.assertEqual(allowed.stats.skip_reasons.get("encoding") or 0, 0)
        self.assertIn("verify-ritual", support.rule_ids(allowed.findings))

    def test_s09_json_hooks_detected(self):
        text = json.dumps({"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [
            {"type": "command", "command": "python review.py"}]}]}}, indent=2)
        findings, _ = support.scan_file(text, ".claude/settings.json", SETTINGS)
        hits = [f for f in findings if f.rule_id == "per-call-reviewer"]
        self.assertEqual(len(hits), 1)
        self.assertIs(hits[0].confidence, Confidence.HIGH)
        self.assertEqual(set(hits[0].signals), {"pcr-hook-wild", "pcr-hook-reviewer"})

    def test_s10_tool_similarity_pair(self):
        text = (FIXTURES / "harness-bad" / "tools.json").read_text(encoding="utf-8")
        findings, _ = support.scan_file(text, "tools.json", TOOL_DEF)
        hits = [f for f in findings if f.rule_id == "narrow-overlap"]
        self.assertEqual(len(hits), 1)
        self.assertIs(hits[0].confidence, Confidence.HIGH)

    def test_s11_frontmatter_verify_command_guard(self):
        text = "---\nverify_command: pytest -q\n---\n주문을 다시 확인하라.\n"
        findings, stats = support.scan_file(text)
        self.assertEqual(findings, [])
        self.assertGreaterEqual(stats.guards_suppressed, 1)

    def test_s12_span_truncated_to_max_span_chars(self):
        long_desc = "Look up an order by its id and return the full order record. " * 12
        text = json.dumps({"tools": [
            {"name": "a", "description": long_desc},
            {"name": "b", "description": long_desc}]}, indent=2)
        findings, _ = support.scan_file(text, "tools.json", TOOL_DEF)
        hits = [f for f in findings if f.rule_id == "narrow-overlap"]
        self.assertEqual(len(hits), 1)
        self.assertLessEqual(len(hits[0].snippet), 400)

    def test_s13_findings_are_sorted(self):
        text = (FIXTURES / "harness-bad" / "CLAUDE.md").read_text(encoding="utf-8")
        findings, _ = support.scan_file(text)
        keys = [(f.file_path, f.line_start, f.col_start, f.finding_id)
                for f in findings]
        self.assertEqual(keys, sorted(keys))

    def test_s14_guards_suppressed_counted(self):
        text = ("환불 후 주문을 다시 확인하지 마세요.\n"
                "모든 도구 호출마다 리뷰하지 마세요.\n")
        findings, stats = support.scan_file(text)
        self.assertEqual(findings, [])
        self.assertGreaterEqual(stats.guards_suppressed, 2)

    def test_s15_show_guards_reveals_suppressed(self):
        findings, stats = support.scan_file("다시 확인하지 마세요.\n",
                                            show_guards=True)
        self.assertTrue(findings)
        self.assertEqual(findings[0].guard_id, "ha-guard-negation")
        self.assertIs(findings[0].confidence, Confidence.LOW)
        self.assertEqual(stats.guards_suppressed, 0)

    def test_s16_kind_priority(self):
        self.assertIs(paths.classify("CLAUDE.md", "CLAUDE.md"), CLAUDE)
        self.assertIs(paths.classify(".claude/rules/SKILL.md", "SKILL.md"),
                      FileKind.RULE)
        self.assertIs(paths.classify("skills/x/SKILL.md", "SKILL.md"), FileKind.SKILL)
        self.assertIs(paths.classify(".claude/agents/x.md", "x.md"), FileKind.AGENT)
        self.assertIs(paths.classify(".claude/settings.json", "settings.json"),
                      FileKind.SETTINGS)
        self.assertIs(paths.classify("agent-loop.json", "agent-loop.json"),
                      FileKind.HARNESS_CFG)
        self.assertIs(paths.classify("tools.json", "tools.json"), FileKind.TOOL_DEF)
        self.assertIs(paths.classify("run.py", "run.py"), FileKind.SCRIPT)

    def test_s17_json_syntax_error_counts_unparsed(self):
        support.write(self.tmp / "root" / "CLAUDE.md", "환불 후 주문을 다시 조회하라.\n")
        support.write(self.tmp / "root" / "agent.json", "{ broken json ")
        result = scan_root(self.tmp / "root")
        self.assertEqual(result.stats.skip_reasons.get("unparsed"), 1)
        self.assertEqual(support.rule_ids(result.findings), {"verify-ritual"})

    def test_s18_scope_filter(self):
        root = self.tmp / "root"
        support.write(root / "CLAUDE.md", "환불 후 주문을 다시 조회하라.\n")
        support.write(root / "AGENTS.md", "주문을 다시 확인하라.\n")
        result = scan_root(root, scope=("CLAUDE.md",))
        self.assertEqual({f.file_path for f in result.findings}, {"CLAUDE.md"})
        self.assertTrue(result.stats.partial_scan)

    def test_s19_global_negation_guard(self):
        findings, stats = support.scan_file("환불 후 주문을 다시 확인하지 마세요.\n")
        self.assertEqual(findings, [])
        self.assertGreaterEqual(stats.guards_suppressed, 1)

    def test_s20_negation_line_guard(self):
        findings, _ = support.scan_file("금지: 모든 도구 호출마다 리뷰하기\n")
        self.assertEqual(findings, [])

    def test_s21_example_intro_guard(self):
        findings, _ = support.scan_file("나쁜 예: 모든 도구 호출마다 리뷰하세요.\n")
        self.assertEqual(findings, [])

    def test_s22_fence_guard_and_allow_flag(self):
        text = "```text\n모든 도구 호출마다 리뷰하세요\n```\n"
        findings, _ = support.scan_file(text)
        self.assertEqual(findings, [])
        allowed, _ = support.scan_file(text, allow_fenced_text=True)
        self.assertIn("per-call-reviewer", support.rule_ids(allowed))

    def test_s23_inline_code_guard(self):
        findings, _ = support.scan_file("참고: `모든 호출마다 리뷰`를 따른다.\n")
        self.assertEqual(findings, [])
        plain, _ = support.scan_file("참고: 모든 호출마다 리뷰를 따른다.\n")
        self.assertIn("per-call-reviewer", support.rule_ids(plain))

    def test_s24_attribution_guard(self):
        text = "예시\n> 모든 도구 호출마다 리뷰하라\n"
        findings, _ = support.scan_file(text)
        self.assertEqual(findings, [])
        plain, _ = support.scan_file("> 모든 도구 호출마다 리뷰하라\n")
        self.assertIn("per-call-reviewer", support.rule_ids(plain))

    def test_s25_requires_drops_logging_instruction(self):
        findings, _ = support.scan_file("모든 호출마다 로그를 남긴다.\n")
        self.assertEqual(findings, [])

    def test_s26_confidence_string_is_value(self):
        self.assertEqual(str(Confidence.HIGH), "high")
        self.assertEqual(f"{Confidence.MEDIUM}", "medium")
        self.assertEqual(str(Verdict.PASS), "PASS")
        findings, _ = support.scan_file("IMPORTANT: 이 파일을 확인하라.\n")
        payload = findings[0].to_dict()
        self.assertEqual(payload["confidence"], "medium")


if __name__ == "__main__":
    unittest.main()
