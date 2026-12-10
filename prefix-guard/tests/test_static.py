"""정적 계약 검사 (§15.2 test_static)."""
from __future__ import annotations

import ast
import pathlib
import unittest

PACKAGE = pathlib.Path(__file__).resolve().parents[1] / "prefix_guard"

WHITELIST = {
    "argparse", "codecs", "dataclasses", "datetime", "decimal", "difflib", "enum",
    "hashlib", "io", "json", "os", "pathlib", "re", "sys", "tempfile", "time",
    "types", "typing", "unicodedata", "zoneinfo", "collections", "itertools", "math",
    "statistics", "traceback", "textwrap", "contextlib", "signal", "shutil", "errno",
    "functools", "__future__",
}
FORBIDDEN_MODULES = {"zipfile", "tarfile", "socket", "subprocess", "ssl", "urllib", "http"}
PRINT_ALLOWED = {"cli.py", "selftest.py"}


def _modules():
    return sorted(PACKAGE.glob("*.py"))


def _imports(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:                     # 상대 import
                continue
            if node.module:
                names.add(node.module.split(".")[0])
    return names


class TestStatic(unittest.TestCase):
    def test_no_third_party_imports(self) -> None:
        for path in _modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for name in _imports(tree):
                if name == "prefix_guard":
                    continue
                self.assertIn(name, WHITELIST, "%s: %s" % (path.name, name))

    def test_stdlib_whitelist(self) -> None:
        self.assertIn("argparse", WHITELIST)
        self.assertIn("zoneinfo", WHITELIST)
        self.assertNotIn("zipfile", WHITELIST)
        self.assertEqual(FORBIDDEN_MODULES, {"zipfile", "tarfile", "socket", "subprocess",
                                             "ssl", "urllib", "http"})
        self.assertFalse(WHITELIST & FORBIDDEN_MODULES)

    def test_no_assert_statements(self) -> None:
        for path in _modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            asserts = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
            self.assertEqual(asserts, [], "%s에 assert가 있습니다" % path.name)

    def test_no_eval_exec(self) -> None:
        for path in _modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"eval", "exec", "compile"},
                                     "%s: %s" % (path.name, node.func.id))

    def test_no_subprocess(self) -> None:
        for path in _modules():
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("subprocess", source, path.name)
            self.assertNotIn("os.system", source, path.name)
            self.assertNotIn("os.popen", source, path.name)

    def test_no_network_modules(self) -> None:
        for path in _modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported = _imports(tree)
            self.assertFalse(imported & {"socket", "http", "urllib", "ssl"}, path.name)

    def test_no_print_in_library(self) -> None:
        for path in _modules():
            if path.name in PRINT_ALLOWED:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotEqual(node.func.id, "print", path.name)

    def test_no_float_money(self) -> None:
        for name in ("pricing.py", "loss.py"):
            source = (PACKAGE / name).read_text(encoding="utf-8")
            self.assertNotIn("float(", source, name)
        from prefix_guard import loss, pricing
        price = pricing.PriceTable.from_seed().resolve("claude-sonnet-4-6")
        estimate = loss.estimate_loss(lost_tokens=10, prev_prefix_tokens=100,
                                      observed_read=5, price=price)
        self.assertIsInstance(estimate.lost_nano, int)
        self.assertIsInstance(estimate.saved_nano, int)


if __name__ == "__main__":
    unittest.main()
