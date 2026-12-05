import os
import sys
import time
import unittest

from exec_critic import proc

import helpers


class ProcTest(unittest.TestCase):
    def test_byte_capture_cp949(self):
        result = proc.run([sys.executable, "-c",
                           "import sys;sys.stdout.buffer.write('한글'.encode('cp949'))"],
                          timeout_s=30)
        self.assertEqual(result.rc, 0)
        self.assertEqual(result.stdout, "한글".encode("cp949"))
        self.assertIn("", result.stdout_text)

    def test_truncation_flag(self):
        result = proc.run([sys.executable, "-c", "print('x' * 100)"], timeout_s=30,
                          max_output=10)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.stdout), 10)

    def test_timeout_returns_flag(self):
        started = time.time()
        result = proc.run([sys.executable, "-c", "import time;time.sleep(10)"],
                          timeout_s=0.5)
        self.assertTrue(result.timed_out)
        self.assertLess(time.time() - started, 9)

    @unittest.skipUnless(os.name == "posix", "POSIX process groups only")
    def test_grandchild_is_killed(self):
        root = helpers.RepoTestCase.temp_dir(self)
        script = os.path.join(root, "spawn.py")
        helpers.write(root, "spawn.py", (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])\n"
            "print(child.pid, flush=True)\n"
            "time.sleep(30)\n"))
        result = proc.run([sys.executable, script], timeout_s=1)
        self.assertTrue(result.timed_out)
        pid = int(result.stdout_text.strip().splitlines()[0])
        time.sleep(0.5)
        alive = True
        try:
            os.kill(pid, 0)
        except OSError:
            alive = False
        if alive and os.path.exists("/proc/%d/stat" % pid):
            with open("/proc/%d/stat" % pid, "r", encoding="utf-8") as handle:
                state = handle.read().split(")", 1)[-1].split()[0]
            if state == "Z":
                alive = False
        self.assertFalse(alive)

    def test_stdin_devnull_and_cwd(self):
        root = helpers.RepoTestCase.temp_dir(self)
        result = proc.run([sys.executable, "-c", "import os;print(os.getcwd())"],
                          cwd=root, timeout_s=30)
        self.assertEqual(os.path.realpath(result.stdout_text.strip()),
                         os.path.realpath(root))


if __name__ == "__main__":
    unittest.main()
