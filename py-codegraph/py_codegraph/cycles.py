"""Circular import detection with an iterative Tarjan SCC (PLAN §11.2)."""

from __future__ import annotations

__all__ = ["find_cycles", "format_text", "graph_edges"]

from .imports_resolve import submodule_imports

MAX_REPORT = 50


def graph_edges(con, *, include_type_checking: bool = False,
                include_dynamic: bool = False,
                include_implicit_package: bool = False) -> list[tuple]:
    """Return (src_file, dst_file, lineno, kind) runtime import edges."""
    rows = con.execute(
        "SELECT file_id, target_file_id, lineno, kind, is_implicit,"
        " is_type_checking, is_guarded, resolution FROM imports"
        " WHERE target_file_id IS NOT NULL ORDER BY file_id, lineno").fetchall()
    edges = []
    seen = set()
    for row in rows:
        if row["resolution"] not in ("module", "package"):
            continue
        if row["kind"] == "dynamic" and not include_dynamic:
            continue
        if row["is_type_checking"] and not include_type_checking:
            continue
        if row["is_implicit"] and not include_implicit_package:
            continue
        if row["is_guarded"]:
            continue
        key = (int(row["file_id"]), int(row["target_file_id"]),
               int(row["lineno"]))
        if key in seen:
            continue
        seen.add(key)
        edges.append(key + (row["kind"],))
    for item in submodule_imports(con):
        if item["is_type_checking"] and not include_type_checking:
            continue
        if item["is_implicit"] and not include_implicit_package:
            continue
        if item["is_guarded"]:
            continue
        if item["src_file"] == item["dst_file"]:
            continue
        key = (item["src_file"], item["dst_file"], item["lineno"])
        if key in seen:
            continue
        seen.add(key)
        edges.append(key + (item["kind"],))
    edges.sort()
    return edges


def _tarjan(vertices: list[int], adjacency: dict[int, list[int]]) -> list[list[int]]:
    """Return strongly connected components (iterative, no recursion)."""
    index_of: dict[int, int] = {}
    low: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    result: list[list[int]] = []
    counter = 0
    for root in vertices:
        if root in index_of:
            continue
        work: list[tuple[int, int]] = [(root, 0)]
        while work:
            node, position = work[-1]
            if position == 0 and node not in index_of:
                index_of[node] = counter
                low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            neighbours = adjacency.get(node, [])
            descended = False
            while position < len(neighbours):
                other = neighbours[position]
                work[-1] = (node, position + 1)
                if other not in index_of:
                    work.append((other, 0))
                    descended = True
                    break
                if other in on_stack:
                    low[node] = min(low[node], index_of[other])
                position += 1
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                component = []
                while True:
                    other = stack.pop()
                    on_stack.discard(other)
                    component.append(other)
                    if other == node:
                        break
                if len(component) > 1:
                    result.append(component)
    return result


def _cycle_path(component: list[int], adjacency: dict[int, list[tuple]],
                start: int) -> list[dict]:
    """Find one deterministic path from ``start`` back to itself inside an SCC.

    Iterative DFS with an explicit stack and per-frame neighbour index so that
    SCCs of many thousands of modules never hit the recursion limit (M-5).
    """
    members = set(component)
    stack: list[int] = [start]
    positions: dict[int, int] = {start: 0}
    parent: dict[int, tuple[int, int]] = {}
    visited: set[int] = {start}
    closing: tuple[int, int] | None = None
    while stack and closing is None:
        node = stack[-1]
        neighbours = sorted(adjacency.get(node, []),
                            key=lambda item: (item[0], item[1]))
        index = positions[node]
        descended = False
        while index < len(neighbours):
            target, lineno, _kind = neighbours[index]
            index += 1
            if target not in members:
                continue
            if target == start:
                positions[node] = index
                closing = (node, lineno)
                break
            if target in visited:
                continue
            positions[node] = index
            visited.add(target)
            parent[target] = (node, lineno)
            positions[target] = 0
            stack.append(target)
            descended = True
            break
        else:
            positions[node] = index
        if closing is not None:
            break
        if not descended:
            stack.pop()
    if closing is None:
        return []
    chain = [closing[0]]
    node = closing[0]
    while node != start:
        previous, _lineno = parent[node]
        chain.append(previous)
        node = previous
    chain.reverse()
    path = []
    for position in range(len(chain) - 1):
        edge = (chain[position], chain[position + 1])
        path.append({"from": edge[0], "to": edge[1],
                     "line": parent[edge[1]][1]})
    path.append({"from": closing[0], "to": start, "line": closing[1]})
    return path


def find_cycles(con, *, include_type_checking: bool = False,
                include_dynamic: bool = False,
                include_implicit_package: bool = False,
                max_report: int = MAX_REPORT) -> dict:
    """Return cycles, self-imports and counts for the module graph."""
    files = {int(row["id"]): row for row in con.execute(
        "SELECT id, relpath, package, is_package FROM files ORDER BY relpath")}
    order = sorted(files, key=lambda fid: files[fid]["relpath"])
    edges = graph_edges(con, include_type_checking=include_type_checking,
                        include_dynamic=include_dynamic,
                        include_implicit_package=include_implicit_package)
    adjacency: dict[int, list[tuple]] = {}
    simple_adjacency: dict[int, list[int]] = {}
    self_imports = []
    for src, dst, lineno, kind in edges:
        if src == dst:
            self_imports.append({"file": files[src]["relpath"], "line": lineno})
            continue
        adjacency.setdefault(src, []).append((dst, lineno, kind))
        simple_adjacency.setdefault(src, []).append(dst)
    for src in simple_adjacency:
        simple_adjacency[src] = sorted(set(simple_adjacency[src]))
    components = _tarjan(order, simple_adjacency)
    components.sort(key=lambda comp: (
        -len(comp), min(files[fid]["relpath"] for fid in comp)))
    cycles = []
    counts = {"hard": 0, "package_init": 0}
    for position, component in enumerate(components):
        relpaths = sorted(files[fid]["relpath"] for fid in component)
        packages = {files[fid]["package"] for fid in component}
        has_init = any(files[fid]["is_package"] for fid in component)
        kind = "package_init" if len(packages) == 1 and has_init else "hard"
        counts[kind] += 1
        entry = {"id": "C%d" % (position + 1), "kind": kind,
                 "size": len(component), "modules": relpaths,
                 "path": []}
        if position < max_report:
            start = min(component, key=lambda fid: files[fid]["relpath"])
            path = _cycle_path(component, adjacency, start)
            entry["path"] = [{"from": files[item["from"]]["relpath"],
                              "to": files[item["to"]]["relpath"],
                              "line": item["line"]} for item in path]
            cycles.append(entry)
    return {"cycles": cycles, "counts": counts, "self_imports": self_imports,
            "truncated": len(components) > max_report,
            "total": len(components)}


def format_text(report: dict, *, ignore_package_init: bool = False) -> str:
    """Render the compact cycles text format."""
    cycles = report["cycles"]
    counts = report["counts"]
    head = ("py-codegraph cycles · %d cycles (hard %d, package-init %d)"
            " · self-import %d(무시)" % (report["total"], counts["hard"],
                                        counts["package_init"],
                                        len(report["self_imports"])))
    lines = [head]
    for cycle in cycles:
        lines.append("%s %s (%d modules)" % (cycle["id"], cycle["kind"],
                                            cycle["size"]))
        for edge in cycle["path"]:
            lines.append("  %s:%d  → %s" % (edge["from"], edge["line"], edge["to"]))
    if report["truncated"]:
        lines.append("(+%d more cycles)" % (report["total"] - len(cycles)))
    found = report["total"] > 0 and not (
        ignore_package_init and counts["hard"] == 0)
    lines.append("exit %d" % (1 if found else 0))
    return "\n".join(lines) + "\n"
