"""Expression rendering, call shapes and annotation walking (PLAN §6.4)."""

from __future__ import annotations

__all__ = ["render", "call_shape", "annotation_leaves", "unwrap_base",
           "literal_str", "decorator_name", "MAX_CHAIN"]

import ast

MAX_CHAIN = 3


def render(node) -> str:
    """Render an AST expression to compact source-like text without unparse."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return render(node.value) + "." + node.attr
    if isinstance(node, ast.Call):
        args = [render(a) for a in node.args]
        args += ["%s=%s" % (k.arg, render(k.value)) if k.arg else "**" + render(k.value)
                 for k in node.keywords]
        return render(node.func) + "(" + ", ".join(args) + ")"
    if isinstance(node, ast.Subscript):
        return render(node.value) + "[" + render(node.slice) + "]"
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return repr(node.value)
        if node.value is Ellipsis:
            return "..."
        return repr(node.value)
    if isinstance(node, ast.List):
        return "[" + ", ".join(render(e) for e in node.elts) + "]"
    if isinstance(node, ast.Tuple):
        return "(" + ", ".join(render(e) for e in node.elts) + ")"
    if isinstance(node, ast.Set):
        return "{" + ", ".join(render(e) for e in node.elts) + "}"
    if isinstance(node, ast.Dict):
        return "{" + ", ".join("%s: %s" % (render(k) if k else "**", render(v))
                               for k, v in zip(node.keys, node.values)) + "}"
    if isinstance(node, ast.BinOp):
        return render(node.left) + _op(node.op) + render(node.right)
    if isinstance(node, ast.BoolOp):
        joiner = " and " if isinstance(node.op, ast.And) else " or "
        return joiner.join(render(v) for v in node.values)
    if isinstance(node, ast.UnaryOp):
        return _op(node.op) + render(node.operand)
    if isinstance(node, ast.Starred):
        return "*" + render(node.value)
    if isinstance(node, ast.Lambda):
        return "lambda"
    if isinstance(node, ast.Compare):
        return render(node.left) + " <cmp> " + ", ".join(render(c) for c in node.comparators)
    if isinstance(node, ast.IfExp):
        return render(node.body) + " if " + render(node.test) + " else " + render(node.orelse)
    if isinstance(node, ast.JoinedStr):
        return "f-string"
    return "<expr>"


def _op(op) -> str:
    """Return the textual operator for common BinOp/UnaryOp operators."""
    table = {
        ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/",
        ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**", ast.BitOr: "|",
        ast.BitAnd: "&", ast.BitXor: "^", ast.Not: "not ", ast.USub: "-",
        ast.UAdd: "+", ast.Invert: "~",
    }
    return table.get(type(op), "?")


def _is_call_to(node, name: str) -> bool:
    """Return True when ``node`` is a call whose callee is ``name``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
        and node.func.id == name


def literal_str(node) -> str | None:
    """Return the string value of a literal node, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def decorator_name(dec) -> str:
    """Return the dotted callee name of a decorator expression."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    return render(target)


def _chain(func):
    """Split ``a.b.c`` into (base_text, base_kind, segments)."""
    segments: list[str] = []
    current = func
    while isinstance(current, ast.Attribute):
        segments.append(current.attr)
        current = current.value
    segments.reverse()
    if isinstance(current, ast.Name):
        if current.id == "self":
            kind = "self"
        elif current.id == "cls":
            kind = "cls"
        else:
            kind = "name"
        return current.id, kind, segments
    if isinstance(current, ast.Call):
        text = render(current)
        kind = "super" if _is_call_to(current, "super") else "call"
        return text, kind, segments
    if isinstance(current, ast.Subscript):
        return render(current), "subscript", segments
    if isinstance(current, ast.Attribute):
        return render(current), "name", segments
    return render(current), "expr", segments


def call_shape(func) -> tuple[str, str, str, int, str, str]:
    """Return (raw, head, tail, depth, recv_kind, flags) for a call target."""
    if isinstance(func, ast.Name):
        return func.id, func.id, "", 1, "none", ""
    if isinstance(func, ast.Attribute):
        base, kind, segments = _chain(func)
        tail = ".".join(segments)
        return base + "." + tail, base, tail, 1 + len(segments), kind, ""
    if isinstance(func, ast.Call):
        inner = func.func
        if isinstance(inner, ast.Name) and inner.id == "getattr" and len(func.args) >= 2:
            target = func.args[0]
            name = literal_str(func.args[1])
            if name is None:
                return render(func), render(func), "", 1, "expr", "getattr_dynamic"
            if name is not None:
                base = render(target)
                kind = "name"
                if isinstance(target, ast.Name):
                    kind = {"self": "self", "cls": "cls"}.get(target.id, "name")
                elif not isinstance(target, (ast.Attribute, ast.Subscript)):
                    kind = "expr"
                return base + "." + name, base, name, 2, kind, "getattr"
        return render(func), render(func), "", 1, "expr", ""
    if isinstance(func, ast.Subscript):
        text = render(func)
        return text, text, "", 1, "subscript", ""
    return render(func), render(func), "", 1, "expr", ""


def unwrap_base(node):
    """Unwrap ``Generic[T]``/``Base[int]`` to its base expression."""
    while isinstance(node, ast.Subscript):
        node = node.value
    return node


def annotation_leaves(node) -> list[tuple[str, str, str, int]]:
    """Return (raw, head, tail, depth) for every name inside an annotation."""
    out: list[tuple[str, str, str, int]] = []
    _collect(node, out, 0)
    return out


def _collect(node, out: list, depth: int) -> None:
    """Recursively collect names from an annotation expression."""
    if depth > 6:
        return
    if isinstance(node, ast.Name):
        out.append((node.id, node.id, "", 1))
    elif isinstance(node, ast.Attribute):
        base, _kind, segments = _chain(node)
        tail = ".".join(segments)
        out.append((base + "." + tail, base, tail, 1 + len(segments)))
    elif isinstance(node, ast.Subscript):
        _collect(node.value, out, depth + 1)
        _collect(node.slice, out, depth + 1)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        _collect(node.left, out, depth + 1)
        _collect(node.right, out, depth + 1)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for element in node.elts:
            _collect(element, out, depth + 1)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            parsed = ast.parse(node.value, mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            return
        _collect(parsed.body, out, depth + 1)
    elif isinstance(node, ast.Call):
        for arg in node.args:
            _collect(arg, out, depth + 1)
