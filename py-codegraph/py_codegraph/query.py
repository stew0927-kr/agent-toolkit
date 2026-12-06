"""Explore queries and shared formatters (PLAN §11.1)."""

from __future__ import annotations

__all__ = ["Index", "open_index", "explore", "format_explore", "format_json"]

import json
import os

from . import db, fts
from .affected import affected as _affected
from .affected import format_text as _affected_text
from .cycles import find_cycles
from .cycles import format_text as _cycles_text
from .errors import IndexIncomplete
from .model import NodeView
from .status import status as _status
from .util import dumps

KIND_ABBR = {"function": "fn", "class": "cls", "method": "mt",
             "property": "pr", "global": "gl", "class_var": "cv", "module": "md"}
LIST_CAP = 5
MAX_LIMIT = 100


class Index:
    """Read-only handle on one index database."""

    def __init__(self, root: str, db_path: str, *, readonly: bool = True):
        """Open the index, validate its schema and read the meta table."""
        self.root = os.path.realpath(root)
        self.db_path = db_path
        self.con = db.connect(db_path, readonly=readonly, check=False)
        try:
            db.check_schema(self.con)
            self.meta = db.read_meta(self.con)
            if self.meta.get("build_state") == "building":
                raise IndexIncomplete(
                    "index build was interrupted (run update): %s" % db_path)
        except BaseException:
            self.con.close()
            raise
        self.warnings: list[str] = []
        self.stale = (db.meta_int(self.con, "extract_generation", 0)
                      != db.meta_int(self.con, "resolve_generation", 0))
        self.degraded = bool(db.meta_int(self.con, "resolve_degraded", 0))

    def close(self) -> None:
        """Close the database connection."""
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        """Enter a context manager."""
        return self

    def __exit__(self, *exc_info):
        """Close on exit."""
        self.close()

    # -- queries ---------------------------------------------------------
    def explore(self, query: str, *, limit: int = 10, kind: str | None = None,
                file: str | None = None, budget: int = 1500,
                include_imports: bool = True) -> dict:
        """Search the graph and attach one-hop context to each hit."""
        hits, warnings = fts.search(self.con, query, limit=limit, kind=kind,
                                    file=file)
        self.warnings.extend(warnings)
        payload = []
        for view in hits:
            payload.append(self._hit(view))
        import_hits = []
        if include_imports:
            import_hits = fts.search_imports(self.con, query, limit=LIST_CAP)
        result = {"ok": True, "query": query, "hits": payload,
                  "imports": import_hits, "total": len(payload),
                  "shown": len(payload), "truncated": False,
                  "index": {"built_at": self.meta.get("last_full_at"),
                            "schema_version": int(self.meta.get("schema_version", 0)),
                            "stale": self.stale}}
        text = format_explore(result)
        if len(text) // 4 > budget:
            while payload and len(format_explore(result)) // 4 > budget:
                payload.pop()
            result["hits"] = payload
            result["shown"] = len(payload)
            result["truncated"] = True
        return result

    def _hit(self, view: NodeView) -> dict:
        """Build the JSON payload for one node hit."""
        callers = self._edges_in(view.id, "call")
        callees = self._edges_out(view.id, "call")
        references = self._edges_in(view.id, "reference")
        types = self._edges_in(view.id, "annotation")
        return {"key": view.key, "kind": view.kind, "name": view.name,
                "qualname": view.qualname, "dotted": view.dotted,
                "module": view.module, "file": view.relpath,
                "line": view.lineno, "end_line": view.end_lineno,
                "signature": view.signature,
                "confidence": "exact",
                "callers": callers[0], "callees": callees[0],
                "references": references[0], "types": types[0],
                "file_context": self._file_context(view.relpath),
                "score": round(view.score, 4),
                "_more": {"callers": callers[1], "callees": callees[1],
                          "references": references[1], "types": types[1]}}

    def _edges_in(self, node_id: int, kind: str) -> tuple[list, int]:
        """Return incoming edges of one kind (capped) and the extra count."""
        rows = self.con.execute(
            "SELECT f.relpath, n.name, n.lineno, e.confidence FROM edges e"
            " JOIN nodes n ON n.id=e.src_node_id JOIN files f ON f.id=n.file_id"
            " WHERE e.dst_node_id=? AND e.kind=? ORDER BY f.relpath, n.lineno",
            (node_id, kind)).fetchall()
        items = [{"file": row[0], "sym": row[1], "line": int(row[2]),
                  "confidence": row[3]} for row in rows]
        return items[:LIST_CAP], max(0, len(items) - LIST_CAP)

    def _edges_out(self, node_id: int, kind: str) -> tuple[list, int]:
        """Return outgoing edges of one kind (capped) and the extra count."""
        rows = self.con.execute(
            "SELECT n.dotted, n.name, e.confidence FROM edges e"
            " JOIN nodes n ON n.id=e.dst_node_id WHERE e.src_node_id=?"
            " AND e.kind=? ORDER BY n.dotted", (node_id, kind)).fetchall()
        items = [{"dotted": row[0], "name": row[1], "confidence": row[2]}
                 for row in rows]
        return items[:LIST_CAP], max(0, len(items) - LIST_CAP)

    def _file_context(self, relpath: str) -> dict:
        """Return file-level counts and imports for a hit."""
        row = self.con.execute(
            "SELECT id, is_test FROM files WHERE relpath=?", (relpath,)).fetchone()
        if row is None:
            return {}
        file_id = int(row[0])
        classes = self.con.execute(
            "SELECT count(*) FROM nodes WHERE file_id=? AND kind='class'",
            (file_id,)).fetchone()[0]
        functions = self.con.execute(
            "SELECT count(*) FROM nodes WHERE file_id=? AND kind IN"
            " ('function','method')", (file_id,)).fetchone()[0]
        imports = []
        for item in self.con.execute(
                "SELECT level, module, resolved_module FROM imports WHERE file_id=?"
                " AND is_implicit=0 ORDER BY lineno LIMIT 10", (file_id,)):
            text = "." * int(item[0]) + (item[1] or item[2] or "")
            if text:
                imports.append(text)
        imported_by = self.con.execute(
            "SELECT count(DISTINCT file_id) FROM imports WHERE target_file_id=?",
            (file_id,)).fetchone()[0]
        return {"classes": int(classes), "functions": int(functions),
                "imports": imports, "imported_by": int(imported_by),
                "is_test": bool(row[1])}

    def cycles(self, **kwargs) -> dict:
        """Return the cycle report (see :func:`cycles.find_cycles`)."""
        return find_cycles(self.con, **kwargs)

    def affected(self, targets, **kwargs) -> dict:
        """Return the affected report."""
        return _affected(self.con, self.root, list(targets), **kwargs)

    def status(self, **kwargs) -> dict:
        """Return the status report for this index."""
        kwargs.setdefault("root", self.root)
        kwargs.setdefault("db_path", self.db_path)
        return _status(**kwargs)


def open_index(root=None, db_path=None, *, readonly: bool = True) -> Index:
    """Open an index for ``root`` (default ``<root>/.codegraph/codegraph.db``)."""
    base = os.path.realpath(root or os.getcwd())
    path = db_path or os.path.join(base, ".codegraph", "codegraph.db")
    return Index(base, path, readonly=readonly)


def explore(root=None, query: str = "", **kwargs) -> dict:
    """Open, query and close an index in one call."""
    index = open_index(root)
    try:
        return index.explore(query, **kwargs)
    finally:
        index.close()


def format_json(payload) -> str:
    """Serialize a JSON payload as one line."""
    return dumps(payload) + "\n"


def _display_query(query: str, limit: int = 200) -> str:
    """Shorten a query for display so one huge query cannot flood a log.

    The full text is still used for the FTS lookup and stays in ``--json``
    (audit PC-06).
    """
    text = " ".join(str(query).split())
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def format_explore(result: dict) -> str:
    """Render the compact explore text format."""
    built = result.get("index", {}).get("built_at") or "-"
    lines = ["py-codegraph explore \"%s\" · %d/%d hits · idx %s"
             % (_display_query(result["query"]), result["shown"],
                result["total"], built)]
    for position, hit in enumerate(result["hits"], 1):
        abbr = KIND_ABBR.get(hit["kind"], hit["kind"][:2])
        line = "%d %s  %s  %s:%d" % (position, abbr, hit["dotted"],
                                     hit["file"], hit["line"])
        if hit.get("signature"):
            line += "  " + hit["signature"]
        lines.append(line)
        more = hit.get("_more", {})
        if hit["callers"]:
            text = ", ".join("%s:%d %s" % (c["file"], c["line"], c["sym"])
                             for c in hit["callers"])
            extra = more.get("callers", 0)
            lines.append("   <- " + text + (" (+%d)" % extra if extra else ""))
        if hit["callees"]:
            text = ", ".join(c["dotted"] for c in hit["callees"])
            extra = more.get("callees", 0)
            lines.append("   -> " + text + (" (+%d)" % extra if extra else ""))
        if hit["references"] or hit["types"]:
            parts = []
            if hit["references"]:
                parts.append("~> " + ", ".join(
                    "%s:%d %s" % (r["file"], r["line"], r["sym"])
                    for r in hit["references"]))
            if hit["types"]:
                parts.append(": " + ", ".join(
                    "%s:%d %s" % (t["file"], t["line"], t["sym"])
                    for t in hit["types"]))
            lines.append("   " + "  ".join(parts))
        context = hit.get("file_context") or {}
        if context:
            lines.append("   @ %s · %dfn %dcls · import: %s%s" % (
                hit["file"], context.get("functions", 0),
                context.get("classes", 0),
                ", ".join(context.get("imports", [])[:6]),
                " · imported_by %d" % context["imported_by"]
                if context.get("imported_by") else ""))
    for item in result.get("imports", []):
        lines.append("= import %s:%d %s" % (item["file"], item["line"],
                                            item["module"]))
    if result.get("truncated"):
        lines.append("(truncated to budget)")
    if not result["hits"]:
        lines.append("(no hits)")
    return "\n".join(lines) + "\n"


def _unused_json() -> None:
    """Keep the json import referenced for downstream formatters."""
    _ = json
