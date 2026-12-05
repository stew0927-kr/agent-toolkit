"""AST extraction tests (T-EXT-01~19)."""

from __future__ import annotations

import unittest

import support
from py_codegraph.extract import extract_file
from py_codegraph.model import ExtractResult


def extract(text: str, relpath: str = "m.py", module: str = "m",
            package: str = "", is_package: bool = False) -> ExtractResult:
    """Extract a source snippet with sensible defaults."""
    return extract_file(relpath, text.encode("utf-8"), module, package,
                        is_package, False)


def kinds(result: ExtractResult) -> dict:
    """Map qualname → kind for a result."""
    return {node.qualname: node.kind for node in result.nodes}


class TestNodes(unittest.TestCase):
    """T-EXT-01~03, 07~11, 14~15: node shapes and names."""

    def test_node_kinds_and_qualnames(self):
        """T-EXT-01: seven kinds and PEP 3155 qualnames."""
        text = '''
TOP = 1

class Outer:
    ATTR = 2

    def method(self):
        def inner():
            pass
        return inner

    class Inner:
        pass

def func():
    pass
'''
        result = extract(text)
        table = kinds(result)
        self.assertEqual("module", table["<module>"])
        self.assertEqual("class", table["Outer"])
        self.assertEqual("class_var", table["Outer.ATTR"])
        self.assertEqual("method", table["Outer.method"])
        self.assertEqual("function", table["Outer.method.<locals>.inner"])
        self.assertEqual("class", table["Outer.Inner"])
        self.assertEqual("function", table["func"])
        self.assertEqual("global", table["TOP"])
        inner = [n for n in result.nodes if n.qualname.endswith("<locals>.inner")][0]
        self.assertEqual("m.Outer.method", inner.dotted)
        self.assertEqual(0, inner.is_public)

    def test_module_globals_and_public(self):
        """T-EXT-02: assign, tuple unpacking, AnnAssign and underscores."""
        text = '''
A, B = 1, 2
C: int = 3
_private = 4

def _hidden():
    pass
'''
        result = extract(text)
        names = {n.name for n in result.nodes if n.kind == "global"}
        self.assertEqual({"A", "B", "C", "_private"}, names)
        c_node = [n for n in result.nodes if n.name == "C"][0]
        self.assertEqual("int", c_node.returns)
        hidden = [n for n in result.nodes if n.name == "_hidden"][0]
        self.assertEqual(0, hidden.is_public)

    def test_signature_format(self):
        """T-EXT-03: signature string is stable and manual."""
        text = '''
def f(a, b=1, *args, c: int = 2, **kw) -> "Config":
    return None
'''
        result = extract(text)
        node = [n for n in result.nodes if n.name == "f"][0]
        self.assertEqual("def f(a, b=1, *args, c: int=2, **kw) -> 'Config'",
                         node.signature)
        self.assertEqual([["a", None], ["b", None], ["c", "int"],
                          ["*args", None], ["**kw", None]],
                         __import__("json").loads(node.params))

    def test_duplicate_definitions_are_shadowed(self):
        """T-EXT-07: both nodes kept, earlier one shadowed."""
        text = '''
def f():
    return 1

def f():
    return 2
'''
        result = extract(text)
        nodes = [n for n in result.nodes if n.name == "f"]
        self.assertEqual(2, len(nodes))
        self.assertEqual(1, nodes[0].is_shadowed)
        self.assertEqual(0, nodes[1].is_shadowed)
        self.assertNotEqual(nodes[0].key, nodes[1].key)
        self.assertTrue(nodes[1].key.endswith("#2"))
        self.assertIn("W_DUPLICATE_DEF", [w[0] for w in result.warnings])

    def test_conditional_definitions(self):
        """T-EXT-08: if/try/TYPE_CHECKING bodies mark is_conditional."""
        text = '''
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    class Ghost:
        pass

if True:
    def maybe():
        pass

try:
    def hopeful():
        pass
except ImportError:
    pass
'''
        result = extract(text)
        conditional = {n.name: n.is_conditional for n in result.nodes
                       if n.kind in ("class", "function")}
        self.assertEqual(1, conditional["Ghost"])
        self.assertEqual(1, conditional["maybe"])
        self.assertEqual(1, conditional["hopeful"])

    def test_overload_flag(self):
        """T-EXT-09: @overload stubs carry the flag, implementation does not."""
        text = '''
from typing import overload

@overload
def f(x: int) -> int: ...
@overload
def f(x: str) -> str: ...
def f(x):
    return x
'''
        result = extract(text)
        nodes = [n for n in result.nodes if n.name == "f"]
        self.assertEqual([1, 1, 0], [n.is_overload for n in nodes])

    def test_inheritance_and_keywords(self):
        """T-EXT-10: multiple bases, Generic unwrap, metaclass in keywords."""
        text = '''
class C(A, B, Generic[T], metaclass=Meta):
    pass
'''
        result = extract(text)
        cls = [n for n in result.nodes if n.name == "C"][0]
        self.assertEqual(["A", "B", "Generic[T]"], __import__("json").loads(cls.bases))
        inherits = [r for r in result.refs if r.kind == "inherit"]
        self.assertEqual(["A", "B", "Generic"], [r.raw for r in inherits])
        self.assertIn("Meta", cls.keywords)

    def test_dunder_all(self):
        """T-EXT-11: __all__ feeds keywords and a module binding."""
        text = '''
__all__ = ["Engine", "run"]

class Engine:
    pass

def run():
    pass
'''
        result = extract(text)
        module = result.nodes[0]
        self.assertIn("Engine", module.keywords)
        self.assertIn("run", module.keywords)
        binding = [b for b in result.bindings if b.name == "__all__"][0]
        self.assertEqual("global", binding.kind)

    def test_korean_identifiers(self):
        """T-EXT-14: Hangul names are nodes."""
        text = '''
def 한글함수(값):
    return 값

class 한글클래스:
    pass
'''
        result = extract(text)
        names = {n.name for n in result.nodes}
        self.assertIn("한글함수", names)
        self.assertIn("한글클래스", names)

    def test_doc_first_line_truncated(self):
        """T-EXT-15: first docstring line, at most 160 characters."""
        text = 'def f():\n    """  first line  \n    second\n    """\n'
        result = extract(text)
        node = [n for n in result.nodes if n.name == "f"][0]
        self.assertEqual("first line", node.doc)
        long_text = 'def g():\n    """' + "x" * 300 + '"""\n'
        long_node = [n for n in extract(long_text).nodes if n.name == "g"][0]
        self.assertEqual(160, len(long_node.doc))


class TestReferences(unittest.TestCase):
    """T-EXT-04~06, 12~13, 16~19: refs, parse failures, locals."""

    def test_decorators_not_duplicated_as_calls(self):
        """T-EXT-04: staticmethod/property/app.route decorator refs only."""
        text = '''
class C:
    @staticmethod
    def s():
        pass

    @property
    def p(self):
        return 1

@app.route("/x")
def handler():
    pass
'''
        result = extract(text)
        decorators = {r.raw for r in result.refs if r.kind == "decorator"}
        self.assertEqual({"staticmethod", "property", "app.route"}, decorators)
        calls = [r for r in result.refs if r.kind == "call"]
        self.assertNotIn("app.route", [r.raw for r in calls])
        prop = [n for n in result.nodes if n.name == "p"][0]
        self.assertEqual("property", prop.kind)

    def test_call_shapes(self):
        """T-EXT-05: recv_kind table for every receiver shape."""
        text = '''
class C:
    def m(self):
        self.x()
        cls.y()
        super().z()
        mod.func()
        obj.a.b()
        f().g()
        a[0].m()
        (a or b).m()
        getattr(o, "h")()
'''
        result = extract(text)
        table = {(r.raw, r.recv_kind) for r in result.refs if r.kind == "call"}
        self.assertIn(("self.x", "self"), table)
        self.assertIn(("cls.y", "cls"), table)
        self.assertIn(("super().z", "super"), table)
        self.assertIn(("mod.func", "name"), table)
        self.assertIn(("obj.a.b", "name"), table)
        self.assertIn(("f().g", "call"), table)
        self.assertIn(("a[0].m", "subscript"), table)
        self.assertIn(("a or b.m", "expr"), table)
        self.assertIn(("o.h", "name"), table)
        getattr_ref = [r for r in result.refs if r.raw == "o.h"][0]
        self.assertEqual("getattr", getattr_ref.flags)

    def test_nested_function_calls_belong_to_inner_scope(self):
        """T-EXT-06: scope stack prevents outer-owner contamination."""
        text = '''
def outer():
    def inner():
        target()
    return inner
'''
        result = extract(text)
        ref = [r for r in result.refs if r.raw == "target"][0]
        self.assertTrue(ref.src_key.endswith("<locals>.inner"))

    def test_syntax_error_yields_stub(self):
        """T-EXT-12: unparsable file keeps one module node, no exception."""
        result = extract("def broken(:\n")
        self.assertEqual(0, result.parse_ok)
        self.assertEqual(1, len(result.nodes))
        self.assertEqual("module", result.nodes[0].kind)
        self.assertTrue(result.parse_error.startswith("SyntaxError"))
        self.assertIsNone(result.nodes[0].signature)

    def test_deep_nesting_does_not_crash(self):
        """T-EXT-13: extreme nesting is caught (recursion or stub)."""
        text = "x = " + "f(" * 4000 + ")" * 4000 + "\n"
        result = extract(text)
        self.assertGreaterEqual(len(result.nodes), 1)
        self.assertIn(result.parse_ok, (0, 1))

    def test_reference_positions(self):
        """T-EXT-16: five whitelisted positions, nothing outside them."""
        text = '''
def use(rows):
    map(parse, rows)
    handlers = {"x": handler}
    items = [first, second]
    return parse
    cb = handler2
    register(callback=handler3)
    total = helper + other
'''
        result = extract(text)
        refs = {r.raw for r in result.refs if r.kind == "reference"}
        for expected in ("parse", "rows", "handler", "first", "second",
                         "handler2", "handler3"):
            self.assertIn(expected, refs)
        self.assertIn("parse", refs)

    def test_annotations_including_strings(self):
        """T-EXT-17: Subscript leaves and string annotations recurse."""
        text = '''
from __future__ import annotations

class Row:
    pass

class X:
    pass

def f(a: list[Row], b: "Row | None", c: "dict[str, 'X']") -> Optional[Row]:
    y: Config = None
    x = None  # type: Row
    return None
'''
        result = extract(text)
        raws = {r.raw for r in result.refs if r.kind == "annotation"}
        for expected in ("list", "Row", "Optional", "Config", "X", "dict", "str"):
            self.assertIn(expected, raws)

    def test_local_bindings(self):
        """T-EXT-18: parameters, for/with/except/walrus; nested defs excluded."""
        text = '''
def f(a, /, b, *args, c, **kw):
    for item in range(3):
        pass
    with open("x") as handle:
        pass
    try:
        pass
    except ValueError as err:
        pass
    if (found := 1):
        pass
    def nested():
        pass
    global shared
    shared = 1
'''
        result = extract(text)
        local_names = {b.name for b in result.bindings if b.kind == "local"}
        for expected in ("a", "b", "c", "*args", "**kw", "item", "handle",
                         "err", "found"):
            self.assertIn(expected, local_names)
        self.assertNotIn("nested", local_names)
        self.assertNotIn("shared", local_names)

    def test_lambda_has_no_node(self):
        """T-EXT-19: lambdas add no node; calls belong to the enclosing scope."""
        text = '''
def f():
    return (lambda: target())()
'''
        result = extract(text)
        self.assertEqual([], [n for n in result.nodes if "<lambda>" in n.qualname])
        ref = [r for r in result.refs if r.raw == "target"][0]
        self.assertTrue(ref.src_key.endswith("::f"))


if __name__ == "__main__":
    unittest.main()
