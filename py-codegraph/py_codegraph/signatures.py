"""Function signatures, params JSON and docstring lines."""

from __future__ import annotations

import ast
import json

from .expr import render

__all__ = ["signature_of", "params_json", "doc_first_line"]

MAX_SIGNATURE = 200
MAX_DOC = 160


def signature_of(node, is_async: bool = False) -> str:
    """Render ``def f(a, b=1, *args, **kw) -> T`` without ast.unparse."""
    parts: list[str] = []
    args = node.args
    positional = list(args.posonlyargs) + list(args.args)
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    for arg, default in zip(positional, defaults):
        text = arg.arg
        if arg.annotation is not None:
            text += ": " + render(arg.annotation)
        if default is not None:
            text += "=" + render(default)
        parts.append(text)
    if args.vararg is not None:
        text = "*" + args.vararg.arg
        if args.vararg.annotation is not None:
            text += ": " + render(args.vararg.annotation)
        parts.append(text)
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        text = arg.arg
        if arg.annotation is not None:
            text += ": " + render(arg.annotation)
        if default is not None:
            text += "=" + render(default)
        parts.append(text)
    if args.kwarg is not None:
        text = "**" + args.kwarg.arg
        if args.kwarg.annotation is not None:
            text += ": " + render(args.kwarg.annotation)
        parts.append(text)
    prefix = "async def " if is_async else "def "
    text = prefix + node.name + "(" + ", ".join(parts) + ")"
    if node.returns is not None:
        text += " -> " + render(node.returns)
    if len(text) > MAX_SIGNATURE:
        text = text[:MAX_SIGNATURE - 3] + "..."
    return text


def params_json(node) -> str:
    """Return the JSON payload stored in ``nodes.params``."""
    items: list[list] = []
    args = node.args
    for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
        items.append([arg.arg, render(arg.annotation) if arg.annotation is not None else None])
    if args.vararg is not None:
        items.append(["*" + args.vararg.arg, render(args.vararg.annotation)
                      if args.vararg.annotation is not None else None])
    if args.kwarg is not None:
        items.append(["**" + args.kwarg.arg, render(args.kwarg.annotation)
                      if args.kwarg.annotation is not None else None])
    import json
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def doc_first_line(node) -> str | None:
    """Return the first docstring line, truncated to 160 characters."""
    text = ast.get_docstring(node, clean=False)
    if not text:
        return None
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    return first[:MAX_DOC] if first else None
