"""Index status, invariants and repair (PLAN §11.4)."""

from __future__ import annotations

__all__ = ["status", "format_text", "PROBLEM_ORDER"]

import os

from . import db
from .codes import S_CODES
from .cycles import find_cycles
from .errors import DBMissing, DBSchema
from .scanner import scan

PROBLEM_ORDER = ["S_SCHEMA_MISMATCH", "S_ENGINE_MISMATCH", "S_INDEX_INCOMPLETE",
                 "S_STALE_EDGES",
                 "S_STALE_FILES", "S_MISSING_FILES", "S_ORPHAN_ROWS",
                 "S_FTS_MISMATCH", "S_FK_VIOLATION", "S_PARSE_FAILED",
                 "S_UNRESOLVED_GAP", "S_CYCLE_HARD", "W_CYCLE_PACKAGE_INIT",
                 "W_UNINDEXED_RATIO", "W_ORPHAN_SYMBOLS", "W_RESOLVE_DEGRADED",
                 "W_INDEX_MISSING", "W_FTS_QUERY", "W_FTS_CHECK_SKIPPED"]

_REQUIRED_TABLES = {"files", "nodes", "imports", "bindings", "refs", "edges",
                    "unresolved", "nodes_fts"}

INVARIANT_SQL = {
    "orphan_nodes": "SELECT count(*) FROM nodes n LEFT JOIN files f ON f.id=n.file_id"
                    " WHERE f.id IS NULL",
    "orphan_edges": "SELECT count(*) FROM edges e LEFT JOIN nodes s ON s.id=e.src_node_id"
                    " LEFT JOIN nodes d ON d.id=e.dst_node_id"
                    " WHERE s.id IS NULL OR d.id IS NULL",
    "orphan_refs": "SELECT count(*) FROM edges e LEFT JOIN refs r ON r.id=e.ref_id"
                   " WHERE r.id IS NULL",
    "dangling_imports": "SELECT count(*) FROM imports i LEFT JOIN files f"
                        " ON f.id=i.target_file_id WHERE i.target_file_id IS NOT NULL"
                        " AND f.id IS NULL",
    "key_prefix": "SELECT count(*) FROM nodes n JOIN files f ON f.id=n.file_id"
                  " WHERE n.key NOT LIKE f.relpath || '::%'",
}


def status(root: str | None = None, db_path: str | None = None, *,
           strict: bool = False, deep: bool = False, repair: bool = False,
           vacuum: bool = False, orphans: bool = False,
           strict_parse: bool = False, _repaired: bool = False) -> dict:
    """Inspect freshness, invariants and cycles; optionally repair."""
    path = db_path or os.path.join(root or ".", ".codegraph", "codegraph.db")
    if not os.path.exists(path):
        raise DBMissing("index not found: %s" % path)
    con = db.connect(path, readonly=not repair, check=False)
    try:
        meta = db.read_meta(con)
        if not meta and "meta" not in db.table_names(con):
            raise DBSchema("not a py-codegraph database: %s" % path)
        problems: list[dict] = []
        warnings: list[str] = []
        schema_version = _int(meta.get("schema_version"), 0)
        if schema_version != db.SCHEMA_VERSION:
            problems.append(_problem("S_SCHEMA_MISMATCH", "error",
                                     "schema_version=%r" % meta.get("schema_version")))
        missing = sorted(_REQUIRED_TABLES - db.table_names(con))
        if missing:
            problems.append(_problem("S_SCHEMA_MISMATCH", "error",
                                     "missing tables: %s" % ", ".join(missing)))
            return _degraded_report(con, path, root, strict, schema_version,
                                    meta, problems)
        if meta.get("engine_version") != db.ENGINE_VERSION:
            problems.append(_problem("S_ENGINE_MISMATCH", "warning",
                                     "engine_version=%r" % meta.get("engine_version")))
        if meta.get("build_state") == "building":
            problems.append(_problem("S_INDEX_INCOMPLETE", "error",
                                     "build_state=building (rerun update)"))
        if db.meta_int(con, "resolve_degraded", 0):
            problems.append(_problem("W_RESOLVE_DEGRADED", "warning",
                                     "resolve_limit=%s"
                                     % meta.get("resolve_limit", "?")))
        missing_indexes = db.missing_indexes(con)
        if missing_indexes:
            problems.append(_problem("W_INDEX_MISSING", "warning",
                                     "missing=%s (run status --repair or update)"
                                     % ",".join(missing_indexes)))
        extract_gen = _int(meta.get("extract_generation"), 0)
        resolve_gen = _int(meta.get("resolve_generation"), 0)
        if extract_gen != resolve_gen:
            problems.append(_problem("S_STALE_EDGES", "error",
                                     "extract=%d resolve=%d" % (extract_gen,
                                                                resolve_gen)))
        integrity = _integrity(con)
        for key, value in integrity.items():
            if value:
                code = "S_ORPHAN_ROWS"
                problems.append(_problem(code, "error", "%s=%d" % (key, value)))
        fk_count = len(con.execute("PRAGMA foreign_key_check").fetchall())
        if fk_count:
            problems.append(_problem("S_FK_VIOLATION", "error",
                                     "foreign_key_check=%d" % fk_count))
        fts_ok, fts_note = _fts_ok(con)
        if fts_note:
            warnings.append(fts_note)
        if not fts_ok:
            problems.append(_problem("S_FTS_MISMATCH", "error", "nodes_fts diverges"))
        bindings_bad = con.execute(
            "SELECT count(*) FROM bindings b LEFT JOIN nodes n ON n.id=b.target_node_id"
            " WHERE b.target_node_id IS NOT NULL AND (n.id IS NULL OR"
            " b.kind <> 'def' OR n.file_id <> b.file_id)").fetchone()[0]
        if bindings_bad:
            problems.append(_problem("S_ORPHAN_ROWS", "error",
                                     "bindings.target_node_id=%d" % bindings_bad))
        gaps = con.execute(
            "SELECT count(*) FROM refs r LEFT JOIN edges e ON e.ref_id=r.id"
            " LEFT JOIN unresolved u ON u.ref_id=r.id"
            " WHERE e.id IS NULL AND u.id IS NULL").fetchone()[0]
        if gaps:
            problems.append(_problem("S_UNRESOLVED_GAP", "error",
                                     "refs_without_result=%d" % gaps))
        parse_rows = con.execute(
            "SELECT relpath, parse_error FROM files WHERE parse_ok=0"
            " ORDER BY relpath").fetchall()
        if parse_rows:
            severity = "error" if strict_parse else "warning"
            problems.append(_problem("S_PARSE_FAILED", severity,
                                     "parse.failed=%d" % len(parse_rows)))
        cycles = find_cycles(con)
        if cycles["counts"]["hard"]:
            problems.append(_problem("S_CYCLE_HARD", "error",
                                     "hard=%d" % cycles["counts"]["hard"]))
        elif cycles["counts"]["package_init"]:
            problems.append(_problem("W_CYCLE_PACKAGE_INIT", "warning",
                                     "package-init=%d"
                                     % cycles["counts"]["package_init"]))
        freshness = _freshness(con, root, deep=deep, problems=problems,
                              warnings=warnings)
        unindexed = _unindexed_ratio(con, root, problems, warnings,
                                     scanned=freshness.pop("_scanned", None))
        orphan_info = _orphans(con, orphans)
        if orphan_info["count"]:
            problems.append(_problem("W_ORPHAN_SYMBOLS", "warning",
                                     "orphans=%d" % orphan_info["count"]))
        if repair:
            _repair(con, vacuum=vacuum)
            con.close()
            report = status(root=root, db_path=db_path, strict=strict,
                            deep=deep, repair=False, vacuum=False,
                            orphans=orphans, strict_parse=strict_parse,
                            _repaired=True)
            report["repaired"] = True
            return report
        report = {
            "ok": not any(item["severity"] == "error" for item in problems),
            "strict": strict,
            "root": os.path.realpath(root) if root else None,
            "db": path,
            "schema_version": schema_version,
            "engine_version": meta.get("engine_version"),
            "index": _index_counts(con),
            "freshness": freshness,
            "integrity": {"orphan_nodes": integrity["orphan_nodes"],
                          "orphan_edges": integrity["orphan_edges"],
                          "orphan_refs": integrity["orphan_refs"],
                          "dangling_imports": integrity["dangling_imports"],
                          "fts_mismatch": 0 if fts_ok else 1,
                          "fk_violations": fk_count},
            "parse": {"failed": len(parse_rows),
                      "files": [row[0] for row in parse_rows]},
            "cycles": dict(cycles["counts"]),
            "orphans": orphan_info,
            "problems": problems,
            "warnings": warnings,
            "unindexed_ratio": unindexed,
            "repaired": repair,
        }
    finally:
        con.close()
    return report


def _int(value, default: int) -> int:
    """Parse an int meta value with a default."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _degraded_report(con, path: str, root: str | None, strict: bool,
                     schema_version: int, meta: dict, problems: list) -> dict:
    """Return a minimal report when required tables are missing.

    Nothing else can be trusted (or even queried), but ``status`` must still
    answer with ``S_SCHEMA_MISMATCH`` instead of a SQL error (M-2).
    """
    return {
        "ok": False,
        "strict": strict,
        "root": os.path.realpath(root) if root else None,
        "db": path,
        "schema_version": schema_version,
        "engine_version": meta.get("engine_version"),
        "index": _index_counts(con),
        "freshness": {"added": 0, "changed": 0, "deleted": 0,
                      "scanned": 0, "ignored": 0},
        "integrity": {"orphan_nodes": 0, "orphan_edges": 0, "orphan_refs": 0,
                      "dangling_imports": 0, "fts_mismatch": 0,
                      "fk_violations": 0},
        "parse": {"failed": 0, "files": []},
        "cycles": {"hard": 0, "package_init": 0},
        "orphans": {"count": 0, "samples": []},
        "problems": problems,
        "warnings": [],
        "unindexed_ratio": 0.0,
        "repaired": False,
    }


def _problem(code: str, severity: str, detail: str) -> dict:
    """Build one problems[] entry."""
    return {"code": code, "severity": severity or S_CODES.get(code, "error"),
            "detail": detail}


def _integrity(con) -> dict:
    """Run the row-orphan invariant queries."""
    out = {}
    for key, sql in INVARIANT_SQL.items():
        try:
            out[key] = int(con.execute(sql).fetchone()[0])
        except Exception:
            out[key] = 0
    return out


def _fts_ok(con) -> tuple[bool, str | None]:
    """Return (ok, warning) for the FTS/content agreement.

    Never opens a write connection and never writes: the rank-1
    ``integrity-check`` command is used when the connection allows it (write
    connections, ``status --repair``), otherwise the read-only
    ``nodes_fts_docsize`` id set is compared with ``nodes.id``. A lock or a
    read-only refusal is reported as ``W_FTS_CHECK_SKIPPED`` instead of a
    mismatch (PLAN §4.1).
    """
    try:
        con.execute("INSERT INTO nodes_fts(nodes_fts, rank) VALUES"
                    "('integrity-check', 1)")
        return True, None
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            return True, "W_FTS_CHECK_SKIPPED: database busy"
    try:
        return db.fts_doc_ids_ok(con), None
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if ("locked" in text or "busy" in text or "readonly" in text
                or "read-only" in text or "no such table" in text):
            return True, "W_FTS_CHECK_SKIPPED: %s" % exc
        return False, None


def _freshness(con, root: str | None, *, deep: bool, problems: list,
               warnings: list | None = None) -> dict:
    """Compare disk files with indexed rows.

    The scan it performs is handed to ``_unindexed_ratio`` through the
    ``_scanned`` key so the tree is walked once per ``status`` (audit PC-05).
    """
    result = {"added": 0, "changed": 0, "deleted": 0, "scanned": 0, "ignored": 0}
    if not root:
        meta_root = con.execute("SELECT value FROM meta WHERE key='root_realpath'"
                                ).fetchone()
        root = meta_root[0] if meta_root else None
    if not root or not os.path.isdir(root):
        return result
    files, scan_warnings = scan(root, include_tests=db.meta_int(
        con, "include_tests", 1) == 1)
    result["_scanned"] = files
    _add_scan_warnings(scan_warnings, warnings)
    result["scanned"] = len(files)
    result["ignored"] = len(scan_warnings)
    by_path = {item.relpath: item for item in files}
    rows = {row["relpath"]: row for row in con.execute(
        "SELECT id, relpath, sha256, size, mtime_ns FROM files")}
    stale = []
    for relpath, row in rows.items():
        scanned = by_path.get(relpath)
        if scanned is None:
            stale.append("missing:" + relpath)
            continue
        # Content hashing is the default: size+mtime alone misses an edit that
        # keeps the length and restores the timestamp (audit P-1). The scanner
        # reads and hashes ordinary files, and streams a full digest for files
        # above ``max_file_bytes``, so the stat comparison is left only for a
        # file that could not be opened at all (digest empty, warning logged).
        if deep or scanned.sha256:
            changed = scanned.sha256 != row["sha256"]
        else:
            changed = (scanned.size != row["size"]
                       or scanned.mtime_ns != row["mtime_ns"])
        if changed:
            stale.append("changed:" + relpath)
    for relpath in by_path:
        if relpath not in rows:
            result["added"] += 1
    result["deleted"] = len([s for s in stale if s.startswith("missing:")])
    result["changed"] = len([s for s in stale if s.startswith("changed:")])
    if result["deleted"]:
        problems.append(_problem("S_MISSING_FILES", "error",
                                 "missing=%d" % result["deleted"]))
    if result["changed"]:
        problems.append(_problem("S_STALE_FILES", "error",
                                 "changed=%d" % result["changed"]))
    return result


def _unindexed_ratio(con, root: str | None, problems: list,
                     warnings: list | None = None, scanned=None) -> float:
    """Count .py files on disk that are not indexed."""
    if not root or not os.path.isdir(root):
        return 0.0
    if scanned is None:
        files, scan_warnings = scan(root, include_tests=db.meta_int(
            con, "include_tests", 1) == 1)
        _add_scan_warnings(scan_warnings, warnings)
    else:
        files = scanned
    if not files:
        return 0.0
    indexed = {row[0] for row in con.execute("SELECT relpath FROM files")}
    missing = [item for item in files if item.relpath not in indexed]
    ratio = len(missing) / float(len(files))
    if ratio > 0.05:
        problems.append(_problem("W_UNINDEXED_RATIO", "warning",
                                 "unindexed=%.1f%%" % (ratio * 100)))
    return round(ratio, 4)


def _add_scan_warnings(scan_warnings, warnings: list | None) -> None:
    """Fold scanner warnings into ``status.warnings`` as per-code counts."""
    if warnings is None:
        return
    counts: dict[str, int] = {}
    for code, _detail in scan_warnings:
        counts[code] = counts.get(code, 0) + 1
    for code in sorted(counts):
        text = "%s: %d" % (code, counts[code])
        if text not in warnings:
            warnings.append(text)


def _orphans(con, include_list: bool) -> dict:
    """Count public symbols with no inbound call/inherit/decorator edge."""
    rows = con.execute(
        "SELECT n.key, n.name, f.relpath, n.lineno FROM nodes n"
        " JOIN files f ON f.id=n.file_id WHERE n.is_public=1"
        " AND n.kind IN ('function','method','class','property')"
        " AND n.is_test=0 AND NOT EXISTS (SELECT 1 FROM edges e"
        " WHERE e.dst_node_id=n.id AND e.kind IN ('call','inherit','decorator'))"
        " AND NOT EXISTS (SELECT 1 FROM bindings b WHERE b.target_node_id=n.id"
        " AND b.kind='def' AND b.scope <> '<module>')"
        " ORDER BY f.relpath, n.lineno").fetchall()
    entries = [{"key": row[0], "name": row[1], "file": row[2],
                "line": int(row[3])} for row in rows]
    return {"count": len(entries), "samples": entries[:50] if include_list else []}


def _index_counts(con) -> dict:
    """Return row counts for the JSON index block."""
    def count(table: str) -> int:
        """Count rows in one table."""
        try:
            return int(con.execute("SELECT count(*) FROM %s" % table).fetchone()[0])
        except Exception:
            return 0
    meta = db.read_meta(con)
    return {"built_at": meta.get("last_full_at") or meta.get("created_at"),
            "files": count("files"), "nodes": count("nodes"),
            "refs": count("refs"), "edges": count("edges"),
            "imports": count("imports"), "unresolved": count("unresolved"),
            "fts_rows": count("nodes_fts")}


def _repair(con, *, vacuum: bool) -> None:
    """Delete orphans, rebuild FTS and synchronise generations."""
    with db.transaction(con):
        con.execute("DELETE FROM edges WHERE dst_node_id NOT IN (SELECT id FROM nodes)")
        con.execute("DELETE FROM edges WHERE src_node_id NOT IN (SELECT id FROM nodes)")
        con.execute("DELETE FROM edges WHERE ref_id NOT IN (SELECT id FROM refs)")
        con.execute("DELETE FROM unresolved WHERE ref_id NOT IN (SELECT id FROM refs)")
        con.execute("DELETE FROM nodes WHERE file_id NOT IN (SELECT id FROM files)")
        con.execute("DELETE FROM imports WHERE file_id NOT IN (SELECT id FROM files)")
        con.execute("DELETE FROM bindings WHERE file_id NOT IN (SELECT id FROM files)")
        con.execute("DELETE FROM imports WHERE target_file_id IS NOT NULL AND"
                    " target_file_id NOT IN (SELECT id FROM files)")
        db.ensure_indexes(con)
        db.fts_rebuild(con)
        generation = db.meta_int(con, "extract_generation", 1)
        db.write_meta(con, "resolve_generation", generation)
    if vacuum:
        con.execute("VACUUM")


def format_text(report: dict, *, show_orphans: bool = False) -> str:
    """Render the compact status text format."""
    index = report["index"]
    head = ("py-codegraph status · %s · files %d nodes %d edges %d"
            % ("ok" if report["ok"] else "problems", index["files"],
               index["nodes"], index["edges"]))
    lines = [head]
    for problem in report["problems"]:
        lines.append("  %-6s %-22s %s" % (problem["severity"], problem["code"],
                                          problem["detail"]))
    if report["parse"]["failed"]:
        lines.append("  parse.failed=%d (%s)" % (
            report["parse"]["failed"],
            ", ".join(report["parse"]["files"][:3])))
    if report["orphans"]["count"] and show_orphans:
        lines.append("orphans (%d)" % report["orphans"]["count"])
        for item in report["orphans"]["samples"]:
            lines.append("  %s:%d %s" % (item["file"], item["line"], item["name"]))
    if not report["problems"]:
        lines.append("  no problems")
    lines.append("exit %d" % (0 if report["ok"] or not report["strict"] else 1))
    return "\n".join(lines) + "\n"
