"""Import and symbol resolution tests (T-IMP-01~18, T-RES-01~23)."""

from __future__ import annotations

import unittest

import support
from py_codegraph.extract import extract_file


def extract(text: str, relpath: str = "m.py", module: str = "m",
            package: str = "", is_package: bool = False):
    """Extract a snippet with defaults."""
    return extract_file(relpath, text.encode("utf-8"), module, package,
                        is_package, False)


class TestImportExtraction(unittest.TestCase):
    """T-IMP-01: the eleven-row table of PLAN §6.3."""

    def test_import_table(self):
        """Form/kinds/levels/names for every import syntax."""
        text = '''
import a.b
import a.b as c
import a, b
from a.b import x, y as z
from . import w
from .foo import bar
from ..pkg import q
from a.b import *
'''
        result = extract(text)
        rows = [(i.kind, i.level, i.module, i.names) for i in result.imports
                if not i.is_implicit]
        self.assertIn(("import", 0, "a.b", '[["a.b",null]]'), rows)
        self.assertIn(("import", 0, "a.b", '[["a.b","c"]]'), rows)
        self.assertIn(("import", 0, "a", '[["a",null]]'), rows)
        self.assertIn(("from", 0, "a.b", '[["x",null],["y","z"]]'), rows)
        self.assertIn(("from", 1, "", '[["w",null]]'), rows)
        self.assertIn(("from", 1, "foo", '[["bar",null]]'), rows)
        self.assertIn(("from", 2, "pkg", '[["q",null]]'), rows)
        self.assertIn(("star", 0, "a.b", '[["*",null]]'), rows)
        bindings = {(b.name, b.kind) for b in result.bindings}
        self.assertIn(("a", "import_module"), bindings)
        self.assertIn(("c", "import_module"), bindings)
        self.assertIn(("z", "import_symbol"), bindings)
        self.assertIn(("*", "star"), bindings)


class TestImportResolution(unittest.TestCase):
    """T-IMP-02~18: module/package/namespace targets and guards."""

    def test_from_dot_import_prefers_submodule(self):
        """T-IMP-02: submodule first, then __init__ binding."""
        files = {
            "p/__init__.py": "from .core import Thing\n",
            "p/core.py": "class Thing:\n    pass\n",
            "p/use.py": "from . import core\n\ndef go():\n    return core.Thing()\n",
            "p/use2.py": "from . import Thing\n\ndef go2():\n    return Thing()\n",
        }
        with support.project(files) as root:
            rows = support.imports(root)
            use = [r for r in rows if r["relpath"] == "p/use.py"
                   and r["module"] == ""][0]
            self.assertEqual("module", use["resolution"])
            use2 = [r for r in rows if r["relpath"] == "p/use2.py"
                    and r["module"] == ""][0]
            self.assertEqual("package", use2["resolution"])
            self.assertTrue([e for e in support.edges(root)
                             if e[1] == "go2" and e[3] == "Thing"])

    def test_relative_two_level_anchor(self):
        """T-IMP-03: ``from ..pkg import x`` climbs one package."""
        files = {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/mod.py": "from ..pkg import helper\n\ndef f():\n"
                              "    return helper()\n",
            "pkg/pkg.py": "def helper():\n    return 1\n",
        }
        with support.project(files) as root:
            rows = [r for r in support.imports(root)
                    if r["relpath"] == "pkg/sub/mod.py" and r["level"] == 2]
            self.assertEqual("pkg.pkg", rows[0]["resolved_module"])

    def test_relative_beyond_root(self):
        """T-IMP-04: climbing too far is R_RELATIVE_BEYOND_ROOT."""
        files = {
            "pkg/__init__.py": "",
            "pkg/mod.py": "from ...far import x\n",
        }
        with support.project(files) as root:
            rows = [r for r in support.imports(root) if r["relpath"] == "pkg/mod.py"
                    and r["level"] == 3]
            self.assertEqual("R_RELATIVE_BEYOND_ROOT", rows[0]["unresolved_code"])
            self.assertEqual("unresolved", rows[0]["resolution"])

    def test_reexport_two_hops(self):
        """T-IMP-05: A→B→definition resolves exact with hops=2."""
        files = {
            "a/__init__.py": "from .b import Engine\n",
            "a/b.py": "from .core import Engine\n",
            "a/core.py": "class Engine:\n    pass\n",
            "use.py": "from a import Engine\n\ndef f():\n    return Engine()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual("Engine", found[0][3])
            self.assertEqual("exact", found[0][5])
            self.assertEqual("reexport", found[0][6])

    def test_reexport_loop(self):
        """T-IMP-06: A→B→A stops with R_REEXPORT_LOOP, no hang."""
        files = {
            "a/__init__.py": "from .b import Thing\n",
            "a/b.py": "from a import Thing\n",
            "use.py": "from a import Thing\n\ndef f():\n    return Thing()\n",
        }
        with support.project(files) as root:
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_REEXPORT_LOOP", codes)
            self.assertEqual([], [e for e in support.edges(root) if e[1] == "f"])

    def test_star_import_public_only(self):
        """T-IMP-07: star import binds public names, not underscore ones."""
        files = {
            "lib.py": "def pub():\n    return 1\n\ndef _priv():\n    return 2\n",
            "use.py": "from lib import *\n\ndef f():\n    return pub()\n\n"
                      "def g():\n    return _priv()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual("pub", found[0][3])
            self.assertEqual("inferred", found[0][5])
            self.assertEqual("star", found[0][6])
            self.assertEqual([], [e for e in support.edges(root) if e[1] == "g"])

    def test_type_checking_propagates_to_bindings(self):
        """T-IMP-08: guard flag reaches imports and bindings."""
        files = {
            "t.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
                    "    from x import Y\n",
            "x.py": "class Y:\n    pass\n",
        }
        with support.project(files) as root:
            row = [r for r in support.imports(root) if r["module"] == "x"][0]
            self.assertEqual(1, row["is_type_checking"])
            bindings = support.table_rows(
                root, "SELECT name, is_type_checking FROM bindings WHERE name='Y'")
            self.assertEqual(1, bindings[0]["is_type_checking"])

    def test_try_import_is_optional_but_resolved(self):
        """T-IMP-09: try/except sets is_optional=1 and still resolves."""
        files = {
            "fast.py": "def speed():\n    return 1\n",
            "slow.py": "def speed():\n    return 2\n",
            "use.py": "try:\n    from fast import speed\nexcept ImportError:\n"
                      "    from slow import speed\n\ndef run():\n    return speed()\n",
        }
        with support.project(files) as root:
            optional = [r for r in support.imports(root)
                        if r["relpath"] == "use.py" and r["is_implicit"] == 0]
            self.assertTrue(any(r["is_optional"] == 1 for r in optional))
            self.assertTrue(all(r["resolution"] == "module" for r in optional))

    def test_dynamic_import_literal_and_variable(self):
        """T-IMP-10: literal resolves, variable becomes R_DYNAMIC_IMPORT."""
        files = {
            "lib.py": "def f():\n    return 1\n",
            "use.py": "import importlib\n\ndef a():\n    return importlib.import_module('lib')\n\n"
                      "def b(name):\n    return importlib.import_module(name)\n",
        }
        with support.project(files) as root:
            rows = [r for r in support.imports(root) if r["kind"] == "dynamic"]
            literal = [r for r in rows if r["module"] == "lib"][0]
            self.assertEqual("module", literal["resolution"])
            variable = [r for r in rows if r["module"] == ""][0]
            self.assertEqual("R_DYNAMIC_IMPORT", variable["unresolved_code"])

    def test_module_alias_call(self):
        """T-IMP-11: ``import a.b as c`` then ``c.x()``."""
        files = {
            "a/__init__.py": "",
            "a/b.py": "def x():\n    return 1\n",
            "use.py": "import a.b as c\n\ndef f():\n    return c.x()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual(("a/b.py", "x"), (found[0][2], found[0][3]))

    def test_external_modules_are_not_errors(self):
        """T-IMP-12: stdlib/third-party imports are external."""
        files = {"m.py": "import os\nimport requests\n"}
        with support.project(files) as root:
            rows = support.imports(root)
            self.assertTrue(all(r["resolution"] == "external" for r in rows))
            self.assertTrue(all(r["unresolved_code"] == "R_EXTERNAL_MODULE"
                                for r in rows))

    def test_function_import_is_guarded(self):
        """T-IMP-13: imports inside functions carry is_guarded=1."""
        files = {"m.py": "def f():\n    import os\n    return os\n"}
        with support.project(files) as root:
            row = support.imports(root)[0]
            self.assertEqual(1, row["is_guarded"])

    def test_namespace_package(self):
        """T-IMP-14: directory without __init__ resolves as namespace."""
        files = {"ns/mod.py": "def f():\n    return 1\n",
                 "use.py": "import ns.mod\n\ndef g():\n    return ns.mod.f()\n"}
        with support.project(files) as root:
            rows = [r for r in support.imports(root) if r["module"] == "ns.mod"]
            self.assertEqual("module", rows[0]["resolution"])
            ns_rows = [r for r in support.imports(root) if r["module"] == "ns"]
            self.assertEqual("namespace", ns_rows[0]["resolution"])
            self.assertEqual("R_NAMESPACE_PACKAGE", ns_rows[0]["unresolved_code"])

    def test_implicit_package_rows(self):
        """T-IMP-15: implicit parent initialisation rows are stored."""
        files = {"pkg/__init__.py": "", "pkg/mod.py": "x = 1\n"}
        with support.project(files) as root:
            rows = [r for r in support.imports(root) if r["is_implicit"] == 1]
            self.assertEqual(1, len(rows))
            self.assertEqual("pkg", rows[0]["module"])
            self.assertEqual("package", rows[0]["resolution"])

    def test_relative_dynamic_import(self):
        """T-IMP-16: import_module('.util', __package__) resolves."""
        files = {
            "p/__init__.py": "",
            "p/util.py": "def f():\n    return 1\n",
            "p/mod.py": "import importlib\n\ndef g():\n"
                        "    return importlib.import_module('.util', __package__)\n",
        }
        with support.project(files) as root:
            row = [r for r in support.imports(root)
                   if r["relpath"] == "p/mod.py" and r["kind"] == "dynamic"][0]
            self.assertEqual("p.util", row["resolved_module"])
            self.assertEqual("module", row["resolution"])

    def test_nested_init_relative_base(self):
        """T-IMP-17: pkg/sub/__init__.py anchors at pkg.sub."""
        files = {
            "pkg/__init__.py": "",
            "pkg/top.py": "def f():\n    return 1\n",
            "pkg/sub/__init__.py": "from .inner import X\nfrom ..top import f\n",
            "pkg/sub/inner.py": "class X:\n    pass\n",
        }
        with support.project(files) as root:
            rows = {r["resolved_module"] for r in support.imports(root)
                    if r["relpath"] == "pkg/sub/__init__.py"}
            self.assertIn("pkg.sub.inner", rows)
            self.assertIn("pkg.top", rows)

    def test_from_dot_import_directory_package(self):
        """T-IMP-18: ``from . import sub`` where sub is a directory package."""
        files = {
            "pkg/__init__.py": "from . import sub\n",
            "pkg/sub/__init__.py": "def f():\n    return 1\n",
            "use.py": "import pkg\n\ndef g():\n    return pkg.sub.f()\n",
        }
        with support.project(files) as root:
            row = [r for r in support.imports(root)
                   if r["relpath"] == "pkg/__init__.py" and r["module"] == ""][0]
            self.assertEqual("module", row["resolution"])
            target = support.table_rows(
                root, "SELECT relpath FROM files WHERE id=?", (row["target_file_id"],))
            self.assertEqual("pkg/sub/__init__.py", target[0]["relpath"])
            self.assertTrue([e for e in support.edges(root) if e[1] == "g"])


class TestSymbolResolution(unittest.TestCase):
    """T-RES-01~23: the ordered symbol rules."""

    def test_nested_definition_wins(self):
        """T-RES-01: R1 nested def beats a global with the same name."""
        files = {"m.py": "def run():\n    return 1\n\ndef outer():\n"
                          "    def run():\n        return 2\n    return run()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "outer"]
            self.assertEqual("run", found[0][3])
            self.assertEqual("m.py", found[0][2])
            self.assertEqual("local", found[0][6])

    def test_same_file_module_function_wins(self):
        """T-RES-02: R2 prefers the same-file module function."""
        files = {
            "m.py": "def parse():\n    return 1\n\ndef use():\n    return parse()\n",
            "other.py": "def parse():\n    return 2\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "use"]
            self.assertEqual("m.py", found[0][2])

    def test_import_symbol_reexport_chain(self):
        """T-RES-03: R3 follows an __init__ reexport."""
        files = {
            "pkg/__init__.py": "from .core import Engine\n",
            "pkg/core.py": "class Engine:\n    pass\n",
            "use.py": "from pkg import Engine\n\ndef f():\n    return Engine()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual(("pkg/core.py", "Engine"), (found[0][2], found[0][3]))

    def test_module_alias_with_tail(self):
        """T-RES-04: R4 module alias + attribute."""
        files = {
            "lib.py": "def func():\n    return 1\n",
            "use.py": "import lib as L\n\ndef f():\n    return L.func()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual("func", found[0][3])

    def test_star_binding(self):
        """T-RES-05: R5 star import binding."""
        files = {
            "lib.py": "def alpha():\n    return 1\n",
            "use.py": "from lib import *\n\ndef f():\n    return alpha()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual("alpha", found[0][3])
            self.assertEqual("inferred", found[0][5])

    def test_builtin_has_no_edge(self):
        """T-RES-06: R6 builtins produce R_BUILTIN only."""
        files = {"m.py": "def f():\n    return print(1)\n"}
        with support.project(files) as root:
            self.assertEqual([], [e for e in support.edges(root) if e[1] == "f"])
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_BUILTIN", codes)

    def test_longest_module_prefix(self):
        """T-RES-07: R7 ``pkg.core.engine.run()``."""
        files = {
            "pkg/__init__.py": "",
            "pkg/core/__init__.py": "",
            "pkg/core/engine.py": "def run():\n    return 1\n",
            "use.py": "import pkg\n\ndef f():\n    return pkg.core.engine.run()\n",
        }
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual("pkg/core/engine.py", found[0][2])
            self.assertEqual("run", found[0][3])

    def test_same_package_tie_break(self):
        """T-RES-08: R12 keeps same-package candidates only."""
        files = {
            "pkg/__init__.py": "",
            "pkg/a.py": "def target():\n    pass\n",
            "pkg/b.py": "def use():\n    return target()\n",
            "other/a.py": "def target():\n    pass\n",
            "other/b.py": "def target():\n    pass\n",
        }
        with support.project(files) as root:
            found = [tuple(e) for e in support.edges(root) if e[1] == "use"]
            self.assertEqual(1, len(found))
            self.assertEqual("pkg/a.py", found[0][2])
            self.assertEqual("ambiguous", found[0][5])

    def test_candidate_cap(self):
        """T-RES-09: more than eight candidates cap at eight."""
        files = {}
        for index in range(9):
            files["m%02d.py" % index] = "def dup():\n    pass\n"
        files["use.py"] = "def f():\n    return dup()\n"
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f"]
            self.assertEqual(8, len(found))
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_AMBIGUOUS_NAME", codes)

    def test_self_call_and_base_chain(self):
        """T-RES-10: R8 walks bases for self.x()."""
        files = {"m.py": "class A:\n    def x(self):\n        return 1\n\n"
                          "class B(A):\n    pass\n\n"
                          "class C(B):\n    def run(self):\n        return self.x()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "run"]
            self.assertEqual("x", found[0][3])
            self.assertEqual("m.py", found[0][2])
            self.assertEqual("mro", found[0][6])

    def test_super_skips_own_class(self):
        """T-RES-11: super().x() looks only at bases."""
        files = {"m.py": "class A:\n    def x(self):\n        return 1\n\n"
                          "class B(A):\n    def x(self):\n        return 2\n\n"
                          "    def run(self):\n        return super().x()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "run"]
            self.assertEqual("x", found[0][3])
            owner = support.table_rows(
                root, "SELECT p.name AS owner FROM edges e"
                      " JOIN nodes d ON d.id=e.dst_node_id"
                      " LEFT JOIN nodes p ON p.id=d.parent_id"
                      " JOIN nodes s ON s.id=e.src_node_id WHERE s.name='run'")
            self.assertEqual("A", owner[0]["owner"])

    def test_inheritance_cycle_terminates(self):
        """T-RES-12: A:B, B:A does not loop forever."""
        files = {"m.py": "class A(B):\n    def run(self):\n        return self.x()\n\n"
                          "class B(A):\n    def x(self):\n        return 1\n"}
        with support.project(files) as root:
            self.assertEqual(1, len([e for e in support.edges(root) if e[1] == "run"]))

    def test_annotated_receiver(self):
        """T-RES-13: R9 annotated parameter → inferred/annotation."""
        files = {"m.py": "class C:\n    def build(self):\n        return 1\n\n"
                          "def f(obj: list[C]):\n    return obj.build()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f" and e[4] == "call"]
            self.assertEqual("build", found[0][3])
            self.assertEqual("inferred", found[0][5])
            self.assertEqual("annotation", found[0][6])

    def test_unannotated_receiver_no_edge(self):
        """T-RES-14: no annotation, forty同名 globals → zero edges."""
        files = {}
        for index in range(40):
            files["m%02d.py" % index] = "def build():\n    pass\n"
        files["use.py"] = "def f(obj):\n    return obj.build()\n"
        with support.project(files) as root:
            self.assertEqual([], [e for e in support.edges(root) if e[1] == "f"])
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_DYNAMIC_RECEIVER", codes)

    def test_call_chain_return_annotation(self):
        """T-RES-15: R10 f().g() via return annotation."""
        files = {"m.py": "class C:\n    def g(self):\n        return 1\n\n"
                          "def make() -> C:\n    return C()\n\n"
                          "def run():\n    return make().g()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "run" and e[3] == "g"]
            self.assertEqual(1, len(found))
            self.assertEqual("return-annotation", found[0][6])

    def test_getattr_literal_and_dynamic(self):
        """T-RES-16: literal getattr infers, variable does not."""
        files = {"m.py": "class C:\n    def go(self):\n        return 1\n\n"
                          "def f(obj: C):\n    return getattr(obj, 'go')()\n\n"
                          "def g(obj, name):\n    return getattr(obj, name)()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "f" and e[3] == "go"]
            self.assertEqual(1, len(found))
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_DYNAMIC_GETATTR", codes)

    def test_property_call(self):
        """T-RES-17: @property resolves to a property node."""
        files = {"m.py": "class C:\n    @property\n    def v(self):\n        return 1\n\n"
                          "    def run(self):\n        return self.v()\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "run"]
            self.assertEqual("property", support.table_rows(
                root, "SELECT kind FROM nodes WHERE id=(SELECT dst_node_id FROM edges"
                      " WHERE id=?)", (support.table_rows(
                          root, "SELECT e.id FROM edges e JOIN nodes n ON n.id=e.src_node_id"
                                " WHERE n.name='run'")[0]["id"],))[0]["kind"])

    def test_overload_choice(self):
        """T-RES-18: implementation chosen when both exist."""
        files = {"m.py": "from typing import overload\n\n"
                          "@overload\ndef f(x: int) -> int: ...\n"
                          "@overload\ndef f(x: str) -> str: ...\n"
                          "def f(x):\n    return x\n\n"
                          "def run():\n    return f(1)\n"}
        with support.project(files) as root:
            found = [e for e in support.edges(root) if e[1] == "run"]
            self.assertEqual(1, len(found))
            rows = support.table_rows(
                root, "SELECT key FROM nodes WHERE id=?", (support.table_rows(
                    root, "SELECT dst_node_id FROM edges WHERE id=?", (support.table_rows(
                        root, "SELECT e.id FROM edges e JOIN nodes n ON n.id=e.src_node_id"
                              " WHERE n.name='run'")[0]["id"],))[0]["dst_node_id"],))
            self.assertTrue(rows[0]["key"].endswith("::f#3"))

    def test_chain_too_deep(self):
        """T-RES-19: four segments → R_CHAIN_TOO_DEEP."""
        files = {"m.py": "def f():\n    return a.b.c.d()\n"}
        with support.project(files) as root:
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_CHAIN_TOO_DEEP", codes)

    def test_parse_failed_target_still_exact(self):
        """T-RES-20: an import of an unparsable file stays exact."""
        files = {"broken.py": "def f(:\n",
                 "use.py": "import broken\n\ndef g():\n    return broken\n"}
        with support.project(files) as root:
            rows = [r for r in support.imports(root) if r["module"] == "broken"]
            self.assertEqual("module", rows[0]["resolution"])
            broken = support.table_rows(
                root, "SELECT parse_ok FROM files WHERE relpath='broken.py'")
            self.assertEqual(0, broken[0]["parse_ok"])

    def test_edges_carry_contract_fields(self):
        """T-RES-21: ref_id/confidence/via/hops are populated."""
        files = {"m.py": "def a():\n    return 1\n\ndef b():\n    return a()\n"}
        with support.project(files) as root:
            rows = support.table_rows(
                root, "SELECT ref_id, confidence, via, hops, lineno FROM edges")
            self.assertEqual(1, len(rows))
            self.assertIsNotNone(rows[0]["ref_id"])
            self.assertIn(rows[0]["confidence"], ("exact", "inferred",
                                                  "heuristic", "ambiguous"))
            self.assertTrue(rows[0]["via"])
            self.assertGreater(rows[0]["hops"], -1)

    def test_reference_promoted_only_for_callables(self):
        """T-RES-22: references to variables are dropped, functions kept."""
        files = {"m.py": "def target():\n    return 1\n\n"
                          "value = 1\n\n"
                          "def f():\n    a = target\n    b = value\n    return a, b\n"}
        with support.project(files) as root:
            refs = [e for e in support.edges(root, "reference")]
            self.assertEqual(["target"], [e[3] for e in refs])
            self.assertEqual("f", refs[0][1])

    def test_shadowing_and_class_scope(self):
        """T-RES-23: parameter shadowing and method-body module lookup."""
        files = {"m.py": "def parse(x):\n    return x\n\n"
                          "def report():\n    return 1\n\n"
                          "class C:\n    def report_method(self):\n        return 2\n\n"
                          "    def use_param(self, parse):\n        return parse(1)\n\n"
                          "    def use_bare(self):\n        return report()\n"}
        with support.project(files) as root:
            codes = {row[3] for row in support.unresolved(root)}
            self.assertIn("R_SHADOWED_LOCAL", codes)
            bare = [e for e in support.edges(root) if e[1] == "use_bare"]
            self.assertEqual("report", bare[0][3])
            self.assertEqual("m.py", bare[0][2])
            self.assertEqual([], [e for e in support.edges(root)
                                  if e[1] == "use_param"])


if __name__ == "__main__":
    unittest.main()
