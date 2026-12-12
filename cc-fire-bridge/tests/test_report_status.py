import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.ledger import Ledger
from cc_fire_bridge.report import (build_report, build_status, next_action,
                                   render_markdown)
from cc_fire_bridge.task import load_task


class ReportStatusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo, self.cfg_path, self.config = support.make_env(self.tmp, "report")
        Ledger.init(self.config, actor="tester", now=support.NOW)
        self.ledger = Ledger.open(self.config)

    def tearDown(self):
        self.ledger.close()
        self._tmp.cleanup()

    def task(self, name="s", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def collected(self, task, idem, cost=4200):
        attempt_id = self.ledger.new_attempt_id()
        self.ledger.insert_planned(task=task, attempt_id=attempt_id, mode="local",
                                   idem_key=idem, est_micros=task.max_cost_micros,
                                   approval=None, pre_hashes={}, actor="t",
                                   now=support.NOW)
        self.ledger.transition(attempt_id, "fired", actor="t", now=support.NOW)
        return self.ledger.transition(attempt_id, "collected", actor="t",
                                      now=support.NOW, finished_ms=support.NOW,
                                      cost_micros=cost, cost_source="headless_json")

    def blocked(self, task, code, idem):
        return self.ledger.insert_blocked(
            task=task, mode="local", idem_key=idem,
            error=CfbError(code, detail="blocked"), actor="t", now=support.NOW)

    def unconfirmed(self, task, idem):
        attempt_id = self.ledger.new_attempt_id()
        self.ledger.insert_planned(task=task, attempt_id=attempt_id, mode="local",
                                   idem_key=idem, est_micros=task.max_cost_micros,
                                   approval=None, pre_hashes={}, actor="t",
                                   now=support.NOW)
        self.ledger.transition(attempt_id, "fired", actor="t", now=support.NOW)
        return self.ledger.transition(attempt_id, "unconfirmed", actor="t",
                                      now=support.NOW,
                                      error=CfbError("CFB-X006", detail="x"))

    def test_rp01_totals(self):
        task = self.task("rp01")
        self.collected(task, "1" * 64)
        self.blocked(task, "CFB-G006", "2" * 64)
        report = build_report(self.ledger, since_ms=0, now=support.NOW + 1000)
        self.assertEqual(report["totals"]["collected"], 1)
        self.assertEqual(report["totals"]["blocked"], 1)
        self.assertEqual(report["totals"]["cost_micros"], 4200)
        self.assertEqual(report["totals"]["cost_usd"], "0.0042")

    def test_rp02_unconfirmed_list(self):
        task = self.task("rp02")
        attempt = self.unconfirmed(task, "3" * 64)
        report = build_report(self.ledger, since_ms=0, now=support.NOW + 60_000)
        self.assertEqual(len(report["unconfirmed"]), 1)
        entry = report["unconfirmed"][0]
        self.assertEqual(entry["attempt_id"], attempt.attempt_id)
        self.assertEqual(entry["age_min"], 1)
        self.assertIn("collect", entry["next"])

    def test_rp03_blocked_codes(self):
        task = self.task("rp03")
        self.blocked(task, "CFB-G006", "4" * 64)
        self.blocked(task, "CFB-G006", "5" * 64)
        self.blocked(task, "CFB-G011", "6" * 64)
        report = build_report(self.ledger, since_ms=0, now=support.NOW + 1000)
        self.assertEqual(report["blocked_codes"]["CFB-G006"], 2)
        self.assertEqual(report["blocked_codes"]["CFB-G011"], 1)

    def test_rp04_chain_summary(self):
        report = build_report(self.ledger, since_ms=0, now=support.NOW)
        self.assertTrue(report["chain"]["ok"])
        self.assertEqual(report["chain"]["anchor_status"], "ok")

    def test_rp05_markdown_escape(self):
        report = {
            "generated_at": "2026-01-01T00:00:00.000Z",
            "window": {"since": "a", "until": "b"},
            "totals": {"attempts": 1, "cost_usd": "0.00",
                       "by_status": {"collected": 1}, "unconfirmed": 0,
                       "blocked": 0, "unsettled": 0},
            "tasks": [{"task_id": "X|Y", "latest": {"attempt_id": "att-1",
                                                    "status": "collected",
                                                    "at": "t", "cost_usd": "0.00",
                                                    "acceptance_overall": "pass",
                                                    "error_code": ""}}],
            "unconfirmed": [],
            "chain": {"ok": True, "events": 1, "anchor_status": "ok"},
        }
        markdown = render_markdown(report)
        self.assertIn("X\\|Y", markdown)

    def test_rp06_since_parsing(self):
        from cc_fire_bridge.cli import _parse_since
        start = _parse_since("30d", support.NOW)
        self.assertLess(start, support.NOW)
        iso = _parse_since("2026-12-01T00:00:00.000Z", support.NOW)
        self.assertEqual(iso, 1796083200000)
        with self.assertRaises(CfbError) as ctx:
            _parse_since("nope", support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-U011")

    def test_rp07_next_action_priority(self):
        status = {"counts": {"unconfirmed": 1, "total": 1}, "live": [],
                  "ledger": {"chain_ok": True}}
        self.assertIn("reconcile", next_action(status))
        status2 = {"counts": {"total": 1}, "live": [],
                   "ledger": {"chain_ok": False}}
        self.assertIn("doctor", next_action(status2))
        status3 = {"counts": {"total": 0}, "live": [],
                   "ledger": {"chain_ok": True}}
        self.assertIn("cfb fire", next_action(status3))

    def test_rp08_status_no_write(self):
        task = self.task("rp08")
        self.collected(task, "7" * 64)
        con = self.ledger._con
        before = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        status = build_status(self.ledger, self.config, now=support.NOW + 1000)
        after = con.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(status["counts"]["collected"], 1)

    def test_rp09_status_schema(self):
        status = build_status(self.ledger, self.config, now=support.NOW)
        self.assertEqual(status["schema"], "cfb-status/1")
        for key in ("ledger", "config", "counts", "live", "limits", "warnings",
                    "next_action"):
            self.assertIn(key, status)

    def test_rp10_empty_ledger(self):
        report = build_report(self.ledger, since_ms=0, now=support.NOW)
        self.assertEqual(report["totals"]["attempts"], 0)
        self.assertEqual(report["totals"]["cost_micros"], 0)
        self.assertEqual(report["tasks"], [])
        result = support.run_cli(["--config", str(self.cfg_path), "report", "--json"])
        self.assertEqual(result.code, 0)
        self.assertTrue(result.envelope["ok"])

    def test_rp11_latest_without_evidence(self):
        from cc_fire_bridge.reconcile import resolve
        task = self.task("rp11")
        attempt = self.unconfirmed(task, "8" * 64)
        evidence_path = Path(self.config.evidence_dir()) / task.task_id / \
            f"{attempt.attempt_id}.json"
        if evidence_path.exists():
            evidence_path.unlink()
        updated, latest = resolve(self.ledger, self.config,
                                  attempt_id=attempt.attempt_id,
                                  as_status="failed", reason="증거 없이 종결",
                                  actor="tester", now=support.NOW + 1000,
                                  settle=False)
        data = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "failed")
        self.assertIn("CFB-W033", data["warnings"])


if __name__ == "__main__":
    unittest.main()
