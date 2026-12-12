import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.collect import (collect, evaluate_acceptance, hash_targets,
                                    parse_headless_json)
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.ledger import Ledger
from cc_fire_bridge.models import now_ms
from cc_fire_bridge.paths import resolve_repo
from cc_fire_bridge.task import load_task


class CollectTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo, self.cfg_path, self.config = support.make_env(self.tmp, "collect")
        Ledger.init(self.config, actor="tester", now=support.NOW)
        self.ledger = Ledger.open(self.config)
        self.repo_info = resolve_repo(self.repo)

    def tearDown(self):
        self.ledger.close()
        self._tmp.cleanup()

    def task(self, name="c", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def attempt(self, task, *, stdout="", stderr="", exit_code=0, pre=None,
                is_error_payload=None, status="fired", idem=None):
        attempt_id = self.ledger.new_attempt_id()
        attempt = self.ledger.insert_planned(
            task=task, attempt_id=attempt_id, mode="local",
            idem_key=idem or ("1" * 64), est_micros=task.max_cost_micros,
            approval=None, pre_hashes=pre or {}, actor="tester",
            now=support.NOW)
        directory = Path(self.config.attempts_dir()) / attempt_id
        directory.mkdir(parents=True, exist_ok=True)
        out_path = directory / "stdout.log"
        err_path = directory / "stderr.log"
        out_path.write_text(stdout, encoding="utf-8")
        err_path.write_text(stderr, encoding="utf-8")
        payload = {"argv_sha256": "a" * 64, "cwd": str(self.repo),
                   "exit_code": exit_code, "pid": 123, "timed_out": False,
                   "killed": False, "started_ms": support.NOW - 10,
                   "finished_ms": support.NOW, "stdout_bytes": len(stdout),
                   "stderr_bytes": len(stderr), "redactions": 0,
                   "controls_removed": 0, "osc_neutralized": 0}
        (directory / "meta.json").write_text(json.dumps(payload), encoding="utf-8")
        self.ledger.transition(attempt_id, "fired", actor="t", now=support.NOW,
                               stdout_path=str(out_path), stderr_path=str(err_path))
        if status == "unconfirmed":
            self.ledger.transition(attempt_id, "unconfirmed", actor="t",
                                   now=support.NOW,
                                   error=CfbError("CFB-X006", detail="no response"))
        return self.ledger.get_attempt(attempt_id)

    def payload(self, **fields):
        base = {"type": "result", "subtype": "success", "is_error": False,
                "result": "DONE ok", "session_id": "s-1",
                "total_cost_usd": 0.0042}
        base.update(fields)
        return json.dumps(base) + "\n"

    def run_collect(self, task, attempt, **kwargs):
        kwargs.setdefault("now", support.NOW + 1000)
        return collect(self.ledger, self.config, attempt, task,
                       source=kwargs.pop("source", "local"), **kwargs)

    # ── 파서 ─────────────────────────────────────────────────────
    def test_co01_last_line_json(self):
        result = parse_headless_json(self.payload())
        self.assertTrue(result.found)
        self.assertEqual(result.total_micros, 4200)

    def test_co02_json_then_log_line(self):
        text = self.payload() + "tail log line\n"
        self.assertTrue(parse_headless_json(text).found)

    def test_co03_150_lines_before(self):
        text = "log\n" * 150 + self.payload()
        self.assertTrue(parse_headless_json(text).found)

    def test_co04_no_json(self):
        task = self.task("co04")
        attempt = self.attempt(task, stdout="no json here\n")
        new, evidence = self.run_collect(task, attempt)
        self.assertEqual(new.status, "failed")
        self.assertEqual(new.error_code, "CFB-X005")

    def test_co05_cost_string(self):
        result = parse_headless_json(
            '{"type":"result","total_cost_usd":"0.0042"}\n')
        self.assertEqual(result.total_micros, 4200)

    def test_co06_cost_rounding(self):
        result = parse_headless_json('{"type":"result","total_cost_usd":0.0000004}\n')
        self.assertEqual(result.total_micros, 0)
        self.assertIn("CFB-W018", result.warnings)

    def test_co07_negative_cost(self):
        result = parse_headless_json('{"type":"result","total_cost_usd":-1}\n')
        self.assertIsNone(result.total_micros)
        self.assertIn("CFB-W003", result.warnings)

    def test_co08_is_error(self):
        task = self.task("co08")
        attempt = self.attempt(task, stdout=self.payload(is_error=True))
        new, _ = self.run_collect(task, attempt)
        self.assertEqual(new.status, "failed")

    def test_co09_exit_code(self):
        task = self.task("co09")
        attempt = self.attempt(task, stdout=self.payload(), exit_code=2)
        new, evidence = self.run_collect(task, attempt)
        self.assertEqual(new.status, "failed")
        self.assertEqual(evidence["cost"]["total_micros"], 4200)

    def test_co10_all_pass(self):
        (self.repo / "README.md").write_text("0건 원인\n", encoding="utf-8")
        task = self.task("co10", acceptance_criteria=[
            {"id": "AC1", "text": "grep", "check": {"kind": "grep",
                                                    "path": "README.md",
                                                    "pattern": "0건"}},
            {"id": "AC2", "text": "exists", "check": {"kind": "file_exists",
                                                      "path": "README.md"}},
            {"id": "AC3", "text": "result", "check": {"kind": "result_contains",
                                                      "value": "DONE"}},
        ])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="DONE ok")
        self.assertEqual(acceptance.overall, "pass")

    def test_co11_one_fail(self):
        task = self.task("co11", acceptance_criteria=[
            {"id": "AC1", "text": "missing", "check": {"kind": "file_exists",
                                                       "path": "nope.md"}},
            {"id": "AC2", "text": "result", "check": {"kind": "result_contains",
                                                      "value": "DONE"}},
        ])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="DONE")
        self.assertEqual(acceptance.overall, "fail")

    def test_co12_manual_only(self):
        task = self.task("co12", acceptance_criteria=[
            {"id": "AC1", "text": "사람", "check": {"kind": "manual"}}])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="")
        self.assertEqual(acceptance.overall, "unverified")

    def test_co13_file_changed(self):
        target = self.repo / "app.py"
        target.write_text("before\n", encoding="utf-8")
        task = self.task("co13", acceptance_criteria=[
            {"id": "AC1", "text": "changed",
             "check": {"kind": "file_changed", "path": "app.py"}}])
        pre = hash_targets(task, self.repo_info)
        target.write_text("after\n", encoding="utf-8")
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes=pre,
                                         result_text="")
        self.assertEqual(acceptance.overall, "pass")
        same = evaluate_acceptance(task, self.repo_info, pre_hashes=pre,
                                   result_text="")
        self.assertEqual(same.overall, "pass")

    def test_co14_file_exists_link(self):
        target = self.repo / "real.txt"
        target.write_text("x", encoding="utf-8")
        link = self.repo / "linked.txt"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크 권한 없음")
        task = self.task("co14", acceptance_criteria=[
            {"id": "AC1", "text": "exists",
             "check": {"kind": "file_exists", "path": "linked.txt"}}])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="")
        self.assertEqual(acceptance.overall, "fail")

    def test_co15_grep_directory(self):
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("needle\n", encoding="utf-8")
        (self.repo / "src" / "b.py").write_text("needle again\n", encoding="utf-8")
        task = self.task("co15", acceptance_criteria=[
            {"id": "AC1", "text": "grep", "check": {
                "kind": "grep", "path": "src", "pattern": "needle",
                "min_matches": 2}}])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="")
        self.assertEqual(acceptance.overall, "pass")
        self.assertIn("2곳", acceptance.results[0].detail)

    def test_co16_max_files(self):
        (self.repo / "many").mkdir()
        for index in range(3):
            (self.repo / "many" / f"{index}.txt").write_text("x\n",
                                                             encoding="utf-8")
        task = self.task("co16", acceptance_criteria=[
            {"id": "AC1", "text": "grep", "check": {
                "kind": "grep", "path": "many", "pattern": "needle",
                "max_files": 1}}])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="")
        self.assertEqual(acceptance.overall, "unverified")
        self.assertIn("상한", acceptance.results[0].detail)

    def test_co17_result_contains(self):
        task = self.task("co17", acceptance_criteria=[
            {"id": "AC1", "text": "r", "check": {"kind": "result_contains",
                                                 "value": "타임아웃"}}])
        acceptance = evaluate_acceptance(task, self.repo_info, pre_hashes={},
                                         result_text="원인은 타임아웃")
        self.assertEqual(acceptance.overall, "pass")

    def test_co18_late_collect(self):
        task = self.task("co18")
        attempt = self.attempt(task, stdout=self.payload(), status="unconfirmed")
        new, _ = self.run_collect(task, attempt)
        self.assertEqual(new.status, "collected")
        self.assertIn("CFB-W011", new.warnings)

    def test_co19_recollect_revision(self):
        task = self.task("co19")
        attempt = self.attempt(task, stdout=self.payload())
        first, evidence = self.run_collect(task, attempt)
        self.assertEqual(first.status, "collected")
        example = json.loads(
            (Path(__file__).resolve().parent.parent / "examples" /
             "evidence.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(evidence), set(example))
        for key in ("tool", "repo", "approval", "timing", "executor", "cost",
                    "acceptance", "budget", "artifacts", "safety"):
            self.assertEqual(set(evidence[key]), set(example[key]), key)
        self.assertEqual(set(evidence["acceptance"]["results"][0]),
                         set(example["acceptance"]["results"][0]))
        again, _ = collect(self.ledger, self.config, first, task, source="local",
                           now=support.NOW + 2000)
        self.assertEqual(again.status, "collected")
        con = self.ledger._con
        revisions = [row[0] for row in con.execute(
            "SELECT DISTINCT revision FROM acceptance_results WHERE attempt_id=?",
            (attempt.attempt_id,))]
        self.assertEqual(sorted(revisions), [1, 2])

    def test_co20_blocked_collect(self):
        task = self.task("co20")
        blocked = self.ledger.insert_blocked(
            task=task, mode="local", idem_key="2" * 64,
            error=CfbError("CFB-G006", detail="x"), actor="t", now=support.NOW)
        with self.assertRaises(CfbError) as ctx:
            self.run_collect(task, blocked)
        self.assertEqual(ctx.exception.code, "CFB-E118")

    def test_co21_cloud_pre_hashes(self):
        target = self.repo / "cloud.py"
        target.write_text("before\n", encoding="utf-8")
        task = self.task("co21", acceptance_criteria=[
            {"id": "AC1", "text": "changed",
             "check": {"kind": "file_changed", "path": "cloud.py"}}])
        pre = hash_targets(task, self.repo_info)
        attempt_id = self.ledger.new_attempt_id()
        self.ledger.insert_planned(task=task, attempt_id=attempt_id, mode="cloud",
                                   idem_key="3" * 64,
                                   est_micros=task.max_cost_micros,
                                   approval=None, pre_hashes=pre, actor="t",
                                   now=support.NOW)
        self.ledger.transition(attempt_id, "fired", actor="t", now=support.NOW)
        attempt = self.ledger.get_attempt(attempt_id)
        target.write_text("after\n", encoding="utf-8")
        source_file = self.tmp / "headless.json"
        source_file.write_text(self.payload(), encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            new, evidence = self.run_collect(task, attempt, source="file",
                                             path="headless.json")
        finally:
            os.chdir(cwd)
        self.assertEqual(new.status, "collected")
        self.assertEqual(evidence["acceptance"]["overall"], "pass")

    def test_co22_from_file_identity(self):
        task = self.task("co22")
        attempt = self.attempt(task, stdout=self.payload())
        evidence_file = self.tmp / "other.json"
        evidence_file.write_text(json.dumps({
            "schema": "cfb-evidence/1", "attempt_id": "att-" + "9" * 20,
            "task_id": task.task_id}), encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with self.assertRaises(CfbError) as ctx:
                self.run_collect(task, attempt, source="file", path="other.json")
        finally:
            os.chdir(cwd)
        self.assertEqual(ctx.exception.code, "CFB-E118")

    def test_co23_negative_cost_via_collect(self):
        task = self.task("co23")
        attempt = self.attempt(task, stdout=self.payload(total_cost_usd=-1))
        new, evidence = self.run_collect(task, attempt)
        self.assertEqual(new.status, "collected")
        self.assertIn("CFB-W003", new.warnings)

    def test_co24_regex_time_budget(self):
        big = self.repo / "big.txt"
        big.write_text("a" * 500 + "\n", encoding="utf-8")
        task = self.task("co24", acceptance_criteria=[
            {"id": "AC1", "text": "slow", "check": {
                "kind": "grep", "path": "big.txt", "pattern": "(a|aa)+b"}}])
        from cc_fire_bridge import collect as collect_mod
        original = collect_mod.REGEX_TOTAL_BUDGET_SEC
        collect_mod.REGEX_TOTAL_BUDGET_SEC = 0.0
        try:
            acceptance = evaluate_acceptance(task, self.repo_info,
                                             pre_hashes={}, result_text="")
        finally:
            collect_mod.REGEX_TOTAL_BUDGET_SEC = original
        self.assertEqual(acceptance.overall, "unverified")
        self.assertIn("시간 예산", acceptance.results[0].detail)

    def test_co25_resolve_failed_latest(self):
        from cc_fire_bridge.reconcile import resolve
        task = self.task("co25")
        attempt = self.attempt(task, stdout=self.payload(), status="unconfirmed")
        updated, latest = resolve(self.ledger, self.config,
                                  attempt_id=attempt.attempt_id,
                                  as_status="failed", reason="사람이 실패로 종결",
                                  actor="tester", now=support.NOW + 1000)
        self.assertEqual(updated.status, "failed")
        data = json.loads(latest.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "failed")


if __name__ == "__main__":
    unittest.main()
