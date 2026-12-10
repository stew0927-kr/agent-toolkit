"""text/md 바이트·정렬·마스킹·폭·배너·C1 이스케이프 (11)."""
from __future__ import annotations

import unittest

import support
from support import TempDir

from compaction_gate import cli, ledger as L, verifier
from compaction_gate.extractor import sanitize_preview
from compaction_gate.models import LoopContext, Severity, Slot


class RenderTests(TempDir):
    def report(self, summary: str | None = None):
        return support.run_check(support.long_source(),
                                 summary or support.GOOD_SUMMARY, self.policy)

    # T-RND-01
    def test_T_RND_01_text_snapshot(self):
        report = self.report()
        text = cli.render_text(report)
        lines = text.split("\n")
        self.assertEqual(lines[0], "compaction-gate 0.1.0  check")
        self.assertTrue(lines[1].startswith("session   "))
        self.assertIn("VERDICT  PASS  (exit 0)", text)
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(text, cli.render_text(report))

    # T-RND-02
    def test_T_RND_02_markdown_banner(self):
        text = cli.render_markdown(self.report())
        self.assertIn("미리보기는 요약 텍스트입니다", text)
        self.assertNotIn("![", text)
        self.assertNotIn("](http", text)

    # T-RND-03
    def test_T_RND_03_finding_order(self):
        report = self.report(support.NO_TAIL_SUMMARY)
        order = [(3 - ["INFO", "WARN", "BLOCK"].index(str(f.effective)), f.code)
                 for f in report.findings]
        self.assertEqual(order, sorted(order, reverse=True))
        text = cli.render_text(report)
        self.assertLess(text.index("C005"), text.index("NEXT  요약"))

    # T-RND-04
    def test_T_RND_04_hash_short(self):
        report = self.report().replace(recorded=True, run_id=7, chain_head="a" * 64)
        text = cli.render_text(report)
        self.assertIn("aaaaaaaa\u2026", text)
        self.assertNotIn("a" * 16, text)

    # T-RND-05
    def test_T_RND_05_big_number(self):
        self.assertEqual(cli._fmt_int(1234567), "1,234,567")
        self.assertEqual(cli._fmt_int(None), "-")
        self.assertEqual(cli._fmt_ratio(0.0148), "1.48%")

    # T-RND-06
    def test_T_RND_06_escape_sequence(self):
        out = sanitize_preview("앞 \x1b[2J 뒤")
        self.assertIn("\\x1b", out)
        self.assertNotIn("\x1b", out)

    # T-RND-07
    def test_T_RND_07_bidi_and_zero_width(self):
        out = sanitize_preview("a\u202eb\u200bc")
        self.assertIn("\\u202e", out)
        self.assertIn("\\u200b", out)
        self.assertNotIn(chr(0x202E), out)

    # T-RND-08
    def test_T_RND_08_masking(self):
        out = sanitize_preview("메일 a.b@example.com 전화 010-1234-5678 해시 "
                               + "a" * 40)
        self.assertIn("[EMAIL]", out)
        self.assertIn("[PHONE]", out)
        self.assertIn("[HEX]", out)
        secret = sanitize_preview("토큰 ghp_" + "a" * 30)
        self.assertIn("[SECRET]", secret)

    # T-RND-09
    def test_T_RND_09_korean_width(self):
        padded = cli._pad("한글", 8)
        self.assertEqual(padded, "한글    ")
        self.assertEqual(cli._width("한글"), 4)
        self.assertEqual(cli._width("abcd"), 4)

    # T-RND-10
    def test_T_RND_10_no_timestamp(self):
        src, summ, _ = self.files(support.long_source(), support.GOOD_SUMMARY)
        first = support.run_cli("--root", self.root, "check", "--source", src,
                                "--summary", summ, "--no-record", "--json")
        second = support.run_cli("--root", self.root, "check", "--source", src,
                                 "--summary", summ, "--no-record", "--no-timestamp",
                                 "--json")
        import json
        a = json.loads(first.out)["data"]
        b = json.loads(second.out)["data"]
        self.assertTrue(a["created_at"])
        self.assertEqual(b["created_at"], "")
        a.pop("created_at")
        b.pop("created_at")
        self.assertEqual(a, b)

    # T-RND-11
    def test_T_RND_11_c1_escape(self):
        out = sanitize_preview("제어 \u009b31m 빨강")
        self.assertIn("\\u009b", out)
        self.assertNotIn("\u009b", out)


if __name__ == "__main__":
    unittest.main()
