"""FTS5 query building with injection-safe tokens and LIKE fallback (PLAN §10)."""

from __future__ import annotations

__all__ = ["build_match", "tokenize", "search", "like_escape", "search_imports"]

import re

from .model import NodeView
from .util import NFC, strip_control

MAX_TOKENS = 16
MAX_TOKEN_LEN = 64
MAX_TEXT = 512
MAX_LIMIT = 100

COLUMNS = ("n.id, n.key, n.kind, n.name, n.qualname, n.dotted, n.module, n.lineno,"
           " n.end_lineno, n.signature, n.is_test, n.is_shadowed, f.relpath")

KIND_RANK_SQL = ("CASE n.kind WHEN 'class' THEN 0 WHEN 'function' THEN 1"
                 " WHEN 'method' THEN 2 WHEN 'property' THEN 2"
                 " WHEN 'global' THEN 3 WHEN 'class_var' THEN 3 ELSE 4 END")


def tokenize(text: str) -> list[str]:
    """Split user text into FTS-safe word tokens."""
    cleaned = strip_control(NFC(text or ""))[:MAX_TEXT]
    tokens = re.findall(r"\w+", cleaned, re.UNICODE)
    return [token[:MAX_TOKEN_LEN] for token in tokens[:MAX_TOKENS] if token]


def build_match(text: str) -> tuple[str | None, list[str]]:
    """Return a quoted MATCH expression and the tokens that built it.

    Operators are inserted only by this function: user text can never become
    ``NEAR(``, ``name:`` or a bare ``AND``.
    """
    tokens = tokenize(text)
    if not tokens:
        return None, []
    parts = []
    for token in tokens:
        escaped = token.replace('"', '""')
        parts.append('"%s"' % escaped)
    return " ".join(parts), tokens


def like_escape(token: str) -> str:
    """Escape ``%`` and ``_`` for a LIKE pattern with ESCAPE '\\'."""
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_view(row, score: float = 0.0) -> NodeView:
    """Convert a sqlite row into a NodeView."""
    return NodeView(id=int(row["id"]), key=row["key"], kind=row["kind"], name=row["name"],
                    qualname=row["qualname"], dotted=row["dotted"],
                    module=row["module"], relpath=row["relpath"],
                    lineno=int(row["lineno"]), end_lineno=row["end_lineno"],
                    signature=row["signature"], is_test=int(row["is_test"]),
                    is_shadowed=int(row["is_shadowed"]), score=score)


def _filters(kind: str | None, file: str | None) -> tuple[str, list]:
    """Build optional kind/file predicates for the nodes alias ``n``."""
    clauses = []
    params: list = []
    if kind:
        kinds = [k.strip() for k in kind.split(",") if k.strip()]
        if kinds:
            clauses.append("n.kind IN (%s)" % ",".join("?" for _ in kinds))
            params.extend(kinds)
    if file:
        clauses.append("f.relpath = ?")
        params.append(file)
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def search(con, text: str, *, limit: int = 10, kind: str | None = None,
           file: str | None = None) -> tuple[list[NodeView], list[str]]:
    """Search nodes: AND MATCH → OR MATCH → LIKE fallback.

    Returns ``(hits, warnings)``. Any SQL error degrades to the LIKE stage
    and is reported as ``W_FTS_QUERY`` (never a crash).
    """
    lim = max(1, min(int(limit), MAX_LIMIT))
    normalized = NFC((text or "").strip()).replace(" ", "")
    warnings: list[str] = []
    match, tokens = build_match(text)
    extra, params = _filters(kind, file)
    seen: dict[str, NodeView] = {}
    if match:
        for operator in (" AND ", " OR "):
            expr = operator.join(match.split(" "))
            order = ("(n.dotted = ?) DESC, (n.name = ?) DESC,"
                     " bm25(nodes_fts, 8.0, 4.0, 1.0), %s,"
                     " f.relpath, n.lineno" % KIND_RANK_SQL)
            sql = ("SELECT " + COLUMNS + " FROM nodes_fts JOIN nodes n"
                   " ON n.id=nodes_fts.rowid JOIN files f ON f.id=n.file_id"
                   " WHERE nodes_fts MATCH ?" + extra + " ORDER BY " + order
                   + " LIMIT ?")
            query_params: list = [expr, normalized, tokens[0]]
            query_params.extend(params)
            query_params.append(lim * 4)
            try:
                rows = con.execute(sql, query_params).fetchall()
            except Exception:
                warnings.append("W_FTS_QUERY")
                rows = []
            for row in rows:
                view = _row_to_view(row)
                if view.key not in seen:
                    seen[view.key] = view
            if len(seen) >= lim:
                break
    if len(seen) < lim and tokens:
        clauses = []
        like_params: list = []
        for token in tokens:
            pattern = "%" + like_escape(token) + "%"
            clauses.append("(n.name LIKE ? ESCAPE '\\' OR n.qualname LIKE ?"
                           " ESCAPE '\\' OR n.dotted LIKE ? ESCAPE '\\')")
            like_params.extend([pattern, pattern, pattern])
        where = "(" + " OR ".join(clauses) + ")" + extra
        sql = ("SELECT " + COLUMNS + " FROM nodes n JOIN files f ON f.id=n.file_id"
               " WHERE " + where + " ORDER BY n.name, n.qualname, f.relpath,"
               " n.lineno LIMIT ?")
        try:
            rows = con.execute(sql, like_params + params + [lim * 4]).fetchall()
        except Exception:
            warnings.append("W_FTS_QUERY")
            rows = []
        for row in rows:
            view = _row_to_view(row)
            if view.key not in seen:
                seen[view.key] = view
    return list(seen.values())[:lim], warnings


def search_imports(con, text: str, *, limit: int = 10) -> list[dict]:
    """Match the imports table directly (for ``requests``-style queries)."""
    tokens = tokenize(text)
    if not tokens:
        return []
    token = tokens[0]
    pattern = "%" + like_escape(token) + "%"
    rows = con.execute(
        "SELECT f.relpath, i.lineno, i.resolved_module, i.names FROM imports i"
        " JOIN files f ON f.id=i.file_id WHERE i.is_implicit=0 AND"
        " (i.resolved_module = ? OR i.resolved_module LIKE ? ESCAPE '\\')"
        " ORDER BY f.relpath, i.lineno LIMIT ?",
        (token, pattern, limit)).fetchall()
    return [{"file": row[0], "line": int(row[1]),
             "module": row[2] or "", "names": row[3]} for row in rows]
