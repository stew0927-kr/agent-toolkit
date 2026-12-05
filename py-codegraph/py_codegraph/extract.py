"""AST extraction entry point (PLAN §6)."""

from __future__ import annotations

__all__ = ["extract_file", "signature_of", "MAX_FILE_BYTES"]

import ast

from .model import MAX_KEYWORDS, ExtractResult, ImportRec, NodeRec
from .scanner import detect_encoding
from .signatures import signature_of
from .util import package_chain
from .walk import Visitor

MAX_FILE_BYTES = 2 * 1024 * 1024


def _stub(relpath: str, module: str, is_test: int, *, parse_ok: int,
          error: str | None, encoding: str, n_lines: int,
          warning: str | None = None) -> ExtractResult:
    """Return a result with a single module node (parse failure path)."""
    name = module.split(".")[-1] if module else "<root>"
    node = NodeRec(key=relpath + "::<module>", kind="module", name=name,
                   qualname="<module>", dotted=module, module=module,
                   parent_key=None, parent_qual="", lineno=1, end_lineno=n_lines,
                   col=0, keywords=module[:MAX_KEYWORDS], is_test=is_test,
                   n_lines=n_lines)
    result = ExtractResult(relpath=relpath, nodes=[node], parse_ok=parse_ok,
                           parse_error=error, encoding=encoding, n_lines=n_lines)
    if warning:
        result.warnings.append((warning, relpath))
    return result


def extract_file(relpath: str, source: bytes | None, module: str, package: str,
                 is_package: bool, is_test: bool,
                 max_file_bytes: int = MAX_FILE_BYTES) -> ExtractResult:
    """Extract every fact one file contributes to the index."""
    if source is None:
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error="W_FILE_TOO_LARGE", encoding="utf-8", n_lines=0,
                     warning="W_FILE_TOO_LARGE")
    n_lines = source.count(b"\n") + (0 if source.endswith(b"\n") else 1)
    encoding, _warn = detect_encoding(source)
    if len(source) > max_file_bytes:
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error="W_FILE_TOO_LARGE", encoding=encoding, n_lines=n_lines,
                     warning="W_FILE_TOO_LARGE")
    if b"\x00" in source:
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error="W_BINARY", encoding=encoding, n_lines=n_lines,
                     warning="W_BINARY")
    try:
        tree = ast.parse(source, filename=relpath, type_comments=True)
    except SyntaxError as exc:
        detail = "%s: line %s: %s" % (type(exc).__name__, exc.lineno, exc.msg)
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error=detail[:500], encoding=encoding, n_lines=n_lines)
    except (RecursionError, MemoryError) as exc:
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error="%s" % type(exc).__name__, encoding=encoding,
                     n_lines=n_lines, warning="W_AST_RECURSION")
    visitor = Visitor(relpath, module, 1 if is_test else 0)
    visitor._is_package = is_package
    visitor._package = package
    try:
        visitor.run(tree)
    except RecursionError:
        return _stub(relpath, module, 1 if is_test else 0, parse_ok=0,
                     error="RecursionError", encoding=encoding, n_lines=n_lines,
                     warning="W_AST_RECURSION")
    _add_implicit_packages(visitor, module, is_package)
    _mark_shadowed(visitor)
    return ExtractResult(relpath=relpath, nodes=visitor.nodes,
                         imports=visitor.imports, bindings=visitor.bindings,
                         refs=visitor.refs, parse_ok=1, parse_error=None,
                         encoding=encoding, n_lines=n_lines,
                         warnings=visitor.warnings)


def _add_implicit_packages(visitor: Visitor, module: str, is_package: bool) -> None:
    """Add synthetic parent-package initialisation imports (PLAN §7.7)."""
    for ancestor in package_chain(module, bool(is_package)):
        visitor.imports.append(ImportRec(
            lineno=0, kind="implicit_package", module=ancestor,
            resolved_module=ancestor, is_implicit=1, resolution="package"))


def _mark_shadowed(visitor: Visitor) -> None:
    """Mark earlier same-scope definitions as shadowed (last one wins)."""
    groups: dict[tuple[str, str], list[NodeRec]] = {}
    for node in visitor.nodes:
        if node.kind == "module":
            continue
        groups.setdefault((node.parent_qual, node.name), []).append(node)
    for (scope, name), items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda n: (n.lineno, n.key))
        for node in items[:-1]:
            node.is_shadowed = 1
        visitor.warnings.append(("W_DUPLICATE_DEF",
                                 "%s.%s x%d" % (scope, name, len(items))))
