"""Explicit scope-stack AST walker (helpers, control flow, assignments)."""

from __future__ import annotations

__all__ = ["Visitor"]

import ast
import json

from .expr import render
from .imports import ImportMixin
from .model import BindingRec, Frame, NodeRec
from .refs import RefMixin
from .scopes import ScopeMixin


class Visitor(ast.NodeVisitor, ScopeMixin, ImportMixin, RefMixin):
    """Walker that keeps an explicit scope stack (never ``ast.walk``)."""

    def __init__(self, relpath: str, module: str, is_test: int):
        """Prepare empty record lists and context counters."""
        self.relpath = relpath
        self.module = module
        self.is_test = is_test
        self.nodes: list[NodeRec] = []
        self.imports: list = []
        self.bindings: list[BindingRec] = []
        self.refs: list = []
        self.frames: list[Frame] = []
        self.counter: dict[str, int] = {}
        self.conditional_depth = 0
        self.tc_depth = 0
        self.dead_depth = 0
        self.optional_depth = 0
        self.call_suppress = 0
        self.tc_alias = "TYPE_CHECKING"
        self.dunder_all: list[str] = []
        self.warnings: list[tuple[str, str]] = []
        self._is_package = False
        self._package = ""

    @property
    def frame(self) -> Frame:
        """Return the current scope frame."""
        return self.frames[-1]

    def _child_qual(self, name: str) -> str:
        """Compute a PEP 3155 qualname for a child of the current frame."""
        frame = self.frame
        if frame.kind == "module":
            return name
        if frame.kind == "function":
            return frame.qualname + ".<locals>." + name
        return frame.qualname + "." + name

    def _key_for(self, qualname: str) -> str:
        """Allocate a deterministic, unique key for a qualname."""
        seen = self.counter.get(qualname, 0) + 1
        self.counter[qualname] = seen
        suffix = "" if seen == 1 else "#%d" % seen
        return self.relpath + "::" + qualname + suffix

    def _dotted(self, qualname: str) -> str:
        """Return the importable dotted path for a qualname."""
        base = qualname.split(".<locals>.")[0]
        return self.module + "." + base if base else self.module

    def _new_node(self, kind: str, name: str, qualname: str, lineno: int,
                  **kwargs) -> NodeRec:
        """Create and register a node record."""
        frame = self.frame
        decorators = kwargs.pop("decorators", None)
        bases = kwargs.pop("bases", None)
        parent_name = frame.qualname.split(".")[-1] if frame.kind != "module" else ""
        words = [self.module, parent_name]
        for item in (decorators or []) + (bases or []):
            words.append(item)
        keywords = " ".join(w for w in words if w)[:512]
        node = NodeRec(
            key=self._key_for(qualname), kind=kind, name=name, qualname=qualname,
            dotted=self._dotted(qualname), module=self.module,
            parent_key=frame.key if frame.kind != "module" else None,
            parent_qual=frame.qualname, lineno=lineno,
            is_public=0 if name.startswith("_") or ".<locals>." in qualname else 1,
            is_conditional=1 if self.conditional_depth > 0 else 0,
            is_test=self.is_test, keywords=keywords, **kwargs)
        if decorators is not None:
            node.decorators = json.dumps(decorators, ensure_ascii=False,
                                         separators=(",", ":"))
        if bases is not None:
            node.bases = json.dumps(bases, ensure_ascii=False,
                                    separators=(",", ":"))
        self.nodes.append(node)
        return node

    def _add_binding(self, scope: str, name: str, kind: str, *, lineno=None,
                     target_key=None, target_module=None, target_name=None,
                     import_index=None, is_type_checking=0) -> None:
        """Append a binding record."""
        self.bindings.append(BindingRec(
            scope=scope, name=name, kind=kind, lineno=lineno,
            target_key=target_key, target_module=target_module,
            target_name=target_name, import_index=import_index,
            is_type_checking=is_type_checking))

    def _is_type_checking_test(self, test) -> bool:
        """Recognise TYPE_CHECKING guards (incl. aliases and ``== True``)."""
        target = test
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            target = test.left
        if isinstance(target, ast.Name):
            return target.id in ("TYPE_CHECKING", self.tc_alias)
        if isinstance(target, ast.Attribute):
            return target.attr == "TYPE_CHECKING"
        return False

    # -- control flow ----------------------------------------------------
    def visit_If(self, node) -> None:
        """Track TYPE_CHECKING, dead branches and conditional definitions."""
        is_tc = self._is_type_checking_test(node.test)
        is_dead = _is_dead_test(node.test)
        structural = self.frame.kind in ("module", "class")
        if is_tc:
            self.tc_depth += 1
        if is_dead:
            self.dead_depth += 1
        if structural:
            self.conditional_depth += 1
        self.visit(node.test)
        for statement in node.body:
            self.visit(statement)
        if structural:
            self.conditional_depth -= 1
        if is_dead:
            self.dead_depth -= 1
        if is_tc:
            self.tc_depth -= 1
        for statement in node.orelse:
            self.visit(statement)

    def visit_Try(self, node) -> None:
        """Mark try bodies optional when an ImportError-shaped handler exists."""
        optional = False
        for handler in node.handlers:
            if handler.type is None:
                optional = True
                break
            names = [render(handler.type)]
            if isinstance(handler.type, ast.Tuple):
                names = [render(e) for e in handler.type.elts]
            if any(n.split(".")[-1] in ("ImportError", "ModuleNotFoundError",
                                        "Exception", "BaseException")
                   for n in names):
                optional = True
                break
        if optional:
            self.optional_depth += 1
        structural = self.frame.kind in ("module", "class")
        if structural:
            self.conditional_depth += 1
        for statement in node.body:
            self.visit(statement)
        if structural:
            self.conditional_depth -= 1
        if optional:
            self.optional_depth -= 1
        for handler in node.handlers:
            self.visit(handler)
        for statement in node.orelse + node.finalbody:
            self.visit(statement)

    def visit_With(self, node) -> None:
        """Visit a with-block; imports inside still execute."""
        structural = self.frame.kind in ("module", "class")
        if structural:
            self.conditional_depth += 1
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._bind_target(item.optional_vars, node.lineno)
        for statement in node.body:
            self.visit(statement)
        if structural:
            self.conditional_depth -= 1

    def visit_For(self, node) -> None:
        """Visit a for-loop, binding its target."""
        structural = self.frame.kind in ("module", "class")
        if structural:
            self.conditional_depth += 1
        self._bind_target(node.target, node.lineno)
        self.visit(node.iter)
        for statement in node.body:
            self.visit(statement)
        if structural:
            self.conditional_depth -= 1
        for statement in node.orelse:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_ExceptHandler(self, node) -> None:
        """Bind ``except ... as name`` as a local."""
        if node.name:
            self._bind_name(node.name, node.lineno)
        if node.type is not None:
            self.visit(node.type)
        for statement in node.body:
            self.visit(statement)

    def visit_Global(self, node) -> None:
        """Record ``global`` declarations (name is not local)."""
        if self.frame.kind == "function":
            for name in node.names:
                self.frame.declared.add(name)

    visit_Nonlocal = visit_Global

    # -- assignments -----------------------------------------------------
    def _bind_name(self, name: str, lineno: int) -> None:
        """Register a local binding for a name in the current function."""
        if self.frame.kind == "function":
            self.frame.locals.setdefault(name, lineno)

    def _bind_target(self, target, lineno: int) -> None:
        """Bind tuple/list/star targets or a single name."""
        if isinstance(target, ast.Name):
            self._bind_name(target.id, lineno)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._bind_target(element, lineno)
        elif isinstance(target, ast.Starred):
            self._bind_target(target.value, lineno)

    def visit_Assign(self, node) -> None:
        """Create global/class-var nodes, local bindings and value refs."""
        for target in node.targets:
            self._bind_target(target, node.lineno)
            self._assignment_node(target, node)
        self._maybe_reference(node.value, node.lineno)
        self.visit(node.value)
        self._add_type_comment(node.type_comment, node.lineno)

    def visit_AnnAssign(self, node) -> None:
        """Handle annotated assignment (annotation refs + node/binding)."""
        self._bind_target(node.target, node.lineno)
        self._assignment_node(node.target, node, annotation=node.annotation)
        self._add_annotation(node.annotation)
        if node.value is not None:
            self._maybe_reference(node.value, node.lineno)
            self.visit(node.value)

    def visit_AugAssign(self, node) -> None:
        """Handle augmented assignment (binding only, no global node)."""
        self._bind_target(node.target, node.lineno)
        self.visit(node.value)

    def _assignment_node(self, target, statement, annotation=None) -> None:
        """Create ``global``/``class_var`` nodes for module/class assignments."""
        if isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._assignment_node(element, statement, annotation)
            return
        if not isinstance(target, ast.Name):
            return
        if self.frame.kind == "module":
            kind = "global"
        elif self.frame.kind == "class":
            kind = "class_var"
        else:
            return
        name = target.id
        self._new_node(kind, name, self._child_qual(name), statement.lineno,
                       end_lineno=getattr(statement, "end_lineno", statement.lineno),
                       col=target.col_offset,
                       returns=render(annotation) if annotation is not None else None)
        self._add_binding(self.frame.qualname, name, "global", lineno=statement.lineno)

    def visit_NamedExpr(self, node) -> None:
        """Bind walrus targets locally."""
        self._bind_target(node.target, node.lineno)
        self.visit(node.value)

    def visit_comprehension(self, node) -> None:
        """Bind comprehension targets locally, then visit iter/ifs."""
        self._bind_target(node.target, getattr(node, "lineno", 1))
        self.visit(node.iter)
        for condition in node.ifs:
            self.visit(condition)


def _is_dead_test(test) -> bool:
    """Return True for ``if False``/``if 0``/``sys.version_info < (3, 0)``."""
    if isinstance(test, ast.Constant):
        return not bool(test.value)
    if isinstance(test, ast.Compare) and len(test.ops) == 1 \
            and isinstance(test.ops[0], ast.Lt):
        left = test.left
        if isinstance(left, ast.Attribute) and render(left) == "sys.version_info":
            comparator = test.comparators[0]
            if isinstance(comparator, ast.Tuple) and comparator.elts:
                first = comparator.elts[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, int):
                    return first.value <= 3
    return False
