"""Lookup helpers for the symbol resolver (module, name, reexport, MRO)."""

from __future__ import annotations

__all__ = ["SymbolHelpers", "annotation_names"]

import json

from .modmap import NodeRow

MAX_HOPS = 4
MAX_MRO = 8


class SymbolHelpers:
    """Module/name/reexport/MRO lookups shared by the resolver rules."""

    def _binds(self, file_id: int, scope: str, name: str) -> list:
        """Return binding rows for one (file, scope, name)."""
        return self.mm.bindings.get((file_id, scope, name), [])

    def _function_chain(self, src: NodeRow) -> list[str]:
        """Return enclosing function/method qualnames (classes excluded)."""
        chain = []
        node = src
        while node is not None and node.kind != "module":
            if node.kind in ("function", "method", "property"):
                chain.append(node.qualname)
            node = self.mm.node_by_id.get(node.parent_id) if node.parent_id else None
        return chain

    def _enclosing_class(self, src: NodeRow) -> NodeRow | None:
        """Return the class a method belongs to."""
        node = src
        while node is not None:
            if node.kind == "class":
                return node
            node = self.mm.node_by_id.get(node.parent_id) if node.parent_id else None
        return None

    def _resolve_type(self, file_id: int, text: str, depth: int = 0) -> NodeRow | None:
        """Resolve an annotation/base text to a class node."""
        if not text or depth > 3:
            return None
        cleaned = text.strip().strip("'\"")
        if "[" in cleaned:
            for leaf in _annotation_names(cleaned):
                found = self._resolve_type(file_id, leaf, depth + 1)
                if found is not None and found.kind == "class":
                    return found
            cleaned = cleaned.split("[", 1)[0]
        if "." in cleaned:
            head, tail = cleaned.split(".", 1)
            node = self._resolve_plain(file_id, head)
            if node is not None and node.kind == "class":
                method = self.mm.method_of(node, tail.split(".")[0])
                if method is not None and method.kind == "class":
                    return method
            module = self._module_of_binding(file_id, head, node)
            if module:
                return self._type_in_module(module, tail)
            return None
        node = self._resolve_plain(file_id, cleaned)
        if node is not None and node.kind == "class":
            return node
        if node is not None and node.kind == "module":
            return None
        unique = [n for n in self.mm.by_name.get(cleaned, []) if n.kind == "class"]
        if len(unique) == 1:
            return unique[0]
        return None

    def _module_of_binding(self, file_id: int, head: str, node) -> str | None:
        """Return the module an imported name stands for, if any."""
        if node is not None and node.kind == "module":
            return node.module
        for binding in self._binds(file_id, "<module>", head):
            kind = binding[3]
            if kind == "import_module":
                return binding[5]
            if kind == "import_symbol" and binding[4]:
                target = self.mm.node_by_id.get(int(binding[4]))
                if target is not None:
                    return target.module
        return None

    def _type_in_module(self, module: str, name: str) -> NodeRow | None:
        """Find a class named ``name`` exported by ``module``."""
        found = self._symbol_in_module(module, name.split(".")[0])
        if found[0] is not None and found[0].kind == "class":
            if "." in name:
                method = self.mm.method_of(found[0], name.split(".")[1])
                if method is not None and method.kind == "class":
                    return method
            return found[0]
        return None

    def _module_node(self, file_row) -> NodeRow | None:
        """Return the module node of a files row."""
        return self.mm.module_node_by_file.get(file_row.id)

    def _symbol_in_module(self, module: str, name: str, hops: int = 0,
                          visited: set | None = None) -> tuple:
        """Find ``name`` exported by ``module`` (reexport chain follows)."""
        visited = visited or set()
        key = (module, name)
        if key in visited:
            return None, None, hops, "R_REEXPORT_LOOP"
        if hops > MAX_HOPS:
            return None, None, hops, "R_REEXPORT_LOOP"
        visited.add(key)
        file_row = self.mm.module_file.get(module)
        if file_row is not None:
            node = self.mm.module_nodes.get((file_row.id, name))
            if node is not None:
                return node, "import", hops, None
            code = None
            for binding in self._binds(file_row.id, "<module>", name):
                result = self._follow_binding(binding, hops + 1, visited)
                if result[0] is not None:
                    return result
                if result[3]:
                    code = result[3]
            return None, None, hops, code or "R_UNKNOWN_NAME"
        init = self.mm.package_init.get(module)
        if init is None:
            return None, None, hops, "R_EXTERNAL_SYMBOL"
        submodule = self.mm.module_file.get(module + "." + name)
        if submodule is not None:
            return self._module_node(submodule), "import", hops, None
        code = None
        for binding in self._binds(init.id, "<module>", name):
            result = self._follow_binding(binding, hops + 1, visited)
            if result[0] is not None:
                return result
            if result[3]:
                code = result[3]
        return None, None, hops, code or "R_UNKNOWN_NAME"

    def _follow_binding(self, binding, hops: int, visited: set) -> tuple:
        """Follow one binding row to a node (or an unresolved reason)."""
        kind = binding[3]
        target_id = binding[4]
        target_module = binding[5]
        target_name = binding[6]
        if kind == "def" and target_id:
            node = self.mm.node_by_id.get(int(target_id))
            if node is not None:
                return node, "local", hops, None
            return None, None, hops, "R_UNKNOWN_NAME"
        if kind == "import_module":
            if not target_module:
                return None, None, hops, "R_EXTERNAL_MODULE"
            file_row = self.mm.module_file.get(target_module)
            if file_row is not None:
                return self._module_node(file_row), "import", hops, None
            init = self.mm.package_init.get(target_module)
            if init is not None:
                return self._module_node(init), "import", hops, None
            return None, None, hops, "R_EXTERNAL_MODULE"
        if kind == "import_symbol":
            if not target_module:
                return None, None, hops, "R_UNKNOWN_NAME"
            if target_name is None:
                return None, None, hops, "R_UNKNOWN_NAME"
            submodule = self.mm.module_file.get(target_module + "." + target_name)
            if submodule is not None:
                return self._module_node(submodule), "import", hops, None
            return self._symbol_in_module(target_module, target_name, hops, visited)
        if kind == "star":
            if not target_module:
                return None, None, hops, "R_STAR_IMPORT"
            found = self._star_name(target_module, binding[2], hops + 1)
            if found is not None:
                return found, "star", hops, None
            return None, None, hops, "R_STAR_IMPORT"
        return None, None, hops, "R_UNKNOWN_NAME"

    def _star_name(self, module: str, name: str, hops: int = 0) -> NodeRow | None:
        """Find a name exported by ``import *`` from ``module``.

        Order: ``__all__`` (when present) gates the name, then a public
        top-level definition, then the module's own ``bindings`` so that a
        package ``__init__`` that only re-exports names (B-03/B-07) still
        resolves (M-7).
        """
        if hops > MAX_HOPS:
            return None
        file_row = self.mm.package_init.get(module) or self.mm.module_file.get(module)
        if file_row is None:
            return None
        exported = self.mm.all_names.get(file_row.id)
        if exported is not None and name not in exported:
            return None
        if exported is None and name.startswith("_"):
            return None
        candidates = [n for n in self.mm.top_level.get(file_row.id, [])
                      if n.name == name and (n.is_public or exported is not None)]
        if candidates:
            return candidates[0]
        for binding in self._binds(file_row.id, "<module>", name):
            result = self._follow_binding(binding, hops + 1, set())
            if result[0] is not None:
                return result[0]
        return None

    def _resolve_plain(self, file_id: int, name: str, scope: str = "<module>") -> NodeRow | None:
        """Resolve a bare name in one file (module nodes + import bindings)."""
        node = self.mm.module_nodes.get((file_id, name))
        if node is not None:
            return node
        for binding in self._binds(file_id, scope, name):
            result = self._follow_binding(binding, 0, set())
            if result[0] is not None:
                return result[0]
        for binding in self._binds(file_id, "<module>", name):
            result = self._follow_binding(binding, 0, set())
            if result[0] is not None:
                return result[0]
        return None

    def _module_member(self, module: str, tail: str, hops: int = 0) -> tuple:
        """Resolve ``module.tail`` with the longest module prefix (R4/R7)."""
        parts = tail.split(".") if tail else []
        for count in range(len(parts), -1, -1):
            candidate = ".".join([module] + parts[:count]) if count else module
            file_row = self.mm.module_file.get(candidate)
            if file_row is None:
                file_row = self.mm.package_init.get(candidate)
            if file_row is None:
                continue
            rest = parts[count:]
            if not rest:
                return self._module_node(file_row), "import", hops, None
            node = self.mm.module_nodes.get((file_row.id, rest[0]))
            if node is None and file_row.is_package:
                for binding in self._binds(file_row.id, "<module>", rest[0]):
                    result = self._follow_binding(binding, hops + 1, set())
                    if result[0] is not None:
                        node = result[0]
                        break
            if node is None:
                return None, None, hops, "R_UNKNOWN_NAME"
            if len(rest) == 1:
                return node, "import", hops, None
            method = self.mm.method_of(node, rest[1]) if node.kind == "class" else None
            return (method or node), "import", hops, None
        return None, None, hops, "R_EXTERNAL_MODULE"

    def _mro(self, cls: NodeRow, name: str, include_self: bool,
             depth: int = 0, visited: set | None = None) -> tuple:
        """Breadth-first method lookup over declared bases (depth 8)."""
        visited = visited or set()
        if cls.id in visited or depth > MAX_MRO:
            return None, None
        visited.add(cls.id)
        if include_self:
            method = self.mm.method_of(cls, name)
            if method is not None:
                via = "mro-overload" if method.is_overload else "mro"
                return method, via
        for base_text in self.mm.class_bases(cls):
            base = self._resolve_type(cls.file_id, base_text)
            if base is None or base.kind != "class":
                continue
            method, via = self._mro(base, name, True, depth + 1, visited)
            if method is not None:
                return method, via
        return None, None

    # -- main ------------------------------------------------------------


def _annotation_names(text: str) -> list[str]:
    """Return candidate identifiers from an annotation text."""
    out = []
    token = ""
    for char in text:
        if char.isalnum() or char in "_.":
            token += char
        else:
            if token:
                out.append(token)
            token = ""
    if token:
        out.append(token)
    return [name for name in out if name not in ("typing", "None")]


