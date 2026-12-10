"""서브프로세스: 마감·트리 종료·출력 상한·디코드(§6.6, E25)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from dev_gate import procs

CHILD = """
import os, sys, time
grand = os.fork() if hasattr(os, "fork") else None
if grand == 0:
    open(sys.argv[1], "a").write("%d\\n" % os.getpid())
    time.sleep(30)
    os._exit(0)
else:
    open(sys.argv[1], "a").write("%d\\n" % os.getpid())
    time.sleep(30)
"""


def _alive(pid: int) -> bool:
    """죽었는지 본다. 좀비(Z)는 이미 죽은 것으로 센다(부모 없는 좀비는 pid 1이 거둔다)."""
    stat = Path("/proc") / str(pid) / "stat"
    try:
        text = stat.read_text()
    except OSError:
        text = ""
    if text and ")" in text:
        state = text.split(")")[1].split()[0]
        return state != "Z"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@unittest.skipUnless(hasattr(os, "fork"), "POSIX 전용 프로세스 트리 검사")
class Deadline(unittest.TestCase):
    def test_e25_deadline_kills_tree(self):
        root = Path(tempfile.mkdtemp())
        script = root / "child.py"
        script.write_text(CHILD)
        pids_file = root / "pids.txt"
        started = time.monotonic()
        result = procs.run([sys.executable, str(script), str(pids_file)], timeout=1.5)
        duration = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertEqual(result.returncode, 124)
        self.assertLess(duration, 12, "마감 뒤에도 프로세스가 남아 있다")
        time.sleep(0.4)
        pids = [int(line) for line in pids_file.read_text().split() if line.strip()]
        self.assertGreaterEqual(len(pids), 1)
        orphans = [pid for pid in pids if _alive(pid)]
        self.assertEqual(orphans, [], "고아 프로세스가 남았다")
        print("orphans=0")

    def test_deadline_in_the_past_does_not_run(self):
        started = time.monotonic()
        result = procs.run([sys.executable, "-c", "print(1)"], deadline=started - 1)
        self.assertTrue(result.timed_out)
        self.assertFalse(result.started)


class Output(unittest.TestCase):
    def test_utf8_output(self):
        result = procs.run([sys.executable, "-c", "print('한글 출력')"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("한글", result.stdout)

    def test_missing_executable(self):
        result = procs.run(["definitely-not-a-real-binary-xyz"])
        self.assertEqual(result.returncode, 127)
        self.assertFalse(result.started)

    def test_nonzero_exit(self):
        result = procs.run([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(result.returncode, 7)
        self.assertFalse(result.ok)

    def test_tail(self):
        result = procs.run([sys.executable, "-c", "print('a');print('b')"])
        self.assertEqual(result.tail(1), "b")


class Decode(unittest.TestCase):
    def test_utf8(self):
        self.assertEqual(procs.decode_output("가".encode("utf-8")), "가")

    def test_cp949(self):
        self.assertEqual(procs.decode_output("가".encode("cp949")), "가")

    def test_garbage(self):
        self.assertTrue(procs.decode_output(b"\xff\xfe\x00bad"))


class Env(unittest.TestCase):
    def test_pythonpath_is_preserved(self):
        env = procs.child_env({"PYTHONPATH": "/guard", "PATH": "/bin"}, tool="x", pythonpath=["/tool"])
        self.assertIn("/tool", env["PYTHONPATH"])
        self.assertIn("/guard", env["PYTHONPATH"])
        self.assertEqual(env["DG_TOOL_NAME"], "x")

    def test_no_pythonpath_keeps_env(self):
        env = procs.child_env({"PATH": "/bin"}, tool=None)
        self.assertNotIn("PYTHONPATH", env)


if __name__ == "__main__":
    unittest.main()
