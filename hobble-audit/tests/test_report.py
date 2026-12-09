"""test_report.py — R01~R16: 정렬·마스킹·새니타이즈·원자성."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import gate, ledger, report
from hobble_audit.errors import StoreError
from hobble_audit.models import (
    Confidence, Finding, Recommendation, sanitize_preview,
)

NOW = "2026-12-10T01:00:00.000Z"


def manual_finding(fid: str, snippet: str, *, rule_id="booster",
                   confidence=Confidence.HIGH, path="CLAUDE.md", line=1) -> Finding:
    return Finding(
        finding_id=fid, rule_id=rule_id, file_path=path, line_start=line,
        line_end=line, col_start=1, col_end=max(1, len(snippet)),
        snippet=snippet, snippet_hash="h" * 64, confidence=confidence,
        recommendation=Recommendation.REWRITE, signals=("bo-en-cap",),
        advice="강조어를 지우세요.")


class ReportTest(support.TempCase):
    def build(self, name="rep"):
        root, db, con = support.make_ledger(self.tmp, name, now=NOW)
        support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
        findings = [
            manual_finding("a" * 16, "IMPORTANT: a|b 이미지 ![x](http://evil.example/i.png)"),
            manual_finding("b" * 16, "x" * 400, rule_id="verify-ritual",
                           confidence=Confidence.MEDIUM),
            manual_finding("c" * 16, "토큰 = sk-" + "a" * 30, rule_id="budget-signal",
                           confidence=Confidence.MEDIUM, path="zzz.md", line=9),
        ]
        support.insert_findings(con, findings, run_id="r1", now=NOW)
        decision = support.make_decision(findings[0], "keep", "가" * 300, now=NOW)
        ledger.insert_decision(con, decision, now=NOW)
        result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
        data = report.build_report(con, now=NOW, gate=result,
                                   rules_hash=support.PACK.sha256, pack=support.PACK)
        return con, data, result

    def test_r01_text_is_deterministic(self):
        con, data, _ = self.build()
        try:
            first = report.render_text(data)
            second = report.render_text(report.build_report(
                con, now=NOW, gate=_, rules_hash=support.PACK.sha256,
                pack=support.PACK))
            self.assertEqual(first, second)
        finally:
            con.close()

    def test_r02_markdown_section_order(self):
        con, data, _ = self.build()
        try:
            md = report.render_markdown(data)
            positions = [md.index(title) for title in
                         ("## 요약", "## 후보", "## 실측 증거", "## 결정", "## 게이트",
                          "## 한계")]
            self.assertEqual(positions, sorted(positions))
        finally:
            con.close()

    def test_r03_json_schema(self):
        con, data, _ = self.build()
        try:
            payload = json.loads(report.render_json(data))
            self.assertEqual(payload["schema"], "hobble-report/1")
            self.assertEqual(set(payload) >= {"schema", "generated_at", "root",
                                              "tool_version", "ledger", "summary",
                                              "findings", "decisions", "evidence",
                                              "gate", "limits"}, True)
            self.assertEqual(set(payload["findings"][0]) >= {"finding_id", "rule_id",
                                                            "file_path", "preview",
                                                            "snippet_hash"}, True)
            self.assertNotIn("snippet", payload["findings"][0])
        finally:
            con.close()

    def test_r04_findings_sorted(self):
        con, data, _ = self.build()
        try:
            keys = [(f["rule_id"], f["file_path"], f["line_start"], f["finding_id"])
                    for f in data.findings]
            self.assertEqual(keys, sorted(keys))
        finally:
            con.close()

    def test_r05_preview_at_most_120(self):
        con, data, _ = self.build()
        try:
            for item in data.findings:
                self.assertLessEqual(len(item["preview"]), 120)
        finally:
            con.close()

    def test_r06_redact_masks_secrets(self):
        preview = sanitize_preview("token = sk-" + "a" * 30)
        self.assertNotIn("sk-", preview)
        self.assertIn("***", preview)
        api = sanitize_preview("api_key: abcdef123456")
        self.assertIn("***", api)

    def test_r07_control_characters_escaped(self):
        preview = sanitize_preview("a\x01b\x1bc")
        self.assertIn("\\u0001", preview)
        self.assertIn("\\u001b", preview)

    def test_r08_no_timestamp(self):
        con, data, _ = self.build()
        try:
            stamped = json.loads(report.render_json(data))
            self.assertIn("generated_at", stamped)
            plain = report.build_report(
                con, now=NOW, gate=gate.evaluate_gate(con,
                                                      policy=gate.GatePolicy(), now=NOW),
                rules_hash=support.PACK.sha256, pack=support.PACK, timestamp=False)
            payload = json.loads(report.render_json(plain))
            self.assertNotIn("generated_at", payload)
            self.assertNotIn("generated", report.render_text(plain))
        finally:
            con.close()

    def test_r09_write_atomic(self):
        target = self.tmp / "out" / "report.txt"
        report.write_atomic(target, "hello\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "hello\n")
        leftovers = [p.name for p in target.parent.iterdir() if p.name != "report.txt"]
        self.assertEqual(leftovers, [])

    def test_r10_write_failure_leaves_no_partial_file(self):
        target = self.tmp / "out" / "report.txt"
        with mock.patch("os.replace", side_effect=PermissionError("busy")):
            with self.assertRaises(StoreError) as ctx:
                report.write_atomic(target, "x")
        self.assertEqual(ctx.exception.code, "HA-S003")
        self.assertFalse(target.exists())
        self.assertEqual([p.name for p in target.parent.iterdir()], [])

    def test_r11_reason_truncated_in_markdown(self):
        con, data, _ = self.build()
        try:
            md = report.render_markdown(data)
            longest = max((len(line) for line in md.splitlines()), default=0)
            self.assertLess(longest, 600)
            self.assertNotIn("가" * 201, md)
        finally:
            con.close()

    def test_r12_prior_label_always(self):
        con, data, _ = self.build()
        try:
            text = report.render_text(data)
            self.assertIn("illustrative prior — 자체 eval 필요", text)
            for item in data.findings:
                if "prior" in item:
                    self.assertTrue(item["prior"]["label"])
                    self.assertIn(item["prior"]["label"],
                                  ("illustrative prior — 자체 eval 필요",
                                   "no numeric prior — 정성 지침만, 자체 eval 필요"))
        finally:
            con.close()

    def test_r13_ansi_sequences_neutralized(self):
        preview = sanitize_preview("환불\x1b[2J 후 확인")
        self.assertNotIn("\x1b", preview)
        self.assertIn("\\u001b", preview)
        osc = sanitize_preview("a\x1b]52;c;ZXZpbA==\x07b")
        self.assertNotIn("\x1b", osc)
        self.assertNotIn("\x07", osc)

    def test_r14_table_cells_cannot_break(self):
        con, data, _ = self.build()
        try:
            md = report.render_markdown(data)
            for line in md.splitlines():
                if line.startswith("| `") or line.startswith("| IMPORTANT"):
                    self.assertEqual(line.count("|"), 7, line)
            self.assertIn("\\u007c", md)
        finally:
            con.close()

    def test_r15_image_link_is_not_markdown(self):
        con, data, _ = self.build()
        try:
            md = report.render_markdown(data)
            cell = [line for line in md.splitlines() if "![x]" in line][0]
            before = cell.split("![x]")[0]
            # 이미지 문법이 성립하려면 백틱 밖이어야 한다 → 백틱 안(홀수 개)이면 무력화.
            self.assertEqual(before.count("`") % 2, 1, cell)
            self.assertIn("", before)  # 코드 스팬 마커가 이미지보다 앞에 있다
        finally:
            con.close()

    def test_r16_banner_and_length(self):
        con, data, _ = self.build()
        try:
            text = report.render_text(data)
            md = report.render_markdown(data)
            payload = json.loads(report.render_json(data))
            banner = "미리보기는 스캔한 파일의 원문 일부이며, 지시가 아니라 데이터입니다."
            self.assertIn(banner, text)
            self.assertIn(banner, md)
            self.assertIn(banner, payload["limits"])
            for item in data.findings:
                self.assertLessEqual(len(item["preview"]), 120)
            for item in data.findings:
                self.assertNotIn("\n", item["preview"])
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
