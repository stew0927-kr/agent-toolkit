"""Style and dependency guards (T-STYLE-01~07)."""

from __future__ import annotations

import ast
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PACKAGE = os.path.join(ROOT, "py_codegraph")

ALLOWED = {
    "model": set(),
    "util": {"errors"},
    "errors": set(),
    "codes": set(),
    "db": {"errors", "util"},
    "scanner": {"model", "util"},
    "expr": set(),
    "signatures": {"expr", "model"},
    "refs": {"expr", "model", "util"},
    "imports": {"expr", "model"},
    "scopes": {"expr", "model", "signatures"},
    "walk": {"expr", "imports", "model", "refs", "scopes"},
    "extract": {"model", "scanner", "signatures", "util", "walk"},
    "modmap": set(),
    "symbol_helpers": {"modmap"},
    "symbols": {"modmap", "symbol_helpers"},
    "imports_resolve": set(),
    "resolve": {"imports_resolve", "model", "modmap", "symbols"},
    "indexer": {"db", "errors", "extract", "model", "resolve", "scanner", "util"},
    "fts": {"model", "util"},
    "cycles": {"imports_resolve"},
    "affected": {"errors", "imports_resolve", "util"},
    "status": {"codes", "cycles", "db", "errors", "scanner", "util"},
    "query": {"affected", "cycles", "db", "errors", "fts", "model", "status",
              "util"},
    "mcp": {"affected", "cycles", "db", "errors", "query"},
    "cli": {"affected", "codes", "cycles", "db", "errors", "indexer", "mcp",
            "query", "status", "util"},
    "__main__": {"cli"},
    "__init__": {"affected", "cycles", "query", "status"},
}


def python_files(folder: str):
    """Yield every .py file under a folder."""
    for current, _dirs, files in os.walk(folder):
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(current, name)


def relative_imports(path: str) -> list[str]:
    """Return the py_codegraph modules imported relatively by ``path``."""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.module:
                modules.append(node.module.split(".")[0])
            elif node.level and not node.module:
                for alias in node.names:
                    if not alias.name.startswith("__"):
                        modules.append(alias.name.split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("py_codegraph."):
                    modules.append(alias.name.split(".")[1])
    return modules


class TestStyle(unittest.TestCase):
    """T-STYLE-01~07: stdlib-only, no asserts, layering and size caps."""

    def test_no_assert_statements(self):
        """T-STYLE-01: ``assert`` never appears as a statement."""
        offenders = []
        for path in python_files(ROOT):
            if os.sep + "." in path:
                continue
            with open(path, encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    stripped = line.lstrip()
                    if stripped.startswith("assert ") or stripped == "assert\n":
                        offenders.append("%s:%d" % (path, number))
        self.assertEqual([], offenders)

    def test_import_direction(self):
        """T-STYLE-02: no reverse edge in the module graph."""
        violations = []
        for path in python_files(PACKAGE):
            module = os.path.basename(path)[:-3]
            allowed = ALLOWED.get(module, set())
            for target in relative_imports(path):
                if target == module or target in allowed:
                    continue
                if target == "__init__":
                    continue
                violations.append("%s -> %s" % (module, target))
        self.assertEqual([], violations)

    def test_module_size_and_print(self):
        """T-STYLE-03: ≤500 lines per module, print only in cli/util."""
        for path in python_files(PACKAGE):
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertLessEqual(len(text.splitlines()), 500,
                                 msg="too long: " + path)
            if os.path.basename(path) not in ("cli.py", "util.py"):
                self.assertNotIn("print(", text, msg="print in " + path)

    def test_stdlib_only(self):
        """T-STYLE-04: imports stay inside the standard library."""
        allowed = set(sys.stdlib_module_names) | {"py_codegraph"}
        for path in python_files(PACKAGE):
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], allowed,
                                      msg=path + ": " + alias.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    self.assertIn((node.module or "").split(".")[0], allowed,
                                  msg=path + ": " + str(node.module))

    def test_no_dangerous_calls(self):
        """T-STYLE-05: eval/exec/subprocess/socket/urllib are absent."""
        banned = {"eval", "exec"}
        for path in python_files(PACKAGE):
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, banned, msg=path)
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        self.assertNotIn(root, {"subprocess", "socket"},
                                         msg=path)
                if isinstance(node, ast.ImportFrom):
                    root = (node.module or "").split(".")[0]
                    self.assertNotIn(root, {"subprocess", "socket", "urllib"},
                                     msg=path)

    def test_docstrings_and_all(self):
        """T-STYLE-06: modules declare __all__, public functions are documented."""
        for path in python_files(PACKAGE):
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            tree = ast.parse(text)
            has_all = any(isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name)
                                  and target.id == "__all__"
                                  for target in node.targets)
                          for node in tree.body)
            self.assertTrue(has_all, msg="missing __all__: " + path)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name.startswith("_"):
                        continue
                    self.assertIsNotNone(ast.get_docstring(node),
                                         msg="%s:%s" % (path, node.name))

    def test_single_path_gate(self):
        """T-STYLE-07: backslash/separator handling lives only in util.py."""
        util_path = os.path.join(PACKAGE, "util.py")
        for path in python_files(PACKAGE):
            if path == util_path:
                continue
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("os.sep", text, msg=path)
            self.assertNotIn("replace('\\\\', '/')", text, msg=path)
            self.assertNotIn('replace("\\\\", "/")', text, msg=path)


if __name__ == "__main__":
    unittest.main()
