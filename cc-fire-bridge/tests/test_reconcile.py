import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.budget import BudgetClient
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.ledger import Ledger
from cc_fire_bridge.reconcile import reconcile, resolve, stale_attempts
from cc_fire_bridge.task import load_task


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo, self.cfg_path, self.config = support.make_env(
            self.tmp, "reconcile")
        Ledger.init(self.config, actor="tester", now=support.NOW)
        self.ledger = Ledger.open(self.config)

    def tearDown(self):
        self.ledger.close()
        self._tmp.cleanup()

    def task(self, name="r", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def attempt(self, task, *, status="fired", age_ms=0, idem=None,
                reservation=None):
        created = support.NOW - age_ms
        attempt_id = self.ledger.new_attempt_id()
        self.ledger.insert_planned(
            task=task, attempt_id=attempt_id, mode="local",
            idem_key=idem or ("1" * 64), est_micros=task.max_cost_micros,
            approval=None, pre_hashes={}, reservation_id=reservation,
            actor="t", now=created)
        if status in ("fired", "unconfirmed"):
            self.ledger.transition(attempt_id, "fired", actor="t", now=created)
        if status == "unconfirmed":
            self.ledger.transition(attempt_id, "unconfirmed", actor="t",
                                   now=created,
                                   error=CfbError("CFB-X006", detail="x"))
        return self.ledger.get_attempt(attempt_id)

    def test_rc01_planned_stale(self):
        task = self.task("rc01")
        attempt = self.attempt(task, status="planned", age_ms=180_000)
        stale = stale_attempts(self.ledger, after_min=5, now=support.NOW)
        self.assertEqual([a.attempt_id for a in stale], [attempt.attempt_id])
        result = reconcile(self.ledger, self.config, after_min=5,
                           now=support.NOW + 1000)
        self.assertEqual(result["transitioned"][0]["status"], "unconfirmed")

    def test_rc02_fired_threshold(self):
        task = self.task("rc02")
        young = self.attempt(task, age_ms=19 * 60_000, idem="2" * 64)
        stale = stale_attempts(self.ledger, after_min=20, now=support.NOW)
        self.assertEqual(stale, [])
        old = self.attempt(task, age_ms=20 * 60_000, idem="3" * 64)
        stale = stale_attempts(self.ledger, after_min=20, now=support.NOW)
        self.assertEqual([a.attempt_id for a in stale], [old.attempt_id])

    def test_rc03_dry_run(self):
        task = self.task("rc03")
        attempt = self.attempt(task, age_ms=21 * 60_000)
        before = self.ledger.get_attempt(attempt.attempt_id)
        result = reconcile(self.ledger, self.config, dry_run=True,
                           now=support.NOW)
        after = self.ledger.get_attempt(attempt.attempt_id)
        self.assertEqual(before.status, after.status)
        self.assertEqual(result["transitioned"], [])
        self.assertEqual(len(result["stale"]), 1)

    def test_rc04_unconfirmed_evidence(self):
        task = self.task("rc04")
        attempt = self.attempt(task, age_ms=21 * 60_000)
        reconcile(self.ledger, self.config, now=support.NOW)
        evidence = json.loads(Path(attempt.evidence_path or
                                   self.config.evidence_dir() / task.task_id /
                                   f"{attempt.attempt_id}.json").read_text(
                                       encoding="utf-8")) if attempt.evidence_path \
            else json.loads((self.config.evidence_dir() / task.task_id /
                             f"{attempt.attempt_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(evidence["status"], "unconfirmed")
        self.assertEqual(evidence["cost"]["source"], "unknown")

    def test_rc05_resolve_collected_needs_file(self):
        task = self.task("rc05")
        attempt = self.attempt(task, status="unconfirmed")
        with self.assertRaises(CfbError) as ctx:
            resolve(self.ledger, self.config, attempt_id=attempt.attempt_id,
                    as_status="collected", reason="사람이 수집으로 종결",
                    actor="tester", now=support.NOW + 1000)
        self.assertEqual(ctx.exception.code, "CFB-E118")

    def test_rc06_resolve_failed_settles(self):
        fake = support.fake_budgetctl(self.tmp)
        _repo, _cfg, config = support.make_env(
            self.tmp, "reconcile-budget",
            **{"budget.enabled": True, "budget.budgetctl": str(fake)})
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            task = load_task(support.make_task(self.tmp / "rc06.json"))
            attempt_id = ledger.new_attempt_id()
            ledger.insert_planned(task=task, attempt_id=attempt_id, mode="local",
                                  idem_key="4" * 64,
                                  est_micros=task.max_cost_micros, approval=None,
                                  pre_hashes={}, reservation_id="res-1",
                                  actor="t", now=support.NOW)
            ledger.transition(attempt_id, "fired", actor="t", now=support.NOW)
            attempt = ledger.transition(attempt_id, "unconfirmed", actor="t",
                                        now=support.NOW,
                                        error=CfbError("CFB-X006", detail="x"))
            updated, latest = resolve(
                ledger, config, attempt_id=attempt.attempt_id,
                as_status="failed", reason="사람이 실패로 종결",
                actor="tester", now=support.NOW + 1000,
                budget_client=BudgetClient(config))
            self.assertEqual(updated.status, "failed")
            self.assertTrue(updated.budget_settled)
        calls = support.budget_calls(fake)
        self.assertTrue(any("settle" in call for call in calls))

    def test_rc07_no_settle(self):
        fake = support.fake_budgetctl(self.tmp, name="budget-nosettle.py")
        _repo, _cfg, config = support.make_env(
            self.tmp, "reconcile-nosettle",
            **{"budget.enabled": True, "budget.budgetctl": str(fake)})
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            task = load_task(support.make_task(self.tmp / "rc07.json"))
            attempt_id = ledger.new_attempt_id()
            ledger.insert_planned(task=task, attempt_id=attempt_id, mode="local",
                                  idem_key="5" * 64,
                                  est_micros=task.max_cost_micros, approval=None,
                                  pre_hashes={}, reservation_id="res-1",
                                  actor="t", now=support.NOW)
            ledger.transition(attempt_id, "fired", actor="t", now=support.NOW)
            attempt = ledger.transition(attempt_id, "unconfirmed", actor="t",
                                        now=support.NOW,
                                        error=CfbError("CFB-X006", detail="x"))
            updated, _latest = resolve(
                ledger, config, attempt_id=attempt.attempt_id,
                as_status="failed", reason="정산 없이 종결", actor="tester",
                now=support.NOW + 1000, settle=False,
                budget_client=BudgetClient(config))
            self.assertFalse(updated.budget_settled)

    def test_rc08_short_reason(self):
        task = self.task("rc08")
        attempt = self.attempt(task, status="unconfirmed")
        with self.assertRaises(CfbError) as ctx:
            resolve(self.ledger, self.config, attempt_id=attempt.attempt_id,
                    as_status="failed", reason="짧", actor="tester",
                    now=support.NOW + 1000)
        self.assertEqual(ctx.exception.code, "CFB-U009")

    def test_rc09_bad_as(self):
        task = self.task("rc09")
        attempt = self.attempt(task, status="unconfirmed")
        with self.assertRaises(CfbError) as ctx:
            resolve(self.ledger, self.config, attempt_id=attempt.attempt_id,
                    as_status="blocked", reason="잘못된 상태", actor="tester",
                    now=support.NOW + 1000)
        self.assertEqual(ctx.exception.code, "CFB-U006")

    def test_rc10_unconfirmed_not_stale(self):
        task = self.task("rc10")
        self.attempt(task, status="unconfirmed", age_ms=999 * 60_000)
        stale = stale_attempts(self.ledger, after_min=20, now=support.NOW)
        self.assertEqual(stale, [])

    def test_rc11_collect_and_reconcile_single_closure(self):
        task = self.task("rc11")
        attempt = self.attempt(task, age_ms=21 * 60_000)
        first = reconcile(self.ledger, self.config, now=support.NOW)
        second = reconcile(self.ledger, self.config, now=support.NOW + 5000)
        self.assertEqual(len(first["transitioned"]), 1)
        self.assertEqual(second["transitioned"], [])
        con = self.ledger._con
        events = con.execute(
            "SELECT COUNT(*) FROM audit_events WHERE event_type='reconcile' "
            "AND attempt_id=?", (attempt.attempt_id,)).fetchone()[0]
        self.assertEqual(events, 1)

    def test_rc12_age_min_integer(self):
        task = self.task("rc12")
        self.attempt(task, age_ms=21 * 60_000 + 30_000)
        result = reconcile(self.ledger, self.config, dry_run=True,
                           now=support.NOW)
        self.assertIsInstance(result["stale"][0]["age_min"], int)

    def test_rc13_event_payload(self):
        task = self.task("rc13")
        attempt = self.attempt(task, age_ms=21 * 60_000)
        reconcile(self.ledger, self.config, now=support.NOW)
        con = self.ledger._con
        row = con.execute("SELECT payload_json FROM audit_events WHERE "
                          "event_type='reconcile' AND attempt_id=?",
                          (attempt.attempt_id,)).fetchone()
        payload = json.loads(row[0])
        self.assertIn("age_ms", payload)

    def test_rc14_after_min_too_small(self):
        support.init_ledger(self.cfg_path)
        result = support.run_cli(["--config", str(self.cfg_path), "reconcile",
                                  "--after-min", "4", "--json"])
        self.assertEqual(result.code, 3)
        self.assertEqual(result.error_code(), "CFB-U008")

    def test_rc15_planned_threshold_integer(self):
        task = self.task("rc15")
        self.attempt(task, status="planned", age_ms=599_000, idem="6" * 64)
        self.assertEqual(stale_attempts(self.ledger, after_min=20,
                                        now=support.NOW), [])
        late = self.attempt(task, status="planned", age_ms=600_000,
                            idem="7" * 64)
        stale = stale_attempts(self.ledger, after_min=20, now=support.NOW)
        self.assertEqual([a.attempt_id for a in stale], [late.attempt_id])


if __name__ == "__main__":
    unittest.main()
