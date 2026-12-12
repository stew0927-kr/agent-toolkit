import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.budget import BudgetClient, reservation_ttl
from cc_fire_bridge.errors import CfbError


class BudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def client(self, mode="ok", name=None):
        fake = support.fake_budgetctl(self.tmp, mode=mode,
                                      name=name or f"budget-{mode}.py")
        _repo, _cfg, config = support.make_env(
            self.tmp, f"b-{mode}-{name or ''}",
            **{"budget.enabled": True, "budget.budgetctl": str(fake)})
        return BudgetClient(config), fake

    def test_bd01_available(self):
        client, _fake = self.client()
        ok, version = client.available()
        self.assertTrue(ok)
        self.assertEqual(version, "0.1.0")

    def test_bd02_missing_executable(self):
        _repo, _cfg, config = support.make_env(
            self.tmp, "missing-budget",
            **{"budget.enabled": True, "budget.budgetctl": "/nonexistent/budgetctl"})
        ok, reason = BudgetClient(config).available()
        self.assertFalse(ok)
        self.assertIn("budgetctl", reason)

    def test_bd03_gate_allowed(self):
        client, _fake = self.client()
        decision = client.gate(task_id="T", est_micros=1000000, idem_key="i",
                               budget_idem_key="b", ttl_sec=300)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reservation_id, "res-1")

    def test_bd04_gate_denied(self):
        client, _fake = self.client("deny")
        decision = client.gate(task_id="T", est_micros=1, idem_key="i",
                               budget_idem_key="b", ttl_sec=300)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, "CFB-G002")

    def test_bd05_kill_switch(self):
        client, _fake = self.client("kill")
        decision = client.gate(task_id="T", est_micros=1, idem_key="i",
                               budget_idem_key="b", ttl_sec=300)
        self.assertEqual(decision.code, "CFB-G004")

    def test_bd06_cooldown(self):
        client, _fake = self.client("cooldown")
        decision = client.gate(task_id="T", est_micros=1, idem_key="i",
                               budget_idem_key="b", ttl_sec=300)
        self.assertEqual(decision.code, "CFB-G005")

    def test_bd07_broken_json(self):
        client, _fake = self.client("bad-json")
        with self.assertRaises(CfbError) as ctx:
            client.gate(task_id="T", est_micros=1, idem_key="i",
                        budget_idem_key="b", ttl_sec=300)
        self.assertEqual(ctx.exception.code, "CFB-G001")

    def test_bd08_settle_ok(self):
        client, _fake = self.client()
        result = client.settle("res-1", 4200)
        self.assertTrue(result.ok)
        self.assertEqual(result.state, "settled")

    def test_bd09_settle_missing_reservation(self):
        client, _fake = self.client("settle-error")
        result = client.settle("res-x", 0)
        self.assertFalse(result.ok)
        self.assertIn("CFB-W005", result.warnings)

    def test_bd10_void_twice(self):
        client, _fake = self.client()
        self.assertTrue(client.void("res-1").ok)
        self.assertTrue(client.void("res-1").ok)

    def test_bd11_price_models(self):
        client, _fake = self.client()
        self.assertEqual(client.price_models(), ("free-local",))

    def test_bd12_disabled(self):
        _repo, _cfg, config = support.make_env(
            self.tmp, "disabled", **{"budget.enabled": False})
        client = BudgetClient(config)
        decision = client.gate(task_id="T", est_micros=5, idem_key="i",
                              budget_idem_key="b", ttl_sec=300)
        self.assertTrue(decision.allowed)
        self.assertIsNone(decision.reservation_id)
        self.assertEqual(client.settle("x", 0).state, "skipped")

    def test_bd13_timeout(self):
        _repo, _cfg, config = support.make_env(
            self.tmp, "timeout", **{"budget.enabled": True})

        def runner(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="budgetctl", timeout=20)

        client = BudgetClient(config, runner=runner)
        with self.assertRaises(CfbError) as ctx:
            client.gate(task_id="T", est_micros=1, idem_key="i",
                        budget_idem_key="b", ttl_sec=300)
        self.assertEqual(ctx.exception.code, "CFB-G001")

    def test_bd14_stderr_truncated(self):
        _repo, _cfg, config = support.make_env(
            self.tmp, "stderr", **{"budget.enabled": True})

        def runner(*args, **kwargs):
            return subprocess.CompletedProcess(args, 4, b"", b"E" * 1024)

        client = BudgetClient(config, runner=runner)
        with self.assertRaises(CfbError) as ctx:
            client.gate(task_id="T", est_micros=1, idem_key="i",
                        budget_idem_key="b", ttl_sec=300)
        self.assertLessEqual(len(ctx.exception.detail), 420)

    def test_bd15_settled_idem(self):
        client, _fake = self.client("settled-idem")
        decision = client.gate(task_id="T", est_micros=1, idem_key="i",
                               budget_idem_key="b", ttl_sec=300)
        self.assertEqual(decision.code, "CFB-G011")

    def test_bd16_usage_error(self):
        client, _fake = self.client("usage-error")
        with self.assertRaises(CfbError) as ctx:
            client.gate(task_id="T", est_micros=1, idem_key="i",
                        budget_idem_key="b", ttl_sec=300)
        self.assertEqual(ctx.exception.code, "CFB-G016")

    def test_bd17_ttl_clamped(self):
        _repo, _cfg, config = support.make_env(
            self.tmp, "ttl", **{"executor.local.timeout_sec": 86400})
        self.assertEqual(reservation_ttl(config, "local"), 86400)
        fake = support.fake_budgetctl(self.tmp, name="budget-ttl2.py")
        _repo2, _cfg2, config2 = support.make_env(
            self.tmp, "ttl2", **{"budget.enabled": True,
                                 "budget.budgetctl": str(fake),
                                 "executor.local.timeout_sec": 86400})
        client = BudgetClient(config2)
        client.gate(task_id="T", est_micros=1, idem_key="i",
                    budget_idem_key="b",
                    ttl_sec=reservation_ttl(config2, "local"))
        calls = support.budget_calls(fake)
        ttl = [call[call.index("--ttl") + 1] for call in calls if "gate" in call]
        self.assertEqual(ttl, ["86400"])

    def test_bd18_void_idempotent(self):
        client, fake = self.client(name="budget-void2.py")
        first = client.void("res-1")
        second = client.void("res-1")
        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertEqual(len([c for c in support.budget_calls(fake)
                              if "void" in c]), 2)

    def test_bd19_settle_amount_mismatch(self):
        client, _fake = self.client("settle-amount")
        result = client.settle("res-1", 4200)
        self.assertFalse(result.ok)
        self.assertIn("CFB-W005", result.warnings)


if __name__ == "__main__":
    unittest.main()
