"""T144~T147 — static guarantees: no assert, no os.kill, stdlib only, one clock."""

from __future__ import annotations

import ast
import os
import re
import sys
import unittest

PACKAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "run_journal")


def _sources():
    for name in sorted(os.listdir(PACKAGE)):
        if name.endswith(".py"):
            path = os.path.join(PACKAGE, name)
            with open(path, encoding="utf-8") as handle:
                yield name, handle.read()


class StaticTests(unittest.TestCase):
    def test_t144_no_assert_and_no_os_kill(self) -> None:
        for name, text in _sources():
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    self.fail(f"assert statement in {name}:{node.lineno}")
            self.assertNotIn("os.kill", text, name)

    def test_t145_standard_library_only(self) -> None:
        allowed = set(sys.stdlib_module_names)
        for name, text in _sources():
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        self.assertTrue(root in allowed or root == "run_journal",
                                        f"{name} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    root = node.module.split(".")[0]
                    self.assertTrue(root in allowed or root == "run_journal",
                                    f"{name} imports from {node.module}")
        for name, text in _sources():
            for banned in ("fcntl", "msvcrt", "signal"):
                self.assertIsNone(re.search(r"\b%s\b" % banned, text),
                                  f"{name} uses {banned}")

    def test_t146_python_310_api_only(self) -> None:
        banned = ("tomllib", "datetime.UTC", "typing.Self", "except*", "RETURNING",
                  "ON CONFLICT")
        for name, text in _sources():
            for token in banned:
                self.assertNotIn(token, text, f"{name} uses {token}")

    def test_t147_clock_calls_live_only_in_clock_py(self) -> None:
        for name, text in _sources():
            if name == "clock.py":
                continue
            self.assertIsNone(re.search(r"time\.time\(|time\.monotonic\(", text),
                              f"{name} reads the clock directly")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
