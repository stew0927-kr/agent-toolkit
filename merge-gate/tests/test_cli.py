import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import GitRepoTestCase

ROOT = Path(__file__).resolve().parents[1]


def run_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "merge_gate", *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )


class CliTests(GitRepoTestCase):
    def test_version(self):
        proc = run_cli(["--version"], self.repo)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("merge-gate 1.0.0", proc.stdout.decode())

    def test_help(self):
        proc = run_cli(["check", "--help"], self.repo)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(b"--staged", proc.stdout)

    def test_check_pass_with_isolation(self):
        self.write("src/app.py", "print('a')\n")
        self.write("DONE.md", "DONE: add app\nEVIDENCE: evidence/log.txt\n")
        self.write("evidence/log.txt", "Ran 1 tests in 0.1s\nOK\n")
        self.stage()
        command = f'"{sys.executable}" -c "print(\'Ran 1 tests in 0.1s\'); print(\'OK\')"'
        proc = run_cli(["check", "--staged", "--test-command", command], self.repo)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() + proc.stdout.decode())
        self.assertIn(b"verdict    PASS", proc.stdout)

    def test_check_block_on_secret(self):
        self.write("src/config.py", "KEY = 'sk-proj-" + "A" * 40 + "'\n")
        self.write("DONE.md", "DONE: config\nEVIDENCE: evidence/log.txt\n")
        self.write("evidence/log.txt", "ok\n")
        self.stage()
        proc = run_cli(["check", "--staged", "--quiet"], self.repo)
        self.assertEqual(proc.returncode, 20)

    def test_check_warn_without_tests(self):
        self.write("src/app.py", "print('a')\n")
        self.write("DONE.md", "DONE: app\nEVIDENCE: evidence/log.txt\n")
        self.write("evidence/log.txt", "ok\n")
        self.stage()
        proc = run_cli(["check", "--staged"], self.repo)
        self.assertEqual(proc.returncode, 10)

    def test_check_writes_reports(self):
        self.write("src/app.py", "print('a')\n")
        self.write("DONE.md", "DONE: app\nEVIDENCE: evidence/log.txt\n")
        self.write("evidence/log.txt", "ok\n")
        self.stage()
        json_path = self.repo / "out" / "report.json"
        md_path = self.repo / "out" / "report.md"
        proc = run_cli(
            ["check", "--staged", "--quiet", "--json", str(json_path), "--markdown", str(md_path)],
            self.repo,
        )
        self.assertEqual(proc.returncode, 10)
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["verdict"], "WARN")
        self.assertIn("merge-gate report", md_path.read_text(encoding="utf-8"))

    def test_check_range(self):
        self.write("src/app.py", "one\n")
        self.stage()
        self.commit("one")
        self.write("src/app.py", "two\n")
        self.stage()
        self.commit("two")
        proc = run_cli(
            ["check", "--range", "HEAD~1..HEAD", "--test-report", str(self._report()), "--quiet"],
            self.repo,
        )
        self.assertEqual(proc.returncode, 10)  # no isolation and no DONE.md

    def test_isolate_success(self):
        proc = run_cli(
            ["isolate", "--test-command", f'"{sys.executable}" -c "print(1)"', "--quiet"],
            self.repo,
        )
        self.assertEqual(proc.returncode, 0)

    def test_isolate_failure(self):
        proc = run_cli(
            ["isolate", "--test-command", f'"{sys.executable}" -c "raise SystemExit(2)"', "--quiet"],
            self.repo,
        )
        self.assertEqual(proc.returncode, 20)

    def test_isolate_writes_json(self):
        path = self.repo / "iso.json"
        proc = run_cli(
            ["isolate", "--test-command", f'"{sys.executable}" -c "print(1)"', "--json", str(path), "--quiet"],
            self.repo,
        )
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["layers"], {"workdir": True, "env": True, "readonly": True, "state": True})

    def test_not_a_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = run_cli(["check", "--staged"], Path(tmp))
            self.assertEqual(proc.returncode, 3)

    def test_missing_config(self):
        proc = run_cli(["check", "--staged", "--config", "nope.json"], self.repo)
        self.assertEqual(proc.returncode, 2)

    def _report(self) -> Path:
        path = self.repo / "tests-report.json"
        path.write_text(json.dumps({"returncode": 0, "ran": 1, "failed": 0, "passed": True}), encoding="utf-8")
        return path


class EvalCliTests(unittest.TestCase):
    def test_eval_on_repository_set(self):
        proc = run_cli(["eval", "--evals", str(ROOT / "evals"), "--quiet"], ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def test_eval_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "eval.json"
            proc = run_cli(["eval", "--evals", str(ROOT / "evals"), "--json", str(out), "--quiet"], ROOT)
            self.assertEqual(proc.returncode, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["metrics"]["solved_rate"], 1.0)
            self.assertEqual(payload["metrics"]["false_pass_rate"], 0.0)

    def test_eval_missing_dir(self):
        proc = run_cli(["eval", "--evals", "does-not-exist"], ROOT)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
