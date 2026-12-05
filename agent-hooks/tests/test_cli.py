"""cli.py 테스트 — 서브커맨드·종료 코드·출력 순수성."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent_hooks import __version__
from agent_hooks.cli import EXIT_ERROR, EXIT_OK, main
from agent_hooks.installer import config_path, entrypoint_path, settings_path


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def call(self, argv: list[str], stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()


class BasicCase(CliCase):
    def test_version_command(self):
        code, out, _ = self.call(["version"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn(__version__, out)

    def test_global_version_flag(self):
        code, out, _ = self.call(["--version"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("agent-hooks", out)

    def test_help(self):
        code, out, _ = self.call(["--help"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("install", out)
        self.assertIn("simulate", out)

    def test_no_command_prints_help(self):
        code, out, _ = self.call([])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("usage", out)

    def test_unknown_command(self):
        code, _, err = self.call(["nonsense"])
        self.assertEqual(code, EXIT_ERROR)

    def test_install_requires_target(self):
        code, _, _ = self.call(["install"])
        self.assertEqual(code, EXIT_ERROR)

    def test_bad_profile(self):
        code, _, _ = self.call(["install", str(self.root), "--profile", "nope"])
        self.assertEqual(code, EXIT_ERROR)


class EventsCase(CliCase):
    def test_events_table(self):
        code, out, _ = self.call(["events"])
        self.assertEqual(code, EXIT_OK)
        for hook in ("pre-edit", "pre-bash", "post-edit", "stop-gate", "read-track", "session-start"):
            self.assertIn(hook, out)

    def test_events_json(self):
        code, out, _ = self.call(["events", "--json"])
        self.assertEqual(code, EXIT_OK)
        rows = json.loads(out)
        self.assertEqual(len(rows), 6)
        self.assertEqual({r["name"] for r in rows}, {"session-start", "read-track", "pre-edit", "pre-bash", "post-edit", "stop-gate"})


class InstallFlowCase(CliCase):
    def test_install_doctor_uninstall(self):
        code, out, _ = self.call(["install", str(self.root)])
        self.assertEqual(code, EXIT_OK, out)
        self.assertTrue(settings_path(self.root).exists())
        self.assertIn("profile=strict-dev", out)

        code, out, _ = self.call(["doctor", str(self.root)])
        self.assertEqual(code, EXIT_OK, out)
        self.assertIn("PASS", out)

        code, out, _ = self.call(["uninstall", str(self.root)])
        self.assertEqual(code, EXIT_OK, out)
        self.assertFalse(entrypoint_path(self.root).exists())

    def test_install_json(self):
        code, out, _ = self.call(["install", str(self.root), "--json"])
        self.assertEqual(code, EXIT_OK)
        data = json.loads(out)
        self.assertEqual(data["profile"], "strict-dev")
        self.assertTrue(data["created_settings"])
        self.assertEqual(data["config_status"], "written")

    def test_doctor_json(self):
        self.call(["install", str(self.root)])
        code, out, _ = self.call(["doctor", str(self.root), "--json"])
        self.assertEqual(code, EXIT_OK)
        data = json.loads(out)
        self.assertEqual(data["exit"], 0)
        names = {c["name"] for c in data["checks"]}
        self.assertIn("probe-block", names)

    def test_install_dry_run(self):
        code, out, _ = self.call(["install", str(self.root), "--dry-run"])
        self.assertEqual(code, EXIT_OK)
        self.assertIn("[dry-run]", out)
        self.assertFalse((self.root / ".claude").exists())

    def test_install_missing_dir(self):
        code, _, err = self.call(["install", str(self.root / "nope")])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("없습니다", err)

    def test_doctor_without_install(self):
        code, out, _ = self.call(["doctor", str(self.root)])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("FAIL", out)

    def test_uninstall_json(self):
        self.call(["install", str(self.root)])
        code, out, _ = self.call(["uninstall", str(self.root), "--json"])
        self.assertEqual(code, EXIT_OK)
        data = json.loads(out)
        self.assertEqual(data["removed_groups"], 6)


class RunCase(CliCase):
    def test_run_deny(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}, "cwd": str(self.root)})
        code, out, _ = self.call(["run", "pre-bash"], stdin=payload)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_run_allow(self):
        self.call(["install", str(self.root)])
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ok"}, "cwd": str(self.root)})
        code, out, _ = self.call(["run", "pre-bash"], stdin=payload)
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "")

    def test_run_config_flag(self):
        self.call(["install", str(self.root)])
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(self.root)})
        code, out, _ = self.call(["run", "pre-bash", "--config", str(config_path(self.root))], stdin=payload)
        self.assertEqual(code, 0)

    def test_run_missing_hook(self):
        code, _, err = self.call(["run"])
        self.assertEqual(code, 2)
        self.assertIn("훅 이름", err)

    def test_run_unknown_hook(self):
        code, _, err = self.call(["run", "nope"], stdin="{}")
        self.assertEqual(code, 2)
        self.assertIn("알 수 없는 훅", err)


class SimulateCase(CliCase):
    def test_simulate_subset(self):
        out = self.root / "r.md"
        js = self.root / "r.json"
        code, stdout, _ = self.call(
            ["simulate", "--only", "new-file,bash-force-push", "--out", str(out), "--json-out", str(js)]
        )
        self.assertEqual(code, EXIT_OK, stdout)
        self.assertTrue(out.exists())
        self.assertTrue(js.exists())
        data = json.loads(js.read_text(encoding="utf-8"))
        self.assertEqual(data["summary"]["total"], 2)
        self.assertEqual(data["verdict"], "PASS")

    def test_simulate_unknown(self):
        code, _, err = self.call(["simulate", "--only", "nope"])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("알 수 없는 시나리오", err)


if __name__ == "__main__":
    unittest.main()
