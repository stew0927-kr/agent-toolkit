"""Scope handling: modules, functions, classes (PLAN §6.2, §6.6)."""

from __future__ import annotations

__all__ = ["ScopeMixin"]

import ast

from .expr import call_shape, decorator_name, literal_str, render, unwrap_base
from .model import MAX_KEYWORDS, Frame, NodeRec
from .signatures import doc_first_line, params_json, signature_of


class ScopeMixin:
    """Module/function/class nodes with an explicit scope stack."""

    def run(self, tree) -> None:
        """Walk a module tree and fill the record lists."""
        module_name = self.module.split(".")[-1] if self.module else "<root>"
        last = getattr(tree, "end_lineno", 1) or 1
        node = NodeRec(
            key=self.relpath + "::<module>", kind="module", name=module_name,
            qualname="<module>", dotted=self.module, module=self.module,
            parent_key=None, parent_qual="", lineno=1, end_lineno=last,
            col=0, keywords=self.module[:MAX_KEYWORDS], is_test=self.is_test,
            is_public=1, n_lines=last)
        self.nodes.append(node)
        frame = Frame("module", "<module>", node.key)
        self.frames.append(frame)
        self._collect_star_imports(tree)
        if self.dunder_all:
            node.keywords = (node.keywords + " " + " ".join(self.dunder_all))[:MAX_KEYWORDS]
        for statement in tree.body:
            self.visit(statement)
        self._finish_locals()
        self.frames.pop()

    def _finish_locals(self) -> None:
        """Flush pending local bindings for the current function frame."""
        frame = self.frame
        if frame.kind != "function":
            return
        for name, lineno in sorted(frame.locals.items()):
            if name in frame.declared:
                continue
            self._add_binding(frame.qualname, name, "local", lineno=lineno)

    def _collect_star_imports(self, tree) -> None:
        """Record module-level ``__all__`` before visiting statements."""
        for statement in tree.body:
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name) and target.id == "__all__":
                        if isinstance(statement.value, (ast.List, ast.Tuple)):
                            names = [literal_str(e) for e in statement.value.elts]
                            self.dunder_all = [n for n in names if n]
                            self._add_binding("<module>", "__all__", "global",
                                              lineno=statement.lineno)

    def _function(self, node, is_async: bool) -> None:
        """Visit a function or async function definition."""
        decorators = [decorator_name(d) for d in node.decorator_list]
        kinds = [d.split(".")[-1] for d in decorators]
        in_class = self.frame.kind == "class"
        kind = "method" if in_class else "function"
        if "property" in kinds or "cached_property" in kinds:
            kind = "property"
        qualname = self._child_qual(node.name)
        child = self._new_node(
            kind, node.name, qualname, node.lineno,
            end_lineno=node.end_lineno, col=node.col_offset,
            signature=signature_of(node, is_async),
            returns=render(node.returns) if node.returns is not None else None,
            params=params_json(node), decorators=decorators,
            is_async=1 if is_async else 0,
            is_static=1 if "staticmethod" in kinds else 0,
            is_classmethod=1 if "classmethod" in kinds else 0,
            is_property=1 if kind == "property" else 0,
            is_overload=1 if "overload" in kinds else 0,
            doc=doc_first_line(node),
            n_lines=(node.end_lineno - node.lineno + 1) if node.end_lineno else None)
        if self.frame.kind in ("module", "class"):
            self._add_binding(self.frame.qualname, node.name, "def",
                              lineno=node.lineno, target_key=child.key)
        for dec in node.decorator_list:
            self.call_suppress += 1
            try:
                self._add_decorator(dec, child.key)
            finally:
                self.call_suppress -= 1
        self._add_annotations_for_function(node, child.key)
        self._add_type_comment(node.type_comment, node.lineno, child.key)
        frame = Frame("function", qualname, child.key)
        self.frames.append(frame)
        args = node.args
        for arg in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            frame.locals.setdefault(arg.arg, node.lineno)
        if args.vararg is not None:
            frame.locals.setdefault("*" + args.vararg.arg, node.lineno)
        if args.kwarg is not None:
            frame.locals.setdefault("**" + args.kwarg.arg, node.lineno)
        for statement in node.body:
            self.visit(statement)
        self._finish_locals()
        self.frames.pop()

    def visit_FunctionDef(self, node) -> None:
        """Visit a function definition."""
        self._function(node, False)

    def visit_AsyncFunctionDef(self, node) -> None:
        """Visit an async function definition."""
        self._function(node, True)

    def visit_ClassDef(self, node) -> None:
        """Visit a class definition, recording bases and decorators."""
        decorators = [decorator_name(d) for d in node.decorator_list]
        qualname = self._child_qual(node.name)
        bases = [render(b) for b in node.bases]
        child = self._new_node(
            "class", node.name, qualname, node.lineno, end_lineno=node.end_lineno,
            col=node.col_offset, decorators=decorators, bases=bases,
            doc=doc_first_line(node),
            n_lines=(node.end_lineno - node.lineno + 1) if node.end_lineno else None)
        if self.frame.kind in ("module", "class"):
            self._add_binding(self.frame.qualname, node.name, "def",
                              lineno=node.lineno, target_key=child.key)
        keyword_words = [render(k.value) for k in node.keywords if k.value is not None]
        if keyword_words:
            child.keywords = (child.keywords + " " + " ".join(keyword_words))[:MAX_KEYWORDS]
        for dec in node.decorator_list:
            self.call_suppress += 1
            try:
                self._add_decorator(dec, child.key)
            finally:
                self.call_suppress -= 1
        for base in node.bases:
            target = unwrap_base(base)
            raw, head, tail, depth, recv, _flags = call_shape(target)
            self._add_ref("inherit", raw, head, tail, depth, recv,
                          base.lineno, base.col_offset, src_key=child.key)
        frame = Frame("class", qualname, child.key)
        self.frames.append(frame)
        for statement in node.body:
            self.visit(statement)
        self.frames.pop()
