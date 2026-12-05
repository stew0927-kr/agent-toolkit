import unittest

from exec_critic import frameworks, model
from exec_critic.errors import ECError

import helpers


def bundle_for(framework, command, **over):
    data = helpers.make_bundle(framework=framework, test_command=command)
    data.update(over)
    return model.Bundle(data)


class PytestAdapterTest(unittest.TestCase):
    def test_rejects_forbidden_flags(self):
        for flag in ("-k", "--deselect", "--ignore", "-p", "--rootdir", "--junitxml"):
            bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py",
                                           flag, "expr"])
            with self.assertRaises(ECError):
                frameworks.pytest_fw.normalize(bundle)

    def test_rejects_shell_metacharacters(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py;rm -rf /"])
        with self.assertRaises(ECError):
            frameworks.pytest_fw.normalize(bundle)

    def test_accepts_path_and_ids(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest",
                                       "tests/test_orders.py::test_sum", "-q"])
        self.assertEqual(frameworks.pytest_fw.normalize(bundle),
                         ["tests/test_orders.py::test_sum"])

    def test_plan_wires_the_guard(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        plan = frameworks.pytest_fw.build_plan(bundle)
        argv = plan["argv"]
        self.assertIn("exec_critic_guard", argv)
        self.assertIn("--ec-report", argv)
        self.assertIn("--ec-nonce-fd", argv)
        self.assertIn("${RUN}/report.json", argv)
        self.assertEqual(argv[0:3], ["${PYTHON}", "-B", "-m"])
        self.assertIn("pytest", argv)

    def test_plan_carries_the_work_root_for_the_module_table(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        plan = frameworks.pytest_fw.build_plan(bundle)
        self.assertIn("--ec-work", plan["argv"])
        self.assertIn("${WORK}", plan["argv"])

    def test_plan_uses_the_handle_flag_when_asked(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        argv = frameworks.pytest_fw.build_plan(bundle, nonce="handle")["argv"]
        self.assertIn("--ec-nonce-handle", argv)
        self.assertNotIn("--ec-nonce-fd", argv)

    def test_collect_plan_never_writes_a_report(self):
        bundle = bundle_for("pytest", ["python", "-m", "pytest", "tests/test_x.py"])
        plan = frameworks.pytest_fw.collect_plan(bundle)
        self.assertNotIn("--ec-report", plan["argv"])
        self.assertIn("--collect-only", plan["argv"])

    def test_collect_ids_are_ownership_free(self):
        text = "tests/test_a.py::test_one\ntests/test_a.py::test_two\n\n2 tests collected\n"
        self.assertEqual(frameworks.pytest_fw.collect_ids(text),
                         ["tests/test_a.py::test_one", "tests/test_a.py::test_two"])


class UnittestAdapterTest(unittest.TestCase):
    def test_rejects_unknown_flags(self):
        bundle = bundle_for("unittest", ["python", "-m", "unittest", "--failfast"])
        with self.assertRaises(ECError):
            frameworks.unittest_fw.normalize(bundle)

    def test_plan_uses_runner_and_nonce(self):
        bundle = bundle_for("unittest", ["python", "-m", "unittest", "test_orders"])
        plan = frameworks.unittest_fw.build_plan(bundle)
        self.assertIn("${RUNNER}", plan["argv"])
        self.assertIn("${RUN}/report.json", plan["argv"])
        self.assertIn("--nonce-fd", plan["argv"])
        self.assertIn("${WORK}/src", plan["argv"])

    def test_plan_carries_the_work_root(self):
        bundle = bundle_for("unittest", ["python", "-m", "unittest", "test_orders"])
        plan = frameworks.unittest_fw.build_plan(bundle)
        self.assertIn("--work", plan["argv"])
        self.assertIn("${WORK}", plan["argv"])

    def test_discover_is_allowed(self):
        bundle = bundle_for("unittest", ["python", "-m", "unittest", "discover",
                                         "-s", "tests", "-p", "test*.py"])
        self.assertEqual(frameworks.unittest_fw.normalize(bundle)[0], "discover")


class JsonAdapterTest(unittest.TestCase):
    def test_plan_points_report_through_env(self):
        bundle = bundle_for("json", ["python", "scripts/run_checks.py"])
        plan = frameworks.json_fw.build_plan(bundle)
        self.assertEqual(plan["env"]["EXEC_CRITIC_REPORT_PATH"], "${RUN}/report.json")

    def test_rejects_missing_script(self):
        bundle = bundle_for("json", ["python", "-m", "pytest"])
        with self.assertRaises(ECError):
            frameworks.json_fw.normalize(bundle)


if __name__ == "__main__":
    unittest.main()
