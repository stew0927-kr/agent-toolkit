import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, name, exit_code=0, sleep=0.0, init=True, **overrides):
        claude = support.fake_claude(self.tmp, name=f"claude-{name}.py",
                                     exit_code=exit_code, sleep=sleep)
        repo, cfg, config = support.make_env(self.tmp, name,
                                             claude_script=claude, **overrides)
        if init:
            support.init_ledger(cfg)
        return repo, cfg, config

    def test_cl01_version_flag(self):
        result = support.run_cli(["--version"])
        self.assertEqual(result.code, 0)
        self.assertIn("cc-fire-bridge 0.1.0", result.out)

    def test_cl02_help(self):
        result = support.run_cli(["--help"])
        self.assertEqual(result.code, 0)
        self.assertIn("usage", result.out.lower())

    def test_cl03_unknown_command(self):
        result = support.run_cli(["nope", "--json"])
        self.assertEqual(result.code, 3)
        self.assertIn(result.error_code(), ("CFB-U001", "CFB-U003"))

    def test_cl04_plan_without_task(self):
        repo, cfg, _config = self.env("cl04")
        result = support.run_cli(["--config", str(cfg), "plan", "--json"])
        self.assertEqual(result.code, 3)
        self.assertIn(result.error_code(), ("CFB-U001", "CFB-U004"))

    def test_cl05_again_without_reason(self):
        repo, cfg, _config = self.env("cl05")
        task = support.make_task(self.tmp / "cl05.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task), "--again", "--json"])
        self.assertEqual(result.code, 3)
        self.assertEqual(result.error_code(), "CFB-U009")

    def test_cl06_from_file_and_fetch(self):
        repo, cfg, _config = self.env("cl06")
        result = support.run_cli(["--config", str(cfg), "collect", "--attempt",
                                  "att-" + "0" * 20, "--from-file", "x",
                                  "--fetch", "--json"])
        self.assertEqual(result.code, 3)
        self.assertEqual(result.error_code(), "CFB-U007")

    def test_cl07_resolve_without_as(self):
        repo, cfg, _config = self.env("cl07")
        result = support.run_cli(["--config", str(cfg), "reconcile", "--resolve",
                                  "att-" + "0" * 20, "--reason", "사유입니다",
                                  "--json"])
        self.assertEqual(result.code, 3)
        self.assertEqual(result.error_code(), "CFB-U009")

    def test_cl08_fire_exit_codes(self):
        repo, cfg, _config = self.env("cl08a")
        task = support.make_task(self.tmp / "cl08a.json")
        success = support.run_cli(["--config", str(cfg), "fire", "--task",
                                   str(task), "--json"])
        self.assertEqual(success.code, 0, success.err)

        repo, cfg, _config = self.env("cl08b", exit_code=3)
        task = support.make_task(self.tmp / "cl08b.json", task_id="CL08-B")
        failed = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task), "--json"])
        self.assertEqual(failed.code, 1, failed.err)

        repo, cfg, _config = self.env("cl08c")
        task = support.make_task(self.tmp / "cl08c.json", task_id="CL08-C",
                                 forbidden_tags=["pay"])
        blocked = support.run_cli(["--config", str(cfg), "fire", "--task",
                                   str(task), "--json"])
        self.assertEqual(blocked.code, 2, blocked.err)
        self.assertEqual(blocked.error_code(), "CFB-G006")

    def test_cl09_envelope_keys(self):
        result = support.run_cli(["--version"])
        payload = support.run_cli(["version", "--json"])
        self.assertEqual(payload.code, 0)
        self.assertEqual(set(payload.envelope), {"schema", "ok", "command", "at",
                                                 "data", "error", "warnings"})

    def test_cl10_json_single_line(self):
        result = support.run_cli(["version", "--json"])
        self.assertTrue(result.out.endswith("\n"))
        self.assertEqual(len(result.out.strip().splitlines()), 1)

    def test_cl11_text_mode_not_envelope(self):
        repo, cfg, _config = self.env("cl11")
        result = support.run_cli(["--config", str(cfg), "status"])
        self.assertEqual(result.code, 0, result.err)
        self.assertFalse(result.out.strip().startswith("{"))
        self.assertIn("원장", result.out)

    def test_cl12_warning_success(self):
        repo, cfg, _config = self.env("cl12")
        text = cfg.read_text(encoding="utf-8").replace(
            json.dumps(str(repo), ensure_ascii=False),
            json.dumps(str(self.tmp / "missing-repo"), ensure_ascii=False))
        cfg.write_text(text, encoding="utf-8")
        task = support.make_task(self.tmp / "cl12.json")
        result = support.run_cli(["--config", str(cfg), "plan", "--task",
                                  str(task), "--json"])
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("CFB-W017", result.envelope["warnings"])

    def test_cl13_error_redacted(self):
        secret_path = self.tmp / ("sk-ant-" + "A" * 24)
        result = support.run_cli(["collect", "--attempt", "att-" + "0" * 20,
                                  "--from-file", str(secret_path), "--json",
                                  "--config", str(self.tmp / "none.toml")])
        self.assertNotIn("sk-ant-AAAAAAAA", result.out)

    def test_cl14_actor_priority(self):
        repo, cfg, _config = self.env("cl14", init=False)
        result = support.run_cli(["--config", str(cfg), "init", "--actor",
                                  "alpha", "--json"])
        self.assertEqual(result.code, 0)
        import sqlite3
        db = str(_config.ledger_db())
        con = sqlite3.connect(db)
        try:
            actors = [row[0] for row in con.execute(
                "SELECT actor FROM audit_events ORDER BY id")]
        finally:
            con.close()
        self.assertTrue(all(actor == "alpha" for actor in actors), actors)

    def test_cl15_cfb_json_env(self):
        result = support.run_cli(["version"], env={"CFB_JSON": "1"})
        self.assertEqual(result.code, 0)
        self.assertTrue(result.out.strip().startswith("{"))

    def test_cl16_sigint(self):
        if os.name == "nt":
            self.skipTest("SIGINT는 POSIX에서만 안정적")
        repo, cfg, _config = self.env("cl16", sleep=20)
        task = support.make_task(self.tmp / "cl16.json")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(support.PKG_PARENT)
        proc = subprocess.Popen(
            [sys.executable, "-m", "cc_fire_bridge", "--config", str(cfg),
             "fire", "--task", str(task), "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        time.sleep(1.5)
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self.assertEqual(proc.returncode, 130)

    def test_cl17_plan_no_attempts(self):
        repo, cfg, config = self.env("cl17")
        task = support.make_task(self.tmp / "cl17.json")
        result = support.run_cli(["--config", str(cfg), "plan", "--task",
                                  str(task), "--json"])
        self.assertEqual(result.code, 0)
        import sqlite3
        con = sqlite3.connect(str(config.ledger_db()))
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attempts")
                             .fetchone()[0], 0)
        finally:
            con.close()

    def test_cl18_no_wait(self):
        repo, cfg, _config = self.env("cl18")
        task = support.make_task(self.tmp / "cl18.json")
        result = support.run_cli(["--config", str(cfg), "fire", "--task",
                                  str(task), "--no-wait", "--json"])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.attempt()["status"], "fired")

    def test_cl19_config_before_command(self):
        repo, cfg, _config = self.env("cl19")
        task = support.make_task(self.tmp / "cl19.json")
        result = support.run_cli(["--config", str(cfg), "plan", "--task",
                                  str(task), "--json"])
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.envelope["command"], "plan")

    def test_cl20_version_command(self):
        result = support.run_cli(["version", "--json"])
        self.assertEqual(result.code, 0)
        self.assertEqual(result.payload()["version"], "0.1.0")

    def test_cl21_broken_config_doctor(self):
        repo, cfg, _config = self.env("cl21")
        cfg.write_text("[bridge]\nversion = 2\n", encoding="utf-8")
        result = support.run_cli(["--config", str(cfg), "doctor", "--json"])
        self.assertEqual(result.code, 5, result.err)
        checks = result.payload()["checks"]
        d02 = [check for check in checks if check["id"] == "D02"][0]
        self.assertEqual(d02["status"], "FAIL")

    def test_cl22_selftest_without_config(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        result = support.run_cli(["selftest", "--json"], cwd=empty, timeout=90)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.payload()["failed"], 0)


if __name__ == "__main__":
    unittest.main()
