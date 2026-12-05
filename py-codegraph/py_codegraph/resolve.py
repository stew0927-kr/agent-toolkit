"""Resolution entry point: imports + (dirty) refs → edges/unresolved."""

from __future__ import annotations

__all__ = ["resolve_all", "resolve_imports", "Resolver", "BUILTINS"]

from .imports_resolve import resolve_imports
from .model import ResolveReport
from .modmap import load_map
from .symbols import BUILTINS, Resolver

MAX_LIMIT = 2_000_000


def resolve_all(con, *, dirty_files=None, full: bool = False,
                limit_nodes: int = MAX_LIMIT) -> ResolveReport:
    """Resolve imports and (dirty or all) refs, writing edges/unresolved."""
    mm = load_map(con)
    report = ResolveReport()
    report.imports_resolved = resolve_imports(con, mm)
    report.degraded = len(mm.nodes) > limit_nodes
    resolver = Resolver(con, mm)
    if dirty_files is None or full:
        refs = con.execute(
            "SELECT id FROM refs ORDER BY id").fetchall()
    else:
        con.execute("CREATE TEMP TABLE IF NOT EXISTS _dirty(file_id INTEGER PRIMARY KEY)")
        con.execute("DELETE FROM _dirty")
        con.executemany("INSERT OR IGNORE INTO _dirty(file_id) VALUES (?)",
                        [(f,) for f in dirty_files])
        con.execute(
            "DELETE FROM edges WHERE ref_id IN (SELECT r.id FROM refs r"
            " JOIN _dirty d ON d.file_id = r.file_id)")
        con.execute(
            "DELETE FROM unresolved WHERE ref_id IN (SELECT r.id FROM refs r"
            " JOIN _dirty d ON d.file_id = r.file_id)")
        refs = con.execute(
            "SELECT r.id FROM refs r JOIN _dirty d ON d.file_id=r.file_id"
            " ORDER BY r.id").fetchall()
    edges = []
    unresolved = []
    for (ref_id,) in refs:
        report.refs_seen += 1
        targets, code, detail = resolver.resolve_ref(int(ref_id))
        ref_row = resolver._load_ref(int(ref_id))
        if ref_row is None:
            continue
        ref_kind = ref_row["kind"]
        kept = []
        for node, confidence, via, hops in targets:
            if ref_kind == "reference" and not node.is_callable:
                continue
            if ref_kind == "inherit" and node.kind != "class":
                continue
            if ref_kind == "annotation" and node.kind == "module":
                continue
            if ref_kind in ("call", "decorator") and node.kind in ("module", "global",
                                                                   "class_var"):
                code = "R_NOT_CALLABLE"
                continue
            kept.append(node)
            edges.append((int(ref_id), int(ref_row["src_node_id"]), node.id,
                          ref_kind, confidence, via, hops, int(ref_row["lineno"])))
        if not kept and not code:
            code = ("R_NOT_CALLABLE" if ref_kind in ("call", "reference", "decorator")
                    else "R_UNKNOWN_NAME")
        if (not kept and code) or (code == "R_AMBIGUOUS_NAME" and detail):
            unresolved.append((int(ref_id), code, detail, int(ref_row["lineno"])))
    if edges:
        con.executemany(
            "INSERT OR IGNORE INTO edges(ref_id, src_node_id, dst_node_id, kind,"
            " confidence, via, hops, lineno) VALUES (?,?,?,?,?,?,?,?)", edges)
    if unresolved:
        con.executemany(
            "INSERT INTO unresolved(ref_id, code, detail, lineno) VALUES (?,?,?,?)",
            unresolved)
    report.edges = len(edges)
    report.unresolved = len(unresolved)
    return report
