"""Import target resolution (PLAN §7.1, §7.2, §7.7)."""

from __future__ import annotations

__all__ = ["resolve_imports", "submodule_imports", "MAX_HOPS"]

import builtins
import json

BUILTINS = frozenset(dir(builtins))
MAX_HOPS = 4
MAX_MRO = 8
MAX_CANDIDATES = 8
MAX_LIMIT = 2_000_000

SUBMODULE_SQL = (
    "SELECT b.file_id AS src_file, sub.id AS dst_file, i.lineno AS lineno,"
    " i.kind AS kind, i.is_type_checking AS is_type_checking,"
    " i.is_guarded AS is_guarded, i.is_implicit AS is_implicit"
    " FROM bindings b JOIN imports i ON i.id=b.import_id"
    " JOIN files sub ON sub.module = b.target_module || '.' || b.target_name"
    " WHERE b.kind='import_symbol' AND i.level > 0 AND i.module=''"
    " AND b.target_module IS NOT NULL AND b.target_name IS NOT NULL"
    " AND b.file_id <> sub.id"
    " AND sub.id = (SELECT MIN(f2.id) FROM files f2 WHERE f2.module = sub.module)")


def submodule_imports(con, target_file_ids=None) -> list[dict]:
    """Return one row per ``from . import name`` submodule target.

    A relative import without a module part (``from . import core, util``)
    keeps the package as its ``resolved_module``; the per-name submodule files
    are recorded on the ``bindings`` rows instead. ``imports`` has a single
    ``target_file_id`` column, so the per-name targets are derived here and
    consumed by ``cycles`` and ``affected`` (PLAN §7.2, C-1).
    """
    sql = SUBMODULE_SQL
    params: list = []
    if target_file_ids is not None:
        values = sorted({int(value) for value in target_file_ids})
        if not values:
            return []
        marks = ",".join("?" for _ in values)
        sql += " AND sub.id IN (%s)" % marks
        params = values
    sql += " ORDER BY b.file_id, i.lineno, sub.id"
    return [{"src_file": int(row[0]), "dst_file": int(row[1]),
             "lineno": int(row[2]), "kind": row[3],
             "is_type_checking": int(row[4]), "is_guarded": int(row[5]),
             "is_implicit": int(row[6])}
            for row in con.execute(sql, params).fetchall()]


def resolve_imports(con, mm) -> int:
    """Resolve every ``imports`` row against the module map."""
    rows = con.execute(
        "SELECT id, kind, level, module, resolved_module, unresolved_code,"
        " is_implicit FROM imports").fetchall()
    prefixes = _namespace_prefixes(mm)
    updates = []
    for row in rows:
        code = row["unresolved_code"]
        target = row["resolved_module"]
        resolution = "unresolved"
        file_id = None
        if code in ("R_RELATIVE_BEYOND_ROOT", "R_RELATIVE_NO_PACKAGE"):
            pass
        elif not target:
            code = code or "R_UNKNOWN_NAME"
        else:
            if target in mm.package_init:
                resolution, file_id, code = "package", mm.package_init[target].id, None
            elif target in mm.module_file:
                resolution, file_id = "module", mm.module_file[target].id
                code = None
            elif target in prefixes:
                resolution, code = "namespace", "R_NAMESPACE_PACKAGE"
            elif row["level"] == 0 and row["kind"] != "implicit_package":
                resolution, code = "external", "R_EXTERNAL_MODULE"
            else:
                code = "R_UNKNOWN_NAME"
        if target and row["level"] > 0 and not row["module"]:
            names = _import_names(con, row["id"])
            if len(names) == 1:
                submodule = mm.module_file.get(target + "." + names[0])
                if submodule is not None:
                    resolution, file_id, code = "module", submodule.id, None
        updates.append((target, resolution, code, file_id, 0, row["id"]))
    con.executemany(
        "UPDATE imports SET resolved_module=?, resolution=?, unresolved_code=?,"
        " target_file_id=?, hops=? WHERE id=?", updates)
    return len(updates)


def _import_names(con, import_id: int) -> list[str]:
    """Return the imported names of one imports row (JSON column)."""
    row = con.execute("SELECT names FROM imports WHERE id=?", (import_id,)).fetchone()
    if row is None:
        return []
    try:
        items = json.loads(row[0])
    except (TypeError, ValueError):
        return []
    return [item[0] for item in items if item and item[0] and item[0] != "*"]


def _namespace_prefixes(mm) -> set[str]:
    """Return every dotted prefix that some module extends (namespace dirs).

    Precomputed once per resolve pass: the old ``any(name.startswith(...))``
    scan made ``import os`` in N modules cost N×modules string comparisons.
    """
    out: set[str] = set()
    for name in mm.module_file:
        parts = name.split(".")
        for count in range(1, len(parts)):
            out.add(".".join(parts[:count]))
    return out
