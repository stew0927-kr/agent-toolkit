"""격리 안 테스트 계획·실행(§6.5, E22·E28)."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

from tests import support
from dev_gate import testrun
from dev_gate.bundle import BundleInfo
from dev_gate.units import Change, split_units


def make_unit_tree(*, with_tests=True):
    root = Path(tempfile.mkdtemp())
    (root / "tool-a" / "tool_a").mkdir(parents=True)
    (root / "tool-a" / "tool_a" / "__init__.py").write_text("")
    (root / "tool-a" / "tool_a" / "mod.py").write_text("def value():\n    return 1\n")
    (root / "tool-a" / "tests").mkdir()
    (root / "tool-a" / "tests" / "__init__.py").write_text("")
    if with_tests:
        (root / "tool-a" / "tests" / "test_a.py").write_text(
            "import unittest\n\n\nclass TestA(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n")
        (root / "tool-a" / "tests" / "test_b.py").write_text(
            "import unittest\n\n\nclass TestB(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n")
    return root


def unit_of(root):
    units, _ = split_units(root, [Change("tool-a/tool_a/mod.py", "M")])
    return units[0]


class Plan(support.TempCase):
    def setUp(self):
        self.root = make_unit_tree()
        self.unit = unit_of(self.root)
        (self.unit.root / "tests" / "test_a.py").write_text(
            "import unittest\n\n\nclass TestA(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n")

    def test_bundle_ids_and_p2p(self):
        info = BundleInfo(issue="S-1", attempt="S-1-a1", path="bundles/S-1.json",
                          frozen_copy=None, base_commit="x",
                          test_ids=("tests.test_a.TestA.test_ok",),
                          p2p=("tests.test_b.TestB.test_ok",),
                          frozen_paths=("tool-a/tests/test_a.py",),
                          target_paths=("tool-a/tool_a/mod.py",))
        plan = testrun.build_plan([self.unit], bundle=info, affected={})
        self.assertEqual(plan, [("tool-a", ["tests.test_a.TestA.test_ok",
                                            "tests.test_b.TestB.test_ok"])])

    def test_affected_module_is_deduped(self):
        info = BundleInfo(issue="S-1", attempt=None, path="bundles/S-1.json",
                          frozen_copy=None, base_commit="x",
                          test_ids=("tests.test_a.TestA.test_ok",),
                          frozen_paths=("tool-a/tests/test_a.py",),
                          target_paths=("tool-a/tool_a/mod.py",))
        plan = testrun.build_plan([self.unit], bundle=info,
                                  affected={"tool-a": ["tests.test_a", "tests.test_b"]})
        self.assertEqual(plan[0][1], ["tests.test_a.TestA.test_ok", "tests.test_b"])

    def test_missing_module_is_dropped(self):
        plan = testrun.build_plan([self.unit], affected={"tool-a": ["tests.test_missing"]})
        self.assertEqual(plan, [])

    def test_stale_unit_runs_all(self):
        plan = testrun.build_plan([self.unit], stale={"tool-a": True})
        self.assertEqual(plan, [("tool-a", None)])

    def test_nonpy_change_runs_all(self):
        units, _ = split_units(self.root, [Change("tool-a/README.md", "M")])
        plan = testrun.build_plan(units, nonpy_all=True)
        self.assertEqual(plan, [("tool-a", None)])
        plan = testrun.build_plan(units, nonpy_all=False)
        self.assertEqual(plan, [])

    def test_empty_plan_has_no_command(self):
        self.assertIsNone(testrun.plan_command([]))

    def test_e28_command_has_no_spaces(self):
        info = BundleInfo(issue="S-1", attempt=None, path="bundles/S-1.json",
                          frozen_copy=None, base_commit="x",
                          test_ids=("tests.test_a.TestA.test_ok",),
                          frozen_paths=("tool-a/tests/test_a.py",),
                          target_paths=("tool-a/tool_a/mod.py",))
        plan = testrun.build_plan([self.unit], bundle=info, affected={})
        command = testrun.plan_command(plan, python="python")
        self.assertIsNotNone(command)
        self.assertNotIn("  ", command)
        self.assertEqual(command.count('"'), 0)
        self.assertTrue(command.startswith("python dev-gate/run_tests.py --unit tool-a="))

    def test_parse_unit_specs(self):
        specs = testrun.parse_unit_specs(["--unit", "a=tests.x,tests.y", "--unit", "c=ALL"])
        self.assertEqual(specs, [("a", ["tests.x", "tests.y"]), ("c", None)])
        self.assertEqual(testrun.parse_unit_specs([]), [])


class Run(support.TempCase):
    def test_runs_tests_and_reports_summary(self):
        root = make_unit_tree()
        buffer = io.StringIO()
        code = testrun.run_plan([("tool-a", ["tests.test_a"])], root=root,
                                python=sys.executable, stream=buffer)
        text = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Ran 1 tests in", text)
        self.assertIn("OK", text)

    def test_e22_zero_tests_not_pass(self):
        root = make_unit_tree()
        # 존재하지만 테스트가 하나도 없는 모듈 → "Ran 0 tests". 0개를 통과로 보지 않는다.
        (root / "tool-a" / "tests" / "test_empty.py").write_text("import unittest\n")
        buffer = io.StringIO()
        code = testrun.run_plan([("tool-a", ["tests.test_empty"])], root=root,
                                python=sys.executable, stream=buffer)
        text = buffer.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("Ran 0 tests in", text)
        self.assertIn("FAILED", text)

    def test_failure_is_aggregated(self):
        root = make_unit_tree()
        (root / "tool-a" / "tests" / "test_bad.py").write_text(
            "import unittest\n\n\nclass Bad(unittest.TestCase):\n"
            "    def test_bad(self):\n        self.assertEqual(1, 2)\n")
        buffer = io.StringIO()
        code = testrun.run_plan([("tool-a", ["tests.test_bad"])], root=root,
                                python=sys.executable, stream=buffer)
        text = buffer.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("failures=1", text)

    def test_missing_unit_is_not_silent(self):
        root = make_unit_tree()
        buffer = io.StringIO()
        code = testrun.run_plan([("missing-tool", ["tests.test_a"])], root=root,
                                python=sys.executable, stream=buffer)
        self.assertEqual(code, 1)
        self.assertIn("Ran 0 tests in", buffer.getvalue())

    def test_pythonpath_is_preserved(self):
        root = make_unit_tree()
        (root / "tool-a" / "tests" / "test_env.py").write_text(
            "import os, unittest\n\n\nclass Env(unittest.TestCase):\n"
            "    def test_guard(self):\n"
            "        self.assertIn('/guard-marker', os.environ.get('PYTHONPATH', ''))\n")
        import os

        saved = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = "/guard-marker"
        try:
            buffer = io.StringIO()
            code = testrun.run_plan([("tool-a", ["tests.test_env"])], root=root,
                                    python=sys.executable, stream=buffer)
        finally:
            if saved is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = saved
        self.assertEqual(code, 0, buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
