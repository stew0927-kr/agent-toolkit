import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.budget import BudgetClient
from cc_fire_bridge.config import load_config
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.gate import (approval_digest, evaluate_gates, idem_key,
                                 make_approval)
from cc_fire_bridge.ledger import Ledger
from cc_fire_bridge.models import now_ms
from cc_fire_bridge.paths import resolve_repo
from cc_fire_bridge.prompt import assemble
from cc_fire_bridge.task import load_task


class GateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo, self.cfg_path, self.config = support.make_env(
            self.tmp, "gate", **{"executor.cloud.routine_id": "r-1"})
        Ledger.init(self.config, actor="tester", now=support.NOW)
        self.ledger = Ledger.open(self.config)
        self.repo_info = resolve_repo(self.repo)

    def tearDown(self):
        self.ledger.close()
        self._tmp.cleanup()

    def task(self, name="t", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def gates(self, task, *, mode="local", **kwargs):
        env = kwargs.pop("env", {})
        return evaluate_gates(self.config, task, self.ledger, self.repo_info,
                              mode=mode, now=kwargs.pop("now", support.NOW),
                              env=env, **kwargs)

    def current_idem(self, task, mode="local"):
        prompt = assemble(task, head=self.repo_info.head, config=self.config,
                          mode=mode)
        return idem_key(task, prompt.sha256, self.repo_info.head, mode)

    def make_attempt(self, task, idem, status, mode="local"):
        attempt_id = self.ledger.new_attempt_id()
        self.ledger.insert_planned(task=task, attempt_id=attempt_id, mode=mode,
                                   idem_key=idem, est_micros=task.max_cost_micros,
                                   approval=None, pre_hashes={}, actor="t",
                                   now=support.NOW)
        if status in ("fired", "collected", "unconfirmed"):
            self.ledger.transition(attempt_id, "fired", actor="t",
                                   now=support.NOW)
        if status == "collected":
            self.ledger.transition(attempt_id, "collected", actor="t",
                                   now=support.NOW, finished_ms=support.NOW,
                                   cost_micros=0, cost_source="none")
        if status == "unconfirmed":
            self.ledger.transition(attempt_id, "unconfirmed", actor="t",
                                   now=support.NOW,
                                   error=CfbError("CFB-X006", detail="x"))
        return self.ledger.get_attempt(attempt_id)

    def test_gt01_no_tags_allowed(self):
        result = self.gates(self.task("gt01"))
        self.assertTrue(result.allowed)
        self.assertEqual(result.denials, ())

    def test_gt02_tag_without_approval(self):
        result = self.gates(self.task("gt02", forbidden_tags=["pay"]))
        self.assertFalse(result.allowed)
        self.assertEqual(result.denials[0].code, "CFB-G006")

    def test_gt03_approval_ok(self):
        task = self.task("gt03", forbidden_tags=["pay"])
        prompt = assemble(task, head=self.repo_info.head, config=self.config,
                          mode="local")
        approval = make_approval(task, prompt.sha256, self.repo_info.head,
                                 mode="local", reason="테스트 승인 사유",
                                 expires_min=60, actor="tester", now=support.NOW)
        self.ledger.add_approval(approval)
        result = self.gates(task, approval_hash=approval.hash)
        self.assertTrue(result.allowed, result.denials)
        self.assertIsNotNone(result.approval)

    def _approval(self, task, name, mode="local"):
        prompt = assemble(task, head=self.repo_info.head, config=self.config,
                          mode=mode)
        approval = make_approval(task, prompt.sha256, self.repo_info.head,
                                 mode=mode, reason="테스트 승인 사유",
                                 expires_min=60, actor="tester", now=support.NOW)
        self.ledger.add_approval(approval)
        return approval

    def test_gt04_expiry_boundary(self):
        task = self.task("gt04", forbidden_tags=["pay"])
        approval = self._approval(task, "gt04")
        just_before = self.gates(task, approval_hash=approval.hash,
                                 now=approval.expires_ms - 1)
        self.assertTrue(just_before.allowed)
        at_expiry = self.gates(task, approval_hash=approval.hash,
                               now=approval.expires_ms)
        self.assertFalse(at_expiry.allowed)
        self.assertEqual(at_expiry.denials[0].code, "CFB-G007")

    def test_gt05_head_changed(self):
        task = self.task("gt05", forbidden_tags=["pay"])
        approval = self._approval(task, "gt05")
        moved = dataclasses.replace(self.repo_info, head="f" * 40)
        result = evaluate_gates(self.config, task, self.ledger, moved,
                                mode="local", approval_hash=approval.hash,
                                now=support.NOW, env={})
        self.assertEqual(result.denials[0].code, "CFB-G007")

    def test_gt06_approval_reuse(self):
        task = self.task("gt06", forbidden_tags=["pay"])
        approval = self._approval(task, "gt06")
        other = self.make_attempt(self.task("gt06b"), "0" * 64, "blocked")
        self.assertTrue(self.ledger.use_approval(approval.hash, other.attempt_id))
        result = self.gates(task, approval_hash=approval.hash)
        self.assertEqual(result.denials[0].code, "CFB-G007")

    def test_gt07_unknown_approval(self):
        result = self.gates(self.task("gt07", forbidden_tags=["pay"]),
                            approval_hash="a" * 64)
        self.assertEqual(result.denials[0].code, "CFB-G007")

    def test_gt08_tampered_approval_row(self):
        task = self.task("gt08", forbidden_tags=["pay"])
        bad_hash = "b" * 64
        self.ledger._con.execute(
            "INSERT INTO approvals(approval_hash, task_id, prompt_sha256, repo_head, "
            "forbidden_tags_json, reason, actor, granted_ms, expires_ms) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (bad_hash, task.task_id, "c" * 64, self.repo_info.head,
             '["pay"]', "변조된 승인 사유입니다", "tester", support.NOW,
             support.NOW + 600000))
        result = self.gates(task, approval_hash=bad_hash)
        self.assertEqual(result.denials[0].code, "CFB-G007")

    def _cloud_config(self, **overrides):
        values = {"executor.cloud.research_preview": True,
                  "executor.cloud.routine_id": "r-1"}
        values.update(overrides)
        repo, cfg, config = support.make_env(self.tmp, "gatecloud", **values)
        Ledger.init(config, actor="tester", now=support.NOW)
        return config

    def test_gt09_preview_needs_flag(self):
        config = self._cloud_config()
        try:
            with Ledger.open(config) as ledger:
                repo_info = resolve_repo(config.repo.path)
                task = load_task(support.make_task(self.tmp / "gt09.json"))
                result = evaluate_gates(config, task, ledger, repo_info,
                                        mode="cloud", now=support.NOW,
                                        env={"CFB_CLOUD_TOKEN": "x" * 16})
            self.assertEqual(result.denials[0].code, "CFB-G008")
        finally:
            pass

    def test_gt10_preview_allowed(self):
        config = self._cloud_config()
        with Ledger.open(config) as ledger:
            repo_info = resolve_repo(config.repo.path)
            task = load_task(support.make_task(self.tmp / "gt10.json"))
            result = evaluate_gates(config, task, ledger, repo_info,
                                    mode="cloud", allow_preview=True,
                                    now=support.NOW,
                                    env={"CFB_CLOUD_TOKEN": "x" * 16})
        self.assertTrue(result.allowed, result.denials)

    def test_gt11_cloud_token_missing(self):
        task = self.task("gt11")
        result = self.gates(task, mode="cloud", allow_preview=True,
                            env={})
        self.assertIn("CFB-G012", [d.code for d in result.denials])

    def test_gt12_routine_id_empty(self):
        config = support.make_env(self.tmp, "noroutine",
                                  **{"executor.cloud.routine_id": ""})[2]
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            task = load_task(support.make_task(self.tmp / "gt12.json"))
            result = evaluate_gates(config, task, ledger,
                                    resolve_repo(config.repo.path),
                                    mode="cloud", allow_preview=True,
                                    now=support.NOW,
                                    env={"CFB_CLOUD_TOKEN": "x" * 16})
        self.assertIn("CFB-G013", [d.code for d in result.denials])

    def test_gt13_local_without_routine(self):
        config = support.make_env(self.tmp, "localnoroutine",
                                  **{"executor.cloud.routine_id": ""})[2]
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            task = load_task(support.make_task(self.tmp / "gt13.json"))
            result = evaluate_gates(config, task, ledger,
                                    resolve_repo(config.repo.path),
                                    mode="local", now=support.NOW, env={})
        self.assertTrue(result.allowed, result.denials)

    def test_gt14_cost_over_hard_cap(self):
        config = support.make_env(self.tmp, "cap",
                                  **{"budget.hard_cap_usd": "0.50"})[2]
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            task = load_task(support.make_task(self.tmp / "gt14.json"))
            result = evaluate_gates(config, task, ledger,
                                    resolve_repo(config.repo.path),
                                    mode="local", now=support.NOW, env={})
        self.assertEqual(result.denials[0].code, "CFB-G003")

    def test_gt15_collected_duplicate(self):
        task = self.task("gt15")
        self.make_attempt(task, self.current_idem(task), "collected")
        result = self.gates(task)
        self.assertEqual(result.denials[0].code, "CFB-G011")

    def test_gt16_failed_same_key_allowed(self):
        task = self.task("gt16")
        self.ledger.insert_blocked(task=task, mode="local",
                                   idem_key=self.current_idem(task),
                                   error=CfbError("CFB-G006", detail="x"),
                                   actor="t", now=support.NOW)
        result = self.gates(task)
        self.assertTrue(result.allowed, result.denials)

    def test_gt17_unconfirmed_again_blocked(self):
        task = self.task("gt17")
        self.make_attempt(task, self.current_idem(task), "unconfirmed")
        result = self.gates(task, again=True, reason="다시 실행할 이유")
        self.assertEqual(result.denials[0].code, "CFB-G011")

    def test_gt18_task_rate_limit(self):
        task = self.task("gt18")
        for _ in range(30):
            self.ledger.record_call(task_id=task.task_id, attempt_id=None,
                                    mode="local", outcome="fired",
                                    now=support.NOW - 1000)
        result = self.gates(task)
        self.assertIn("CFB-G009", [d.code for d in result.denials])

    def test_gt19_account_rate_limit(self):
        task = self.task("gt19")
        for index in range(100):
            self.ledger.record_call(task_id=f"OTHER-{index}", attempt_id=None,
                                    mode="local", outcome="fired",
                                    now=support.NOW - 1000)
        result = self.gates(task)
        self.assertIn("CFB-G010", [d.code for d in result.denials])

    def test_gt20_refused_not_counted(self):
        task = self.task("gt20")
        for _ in range(50):
            self.ledger.record_call(task_id=task.task_id, attempt_id=None,
                                    mode="local", outcome="refused",
                                    now=support.NOW - 1000)
        result = self.gates(task)
        self.assertTrue(result.allowed, result.denials)

    def test_gt21_cloud_429_mapping(self):
        support.stop_servers()
        url, _requests = support.start_fake_server([
            {"status": 429, "headers": {"Retry-After": "30"}, "body": b"{}"}])
        repo, cfg, config = support.make_env(
            self.tmp, "g429",
            **{"executor.cloud.base_url": url,
               "executor.cloud.routine_id": "r-1",
               "executor.cloud.allow_insecure_loopback": True,
               "executor.cloud.research_preview": False})
        support.init_ledger(cfg)
        task_path = support.make_task(self.tmp / "gt21.json")
        result = support.run_cli(
            ["--config", str(cfg), "fire", "--task", str(task_path),
             "--mode", "cloud", "--json"],
            env={"CFB_CLOUD_TOKEN": "token-value-1234"})
        support.stop_servers()
        self.assertEqual(result.code, 2, result.err)
        self.assertEqual(result.error_code(), "CFB-G009")
        self.assertEqual(result.attempt()["status"], "blocked")

    def test_gt22_all_check_ids(self):
        result = self.gates(self.task("gt22"))
        ids = [check["id"] for check in result.checks]
        self.assertEqual(ids, ["config", "task", "repo", "dirty", "preview",
                               "tags", "mode", "cost", "dup", "rate", "budget",
                               "journal"])

    def test_gt23_approve_mode_mismatch(self):
        repo, cfg, config = support.make_env(
            self.tmp, "modemix",
            **{"executor.cloud.routine_id": "r-1",
               "executor.cloud.research_preview": False})
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            repo_info = resolve_repo(repo)
            task = load_task(support.make_task(self.tmp / "gt23.json",
                                               forbidden_tags=["pay"]))
            prompt_local = assemble(task, head=repo_info.head, config=config,
                                    mode="local")
            approval = make_approval(task, prompt_local.sha256, repo_info.head,
                                     mode="local", reason="로컬 모드 승인",
                                     expires_min=60, actor="t", now=support.NOW)
            ledger.add_approval(approval)
            result = evaluate_gates(config, task, ledger, repo_info,
                                    mode="cloud", approval_hash=approval.hash,
                                    now=support.NOW,
                                    env={"CFB_CLOUD_TOKEN": "x" * 16})
        self.assertEqual(result.denials[0].code, "CFB-G007")

    def test_gt24_approve_cloud_matches(self):
        repo, cfg, config = support.make_env(
            self.tmp, "modecloud",
            **{"executor.cloud.routine_id": "r-1",
               "executor.cloud.research_preview": False})
        Ledger.init(config, actor="tester", now=support.NOW)
        with Ledger.open(config) as ledger:
            repo_info = resolve_repo(repo)
            task = load_task(support.make_task(self.tmp / "gt24.json",
                                               forbidden_tags=["pay"]))
            prompt_cloud = assemble(task, head=repo_info.head, config=config,
                                    mode="cloud")
            approval = make_approval(task, prompt_cloud.sha256, repo_info.head,
                                     mode="cloud", reason="클라우드 모드 승인",
                                     expires_min=60, actor="t", now=support.NOW)
            ledger.add_approval(approval)
            result = evaluate_gates(config, task, ledger, repo_info,
                                    mode="cloud", approval_hash=approval.hash,
                                    now=support.NOW,
                                    env={"CFB_CLOUD_TOKEN": "x" * 16})
        self.assertTrue(result.allowed, result.denials)

    def test_gt25_budget_key_salted(self):
        fake = support.fake_budgetctl(self.tmp, mode="ok")
        repo, cfg, config = support.make_env(
            self.tmp, "salt",
            **{"budget.enabled": True, "budget.budgetctl": str(fake)})
        support.init_ledger(cfg)
        claude = support.fake_claude(self.tmp, exit_code=3)
        cfg.write_text(cfg.read_text(encoding="utf-8").replace(
            'command = "claude"', f'command = {__import__("json").dumps(sys.executable)}'
        ).replace('args = ["-p", "--output-format", "json"]',
                  f'args = {__import__("json").dumps([str(claude), "-p"])}'),
            encoding="utf-8")
        task_path = support.make_task(self.tmp / "gt25.json")
        first = support.run_cli(["--config", str(cfg), "fire", "--task",
                                 str(task_path), "--json"])
        second = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task_path), "--json"])
        self.assertIn(first.attempt().get("status"), ("failed", "collected"),
                      first.err)
        keys = [call[call.index("--idem-key") + 1]
                for call in support.budget_calls(fake) if "gate" in call]
        self.assertEqual(len(keys), 2, keys)
        self.assertNotEqual(keys[0], keys[1])

    def test_gt26_prompt_arg_limit(self):
        repo, cfg, config = support.make_env(
            self.tmp, "arglimit", **{"executor.local.prompt_arg": True})
        Ledger.init(config, actor="tester", now=support.NOW)
        task = load_task(support.make_task(self.tmp / "gt26.json",
                                           prompt="y" * 8190))
        with Ledger.open(config) as ledger:
            with self.assertRaises(CfbError) as ctx:
                evaluate_gates(config, task, ledger, resolve_repo(repo),
                               mode="local", now=support.NOW, env={})
        self.assertEqual(ctx.exception.code, "CFB-E111")


if __name__ == "__main__":
    unittest.main()
