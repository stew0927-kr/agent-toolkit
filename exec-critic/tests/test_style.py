import ast
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.join(ROOT, "exec_critic")
STDLIB = set(sys.stdlib_module_names) | {"__future__"}


def python_files(root):
    for current, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(current, name)


class StyleTest(unittest.TestCase):
    def test_no_assert_statements(self):
        offenders = []
        for path in python_files(PACKAGE):
            with open(path, "r", encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    offenders.append((path, node.lineno))
        self.assertEqual(offenders, [])

    def test_only_standard_library_imports(self):
        offenders = []
        for path in python_files(PACKAGE):
            with open(path, "r", encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    names = [(node.module or "").split(".")[0]]
                for name in names:
                    if name and name not in STDLIB and name != "exec_critic":
                        offenders.append((path, name))
        self.assertEqual(offenders, [])

    def test_no_shell_true(self):
        offenders = []
        for path in python_files(PACKAGE):
            with open(path, "r", encoding="utf-8") as handle:
                source = handle.read()
            if "shell=True" in source:
                offenders.append(path)
        self.assertEqual(offenders, [])

    def test_runner_removes_own_directory_from_sys_path(self):
        path = os.path.join(PACKAGE, "runner", "ec_unittest_runner.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("sys.dont_write_bytecode = True", source)
        self.assertIn("sys.path[:]", source)


if __name__ == "__main__":
    unittest.main()
