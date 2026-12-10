"""바뀐 파일 → 도구 단위(§4.2, E14·E16·E17·E18·E28)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests import support
from dev_gate import globs
from dev_gate.units import Change, split_units, test_modules_for


def make_repo(*tools):
    root = Path(tempfile.mkdtemp())
    for tool, package in tools:
        (root / tool / package).mkdir(parents=True, exist_ok=True)
        (root / tool / package / "__init__.py").write_text("")
        (root / tool / "tests").mkdir(parents=True, exist_ok=True)
        (root / tool / "tests" / "__init__.py").write_text("")
    return root


class Split(support.TempCase):
    def setUp(self):
        self.root = make_repo(("tool-a", "tool_a"), ("tool-b", "tool_b"))

    def test_two_tools_are_separate(self):
        changes = [Change("tool-a/tool_a/mod.py", "M"), Change("tool-b/tool_b/mod.py", "M")]
        units, roots = split_units(self.root, changes)
        self.assertEqual([u.tool for u in units], ["tool-a", "tool-b"])
        self.assertEqual(units[0].py_files, ["tool_a/mod.py"])
        self.assertEqual(roots, [])

    def test_root_files_recorded_only(self):
        changes = [Change(".github/workflows/ci.yml", "M"), Change("README.md", "M")]
        units, roots = split_units(self.root, changes)
        self.assertEqual(units, [])
        self.assertEqual(roots, [".github/workflows/ci.yml", "README.md"])

    def test_deleted_file_not_in_affected_input(self):
        changes = [Change("tool-a/tool_a/gone.py", "D")]
        units, _ = split_units(self.root, changes)
        self.assertEqual(units[0].py_files, [])
        self.assertEqual(units[0].deleted, ["tool_a/gone.py"])
        self.assertIn("tool-a/tool_a/gone.py", units[0].files)

    def test_non_python_change(self):
        changes = [Change("tool-a/README.md", "M")]
        units, _ = split_units(self.root, changes)
        self.assertEqual(units[0].nonpy, ["README.md"])
        self.assertFalse(units[0].has_python)

    def test_folder_without_package_is_root_file(self):
        changes = [Change("notes/random.txt", "M")]
        units, roots = split_units(self.root, changes)
        self.assertEqual(units, [])
        self.assertEqual(roots, ["notes/random.txt"])

    def test_exclude_drops_codegraph(self):
        changes = [Change("tool-a/.codegraph/codegraph.db", "A")]
        units, roots = split_units(self.root, changes, exclude=("**/.codegraph/**",))
        self.assertEqual(units, [])
        self.assertEqual(roots, [])

    def test_test_modules_for(self):
        (self.root / "tool-a" / "tests" / "test_one.py").write_text("")
        unit = split_units(self.root, [Change("tool-a/README.md", "M")])[0][0]
        self.assertEqual(test_modules_for(unit), ["tests.test_one"])


class Windows(unittest.TestCase):
    def test_e28_windows_paths(self):
        root = make_repo(("run-journal", "run_journal"))
        changes = [Change("run-journal\\tests\\test_x.py", "M")]
        units, _ = split_units(root, changes, casefold=True)
        self.assertEqual(units[0].tool, "run-journal")
        self.assertEqual(units[0].py_files, ["tests/test_x.py"])

    def test_case_insensitive_top_folder(self):
        root = make_repo(("run-journal", "run_journal"))
        changes = [Change("RUN-JOURNAL/run_journal/x.py", "M")]
        units, _ = split_units(root, changes, casefold=True)
        self.assertEqual([u.tool for u in units], ["run-journal"])


class Submodule(unittest.TestCase):
    def test_e17_deleted_renamed_submodule(self):
        root = make_repo(("tool-a", "tool_a"))
        changes = [
            Change("tool-a/tool_a/mod.py", "A"),
            Change("tool-a/tool_a/old.py", "D"),
            Change("vendor/lib", "M", old_mode="160000", new_mode="160000"),
        ]
        units, roots = split_units(root, changes)
        self.assertEqual([u.tool for u in units], ["tool-a"])
        self.assertIn("submodule:vendor/lib", roots)


class Shapes(unittest.TestCase):
    def test_e16_root_only_change(self):
        root = make_repo(("tool-a", "tool_a"))
        units, roots = split_units(root, [Change(".github/workflows/ci.yml", "M")])
        self.assertEqual(units, [])
        self.assertEqual(roots, [".github/workflows/ci.yml"])

    def test_e18_non_python_only(self):
        root = make_repo(("tool-a", "tool_a"))
        units, _ = split_units(root, [Change("tool-a/data.json", "M")])
        self.assertFalse(units[0].has_python)
        self.assertEqual(units[0].nonpy, ["data.json"])

    def test_e14_index_committed_blocks(self):
        paths = ["tool-a/.codegraph/codegraph.db", "tool-a/tool_a/mod.py"]
        self.assertTrue(globs.any_match(paths, ("**/.codegraph/**",)))

    def test_new_tool_folder_is_detected(self):
        root = make_repo(("tool-c", "tool_c"))
        units, _ = split_units(root, [Change("tool-c/tool_c/new.py", "A")])
        self.assertEqual(units[0].tool, "tool-c")
        self.assertEqual(units[0].package, "tool_c")

    def test_glob_matcher(self):
        self.assertTrue(globs.match("a/b/c.py", "**/*.py"))
        self.assertTrue(globs.match("c.py", "**/*.py"))
        self.assertTrue(globs.match("a/.codegraph/x.db", "**/.codegraph/**"))
        self.assertFalse(globs.match("a/x.db", "**/.codegraph/**"))
        self.assertTrue(globs.match("evals/x/y.json", "**/evals/**"))


if __name__ == "__main__":
    unittest.main()
