"""test_export — bridge-mem 키·매핑·정렬·필터·상한 (14)."""
from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path

from tests.support import Env, write

from mem_intake import ledger

NOW = "2026-12-11T00:00:00Z"
TEXT = ("force push 하지 마 — main은 보호 브랜치\n"
        "기말 과제 마감은 12월 15일이다\n"
        "리뷰는 작은 단위로 자주 한다\n"
        "이 API는 429를 200으로 준다\n"
        "배포 계획은 다음 주 화요일이다\n"
        "배포는 화요일에 한다\n"
        "택배가 오늘 도착한다\n")


def obj(kind, claim, quote, layer, subject, verified="2026-12-10T00:00:00Z", line=None):
    src = {"path": "s.md", "quote": quote}
    if line:
        src["line"] = line
    return {"subject": subject, "claim": claim, "kind": kind, "layer": layer,
            "verified_at": verified, "source": src}


class TestExport(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        write(self.env.root, "s.md", TEXT)
        self.env.intake([
            obj("rule", "main에 force push를 쓰지 않는다",
                "force push 하지 마 — main은 보호 브랜치", "L3",
                "deploy.rule.force-push", line=1),
            obj("trap", "이 API는 429를 성공으로 돌려준다",
                "이 API는 429를 200으로 준다", "L2", "api.trap.429"),
            obj("preference", "리뷰는 작게 자주 하자",
                "리뷰는 작은 단위로 자주 한다", "L2", "team.preference.review"),
            obj("plan", "배포는 다음 주 화요일에 한다",
                "배포 계획은 다음 주 화요일이다", "L2", "deploy.plan.release"),
            obj("fact", "기말 과제 마감은 십이월 십오일이다",
                "기말 과제 마감은 12월 15일이다", "L1", "deadline.term-paper"),
        ])
        self.env.intake([{"subject": "shipment.status.1", "claim": "택배가 오늘 도착한다",
                          "kind": "state", "verified_at": "2026-12-10T12:00:00Z"}])

    def _rows(self, **kw):
        return self.env.with_db(lambda con: list(ledger.export_bridge_rows(
            con, now=NOW, policy=self.env.policy, **kw)))

    def _by_kind(self, kind):
        return [r for r in self._rows() if r["kind"] == kind]

    def test_T_EXP_01_keys_subset(self):
        allowed = {"summary", "detail", "kind", "session_id", "ts", "source_ref",
                   "vector", "rule_source", "rule_topic"}
        for row in self._rows():
            self.assertTrue(set(row) <= allowed)

    def test_T_EXP_02_rule(self):
        row = self._by_kind("rule")[0]
        self.assertEqual(row["rule_source"], "imported")
        self.assertEqual(row["rule_topic"], "deploy.rule.force-push")

    def test_T_EXP_03_trap(self):
        row = [r for r in self._rows() if "429" in r["summary"]][0]
        self.assertEqual(row["kind"], "rule")

    def test_T_EXP_04_preference(self):
        row = [r for r in self._rows() if "리뷰" in r["summary"]][0]
        self.assertEqual(row["kind"], "rule")
        self.assertIn("rule_topic", row)

    def test_T_EXP_05_plan(self):
        row = [r for r in self._rows() if "배포는 다음 주" in r["summary"]][0]
        self.assertEqual(row["kind"], "decision")
        self.assertNotIn("rule_source", row)

    def test_T_EXP_06_fact(self):
        row = [r for r in self._rows() if "마감" in r["summary"]][0]
        self.assertEqual(row["kind"], "observation")
        self.assertNotIn("rule_source", row)

    def test_T_EXP_07_state_excluded(self):
        self.assertFalse(any(r["summary"] == "택배가 오늘 도착한다" for r in self._rows()))

    def test_T_EXP_08_include_state(self):
        rows = [r for r in self._rows(include_state=True) if "택배" in r["summary"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "observation")

    def test_T_EXP_09_ts_ms(self):
        rows = self._rows()
        for row in rows:
            self.assertIsInstance(row["ts"], int)
        self.assertEqual(rows[0]["ts"], 1796860800000)

    def test_T_EXP_10_source_ref_line(self):
        row = [r for r in self._rows() if r["summary"].startswith("main에")][0]
        self.assertEqual(row["source_ref"], "s.md#L1")

    def test_T_EXP_11_source_ref_sha(self):
        row = [r for r in self._rows() if "마감" in r["summary"]][0]
        self.assertTrue(row["source_ref"].startswith("s.md#sha:"))

    def test_T_EXP_12_ordering(self):
        rows = self._rows()
        kinds = [r["kind"] for r in rows]
        self.assertEqual(kinds, ["rule", "rule", "rule", "decision", "observation"])
        rules = [r for r in rows if r["kind"] == "rule"]
        verified = [r["ts"] for r in rules]
        self.assertEqual(verified, sorted(verified))

    def test_T_EXP_13_deterministic(self):
        a = "\n".join(json.dumps(r, sort_keys=True) for r in self._rows())
        b = "\n".join(json.dumps(r, sort_keys=True) for r in self._rows())
        self.assertEqual(hashlib.sha256(a.encode()).hexdigest(),
                         hashlib.sha256(b.encode()).hexdigest())

    def test_T_EXP_14_max_records(self):
        code, _, err = self.env.cli(["export-bridge", "--out", "out.jsonl",
                                     "--set", "export.max_records=1"])
        self.assertEqual(code, 2)
        self.assertIn("MI-V002", err)

    # ---- V59~ 감독 감사 회귀 ----
    def test_T_EXP_15_rule_topic_truncated_warns(self):
        long_subject = "deploy.rule." + ".".join(["t" + "x" * 30] * 4)
        self.env.intake([obj("rule", "긴 주제 규칙을 지킨다",
                             "리뷰는 작은 단위로 자주 한다", "L3", long_subject)])
        code, data, _ = self.env.json_cli(["export-bridge", "--kinds", "rule"])
        self.assertEqual(code, 0)
        self.assertIn("rule_topic_truncated", data["data"]["warnings"])

    def test_T_EXP_16_bridge_mem_accepts_output(self):
        """실연동: export-bridge 출력물을 실제 bridge-mem 에 넣어 본다(형제 도구가 있을 때만)."""
        import subprocess
        import sys
        sibling = Path(__file__).resolve().parents[2] / "bridge-mem"
        if not (sibling / "bridge_mem").is_dir():
            self.skipTest("bridge-mem 없음")
        code, data, err = self.env.json_cli(["export-bridge"])
        self.assertEqual(code, 0, err)
        out = self.env.root / "bridge.jsonl"
        self.env.cli(["export-bridge", "--out", "bridge.jsonl"])
        lines = [json.loads(line) for line in
                 out.read_text(encoding="utf-8").splitlines() if line]
        self.assertTrue(lines)
        allowed = {"summary", "detail", "kind", "session_id", "ts", "source_ref",
                   "vector", "rule_source", "rule_topic"}
        for rec in lines:
            self.assertLessEqual(set(rec), allowed)
            if rec["kind"] != "rule":
                self.assertNotIn("rule_source", rec)
                self.assertNotIn("rule_topic", rec)
        env = dict(os.environ, PYTHONPATH=str(sibling))
        db = self.env.base / "bm.db"
        run = lambda *a: subprocess.run(
            [sys.executable, "-m", "bridge_mem", "--db", str(db)] + list(a),
            capture_output=True, text=True, env=env, cwd=str(sibling))
        init = run("init")
        self.assertEqual(init.returncode, 0, init.stderr)
        added = run("add", "--from-json", str(out), "--atomic")
        self.assertEqual(added.returncode, 0, added.stderr + added.stdout)
        self.assertIn("committed=True", added.stdout)


if __name__ == "__main__":
    unittest.main()
