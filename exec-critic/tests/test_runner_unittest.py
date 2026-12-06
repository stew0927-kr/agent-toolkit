import json
import os
import subprocess
import sys
import unittest

from exec_critic import canon

import helpers

RUNNER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "exec_critic", "runner", "ec_unittest_runner.py")


def _nonce_transport(nonce, use_fd):
    """비밀 nonce를 자식에게 넘기는 명령 인자와 subprocess 옵션을 만든다.

    POSIX는 상속 파이프 디스크립터를 `--nonce-fd`로, Windows는 상속 가능한
    핸들을 `--nonce-handle`로 넘긴다(subprocess가 Windows에서 pass_fds를
    지원하지 않으므로 close_fds=False로 상속시킨다).
    """
    if not use_fd:
        return ["--nonce-path", nonce], (), {}, ()
    read_fd, write_fd = os.pipe()
    os.write(write_fd, nonce.encode("ascii"))
    os.close(write_fd)
    if os.name == "posix":
        return ["--nonce-fd", str(read_fd)], (read_fd,), {}, (read_fd,)
    import msvcrt

    os.set_inheritable(read_fd, True)
    handle = msvcrt.get_osfhandle(read_fd)
    return ["--nonce-handle", str(handle)], (), {"close_fds": False}, (read_fd,)


def run_runner(work, targets, report_path, nonce="abc123", use_fd=False, extra_path=()):
    argv = [sys.executable, "-B", RUNNER, "--report", report_path]
    nonce_argv, pass_fds, options, inherited = _nonce_transport(nonce, use_fd)
    argv += nonce_argv
    for entry in extra_path:
        argv += ["--path", entry]
    argv += ["--"] + list(targets)
    try:
        result = subprocess.run(argv, cwd=work, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, pass_fds=pass_fds,
                                **options)
    finally:
        for fd in inherited:
            try:
                os.close(fd)
            except OSError:
                pass
    result.args = argv
    return result


class RunnerTest(helpers.RepoTestCase):
    def work(self, files):
        root = self.temp_dir("ec-runner-")
        for rel, text in files.items():
            helpers.write(root, rel, text)
        return root

    def read(self, path):
        with open(path, "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))

    def test_failed_test_is_a_collection_error(self):
        work = self.work({"test_ok.py": "def test_x():\n    pass\n"})
        report_path = os.path.join(work, "report.json")
        result = run_runner(work, ["missing_module.TestX.test_y"], report_path,
                            extra_path=[work])
        self.assertEqual(result.returncode, 1)
        payload = self.read(report_path)
        self.assertTrue(payload["collection_errors"])
        self.assertEqual(payload["nonce"], "abc123")

    def test_zero_tests(self):
        work = self.work({"test_empty.py": "VALUE = 1\n"})
        report_path = os.path.join(work, "report.json")
        run_runner(work, ["test_empty"], report_path, extra_path=[work])
        payload = self.read(report_path)
        self.assertEqual(payload["summary"]["collected"], 0)
        self.assertEqual(payload["tests"], [])

    def test_failure_and_error_are_distinguished(self):
        work = self.work({"test_mix.py": (
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_fail(self):\n"
            "        self.assertEqual(1, 2)\n\n"
            "    def test_name(self):\n"
            "        return undefined_name\n")})
        report_path = os.path.join(work, "report.json")
        run_runner(work, ["test_mix"], report_path, extra_path=[work])
        payload = self.read(report_path)
        outcomes = {test["id"]: test for test in payload["tests"]}
        self.assertEqual(outcomes["test_mix.T.test_fail"]["outcome"], "failed")
        self.assertEqual(outcomes["test_mix.T.test_fail"]["exc_type"], "AssertionError")
        self.assertEqual(outcomes["test_mix.T.test_name"]["outcome"], "errored")
        self.assertEqual(outcomes["test_mix.T.test_name"]["exc_type"], "NameError")
        frames = outcomes["test_mix.T.test_name"]["frames"]
        self.assertTrue(frames)
        self.assertEqual(frames[-1]["file"], "test_mix.py")

    def test_fixture_phase_detected(self):
        work = self.work({"test_fix.py": (
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def setUp(self):\n"
            "        raise RuntimeError('boom')\n\n"
            "    def test_x(self):\n"
            "        pass\n")})
        report_path = os.path.join(work, "report.json")
        run_runner(work, ["test_fix"], report_path, extra_path=[work])
        payload = self.read(report_path)
        self.assertEqual(payload["tests"][0]["phase"], "fixture")

    def test_nonce_from_inherited_descriptor(self):
        work = self.work({"test_ok.py": (
            "import unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        pass\n")})
        report_path = os.path.join(work, "report.json")
        run_runner(work, ["test_ok"], report_path, nonce="fdnonce", use_fd=True,
                   extra_path=[work])
        payload = self.read(report_path)
        self.assertEqual(payload["nonce"], "fdnonce")
        self.assertEqual(payload["nonce_source"], "fd" if os.name == "posix" else "handle")

    def test_os_exit_writes_no_report(self):
        work = self.work({"test_die.py": (
            "import os\nimport unittest\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        os._exit(0)\n")})
        report_path = os.path.join(work, "report.json")
        result = run_runner(work, ["test_die"], report_path, extra_path=[work])
        self.assertEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(report_path))


if __name__ == "__main__":
    unittest.main()
