"""Reverse reachability for ``affected`` (PLAN §11.3)."""

from __future__ import annotations

__all__ = ["resolve_targets", "affected", "format_text"]

import json
import os

from .errors import TargetNotFound
from .imports_resolve import submodule_imports
from .util import like_escape, normalize_path, normalize_path_literal

MAX_DEPTH = 64
MAX_RESULTS = 5000


def _file_row(con, relpath: str):
    """Return the files row for a relpath, or None."""
    return con.execute("SELECT id, relpath, package, is_package, is_test"
                       " FROM files WHERE relpath=?", (relpath,)).fetchone()


def resolve_targets(con, root: str, targets: list[str], *,
                    package: bool = False) -> tuple[list[dict], bool]:
    """Resolve CLI targets to files and nodes (PLAN §11.3 table)."""
    resolved: list[dict] = []
    ambiguous = False
    seen = set()
    for target in targets:
        text = target.strip()
        if not text:
            continue
        kind = None
        row = None
        node_rows = []
        looks_like_path = (text.endswith(".py") or "/" in text or "\\" in text
                           or text.startswith(".") or os.path.isabs(text))
        if looks_like_path:
            relpath = normalize_path(root, text)
            row = _file_row(con, relpath)
            if row is None and "\\" in text:
                literal = normalize_path_literal(root, text)
                row = _file_row(con, literal)
                if row is not None:
                    relpath = literal
            kind = "file"
        elif con.execute("SELECT 1 FROM files WHERE module=? LIMIT 1",
                         (text,)).fetchone() is not None:
            row = con.execute("SELECT id, relpath, package, is_package, is_test"
                              " FROM files WHERE module=? ORDER BY relpath LIMIT 1",
                              (text,)).fetchone()
            kind = "module"
        if row is None:
            node_rows = con.execute(
                "SELECT id, key, name, kind, dotted FROM nodes WHERE dotted=?"
                " ORDER BY file_id, lineno", (text,)).fetchall()
            if node_rows:
                kind = "symbol"
            else:
                node_rows = con.execute(
                    "SELECT id, key, name, kind, dotted FROM nodes WHERE name=?"
                    " ORDER BY file_id, lineno", (text,)).fetchall()
                if node_rows:
                    kind = "symbol"
                    ambiguous = len(node_rows) > 1
        if row is None and not node_rows:
            raise TargetNotFound("target not found: %s" % target)
        key = (kind, row["relpath"] if row is not None else None,
               tuple(sorted(int(n["id"]) for n in node_rows)))
        if key in seen:
            continue
        seen.add(key)
        entry = {"input": target, "kind": kind, "resolved": None, "files": [],
                 "nodes": []}
        if row is not None:
            entry["resolved"] = row["relpath"]
            entry["files"].append(row["relpath"])
            if package:
                prefix = os.path.dirname(row["relpath"])
                prefix = (prefix + "/") if prefix else ""
                # LIKE에서 `_`와 `%`는 와일드카드다. 디렉터리 이름에 흔한 `_`(py_codegraph/)를
                # 그대로 넘기면 `pyXcodegraph/…`까지 영향 범위에 끼어든다.
                pattern = like_escape(prefix) + "%.py"
                for sub in con.execute(
                        "SELECT relpath FROM files WHERE relpath LIKE ? ESCAPE '\\'"
                        " ORDER BY relpath", (pattern,)):
                    if sub["relpath"] not in entry["files"]:
                        entry["files"].append(sub["relpath"])
        if node_rows:
            entry["nodes"] = [n["key"] for n in node_rows]
            if entry["resolved"] is None:
                entry["resolved"] = node_rows[0]["dotted"]
        resolved.append(entry)
    if not resolved:
        raise TargetNotFound("no usable target")
    return resolved, ambiguous


def _seed_ids(con, entries: list[dict]) -> tuple[set[int], set[int]]:
    """Return (node ids, file ids) for the resolved targets.

    A file/module target seeds *every* node of that file (a change to the file
    can affect any of them). A symbol target seeds only that symbol plus the
    file's module node, so ``a.f1`` and ``a.f2`` stay distinct (M-6).
    """
    node_ids: set[int] = set()
    file_ids: set[int] = set()
    for entry in entries:
        for relpath in entry["files"]:
            row = _file_row(con, relpath)
            if row is None:
                continue
            file_ids.add(int(row["id"]))
            for item in con.execute("SELECT id FROM nodes WHERE file_id=?",
                                    (int(row["id"]),)):
                node_ids.add(int(item[0]))
        for key in entry["nodes"]:
            row = con.execute("SELECT id, file_id FROM nodes WHERE key=?",
                              (key,)).fetchone()
            if row is not None:
                node_ids.add(int(row["id"]))
                file_ids.add(int(row["file_id"]))
    for file_id in list(file_ids):
        module = con.execute(
            "SELECT id FROM nodes WHERE file_id=? AND kind='module'",
            (file_id,)).fetchone()
        if module is not None:
            node_ids.add(int(module[0]))
    return node_ids, file_ids


def _seed_symbol_names(con, entries: list[dict]) -> dict[int, set[str]]:
    """Map seed file id → the symbol names explicitly targeted in it.

    Used to keep ``from a import f1`` importers apart from ``from a import f2``
    importers when the target is a symbol (M-6).
    """
    out: dict[int, set[str]] = {}
    for entry in entries:
        if entry["kind"] != "symbol":
            continue
        for key in entry["nodes"]:
            row = con.execute("SELECT file_id, name FROM nodes WHERE key=?",
                              (key,)).fetchone()
            if row is not None:
                out.setdefault(int(row[0]), set()).add(row[1])
    return out


def _import_reaches_symbol(row, allowed: set[str] | None) -> bool:
    """Decide whether one imports row can reach a targeted symbol name."""
    if allowed is None:
        return True
    kind = row["kind"]
    if kind == "import":
        return True
    names = _imported_names(row["names"])
    if not names:
        return True
    if "*" in names:
        return True
    return bool(names & allowed)


def _placeholders(values) -> str:
    """Return a comma-separated placeholder list."""
    return ",".join("?" for _ in values)


def _relpath(con, file_id: int) -> str:
    """Return the relpath of a file id."""
    row = con.execute("SELECT relpath FROM files WHERE id=?", (file_id,)).fetchone()
    return row[0] if row else "?"


def affected(con, root: str, targets: list[str], *, depth: int | None = None,
             tests_only: bool = False, exact_only: bool = False,
             include_possible: bool = False, include_type_checking: bool = True,
             runtime_only: bool = False, include_implicit_package: bool = True,
             explain: bool = False, package: bool = False,
             max_results: int = MAX_RESULTS) -> dict:
    """Compute the reverse closure of the target set (files and tests)."""
    entries, ambiguous = resolve_targets(con, root, targets, package=package)
    seed_nodes, seed_files = _seed_ids(con, entries)
    seed_names = _seed_symbol_names(con, entries)
    limit_depth = MAX_DEPTH if depth is None else max(1, min(int(depth), MAX_DEPTH))
    found: dict[int, dict] = {}
    parent: dict[int, tuple[int | None, str | None]] = {
        file_id: (None, None) for file_id in seed_files}
    visited_files = set(seed_files)
    visited_nodes = set(seed_nodes)
    frontier_nodes = set(seed_nodes)
    frontier_files = set(seed_files)
    kinds = ["call", "reference", "inherit", "decorator"]
    if not runtime_only:
        kinds.append("annotation")
    current = 0
    while current < limit_depth and (frontier_nodes or frontier_files):
        current += 1
        next_nodes: set[int] = set()
        next_files: set[int] = set()
        import_files: set[int] = set()
        if frontier_nodes:
            marks = _placeholders(frontier_nodes)
            rows = con.execute(
                "SELECT e.kind, e.confidence, e.lineno, src.id AS src_node,"
                " src.file_id AS src_file, src.name AS src_name,"
                " dst.file_id AS dst_file FROM edges e"
                " JOIN nodes dst ON dst.id=e.dst_node_id"
                " JOIN nodes src ON src.id=e.src_node_id"
                " WHERE e.dst_node_id IN (%s)" % marks,
                list(frontier_nodes)).fetchall()
            for row in rows:
                if row["kind"] not in kinds:
                    continue
                if row["kind"] == "annotation" and not include_type_checking:
                    continue
                if exact_only and row["confidence"] not in ("exact", "inferred"):
                    continue
                src_file = int(row["src_file"])
                if src_file in visited_files:
                    continue
                _record(found, parent, src_file, current,
                        "%s:%d %s" % (_relpath(con, src_file),
                                      int(row["lineno"]), row["src_name"]),
                        int(row["dst_file"]))
                next_nodes.add(int(row["src_node"]))
                next_files.add(src_file)
        if frontier_files:
            marks = _placeholders(frontier_files)
            rows = con.execute(
                "SELECT file_id, target_file_id, is_implicit, kind, names FROM imports"
                " WHERE target_file_id IN (%s)" % marks,
                list(frontier_files)).fetchall()
            for row in rows:
                if row["is_implicit"] and not include_implicit_package:
                    continue
                if not _import_reaches_symbol(row, seed_names.get(
                        int(row["target_file_id"]))):
                    continue
                src_file = int(row["file_id"])
                if src_file in visited_files:
                    continue
                _record(found, parent, src_file, current,
                        "import %s" % _relpath(con, int(row["target_file_id"])),
                        int(row["target_file_id"]))
                next_files.add(src_file)
                import_files.add(src_file)
            for item in submodule_imports(con, frontier_files):
                if item["is_implicit"] and not include_implicit_package:
                    continue
                src_file = item["src_file"]
                if src_file in visited_files:
                    continue
                _record(found, parent, src_file, current,
                        "import %s" % _relpath(con, item["dst_file"]),
                        item["dst_file"])
                next_files.add(src_file)
                import_files.add(src_file)
            for src_file, package_name, init_file in _reexport_importers(
                    con, frontier_files):
                if src_file in visited_files:
                    continue
                _record(found, parent, src_file, current,
                        "reexport %s" % package_name, init_file)
                next_files.add(src_file)
                import_files.add(src_file)
        for file_id in import_files:
            for item in con.execute("SELECT id FROM nodes WHERE file_id=?",
                                    (file_id,)):
                next_nodes.add(int(item[0]))
        next_nodes -= visited_nodes
        next_files -= visited_files
        visited_nodes |= next_nodes
        visited_files |= next_files
        frontier_nodes = next_nodes
        frontier_files = next_files
    result_files = []
    for file_id, info in sorted(found.items(),
                                key=lambda item: _relpath(con, item[0])):
        row = con.execute("SELECT relpath, is_test FROM files WHERE id=?",
                          (file_id,)).fetchone()
        if row is None:
            continue
        item = {"file": row["relpath"], "depth": info["depth"],
                "is_test": int(row["is_test"]), "reason": info["reason"]}
        if explain:
            item["chain"] = _chain(con, parent, file_id)
        result_files.append(item)
    tests = [item for item in result_files if item["is_test"]]
    sources = [item for item in result_files if not item["is_test"]]
    if tests_only:
        sources = []
    possible = _possible_files(con, entries) if include_possible else []
    truncated = len(result_files) > max_results
    return {"targets": entries, "tests": tests[:max_results],
            "sources": sources[:max_results], "possible": possible,
            "truncated": truncated, "ambiguous": ambiguous,
            "depth": None if depth is None else limit_depth,
            "explain": explain}


def _record(found: dict, parent: dict, file_id: int, depth: int, reason: str,
            source_file: int | None) -> None:
    """Record one newly reached file and the edge that reached it."""
    if file_id in found:
        return
    found[file_id] = {"depth": depth, "reason": reason}
    parent[file_id] = (source_file, reason)


def _chain(con, parent: dict, file_id: int) -> list[dict]:
    """Return the seed-to-file explanation chain for ``--explain``."""
    steps = []
    node: int | None = file_id
    while node is not None:
        previous, reason = parent.get(node, (None, None))
        steps.append({"file": _relpath(con, node), "reason": reason})
        node = previous
    steps.reverse()
    return steps


def _reexport_importers(con, file_ids) -> list[tuple[int, str, int]]:
    """Files importing a package name that the target module reexports."""
    out: list[tuple[int, str, int]] = []
    marks = _placeholders(file_ids)
    targets = con.execute(
        "SELECT module, package, is_package FROM files WHERE id IN (%s)" % marks,
        list(file_ids)).fetchall()
    for target in targets:
        module = target["module"]
        package = module if target["is_package"] else target["package"]
        if not package or package == module:
            continue
        init = con.execute(
            "SELECT id FROM files WHERE module=? AND is_package=1",
            (package,)).fetchone()
        if init is None:
            continue
        names = [row[0] for row in con.execute(
            "SELECT name FROM bindings WHERE file_id=? AND target_module=?",
            (int(init[0]), module))]
        if not names:
            continue
        wanted = set(names)
        for row in con.execute(
                "SELECT DISTINCT file_id, names FROM imports WHERE resolved_module=?"
                " AND is_implicit=0", (package,)).fetchall():
            imported = _imported_names(row[1])
            if wanted & imported:
                out.append((int(row[0]), package, int(init[0])))
    return out


def _imported_names(text: str) -> set[str]:
    """Parse an imports.names JSON value into a set of names."""
    try:
        items = json.loads(text or "[]")
    except (TypeError, ValueError):
        return set()
    out = set()
    for item in items:
        if isinstance(item, list) and item and item[0]:
            out.add(item[0])
    return out


def _possible_files(con, entries) -> list[dict]:
    """Files with unresolved refs matching the target names (--include-possible)."""
    names = set()
    for entry in entries:
        names.add(os.path.basename(entry["input"]).replace(".py", ""))
        if entry["resolved"]:
            names.add(entry["resolved"].split(".")[-1])
        for relpath in entry["files"]:
            row = _file_row(con, relpath)
            if row is None:
                continue
            for node in con.execute(
                    "SELECT name FROM nodes WHERE file_id=? AND kind<>'module'",
                    (int(row["id"]),)):
                names.add(node[0])
    out = []
    for name in sorted(names):
        rows = con.execute(
            "SELECT DISTINCT f.relpath FROM unresolved u JOIN refs r ON r.id=u.ref_id"
            " JOIN files f ON f.id=r.file_id WHERE r.raw=? OR r.head=?",
            (name, name)).fetchall()
        for row in rows:
            out.append({"file": row[0], "reason": "unresolved %s" % name})
    return out


def format_text(result: dict) -> str:
    """Render the compact affected text format."""
    target_text = ", ".join(item["input"] for item in result["targets"])
    depth_text = "depth %s" % result["depth"] if result["depth"] else "depth ∞"
    lines = ["py-codegraph affected %s · %d tests, %d sources (%s)"
             % (target_text, len(result["tests"]), len(result["sources"]), depth_text)]
    if result["tests"]:
        lines.append("tests (%d)" % len(result["tests"]))
        for item in result["tests"]:
            lines.append("  %-28s d%d via %s" % (item["file"], item["depth"],
                                                 item["reason"]))
    if result["sources"]:
        lines.append("sources (%d)" % len(result["sources"]))
        for item in result["sources"]:
            lines.append("  %-28s d%d %s" % (item["file"], item["depth"],
                                             item["reason"]))
    if result.get("explain"):
        for item in result["sources"] + result["tests"]:
            for step in item.get("chain", []):
                lines.append("  chain %s <- %s" % (step["file"],
                                                  step["reason"] or "target"))
    if result["possible"]:
        lines.append("possible (%d)" % len(result["possible"]))
        for item in result["possible"]:
            lines.append("  %-28s %s" % (item["file"], item["reason"]))
    if result["truncated"]:
        lines.append("(truncated)")
    return "\n".join(lines) + "\n"
