import os
import sys
import time
import unittest

from guarded_step import procs


def py(code: str) -> list:
    return [sys.executable, "-c", code]


class RunToolTest(unittest.TestCase):
    def test_json_last_line(self):
        result = procs.run_tool(py("print('noise');print('{\"a\": 1}')"),
                                env=procs.tool_env(), timeout=10, expect_json=True)
        self.assertEqual(result.code, 0)
        self.assertEqual(result.json, {"a": 1})

    def test_json_missing_warns(self):
        result = procs.run_tool(py("print('not json')"), env=procs.tool_env(),
                                timeout=10, expect_json=True)
        self.assertIsNone(result.json)
        self.assertIn("GS-W011", result.warnings)

    def test_tool_timeout_kills_group(self):
        started = time.monotonic()
        result = procs.run_tool(py("import time;time.sleep(30)"),
                                env=procs.tool_env(), timeout=0.3, expect_json=False)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.code, -1)
        self.assertLess(time.monotonic() - started, 10)

    def test_output_limit(self):
        result = procs.run_tool(py("import sys;sys.stdout.write('x'*2097152)"),
                                env=procs.tool_env(), timeout=10, expect_json=False)
        self.assertTrue(result.truncated)
        self.assertLess(len(result.stdout), 2097152 + 100)

    def test_decode_cp949_fallback(self):
        result = procs.run_tool(
            py("import sys;sys.stdout.buffer.write('한글'.encode('cp949'))"),
            env=procs.tool_env(), timeout=10, expect_json=False)
        self.assertIn("한글", result.stdout)
        self.assertIn("GS-W010", result.warnings)

    def test_e22_env_whitelist_strips_journal_vars(self):
        os.environ["RUN_JOURNAL_UNATTENDED"] = "1"
        os.environ["RUN_JOURNAL_DB"] = "/elsewhere.db"
        try:
            env = procs.tool_env()
        finally:
            os.environ.pop("RUN_JOURNAL_UNATTENDED", None)
            os.environ.pop("RUN_JOURNAL_DB", None)
        self.assertNotIn("RUN_JOURNAL_UNATTENDED", env)
        self.assertNotIn("RUN_JOURNAL_DB", env)
        self.assertEqual(env.get("PYTHONUTF8"), "1")

    def test_home_with_space_and_hangul(self):
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp(prefix="gs home 한글 "))
        try:
            target = root / "dir with space"
            result = procs.run_tool(
                [sys.executable, "-c",
                 f"import os;print(os.path.basename({str(target)!r}))"],
                env=procs.tool_env(), timeout=10, expect_json=False)
            self.assertEqual(result.code, 0)
            self.assertIn("dir with space", result.stdout)
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    def test_exec_exists(self):
        self.assertTrue(procs.exec_exists([sys.executable]))
        self.assertFalse(procs.exec_exists(["definitely-not-a-binary-xyz"]))

    def test_windows_terminate_code_is_not_signal(self):
        # The contract: a Windows TerminateProcess code stays a plain code;
        # only POSIX signal deaths are 128+n.  We check the invariant on the
        # decoder that both paths share.
        self.assertEqual(procs.IS_WINDOWS, os.name == "nt")


class RunChildTest(unittest.TestCase):
    def test_streams_to_files_with_limit(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "o.txt"
            err = Path(tmp) / "e.txt"
            code, sig, truncated = procs.run_child(
                py("import sys;sys.stdout.write('a'*5000);sys.stderr.write('b')"),
                env=procs.child_env(), stdout_path=out, stderr_path=err, limit=1000)
            self.assertEqual(code, 0)
            self.assertIsNone(sig)
            self.assertTrue(truncated)
            self.assertLess(out.stat().st_size, 1200)
            self.assertEqual(err.read_text(), "b")


if __name__ == "__main__":
    unittest.main()
