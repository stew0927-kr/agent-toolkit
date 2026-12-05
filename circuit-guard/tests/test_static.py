"""T96, T97, T110, T116, T117 — 정적 검사(stdlib 전용·assert 금지·시계 단일 경로)."""

from __future__ import annotations

import ast
import os
import sys
import unittest

from tests.helpers import ROOT

PACKAGE = os.path.join(ROOT, "circuit_guard")


def package_files() -> list[str]:
    files = []
    for base, _dirs, names in os.walk(PACKAGE):
        for name in names:
            if name.endswith(".py"):
                files.append(os.path.join(base, name))
    return sorted(files)


def parse(path: str) -> ast.Module:
    with open(path, encoding="utf-8") as handle:
        return ast.parse(handle.read(), filename=path)


class StaticScanTests(unittest.TestCase):
    def test_t96_no_assert_and_stdlib_only(self) -> None:
        offenders: list[str] = []
        imports: set[str] = set()
        for path in package_files():
            tree = parse(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    offenders.append(f"{os.path.relpath(path, ROOT)}:{node.lineno}")
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imports.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    if node.module:
                        imports.add(node.module.split(".")[0])
        self.assertEqual(offenders, [], f"assert 문 발견: {offenders}")
        external = {name for name in imports
                    if name not in sys.stdlib_module_names and name != "circuit_guard"}
        self.assertEqual(external, set(), f"stdlib 외 import: {external}")

    def test_t97_time_calls_only_in_clock_module(self) -> None:
        offenders: list[str] = []
        for path in package_files():
            if os.path.basename(path) == "clock.py":
                continue
            tree = parse(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    owner = node.func.value
                    if isinstance(owner, ast.Name) and owner.id == "time" and \
                            node.func.attr in ("time", "monotonic", "perf_counter"):
                        if os.path.basename(path) == "bench.py":
                            continue   # bench는 측정 도구(판정 경로 아님)
                        offenders.append(f"{os.path.relpath(path, ROOT)}:{node.lineno}"
                                         f" time.{node.func.attr}")
        self.assertEqual(offenders, [])

    def test_t110_no_sql_now_functions(self) -> None:
        offenders = []
        for path in package_files():
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            for needle in ("strftime", "julianday", "datetime('now')"):
                if needle in text:
                    offenders.append(f"{os.path.relpath(path, ROOT)}: {needle}")
        self.assertEqual(offenders, [])

    def test_t116_no_file_locks_or_alarms(self) -> None:
        offenders = []
        for path in package_files():
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            for needle in ("import fcntl", "import msvcrt", "signal.alarm", "SIGALRM"):
                if needle in text:
                    offenders.append(f"{os.path.relpath(path, ROOT)}: {needle}")
        self.assertEqual(offenders, [])

    def test_t117_no_python311_plus_api(self) -> None:
        offenders = []
        for path in package_files():
            tree = parse(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in ("tomllib",):
                            offenders.append(f"{path}: {alias.name}")
                if isinstance(node, ast.Attribute) and node.attr == "UTC":
                    offenders.append(f"{path}: datetime.UTC")
                if isinstance(node, ast.Name) and node.id == "Self":
                    offenders.append(f"{path}: Self")
                if hasattr(ast, "TryStar") and isinstance(node, getattr(ast, "TryStar")):
                    offenders.append(f"{path}: except*")
        self.assertEqual(offenders, [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
