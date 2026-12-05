"""T148~T151 — portability: hash seeds, paths, consoles, launchers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PortabilityTests(unittest.TestCase):
    def test_t148_hash_is_independent_of_pythonhashseed(self) -> None:
        script = ("import sys; sys.path.insert(0, %r);"
                  "from run_journal.hashchain import event_hash, GENESIS;"
                  "print(event_hash(seq=1, ts=1.5, run_id='r', step_id='a',"
                  " generation=1, kind='note', from_state=None, to_state=None,"
                  " actor=None, detail_json='{\"a\":1,\"b\":2}',"
                  " prev_hash=GENESIS))" % ROOT)
        digests = set()
        for seed in ("0", "1", "2"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                 text=True, env=env, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            digests.add(out.stdout.strip())
        self.assertEqual(len(digests), 1)

    def test_t149_korean_space_and_long_paths(self) -> None:
        from run_journal.clock import ManualClock
        from run_journal.journal import Journal

        directory = tempfile.mkdtemp(prefix="한글 경로 ")
        try:
            path = os.path.join(directory, "저널 파일 " + "x" * 40 + ".db")
            journal = Journal(path, clock=ManualClock())
            try:
                journal.init()
                journal.start_run("korean-run", title="한글 제목", planned_steps=["send"])
                outcome = journal.claim_step("korean-run", "send", key="키-값", pure=True)
                self.assertEqual(outcome.exit_code, 0)
            finally:
                journal.close()
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_t150_cp949_console_does_not_crash(self) -> None:
        directory = tempfile.mkdtemp(prefix="rj-cp949-")
        try:
            path = os.path.join(directory, "journal.db")
            env = dict(os.environ, PYTHONIOENCODING="cp949")
            out = subprocess.run(
                [sys.executable, "-m", "run_journal", "--db", path, "start",
                 "--run", "r", "--steps", "a"],
                capture_output=True, text=True, env=env, cwd=ROOT, timeout=60,
                errors="replace")
            self.assertEqual(out.returncode, 0, out.stderr)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_t151_launchers_exist_and_run(self) -> None:
        sh = os.path.join(ROOT, "bin", "run-journal")
        cmd = os.path.join(ROOT, "bin", "run-journal.cmd")
        self.assertTrue(os.path.exists(sh))
        self.assertTrue(os.path.exists(cmd))
        with open(cmd, encoding="utf-8") as handle:
            self.assertIn("python", handle.read())
        if os.name == "posix":
            directory = tempfile.mkdtemp(prefix="rj-launch-")
            try:
                path = os.path.join(directory, "journal.db")
                out = subprocess.run([sh, "--db", path, "init"], capture_output=True,
                                     text=True, timeout=60, cwd=ROOT)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("schema v1", out.stdout)
            finally:
                shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
