import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.executor import (argv_for, capture_paths, hash_argv,
                                     run_local)


class ExecutorLocalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, name, **overrides):
        script = support.fake_claude(self.tmp, name=f"{name}.py", **overrides)
        repo, cfg, config = support.make_env(self.tmp, name,
                                             claude_script=script)
        return repo, config, script

    def run_exec(self, config, repo, *, prompt="PROMPT", env=None,
                 timeout=None, name="cap"):
        capture = capture_paths(self.tmp / name)
        return run_local(config, prompt, cwd=repo, capture=capture,
                         patterns=(), env=env, timeout_sec=timeout)

    def marker(self):
        return self.tmp / "marker.json"

    def script_with_marker(self, name, code, **kwargs):
        extra = (f"open({str(self.marker())!r}, 'w', encoding='utf-8').write("
                 f"{code})")
        return self.make(name, extra=extra, **kwargs)

    def test_el01_prompt_via_stdin(self):
        repo, config, _script = self.script_with_marker(
            "el01", 'json.dumps({"prompt": prompt, "argv": sys.argv})')
        outcome = self.run_exec(config, repo, name="el01")
        self.assertEqual(outcome.kind, "spawned")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertEqual(recorded["prompt"], "PROMPT")
        self.assertNotIn("PROMPT", recorded["argv"])

    def test_el02_prompt_as_argument(self):
        repo, config, _script = self.script_with_marker(
            "el02", 'json.dumps({"prompt": prompt, "argv": sys.argv})')
        config = __import__("dataclasses").replace(
            config, local=__import__("dataclasses").replace(config.local,
                                                            prompt_arg=True))
        self.run_exec(config, repo, name="el02")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertEqual(recorded["argv"][-1], "PROMPT")

    def test_el03_prompt_arg_too_long(self):
        script = support.fake_claude(self.tmp, name="el03.py")
        repo, cfg, config = support.make_env(self.tmp, "el03",
                                             claude_script=script)
        task_path = support.make_task(self.tmp / "el03.json", prompt="z" * 8190)
        support.init_ledger(cfg)
        result = support.run_cli(["--config", str(cfg), "plan", "--task",
                                  str(task_path), "--json"])
        # prompt_arg 기본 false라 통과하지만, 길이 상한은 G1이 본다(아래 직접 호출)
        from cc_fire_bridge.gate import evaluate_gates
        from cc_fire_bridge.ledger import Ledger
        from cc_fire_bridge.paths import resolve_repo
        from cc_fire_bridge.task import load_task
        config_arg = __import__("dataclasses").replace(
            config, local=__import__("dataclasses").replace(config.local,
                                                            prompt_arg=True))
        with Ledger.open(config) as ledger:
            with self.assertRaises(CfbError) as ctx:
                evaluate_gates(config_arg, load_task(task_path), ledger,
                               resolve_repo(repo), mode="local",
                               now=support.NOW, env={})
        self.assertEqual(ctx.exception.code, "CFB-E111")
        self.assertIn(result.code, (0, 2, 3))

    def test_el04_command_missing(self):
        repo, cfg, config = support.make_env(self.tmp, "el04")
        config = __import__("dataclasses").replace(
            config, local=__import__("dataclasses").replace(
                config.local, command=str(self.tmp / "no-such-binary")))
        outcome = self.run_exec(config, repo, name="el04")
        self.assertEqual(outcome.kind, "failed")
        self.assertEqual(outcome.error_code, "CFB-X002")

    def test_el05_exit_code(self):
        repo, config, _script = self.make("el05", exit_code=3)
        outcome = self.run_exec(config, repo, name="el05")
        self.assertEqual(outcome.exit_code, 3)

    def test_el06_timeout_kills(self):
        repo, config, _script = self.make("el06", sleep=5)
        outcome = self.run_exec(config, repo, timeout=1, name="el06")
        self.assertEqual(outcome.kind, "timeout")
        self.assertTrue(outcome.killed)
        self.assertEqual(outcome.error_code, "CFB-X003")

    def test_el07_signal_exit(self):
        if os.name == "nt":
            self.skipTest("POSIX 신호 전용")
        repo, config, _script = self.make(
            "el07", extra="import os, signal\nos.kill(os.getpid(), signal.SIGTERM)")
        outcome = self.run_exec(config, repo, name="el07")
        self.assertEqual(outcome.exit_code, -1)
        self.assertIn("CFB-W019", outcome.warnings)

    def test_el08_large_stdout_truncated(self):
        repo, config, _script = self.make("el08", stdout="x" * (2 * 1024 * 1024))
        outcome = self.run_exec(config, repo, name="el08")
        self.assertIn("CFB-W030", outcome.warnings)
        self.assertLessEqual(Path(outcome.stdout_path).stat().st_size,
                             config.redaction.max_capture_bytes)

    def test_el09_secret_in_stderr(self):
        secret = "sk-" + "a" * 24
        repo, config, _script = self.make("el09", stderr=f"bad {secret}\n")
        outcome = self.run_exec(config, repo, name="el09")
        stored = Path(outcome.stderr_path).read_text(encoding="utf-8")
        self.assertNotIn(secret, stored)
        self.assertIn("REDACTED", stored)

    def test_el10_cloud_token_removed(self):
        repo, config, _script = self.script_with_marker(
            "el10", 'json.dumps({"token": os.environ.get("CFB_CLOUD_TOKEN")})')
        outcome = self.run_exec(config, repo, name="el10",
                                env={"CFB_CLOUD_TOKEN": "secret-token-value"})
        self.assertEqual(outcome.kind, "spawned")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertIsNone(recorded["token"])

    def test_el11_no_color_added(self):
        repo, config, _script = self.script_with_marker(
            "el11", 'json.dumps({"no_color": os.environ.get("NO_COLOR")})')
        env = {key: value for key, value in os.environ.items()
               if key != "NO_COLOR"}
        self.run_exec(config, repo, name="el11", env=env)
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertEqual(recorded["no_color"], "1")

    def test_el12_meta_fields(self):
        repo, config, _script = self.make("el12")
        outcome = self.run_exec(config, repo, name="el12")
        meta = json.loads(Path(outcome.stdout_path).with_name("meta.json")
                          .read_text(encoding="utf-8"))
        for key in ("argv_sha256", "cwd", "exit_code", "pid", "timed_out",
                    "killed", "started_ms", "finished_ms", "stdout_bytes",
                    "stderr_bytes", "redactions", "controls_removed"):
            self.assertIn(key, meta)

    def test_el13_cwd_is_repo(self):
        repo, config, _script = self.script_with_marker(
            "el13", 'json.dumps({"cwd": os.getcwd()})')
        self.run_exec(config, repo, name="el13")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertEqual(Path(recorded["cwd"]).resolve(), repo.resolve())

    def test_el14_large_both_streams(self):
        repo, config, _script = self.make(
            "el14", stdout="o" * (1024 * 1024), stderr="e" * (1024 * 1024))
        outcome = self.run_exec(config, repo, name="el14")
        self.assertEqual(outcome.kind, "spawned")
        self.assertGreater(outcome.stdout_bytes, 0)
        self.assertGreater(outcome.stderr_bytes, 0)

    def test_el15_korean_preserved(self):
        repo, config, _script = self.make("el15", stdout="한글 결과\n")
        outcome = self.run_exec(config, repo, name="el15")
        self.assertIn("한글 결과", Path(outcome.stdout_path).read_text(encoding="utf-8"))

    def test_el16_crlf_normalized(self):
        repo, config, _script = self.make("el16", raw_stdout=b"line1\r\nline2\r\n")
        outcome = self.run_exec(config, repo, name="el16")
        stored = Path(outcome.stdout_path).read_bytes()
        self.assertNotIn(b"\r\n", stored)

    def test_el17_exit_255(self):
        repo, config, _script = self.make("el17", exit_code=255)
        outcome = self.run_exec(config, repo, name="el17")
        self.assertEqual(outcome.exit_code, 255)

    def test_el18_grandchild_killed(self):
        if os.name == "nt":
            self.skipTest("POSIX 프로세스 그룹 전용")
        extra = ("import subprocess, time\n"
                 "subprocess.Popen([sys.executable, '-c', 'import time; "
                 "time.sleep(30)'])\n"
                 "time.sleep(30)")
        repo, config, _script = self.make("el18", extra=extra)
        outcome = self.run_exec(config, repo, timeout=1, name="el18")
        self.assertTrue(outcome.killed)
        self.assertEqual(outcome.kind, "timeout")

    def test_el19_stdin_devnull(self):
        repo, config, _script = self.script_with_marker(
            "el19", 'json.dumps({"prompt": prompt})')
        config = __import__("dataclasses").replace(
            config, local=__import__("dataclasses").replace(config.local,
                                                            prompt_arg=True))
        self.run_exec(config, repo, name="el19")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertEqual(recorded["prompt"], "")

    def test_el20_model_argument(self):
        repo, config, _script = self.script_with_marker(
            "el20", 'json.dumps({"argv": sys.argv})')
        config = __import__("dataclasses").replace(
            config, local=__import__("dataclasses").replace(config.local,
                                                            model="m-1"))
        self.run_exec(config, repo, name="el20")
        recorded = json.loads(self.marker().read_text(encoding="utf-8"))
        self.assertIn("--model", recorded["argv"])
        self.assertIn("m-1", recorded["argv"])


if __name__ == "__main__":
    unittest.main()
