"""Symbol resolution: refs → nodes with the R0~R12 rules (PLAN §8)."""

from __future__ import annotations

__all__ = ["Resolver", "BUILTINS"]

import builtins
import json

from .modmap import NodeRow
from .symbol_helpers import SymbolHelpers

BUILTINS = frozenset(dir(builtins))
MAX_CANDIDATES = 8



class Resolver(SymbolHelpers):
    """Resolve refs to nodes with the R0~R12 rules."""

    def __init__(self, con, mm):
        """Store the connection, map and a per-ref result cache."""
        self.con = con
        self.mm = mm
        self.cache: dict[int, tuple] = {}
        self.serial = 0

    # -- helpers ---------------------------------------------------------

    def resolve_ref(self, ref_id: int) -> tuple:
        """Resolve one ref; returns (targets, code, detail)."""
        if ref_id in self.cache:
            return self.cache[ref_id]
        self.serial += 1
        if self.serial > 100000:
            self.cache.clear()
            self.serial = 0
        row = self._load_ref(ref_id)
        if row is None:
            result = ([], "R_UNKNOWN_NAME", None)
        else:
            result = self._resolve_row(row)
        self.cache[ref_id] = result
        return result

    def _load_ref(self, ref_id: int):
        """Load one ref joined with its source node."""
        row = self.con.execute(
            "SELECT r.id, r.file_id, r.kind, r.raw, r.head, r.tail, r.depth,"
            " r.recv_kind, r.lineno, r.flags, r.src_node_id FROM refs r"
            " WHERE r.id=?", (ref_id,)).fetchone()
        return row

    def _chain(self, file_id: int, scope_chain: list[str], name: str, kinds):
        """Yield bindings for a name from the innermost scope outward."""
        for scope in scope_chain:
            for binding in self._binds(file_id, scope, name):
                if binding[3] in kinds:
                    yield binding
        for binding in self._binds(file_id, "<module>", name):
            if binding[3] in kinds:
                yield binding

    def _resolve_row(self, row) -> tuple:
        """Apply the ordered rules to one ref row."""
        head = row["head"]
        tail = row["tail"]
        recv = row["recv_kind"]
        kind = row["kind"]
        src = self.mm.node_by_id.get(int(row["src_node_id"]))
        if src is None:
            return [], "R_UNKNOWN_NAME", None
        too_deep = row["flags"] == "chain_too_deep" or int(row["depth"]) > 3
        if row["flags"] == "getattr_dynamic":
            return [], "R_DYNAMIC_GETATTR", None
        if recv in ("expr", "subscript"):
            return [], "R_DYNAMIC_RECEIVER", None
        file_id = int(row["file_id"])
        chain = self._function_chain(src)
        if recv in ("self", "cls", "super"):
            cls = self._enclosing_class(src)
            if cls is None:
                return [], "R_DYNAMIC_RECEIVER", None
            target, via = self._mro(cls, tail.split(".")[0], recv != "super")
            if target is None:
                return [], "R_DYNAMIC_GETATTR", None
            return ([(target, "exact", via or "mro", 0)], None, None)
        if recv == "call":
            return self._resolve_from_call(row, src, kind)
        if recv in ("none", "name") or kind in ("annotation", "inherit", "decorator"):
            local = list(self._chain(file_id, chain, head, ("local",))) if recv == "none" else []
            if local and tail == "":
                return [], "R_SHADOWED_LOCAL", None
            def_targets = []
            for binding in self._chain(file_id, chain, head, ("def",)):
                if tail == "" and recv == "none" and binding[4]:
                    target = self.mm.node_by_id.get(int(binding[4]))
                    if target is not None:
                        def_targets.append(target)
            if def_targets:
                chosen = [n for n in def_targets if not n.is_shadowed]
                return ([(chosen[-1] if chosen else def_targets[-1], "exact",
                          "local", 0)], None, None)
            import_targets = []
            import_code = None
            star_present = False
            for binding in self._chain(file_id, chain, head,
                                       ("import_symbol", "import_module")):
                targets, via, hops, code = self._from_import_binding(binding, tail)
                if targets:
                    import_targets.extend((t, via, hops) for t in targets)
                elif code and import_code is None:
                    import_code = code
            if import_targets:
                seen = []
                for target, via, hops in import_targets:
                    if target.id in [n.id for n, _v, _h in seen]:
                        continue
                    if via == "import" and hops > 0:
                        via = "reexport"
                    seen.append((target, via, hops))
                multiple = len(seen) > 1
                return ([(t, "inferred" if via == "star" or multiple else "exact",
                          via, hops) for t, via, hops in seen], None, None)
            for binding in self._chain(file_id, chain, "*", ("star",)):
                star_present = True
                module = binding[5]
                found = self._star_name(module or "", head) if tail == "" else None
                if found is not None:
                    return ([(found, "inferred", "star", 0)], None, None)
            if star_present and tail == "":
                return [], "R_STAR_IMPORT", None
            if import_code and recv in ("none", "name"):
                return [], import_code, None
            node = self.mm.module_nodes.get((file_id, head))
            if node is not None:
                if tail and node.kind == "class":
                    method = self.mm.method_of(node, tail.split(".")[0])
                    if method is not None:
                        return ([(method, "exact", "local", 0)], None, None)
                if tail == "":
                    if kind == "call" and not node.is_callable:
                        return [], "R_NOT_CALLABLE", None
                    return ([(node, "exact", "local", 0)], None, None)
            typed = self._from_annotation(file_id, head, tail)
            if typed != ():
                return typed
            if tail == "":
                if head in BUILTINS:
                    return [], "R_BUILTIN", None
                return self._global_name(head, file_id)
            if too_deep:
                return [], "R_CHAIN_TOO_DEEP", None
            if recv == "name":
                return [], "R_DYNAMIC_RECEIVER", None
            if head in BUILTINS:
                return [], "R_BUILTIN", None
            return self._global_name(head, file_id)
        return [], "R_UNKNOWN_NAME", None

    def _from_import_binding(self, binding, tail: str) -> tuple:
        """Resolve an import binding, then apply the remaining tail.

        Returns ``(targets, via, hops, code)``; ``targets`` is empty on
        failure and ``code`` explains why.
        """
        result = self._follow_binding(binding, 0, set())
        node, via, hops, code = result
        if node is None:
            return [], None, hops, code or "R_UNKNOWN_NAME"
        if not tail:
            return [node], via, hops, None
        if node.kind == "module":
            member = self._module_member(node.module, tail, hops)
            if member[0] is None:
                return [], None, hops, member[3]
            return [member[0]], member[1], hops, None
        if node.kind == "class":
            method = self.mm.method_of(node, tail.split(".")[0])
            if method is not None:
                return [method], via, hops, None
        return [], None, hops, code or "R_UNKNOWN_NAME"

    def _resolve_from_call(self, row, src: NodeRow, kind: str) -> tuple:
        """R10: ``f().g()`` uses the inner call's return annotation."""
        head = row["head"]
        file_id = int(row["file_id"])
        candidates = self.con.execute(
            "SELECT id, raw FROM refs WHERE file_id=? AND lineno=? AND"
            " kind='call' AND id<>? ORDER BY id", (file_id, row["lineno"], row["id"]))
        inner_id = None
        for candidate in candidates:
            raw = candidate[1] or ""
            if raw == head or head == raw or head.startswith(raw + "("):
                inner_id = int(candidate[0])
                break
        if inner_id is None:
            return [], "R_CHAIN_FROM_CALL", None
        targets, code, _detail = self.resolve_ref(inner_id)
        tail_name = row["tail"].split(".")[0]
        dynamic = self._dynamic_target(file_id, row["lineno"], head)
        if dynamic is not None:
            member = self._module_member(dynamic, row["tail"])
            if member[0] is not None:
                return ([(member[0], "exact", "import", 0)], None, None)
        for target, _conf, _via, _hops in targets:
            if target.kind == "module":
                member = self._module_member(target.module, row["tail"])
                if member[0] is not None:
                    return ([(member[0], "exact", "import", 0)], None, None)
            text = target.returns
            if not text:
                continue
            cls = self._resolve_type(target.file_id, text)
            if cls is None:
                continue
            method = self.mm.method_of(cls, tail_name)
            if method is not None:
                _ = kind
                return ([(method, "inferred", "return-annotation", 0)], None, None)
        return [], "R_CHAIN_FROM_CALL", None

    def _dynamic_target(self, file_id: int, lineno: int, head: str) -> str | None:
        """Return the resolved module of a dynamic import on this line."""
        if not (head.startswith("importlib.import_module") or
                head.startswith("__import__") or head.startswith("import_module(")):
            return None
        row = self.con.execute(
            "SELECT resolved_module FROM imports WHERE file_id=? AND lineno=?"
            " AND kind='dynamic' ORDER BY id LIMIT 1", (file_id, lineno)).fetchone()
        return row[0] if row is not None else None

    def _from_annotation(self, file_id: int, head: str, tail: str) -> tuple:
        """R9: receiver annotated with an in-repo class."""
        if not tail:
            return ()
        annotation = self._annotation_of(file_id, head)
        if not annotation:
            return ()
        cls = self._resolve_type(file_id, annotation)
        if cls is None:
            return ()
        method = self.mm.method_of(cls, tail.split(".")[0])
        if method is None:
            return ()
        return ([(method, "inferred", "annotation", 0)], None, None)

    def _annotation_of(self, file_id: int, name: str) -> str | None:
        """Find the declared annotation for a parameter or module global."""
        return self.mm.annotation_of(file_id, name)

    def _global_name(self, name: str, file_id: int) -> tuple:
        """R11/R12: repo-wide *module-level* name fallback.

        A bare name inside a function body can only see module globals and
        builtins, never class attributes or methods, so the candidate pool is
        limited to top-level class/function/global definitions (C-2, D-02).
        """
        candidates = [n for n in self.mm.by_name.get(name, [])
                      if n.kind in ("class", "function", "global")
                      and n.parent_qual == "<module>" and not n.is_shadowed]
        if not candidates:
            return [], "R_UNKNOWN_NAME", None
        if len(candidates) == 1:
            return ([(candidates[0], "heuristic", "global", 0)], None, None)
        package = self.mm.files[file_id].package if file_id in self.mm.files else ""
        same = [n for n in candidates if self.mm.files[n.file_id].package == package]
        pool = same or candidates
        pool = sorted(pool, key=lambda n: (n.file_id, n.lineno))
        detail = json.dumps({"candidates": [n.key for n in pool[:MAX_CANDIDATES]],
                             "total": len(pool)}, ensure_ascii=False)[:400]
        if len(pool) > MAX_CANDIDATES:
            pool = pool[:MAX_CANDIDATES]
            targets = [(n, "ambiguous", "global", 0) for n in pool]
            return targets, "R_AMBIGUOUS_NAME", detail
        targets = [(n, "ambiguous", "global", 0) for n in pool]
        return targets, "R_AMBIGUOUS_NAME", detail
