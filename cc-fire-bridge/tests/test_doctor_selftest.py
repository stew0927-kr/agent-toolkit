import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge import ledger as ledger_mod
from cc_fire_bridge import selftest as selftest_mod


class DoctorSelftestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        support.stop_servers()
        self._tmp.cleanup()

    def full_env(self, name="ds", **overrides):
        budget = support.fake_budgetctl(self.tmp, name=f"budget-{name}.py")
        claude = support.fake_claude(self.tmp, name=f"claude-{name}.py")
        values = {
            "budget.enabled": True,
            "budget.budgetctl": str(budget),
            "executor.cloud.routine_id": "r-1",
            "executor.cloud.research_preview": False,
        }
        values.update(overrides)
        repo, cfg, config = support.make_env(self.tmp, name,
                                             claude_script=claude, **values)
        support.init_ledger(cfg)
        return repo, cfg, config

    def doctor(self, cfg, *extra, env=None):
        return support.run_cli(["--config", str(cfg), "doctor", "--json", *extra],
                               env=env or {"CFB_CLOUD_TOKEN": "token-value-1234"})

    def test_ds01_all_ok(self):
        repo, cfg, _config = self.full_env("ds01")
        result = self.doctor(cfg)
        self.assertEqual(result.code, 0, result.out + result.err)
        statuses = {check["id"]: check["status"]
                    for check in result.payload()["checks"]}
        self.assertNotIn("FAIL", statuses.values())
        self.assertNotIn("WARN", statuses.values())

    def test_ds02_future_schema(self):
        repo, cfg, config = self.full_env("ds02")
        con = sqlite3.connect(str(config.ledger_db()))
        con.execute("PRAGMA user_version = 99")
        con.close()
        result = self.doctor(cfg)
        self.assertEqual(result.code, 5)
        checks = {c["id"]: c for c in result.payload()["checks"]}
        self.assertEqual(checks["D06"]["status"], "FAIL")

    def test_ds03_missing_claude_warns(self):
        repo, cfg, _config = self.full_env(
            "ds03", **{"executor.local.command": "no-such-claude-binary"})
        result = self.doctor(cfg)
        self.assertEqual(result.code, 1, result.out)
        checks = {c["id"]: c for c in result.payload()["checks"]}
        self.assertEqual(checks["D12"]["status"], "WARN")

    def test_ds04_assumptions(self):
        repo, cfg, _config = self.full_env("ds04")
        result = self.doctor(cfg, "--assumptions")
        ids = [check["id"] for check in result.payload()["checks"]]
        for key in ("A1", "A2", "A3", "A4", "A5", "A6"):
            self.assertIn(key, ids)

    def test_ds05_selftest_passes(self):
        data = selftest_mod.run()
        self.assertEqual(data["failed"], 0, [c for c in data["cases"]
                                             if c["status"] == "FAIL"])
        self.assertEqual(data["passed"], 12)

    def test_ds06_selftest_detects_tamper(self):
        """체인 변조 탐지가 깨어지면 selftest는 실패 케이스 1개·exit 6으로 끝난다.

        selftest는 자기 임시 원장만 쓰므로 바깥 원장을 변조해도 보지 않는다(그래서 외부
        변조를 주입하는 형태는 계약상 불가능하다). 대신 변조 탐지 경로를 무력화해
        “실패 케이스 → exit 6” 매핑을 실제 실행으로 검증한다(S10만 실패해야 한다).
        """
        from cc_fire_bridge.ledger import Ledger
        from cc_fire_bridge.models import ChainStatus

        def fake_verify(_self, *args, **kwargs):
            return ChainStatus(ok=True, events=1, head="0" * 64, chain_len=1,
                               anchor_present=True, anchor_status="ok")

        with mock.patch.object(Ledger, "verify_chain", fake_verify):
            data = selftest_mod.run()
        self.assertEqual(data["failed"], 1, data)
        self.assertEqual(data["__exit__"], 6, data)
        self.assertEqual([case["id"] for case in data["cases"]
                          if case["status"] != "OK"], ["S10"])

    def test_ds07_temp_cleanup(self):
        before = {p.name for p in Path(tempfile.gettempdir()).glob("cfb-selftest-*")}
        selftest_mod.run()
        after = {p.name for p in Path(tempfile.gettempdir()).glob("cfb-selftest-*")}
        self.assertEqual(before, after)

    def test_ds08_keep(self):
        data = selftest_mod.run(keep=True)
        path = Path(data["tmp"])
        self.assertTrue(path.exists())
        self.assertEqual(data["failed"], 0)
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def test_ds09_doctor_schema(self):
        repo, cfg, _config = self.full_env("ds09")
        result = self.doctor(cfg)
        self.assertEqual(result.payload()["schema"], "cfb-doctor/1")
        for key in ("checks", "ok", "warn", "fail"):
            self.assertIn(key, result.payload())

    def test_ds10_no_external_network(self):
        repo, cfg, _config = self.full_env("ds10")
        original = socket_getaddrinfo

        def guarded(host, *args, **kwargs):
            if str(host) not in ("127.0.0.1", "::1", "localhost"):
                raise OSError("network disabled in test")
            return original(host, *args, **kwargs)

        with mock.patch("socket.getaddrinfo", side_effect=guarded):
            result = self.doctor(cfg)
        self.assertIn(result.code, (0, 1))

    def test_ds11_recursive_triggers_off(self):
        repo, cfg, _config = self.full_env("ds11")
        real_connect = ledger_mod.connect

        def fake_connect(db, *, readonly=False, timeout_ms=5000):
            con = real_connect(db, readonly=readonly, timeout_ms=timeout_ms)
            con.execute("PRAGMA recursive_triggers=OFF")
            return con

        from cc_fire_bridge import doctor as doctor_mod
        from cc_fire_bridge.config import load_config
        with mock.patch("cc_fire_bridge.ledger.connect", side_effect=fake_connect):
            checks, code = doctor_mod.run(load_config(cfg),
                                          {"CFB_CLOUD_TOKEN": "token-value-1234"})
        statuses = {c["id"]: c["status"] for c in checks}
        self.assertEqual(statuses["D17"], "FAIL")
        self.assertEqual(code, 5)

    def test_ds12_guard_row_missing(self):
        repo, cfg, config = self.full_env("ds12")
        from cc_fire_bridge.ledger import Ledger
        from cc_fire_bridge.task import load_task
        task = load_task(support.make_task(self.tmp / "ds12-task.json"))
        with Ledger.open(config) as ledger:
            ledger.insert_planned(
                task=task, attempt_id=ledger.new_attempt_id(), mode="local",
                idem_key="1" * 64, est_micros=task.max_cost_micros,
                approval=None, pre_hashes={}, actor="t", now=support.NOW)
        con = sqlite3.connect(str(config.ledger_db()))
        # guard 행이 없는 상태는 마이그레이션 전 원장에서만 나온다 — 트리거를 걷어 내고 만든다.
        con.execute("DROP TRIGGER immutability_guard_no_delete")
        con.execute("DELETE FROM immutability_guard WHERE kind='attempt'")
        con.commit()
        con.close()
        from cc_fire_bridge import doctor as doctor_mod
        checks, code = doctor_mod.run(config, {"CFB_CLOUD_TOKEN": "token-value-1234"})
        statuses = {c["id"]: c["status"] for c in checks}
        self.assertEqual(statuses["D16"], "WARN")
        self.assertEqual(code, 1)


from socket import getaddrinfo as socket_getaddrinfo  # noqa: E402

if __name__ == "__main__":
    unittest.main()
