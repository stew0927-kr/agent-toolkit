"""Reference extraction mixin: calls, callbacks and annotations (PLAN §6.4)."""

from __future__ import annotations

__all__ = ["RefMixin"]

import ast

from .expr import MAX_CHAIN, annotation_leaves, call_shape
from .model import RefRec
from .util import NFC


class RefMixin:
    """Call / reference / annotation recording, mixed into the walker."""

    def _add_ref(self, kind: str, raw: str, head: str, tail: str, depth: int,
                 recv: str, lineno: int, col: int | None, *, flags: str = "",
                 src_key: str | None = None, tc: int | None = None) -> None:
        """Append a reference record attributed to the innermost scope."""
        if depth > MAX_CHAIN and kind == "call" and not flags:
            flags = "chain_too_deep"
        self.refs.append(RefRec(
            src_key=src_key or self.frame.key, kind=kind, raw=NFC(raw),
            head=NFC(head), tail=NFC(tail), depth=depth, recv_kind=recv,
            lineno=lineno, col=col,
            is_conditional=1 if self.conditional_depth > 0 else 0,
            in_type_checking=1 if (tc if tc is not None else self.tc_depth) > 0 else 0,
            flags=flags))

    def _add_annotation(self, node, src_key: str | None = None) -> None:
        """Add annotation refs for every name inside ``node``."""
        if node is None:
            return
        for raw, head, tail, depth in annotation_leaves(node):
            self._add_ref("annotation", raw, head, tail, depth, "none",
                          getattr(node, "lineno", 1),
                          getattr(node, "col_offset", None), src_key=src_key)

    def _add_type_comment(self, text: str | None, lineno: int,
                          src_key: str | None = None) -> None:
        """Parse and record a ``# type: ...`` comment."""
        if not text:
            return
        try:
            parsed = ast.parse(text, mode="eval")
        except (SyntaxError, ValueError, RecursionError):
            return
        for raw, head, tail, depth in annotation_leaves(parsed.body):
            self._add_ref("annotation", raw, head, tail, depth, "none",
                          lineno, None, src_key=src_key)

    def _maybe_reference(self, value, lineno: int) -> None:
        """Add a ``reference`` ref when ``value`` is a plain name/attribute."""
        if isinstance(value, ast.Name):
            self._add_ref("reference", value.id, value.id, "", 1, "none",
                          lineno, getattr(value, "col_offset", None))
        elif isinstance(value, ast.Attribute):
            raw, head, tail, depth, recv, _flags = call_shape(value)
            self._add_ref("reference", raw, head, tail, depth, recv, lineno,
                          getattr(value, "col_offset", None))

    def _add_decorator(self, dec, src_key: str) -> None:
        """Record a decorator ref (calls are not duplicated as call refs)."""
        target = dec.func if isinstance(dec, ast.Call) else dec
        raw, head, tail, depth, recv, _flags = call_shape(target)
        self._add_ref("decorator", raw, head, tail, depth, recv,
                      dec.lineno, dec.col_offset, src_key=src_key)
        if isinstance(dec, ast.Call):
            for arg in list(dec.args) + [k.value for k in dec.keywords]:
                self._maybe_reference(arg, dec.lineno)

    def _add_annotations_for_function(self, node, src_key: str) -> None:
        """Add annotation refs for parameters and the return type."""
        args = node.args
        for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            self._add_annotation(arg.annotation, src_key)
        if args.vararg is not None:
            self._add_annotation(args.vararg.annotation, src_key)
        if args.kwarg is not None:
            self._add_annotation(args.kwarg.annotation, src_key)
        self._add_annotation(node.returns, src_key)

    def visit_Call(self, node) -> None:
        """Record call refs, dynamic imports and argument references."""
        self._maybe_dynamic_import(node)
        if self.call_suppress == 0:
            raw, head, tail, depth, recv, flags = call_shape(node.func)
            self._add_ref("call", raw, head, tail, depth, recv, node.lineno,
                          node.col_offset, flags=flags)
            for arg in node.args:
                self._maybe_reference(arg, node.lineno)
            for keyword in node.keywords:
                self._maybe_reference(keyword.value, node.lineno)
        self.generic_visit(node)

    def visit_List(self, node) -> None:
        """Record references from collection literals."""
        for element in node.elts:
            self._maybe_reference(element, node.lineno)
        self.generic_visit(node)

    visit_Tuple = visit_List
    visit_Set = visit_List

    def visit_Dict(self, node) -> None:
        """Record references from dict keys and values."""
        for key, value in zip(node.keys, node.values):
            if key is not None:
                self._maybe_reference(key, node.lineno)
            self._maybe_reference(value, node.lineno)
        self.generic_visit(node)

    def visit_Return(self, node) -> None:
        """Record the returned name as a reference."""
        if node.value is not None:
            self._maybe_reference(node.value, node.lineno)
        self.generic_visit(node)

    def visit_Lambda(self, node) -> None:
        """Visit a lambda body in the enclosing scope (no node, no ref)."""
        self.generic_visit(node)
