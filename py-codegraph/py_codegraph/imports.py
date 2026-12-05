"""Import statement extraction and relative anchors (PLAN §6.3, §7.2)."""

from __future__ import annotations

__all__ = ["ImportMixin", "relative_target", "names_json"]

import ast
import json

from .expr import literal_str, render
from .model import ImportRec


def names_json(names: list[list]) -> str:
    """Serialize import names as compact JSON."""
    return json.dumps(names, ensure_ascii=False, separators=(",", ":"))


def relative_target(module_text: str, level: int,
                    base_package: str) -> tuple[str | None, str | None]:
    """Resolve a relative import anchor (PLAN §7.2).

    ``base_package`` is ``module`` for ``__init__.py`` and ``package`` for
    ordinary files, so ``pkg/sub/__init__.py`` anchors at ``pkg.sub``.
    """
    if level == 0:
        return module_text, None
    parts = base_package.split(".") if base_package else []
    up = level - 1
    if not parts:
        return None, "R_RELATIVE_NO_PACKAGE"
    if up > len(parts):
        return None, "R_RELATIVE_BEYOND_ROOT"
    anchor = ".".join(parts[:len(parts) - up])
    target = anchor + ("." + module_text if module_text else "")
    return target, None


class ImportMixin:
    """``import``/``from ... import`` extraction with guard flags."""

    def _import_flags(self) -> tuple[int, int, int]:
        """Return (is_type_checking, is_guarded, is_optional) for an import."""
        tc = 1 if self.tc_depth > 0 else 0
        guarded = 1 if (self.frame.kind != "module" or self.dead_depth > 0) else 0
        optional = 1 if self.optional_depth > 0 else 0
        return tc, guarded, optional

    def _relative_base(self) -> str:
        """Return the anchor package for relative imports in this file."""
        return self.module if self._is_package else self._package

    def visit_Import(self, node) -> None:
        """Record ``import a.b`` statements and their bindings."""
        tc, guarded, optional = self._import_flags()
        for alias in node.names:
            record = ImportRec(lineno=node.lineno, col=node.col_offset, kind="import",
                               module=alias.name, level=0,
                               names=names_json([[alias.name, alias.asname]]),
                               resolved_module=alias.name, is_type_checking=tc,
                               is_guarded=guarded, is_optional=optional,
                               resolution="unresolved")
            self.imports.append(record)
            if alias.asname:
                self._add_binding(self.frame.qualname, alias.asname, "import_module",
                                  lineno=node.lineno, target_module=alias.name,
                                  import_index=len(self.imports) - 1,
                                  is_type_checking=tc)
            else:
                head = alias.name.split(".")[0]
                self._add_binding(self.frame.qualname, head, "import_module",
                                  lineno=node.lineno, target_module=head,
                                  import_index=len(self.imports) - 1,
                                  is_type_checking=tc)

    def visit_ImportFrom(self, node) -> None:
        """Record ``from ... import ...`` statements and their bindings."""
        tc, guarded, optional = self._import_flags()
        module_text = node.module or ""
        resolved, code = relative_target(module_text, node.level, self._relative_base())
        names = [[a.name, a.asname] for a in node.names]
        kind = "star" if any(a.name == "*" for a in node.names) else "from"
        record = ImportRec(lineno=node.lineno, col=node.col_offset, kind=kind,
                           module=module_text, level=node.level,
                           names=names_json(names), resolved_module=resolved,
                           is_type_checking=tc, is_guarded=guarded,
                           is_optional=optional, resolution="unresolved",
                           unresolved_code=code)
        self.imports.append(record)
        index = len(self.imports) - 1
        for alias in node.names:
            if alias.name == "*":
                self._add_binding(self.frame.qualname, "*", "star", lineno=node.lineno,
                                  target_module=resolved, import_index=index,
                                  is_type_checking=tc)
                continue
            bind_name = alias.asname or alias.name
            self._add_binding(self.frame.qualname, bind_name, "import_symbol",
                              lineno=node.lineno, target_module=resolved,
                              target_name=alias.name, import_index=index,
                              is_type_checking=tc)

    def _maybe_dynamic_import(self, node) -> None:
        """Record literal and non-literal importlib/__import__ calls."""
        name = render(node.func)
        if name not in ("importlib.import_module", "import_module", "__import__"):
            return
        tc, guarded, optional = self._import_flags()
        if not node.args:
            return
        module_arg = literal_str(node.args[0])
        if module_arg is None:
            self.imports.append(ImportRec(
                lineno=node.lineno, col=node.col_offset, kind="dynamic",
                module="", names=names_json([["", None]]), is_literal=0,
                is_type_checking=tc, is_guarded=guarded, is_optional=optional,
                resolution="unresolved", unresolved_code="R_DYNAMIC_IMPORT"))
            return
        level = 0
        module_text = module_arg
        base = ""
        if module_arg.startswith("."):
            level = len(module_arg) - len(module_arg.lstrip("."))
            module_text = module_arg[level:]
            base = self._relative_base()
        if node.args[1:]:
            second = node.args[1]
            if isinstance(second, ast.Name) and second.id == "__package__":
                base = self._relative_base()
            elif isinstance(second, ast.Name) and second.id == "__name__":
                base = self.module if self._is_package else self._package
            elif literal_str(second) is not None:
                base = literal_str(second) or ""
        resolved, code = relative_target(module_text, level, base)
        self.imports.append(ImportRec(
            lineno=node.lineno, col=node.col_offset, kind="dynamic",
            module=module_text, level=level,
            names=names_json([[module_arg, None]]), resolved_module=resolved,
            is_type_checking=tc, is_guarded=guarded, is_optional=optional,
            resolution="unresolved", unresolved_code=code))
