"""In-memory module/node map used by the resolver (PLAN §8)."""

from __future__ import annotations

__all__ = ["NodeRow", "FileRow", "ModuleMap", "load_map"]

import json
import sqlite3


class FileRow:
    """One row of ``files`` with the fields resolution needs."""

    __slots__ = ("id", "relpath", "module", "package", "is_package", "is_test",
                 "parse_ok")

    def __init__(self, row):
        self.id = int(row[0])
        self.relpath = row[1]
        self.module = row[2]
        self.package = row[3]
        self.is_package = int(row[4])
        self.is_test = int(row[5])
        self.parse_ok = int(row[6])


class NodeRow:
    """One row of ``nodes`` with the fields resolution needs."""

    __slots__ = ("id", "file_id", "key", "kind", "name", "qualname", "dotted",
                 "module", "parent_id", "lineno", "returns", "params", "bases",
                 "keywords", "is_overload", "is_shadowed", "is_public",
                 "is_conditional")

    def __init__(self, row):
        self.id = int(row[0])
        self.file_id = int(row[1])
        self.key = row[2]
        self.kind = row[3]
        self.name = row[4]
        self.qualname = row[5]
        self.dotted = row[6]
        self.module = row[7]
        self.parent_id = row[8]
        self.lineno = int(row[9])
        self.returns = row[10]
        self.params = row[11]
        self.bases = row[12]
        self.keywords = row[13] or ""
        self.is_overload = int(row[14] or 0)
        self.is_shadowed = int(row[15] or 0)
        self.is_public = int(row[16] or 0)
        self.is_conditional = int(row[17] or 0)

    @property
    def parent_qual(self) -> str:
        """Return the qualname of the enclosing scope."""
        if "<locals>" in self.qualname:
            head, _tail = self.qualname.split(".<locals>.", 1)
            return head
        if "." in self.qualname:
            return self.qualname.rsplit(".", 1)[0]
        return "<module>"

    @property
    def is_callable(self) -> bool:
        """Return True for node kinds that can be called or referenced."""
        return self.kind in ("function", "method", "property", "class")

    def is_method(self) -> bool:
        """Return True for class member kinds."""
        return self.kind in ("method", "property", "class_var")


class ModuleMap:
    """Loaded maps: module→file, name→nodes, bindings, children."""

    def __init__(self):
        """Create empty maps."""
        self.files: dict[int, FileRow] = {}
        self.by_relpath: dict[str, FileRow] = {}
        self.module_file: dict[str, FileRow] = {}
        self.package_init: dict[str, FileRow] = {}
        self.nodes: list[NodeRow] = []
        self.node_by_id: dict[int, NodeRow] = {}
        self.node_by_key: dict[str, NodeRow] = {}
        self.by_name: dict[str, list[NodeRow]] = {}
        self.by_file_name: dict[tuple[int, str], list[NodeRow]] = {}
        self.module_nodes: dict[tuple[int, str], NodeRow] = {}
        self.module_node_by_file: dict[int, NodeRow] = {}
        self.top_level: dict[int, list[NodeRow]] = {}
        self.by_dotted: dict[str, list[NodeRow]] = {}
        self.by_module_qual: dict[tuple[str, str], list[NodeRow]] = {}
        self.children: dict[int, list[NodeRow]] = {}
        self.bindings: dict[tuple[int, str, str], list] = {}
        self.binding_rows: list = []
        self.annotations: dict[tuple[int, str], str] = {}
        self.global_annotations: dict[tuple[int, str], str] = {}
        self.all_names: dict[int, list[str]] = {}

    def add_file(self, row) -> None:
        """Register one files row and its module indexes."""
        file_row = FileRow(row)
        self.files[file_row.id] = file_row
        self.by_relpath[file_row.relpath] = file_row
        if file_row.module and not file_row.module.startswith("__file__:"):
            self.module_file.setdefault(file_row.module, file_row)
            if file_row.is_package:
                self.package_init.setdefault(file_row.module, file_row)

    def add_node(self, row) -> None:
        """Register one nodes row in every index."""
        node = NodeRow(row)
        self.nodes.append(node)
        self.node_by_id[node.id] = node
        self.node_by_key[node.key] = node
        self.by_name.setdefault(node.name, []).append(node)
        self.by_file_name.setdefault((node.file_id, node.name), []).append(node)
        if node.kind == "module":
            self.module_node_by_file[node.file_id] = node
            self._record_all_names(node)
        elif node.parent_qual == "<module>":
            self.module_nodes[(node.file_id, node.name)] = node
            self.top_level.setdefault(node.file_id, []).append(node)
        self.by_dotted.setdefault(node.dotted, []).append(node)
        self.by_module_qual.setdefault((node.module, node.qualname), []).append(node)
        if node.parent_id:
            self.children.setdefault(int(node.parent_id), []).append(node)
        self._record_annotation(node)

    def _record_annotation(self, node: NodeRow) -> None:
        """Index one declared annotation by (file, name) for O(1) R9 lookup.

        The extractor stores parameter annotations as ``[[name, annotation]]``
        and module-level annotated assignments as a ``global`` node's
        ``returns``; both are folded into one dictionary so that resolution
        never scans every node per reference (M-8).
        """
        if node.kind == "global" and node.returns:
            self.global_annotations[(node.file_id, node.name)] = node.returns
        if not node.params:
            return
        try:
            items = json.loads(node.params)
        except (TypeError, ValueError):
            return
        for item in items:
            if item and len(item) > 1 and item[1]:
                key = (node.file_id, str(item[0]).lstrip("*"))
                self.annotations.setdefault(key, item[1])

    def _record_all_names(self, node: NodeRow) -> None:
        """Recover ``__all__`` from the module node's keyword text.

        The extractor appends the ``__all__`` names after the module name in
        ``nodes.keywords``; the first token is the module's dotted name.
        """
        tokens = node.keywords.split()
        if len(tokens) > 1 and node.module and tokens[0] == node.module:
            self.all_names[node.file_id] = tokens[1:]

    def annotation_of(self, file_id: int, name: str) -> str | None:
        """Return the declared annotation for a name in one file."""
        key = (file_id, name)
        found = self.global_annotations.get(key)
        if found:
            return found
        return self.annotations.get(key)

    def add_binding(self, row) -> None:
        """Register one bindings row under (file, scope, name)."""
        self.bindings.setdefault((int(row[0]), row[1], row[2]), []).append(row)
        self.binding_rows.append(row)

    def module_node(self, file_id: int) -> NodeRow | None:
        """Return the module node of a file."""
        return self.module_node_by_file.get(file_id)

    def class_bases(self, node: NodeRow) -> list[str]:
        """Return base names of a class node (unwrapped from subscripts)."""
        if not node.bases:
            return []
        try:
            values = json.loads(node.bases)
        except (TypeError, ValueError):
            return []
        out = []
        for text in values:
            out.append(text.split("[", 1)[0].strip())
        return out

    def method_of(self, class_node: NodeRow, name: str) -> NodeRow | None:
        """Find a method/property/class_var by name directly on a class."""
        candidates = [n for n in self.children.get(class_node.id, [])
                      if n.name == name and n.is_method()]
        if not candidates:
            return None
        implementations = [n for n in candidates if not n.is_overload]
        chosen = implementations or candidates
        return sorted(chosen, key=lambda n: n.lineno)[-1]


def load_map(con) -> ModuleMap:
    """Read files, nodes and bindings into a :class:`ModuleMap`."""
    mm = ModuleMap()
    for row in con.execute(
            "SELECT id, relpath, module, package, is_package, is_test, parse_ok"
            " FROM files ORDER BY relpath"):
        mm.add_file(row)
    for row in con.execute(
            "SELECT id, file_id, key, kind, name, qualname, dotted, module,"
            " parent_id, lineno, returns, params, bases, keywords, is_overload,"
            " is_shadowed, is_public, is_conditional FROM nodes ORDER BY id"):
        mm.add_node(row)
    for row in con.execute(
            "SELECT file_id, scope, name, kind, target_node_id, target_module,"
            " target_name, import_id, lineno, is_type_checking FROM bindings"
            " ORDER BY id"):
        mm.add_binding(row)
    return mm


def module_chain(name: str) -> list[str]:
    """Return the successive dotted prefixes of ``name`` (longest first)."""
    parts = name.split(".") if name else []
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


def sqlite_row_dict(row) -> dict:
    """Convert a sqlite3.Row to a plain dict."""
    if isinstance(row, sqlite3.Row):
        return {key: row[key] for key in row.keys()}
    return dict(row)
