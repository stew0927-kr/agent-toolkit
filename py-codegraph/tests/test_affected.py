"""Affected-set tests (T-AFF-01~12)."""

from __future__ import annotations

import unittest

import support


class TestAffected(unittest.TestCase):
    """T-AFF-01~12: reverse closure, classification and switches."""

    def test_file_target_reaches_importers(self):
        """T-AFF-01: direct and transitive importers are included."""
        files = {"core.py": "def f():\n    return 1\n",
                 "mid.py": "import core\n",
                 "top.py": "import mid\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "core.py", "--root", root,
                                       "--json"])
            payload = __import__("json").loads(result[1])
            names = {item["file"] for item in payload["sources"]}
            self.assertIn("mid.py", names)
            self.assertIn("top.py", names)

    def test_symbol_target_and_depth(self):
        """T-AFF-02: symbol target follows callers, depth limits the walk."""
        files = {"core.py": "def f():\n    return 1\n",
                 "mid.py": "from core import f\n\ndef g():\n    return f()\n",
                 "top.py": "from mid import g\n\ndef h():\n    return g()\n"}
        with support.project(files) as root:
            full = support.run_main(["affected", "core.f", "--root", root, "--json"])
            shallow = support.run_main(["affected", "core.f", "--root", root,
                                        "--depth", "1", "--json"])
            full_names = {item["file"] for item in
                          __import__("json").loads(full[1])["sources"]}
            shallow_names = {item["file"] for item in
                             __import__("json").loads(shallow[1])["sources"]}
            self.assertIn("mid.py", full_names)
            self.assertIn("top.py", full_names)
            self.assertIn("mid.py", shallow_names)
            self.assertNotIn("top.py", shallow_names)

    def test_test_classification(self):
        """T-AFF-03: tests/ and test_*.py land in the tests section."""
        files = {"core.py": "def f():\n    return 1\n",
                 "tests/test_core.py": "from core import f\n\ndef test_f():\n"
                                       "    return f()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "core.py", "--root", root,
                                       "--json"])
            payload = __import__("json").loads(result[1])
            self.assertEqual(["tests/test_core.py"],
                             [item["file"] for item in payload["tests"]])

    def test_cycle_terminates(self):
        """T-AFF-04: an importing cycle does not loop forever."""
        files = {"a.py": "import b\n", "b.py": "import a\n"}
        with support.project(files) as root:
            code, _out, _err = support.run_main(["affected", "a.py", "--root", root])
            self.assertEqual(0, code)

    def test_exact_only_filters_heuristic(self):
        """T-AFF-05: --exact-only drops heuristic/ambiguous edges."""
        files = {}
        for index in range(3):
            files["m%d.py" % index] = "def dup():\n    return 1\n"
        files["use.py"] = "def caller():\n    return dup()\n"
        with support.project(files) as root:
            with_all = support.run_main(["affected", "dup", "--root", root, "--json"])
            exact = support.run_main(["affected", "dup", "--root", root,
                                      "--exact-only", "--json"])
            names_all = {item["file"] for item in
                         __import__("json").loads(with_all[1])["sources"]}
            names_exact = {item["file"] for item in
                           __import__("json").loads(exact[1])["sources"]}
            self.assertIn("use.py", names_all)
            self.assertNotIn("use.py", names_exact)

    def test_explain_chain(self):
        """T-AFF-06: --explain records a reason chain per file."""
        files = {"core.py": "def f():\n    return 1\n",
                 "mid.py": "from core import f\n\ndef g():\n    return f()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "core.py", "--root", root,
                                       "--explain", "--json"])
            payload = __import__("json").loads(result[1])
            self.assertTrue(payload["sources"])
            self.assertIn("mid.py", payload["sources"][0]["reason"])

    def test_reexport_dependency(self):
        """T-AFF-07: a consumer importing through __init__ is included."""
        files = {"pkg/__init__.py": "from .core import Engine\n",
                 "pkg/core.py": "class Engine:\n    pass\n",
                 "use.py": "from pkg import Engine\n\ndef boot():\n"
                           "    return Engine()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "pkg/core.py", "--root", root,
                                       "--json"])
            names = {item["file"] for item in
                     __import__("json").loads(result[1])["sources"]}
            self.assertIn("use.py", names)

    def test_ambiguous_name_targets_all(self):
        """T-AFF-08: a bare ambiguous name targets every match."""
        files = {"a.py": "def dup():\n    return 1\n",
                 "b.py": "def dup():\n    return 2\n",
                 "use.py": "import a\nimport b\n\ndef f():\n    return a.dup()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "dup", "--root", root, "--json"])
            self.assertEqual(0, result[0])
            payload = __import__("json").loads(result[1])
            self.assertTrue(payload["ambiguous"])

    def test_missing_target(self):
        """T-AFF-09: unknown target → E_TARGET_NOT_FOUND exit 2."""
        with support.project({"a.py": "x = 1\n"}) as root:
            code, _out, err = support.run_main(["affected", "nope.py", "--root", root])
            self.assertEqual(2, code)
            self.assertIn("E_TARGET_NOT_FOUND", err)

    def test_require_dependents_exit(self):
        """--require-dependents exits 1 when nothing depends on the target."""
        with support.project({"a.py": "x = 1\n"}) as root:
            code, _out, _err = support.run_main(
                ["affected", "a.py", "--root", root, "--require-dependents"])
            self.assertEqual(1, code)

    def test_include_possible(self):
        """T-AFF-10: unresolved name matches go to possible only."""
        files = {"lib/impl.py": "def target():\n    return 1\n",
                 "app.py": "def f(target):\n    return target()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "lib/impl.py", "--root", root,
                                       "--include-possible", "--json"])
            payload = __import__("json").loads(result[1])
            names = {item["file"] for item in payload["possible"]}
            self.assertIn("app.py", names)

    def test_implicit_package_switch(self):
        """T-AFF-11: pkg/__init__ change includes submodules unless disabled."""
        files = {"pkg/__init__.py": "from .core import X\n",
                 "pkg/core.py": "class X:\n    pass\n",
                 "pkg/sub/use.py": "x = 1\n"}
        with support.project(files) as root:
            default = support.run_main(["affected", "pkg/__init__.py", "--root",
                                        root, "--json"])
            off = support.run_main(["affected", "pkg/__init__.py", "--root", root,
                                    "--no-implicit-package", "--json"])
            default_names = {item["file"] for item in
                             __import__("json").loads(default[1])["sources"]}
            off_names = {item["file"] for item in
                         __import__("json").loads(off[1])["sources"]}
            self.assertIn("pkg/sub/use.py", default_names)
            self.assertNotIn("pkg/sub/use.py", off_names)

    def test_registry_callback_path(self):
        """T-AFF-12: a registry literal callback brings its file into affected."""
        files = {"handlers.py": "def load_config(x):\n    return x\n",
                 "registry.py": "from handlers import load_config\n\n"
                                "HANDLERS = {'x': load_config}\n\n"
                                "def dispatch(key):\n    return HANDLERS[key]()\n"}
        with support.project(files) as root:
            result = support.run_main(["affected", "handlers.py", "--root", root,
                                       "--json"])
            names = {item["file"] for item in
                     __import__("json").loads(result[1])["sources"]}
            self.assertIn("registry.py", names)


if __name__ == "__main__":
    unittest.main()
