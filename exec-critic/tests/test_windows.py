import os
import sys
import unittest

from exec_critic import frameworks, model, paths, sandbox
from exec_critic.errors import ECError

import helpers


def bundle_for(framework, command, **over):
    data = helpers.make_bundle(framework=framework, test_command=command)
    data.update(over)
    return model.Bundle(data)


def render(plan, extra=None):
    values = {"PYTHON": sys.executable, "WORK": "/work", "RUN": "/work/run",
              "SANDBOX": "/sandbox", "RUNNER": "/sandbox/runner/ec_unittest_runner.py",
              "NONCE_FD": "", "NONCE_HANDLE": ""}
    values.update(extra or {})
    return sandbox.render_plan(plan, values)


class PathTest(unittest.TestCase):
    """Platform-independent path rules (no Windows needed)."""

    def test_drive_paths_are_rejected(self):
        with self.assertRaises(ECError):
            paths.validate_relative("C:/Windows/system32")

    def test_backslashes_are_normalized(self):
        self.assertEqual(paths.validate_relative("tests\\test_a.py"), "tests/test_a.py")


class NonceWiringTest(unittest.TestCase):
    """The exec plan and the nonce delivery agree on one flag (§7.5, M-2)."""

    def test_nonce_mode_is_one_of_the_supported_modes(self):
        self.assertIn(sandbox.nonce_mode(), ("fd", "handle"))

    def test_pytest_plan_renders_a_nonce_value_in_both_modes(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        for mode, flag, token, value in (
                ("fd", "--ec-nonce-fd", "${NONCE_FD}", "17"),
                ("handle", "--ec-nonce-handle", "${NONCE_HANDLE}", "1234")):
            plan = frameworks.pytest_fw.build_plan(bundle, nonce=mode)
            self.assertIn(flag, plan["argv"])
            self.assertIn(token, plan["argv"])
            rendered = render(plan, {"NONCE_FD": "17", "NONCE_HANDLE": "1234"})
            argv = rendered["argv"]
            self.assertNotIn("", argv)
            self.assertEqual(argv[argv.index(flag) + 1], value)

    def test_unittest_plan_wires_the_handle_flag(self):
        bundle = bundle_for("unittest", ["python", "-m", "unittest", "test_orders"])
        plan = frameworks.unittest_fw.build_plan(bundle, nonce="handle")
        self.assertIn("--nonce-handle", plan["argv"])
        self.assertNotIn("--nonce-fd", plan["argv"])
        self.assertNotIn("", render(plan, {"NONCE_HANDLE": "99"})["argv"])

    def test_delivery_matches_the_plan_flag(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        for mode in sandbox.nonce_mode(), ("handle" if sandbox.nonce_mode() == "fd"
                                          else "fd"):
            plan = frameworks.pytest_fw.build_plan(bundle, nonce=mode)
            delivery = sandbox.nonce_delivery("abc123", mode)
            try:
                self.assertEqual(delivery["source"], plan["nonce"])
                flag = "--ec-nonce-fd" if mode == "fd" else "--ec-nonce-handle"
                self.assertEqual(delivery["argv"][0], flag)
                self.assertIn(flag, plan["argv"])
                self.assertTrue(delivery["handle"])
                self.assertTrue(delivery["pass_fds"])
            finally:
                sandbox.close_nonce(delivery)

    def test_default_delivery_follows_the_platform_mode(self):
        delivery = sandbox.nonce_delivery("abc123")
        try:
            self.assertEqual(delivery["source"], sandbox.nonce_mode())
        finally:
            sandbox.close_nonce(delivery)


@unittest.skipUnless(sys.platform == "win32", "Windows-specific behaviour")
class WindowsTest(unittest.TestCase):
    def test_taskkill_helper_exists(self):
        from exec_critic import proc

        source = open(proc.__file__, "r", encoding="utf-8").read()
        self.assertIn("taskkill", source)

    def test_handle_mode_is_the_default(self):
        self.assertEqual(sandbox.nonce_mode(), "handle")


if __name__ == "__main__":
    unittest.main()
