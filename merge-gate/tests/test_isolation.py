import os
import sys
import unittest
from pathlib import Path

from merge_gate.config import load_config
from merge_gate.isolation import (
    IsolationResult,
    build_env,
    prepare_command,
    run_in_place,
    run_isolated,
)

from tests.helpers import GitRepoTestCase


class IsolationTests(GitRepoTestCase):
    def test_clean_run_verifies_all_four_layers(self):
        self.write("src/app.py", "print('ok')\n")
        result = run_isolated(self.repo, f'"{sys.executable}" -c "print(1)"')
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.ok)
        self.assertEqual(result.layers, {"workdir": True, "env": True, "readonly": True, "state": True})
        self.assertEqual(result.layers_verified, 4)

    def test_runs_in_isolated_copy_not_original(self):
        result = run_isolated(self.repo, f'"{sys.executable}" -c "import os; print(os.getcwd())"')
        self.assertIn("merge-gate-iso-", result.stdout_tail)
        self.assertNotIn(str(self.repo) + "\n", result.stdout_tail)

    def test_environment_whitelist_drops_secrets(self):
        os.environ["MERGE_GATE_TEST_SECRET_TOKEN"] = "should-not-leak"
        try:
            result = run_isolated(
                self.repo,
                f'"{sys.executable}" -c "import os; print(os.environ.get(\'MERGE_GATE_TEST_SECRET_TOKEN\')); print(os.environ.get(\'MERGE_GATE_NO_MEMORY\'))"',
            )
        finally:
            del os.environ["MERGE_GATE_TEST_SECRET_TOKEN"]
        self.assertEqual(result.returncode, 0)
        lines = result.stdout_tail.strip().splitlines()
        self.assertEqual(lines[0], "None")
        self.assertEqual(lines[1], "1")

    def test_write_inside_sandbox_allowed(self):
        result = run_isolated(self.repo, f'"{sys.executable}" -c "open(\'scratch.txt\', \'w\').write(\'ok\')"')
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.ok)

    def test_write_outside_sandbox_blocked(self):
        target = self.repo / "outside.txt"
        result = run_isolated(self.repo, f'"{sys.executable}" -c "open(r\'{target}\', \'w\').write(\'bad\')"')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.ok)
        self.assertIn("ISO_WRITE_OUTSIDE", [f.code for f in result.findings])
        self.assertFalse(result.layers["state"])
        self.assertFalse(target.exists())

    def test_network_blocked(self):
        result = run_isolated(
            self.repo,
            f'"{sys.executable}" -c "import socket; socket.getaddrinfo(\'example.com\', 80)"',
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ISO_NETWORK", [f.code for f in result.findings])

    def test_forbidden_path_read_recorded(self):
        self.write("memory/notes.md", "private\n")
        target = self.repo / "memory" / "notes.md"
        result = run_isolated(self.repo, f'"{sys.executable}" -c "print(open(r\'{target}\').read())"')
        self.assertEqual(result.returncode, 0)
        self.assertIn("ISO_FORBIDDEN_READ", [f.code for f in result.findings])
        self.assertTrue(result.layers["state"])

    @unittest.skipIf(os.name == "nt", "POSIX shell required for the unaudited child")
    def test_original_mutation_detected(self):
        target = self.repo / "README.md"
        script = f"import subprocess; subprocess.run(['sh', '-c', 'echo x >> {target}'])"
        result = run_isolated(self.repo, [sys.executable, "-c", script])
        self.assertIn("ISO_ORIGINAL_MODIFIED", [f.code for f in result.findings])
        self.assertFalse(result.layers["readonly"])

    def test_timeout(self):
        result = run_isolated(self.repo, f'"{sys.executable}" -c "import time; time.sleep(3)"', timeout=1)
        self.assertIn("ISO_TIMEOUT", [f.code for f in result.findings])
        self.assertFalse(result.ok)

    def test_non_python_command_leaves_state_unverified(self):
        result = run_isolated(self.repo, "echo hello")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.layers["state"])
        self.assertIn("ISO_GUARD_UNVERIFIED", [f.code for f in result.findings])
        self.assertFalse(result.all_layers_ok)

    def test_missing_command_is_error(self):
        result = run_isolated(self.repo, ["definitely-not-a-real-binary-xyz"])
        self.assertIsNone(result.returncode)
        self.assertIn("ISO_COMMAND_NOT_FOUND", [f.code for f in result.findings])

    def test_workdir_cleanup(self):
        result = run_isolated(self.repo, f'"{sys.executable}" -c "print(1)"')
        self.assertIsNone(result.workdir)

    def test_keep_workdir(self):
        result = run_isolated(self.repo, f'"{sys.executable}" -c "print(1)"', keep_workdir=True)
        try:
            self.assertIsNotNone(result.workdir)
            self.assertTrue(Path(result.workdir).is_dir())
        finally:
            import shutil

            shutil.rmtree(result.workdir, ignore_errors=True)


class InPlaceTests(GitRepoTestCase):
    def test_in_place_runs_in_repo(self):
        result = run_in_place(self.repo, f'"{sys.executable}" -c "import os; print(os.getcwd())"')
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.in_place)
        # Windows는 임시 경로를 8.3 단축명으로 돌려줄 수 있어 실제 경로로 비교한다.
        self.assertEqual(os.path.realpath(result.stdout_tail.strip()), os.path.realpath(str(self.repo)))

    def test_in_place_failure(self):
        result = run_in_place(self.repo, f'"{sys.executable}" -c "raise SystemExit(3)"')
        self.assertEqual(result.returncode, 3)
        self.assertFalse(result.ok)


class EnvAndCommandTests(unittest.TestCase):
    def test_prepare_command_replaces_python(self):
        parts = prepare_command("python -m unittest")
        self.assertEqual(parts[0], sys.executable)
        self.assertEqual(parts[1:], ["-m", "unittest"])

    def test_prepare_command_rejects_empty(self):
        from merge_gate.config import ConfigError

        with self.assertRaises(ConfigError):
            prepare_command("   ")

    def test_build_env_drops_secretish_even_if_whitelisted(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            guard = base / "_guard"
            guard.mkdir()
            os.environ["MY_API_TOKEN"] = "x"
            try:
                env, _ = build_env(base, guard, load_config(overrides={"isolation": {"env_allow": ["PATH", "MY_API_TOKEN"]}}))
            finally:
                del os.environ["MY_API_TOKEN"]
            self.assertNotIn("MY_API_TOKEN", env)
            self.assertEqual(env["MERGE_GATE_NO_MEMORY"], "1")

    def test_result_layer_count(self):
        result = IsolationResult(executed=True, ok=True, layers={"a": True, "b": True})
        self.assertEqual(result.layers_verified, 2)
        self.assertFalse(result.all_layers_ok)


if __name__ == "__main__":
    unittest.main()
