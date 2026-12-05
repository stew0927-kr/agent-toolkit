"""Cycle detection tests (T-CYC-01~09)."""

from __future__ import annotations

import unittest

import support
from py_codegraph.cycles import _tarjan, find_cycles, format_text
from py_codegraph.indexer import init_index


class TestCycles(unittest.TestCase):
    """T-CYC-01~09: SCCs, classification and iteration."""

    def test_two_module_cycle(self):
        """T-CYC-01: two modules form one SCC with line numbers."""
        files = {"a.py": "import b\n", "b.py": "import a\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["total"])
            self.assertEqual(2, report["cycles"][0]["size"])
            self.assertTrue(all(item["line"] >= 1
                                for item in report["cycles"][0]["path"]))

    def test_three_module_cycle_and_self_import(self):
        """T-CYC-02: 3-module SCC, self import only in self_imports."""
        files = {"a.py": "import b\n", "b.py": "import c\n",
                 "c.py": "import a\n", "s.py": "import s\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["total"])
            self.assertEqual(3, report["cycles"][0]["size"])
            self.assertEqual(["s.py"], [item["file"] for item in report["self_imports"]])

    def test_acyclic_is_clean(self):
        """T-CYC-03: no cycles → empty report."""
        with support.project({"a.py": "import b\n", "b.py": "x = 1\n"}) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual([], report["cycles"])
            self.assertEqual(0, report["total"])

    def test_type_checking_excluded_by_default(self):
        """T-CYC-04: TYPE_CHECKING cycles need --include-type-checking."""
        files = {
            "a.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
                    "    import b\n",
            "b.py": "import a\n",
        }
        with support.project(files) as root:
            con = support.connect(root)
            try:
                default = find_cycles(con)
                included = find_cycles(con, include_type_checking=True)
            finally:
                con.close()
            self.assertEqual(0, default["total"])
            self.assertEqual(1, included["total"])

    def test_package_init_classification(self):
        """T-CYC-05: intra-package cycle is classified package_init."""
        files = {"pkg/__init__.py": "from .core import X\n",
                 "pkg/core.py": "from pkg import X\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["counts"]["package_init"])
            self.assertEqual(0, report["counts"]["hard"])

    def test_iterative_tarjan_handles_long_chain(self):
        """T-CYC-06: a 3,000-node chain does not recurse."""
        vertices = list(range(3000))
        adjacency = {node: [node + 1] for node in vertices[:-1]}
        components = _tarjan(vertices, adjacency)
        self.assertEqual([], components)

    def test_deterministic_output(self):
        """T-CYC-07: two runs produce identical text and ids."""
        files = {"a.py": "import b\n", "b.py": "import a\n",
                 "c.py": "import d\n", "d.py": "import c\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                first = find_cycles(con)
                second = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(format_text(first), format_text(second))
            self.assertEqual([item["id"] for item in first["cycles"]],
                             [item["id"] for item in second["cycles"]])

    def test_max_report_truncates(self):
        """T-CYC-08: cycles beyond max_report are counted only."""
        files = {}
        for index in range(3):
            files["a%d.py" % index] = "import b%d\n" % index
            files["b%d.py" % index] = "import a%d\n" % index
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con, max_report=1)
            finally:
                con.close()
            self.assertTrue(report["truncated"])
            self.assertEqual(1, len(report["cycles"]))
            self.assertEqual(3, report["total"])

    def test_try_import_cycle_is_found(self):
        """T-CYC-09: is_optional imports still count as runtime edges."""
        files = {"a.py": "try:\n    import b\nexcept ImportError:\n    b = None\n",
                 "b.py": "import a\n"}
        with support.project(files) as root:
            con = support.connect(root)
            try:
                report = find_cycles(con)
            finally:
                con.close()
            self.assertEqual(1, report["total"])

    def test_cli_exit_codes(self):
        """cycles exits 1 on findings, 0 when clean, honours --ignore-package-init."""
        files = {"pkg/__init__.py": "from .core import X\n",
                 "pkg/core.py": "from pkg import X\n"}
        with support.project(files) as root:
            code, _out, _err = support.run_main(["cycles", "--root", root])
            self.assertEqual(1, code)
            code2, _out2, _err2 = support.run_main(
                ["cycles", "--root", root, "--ignore-package-init"])
            self.assertEqual(0, code2)
            init_index(root)
        with support.project({"a.py": "x = 1\n"}) as root:
            code, _out, _err = support.run_main(["cycles", "--root", root])
            self.assertEqual(0, code)


if __name__ == "__main__":
    unittest.main()
