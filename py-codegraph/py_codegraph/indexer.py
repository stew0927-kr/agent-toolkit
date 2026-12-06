"""init/update orchestration: scan → T1 → dirty → T2 (PLAN §9.3)."""

from __future__ import annotations

__all__ = ["init_index", "update_index", "UpdateReport"]

import os
import sys

from . import db
from .errors import DBMissing, UnsafeRoot
from .extract import extract_file
from .model import ScannedFile
from .resolve import resolve_all
from .scanner import scan
from .util import is_unsafe_root, iso_now, package_chain, write_text_if_absent


class UpdateReport:
    """Counts and warnings for one init/update run."""

    def __init__(self):
        """Start with zeroed counters."""
        self.added = 0
        self.changed = 0
        self.deleted = 0
        self.same = 0
        self.scanned = 0
        self.dirty = 0
        self.refs = 0
        self.edges = 0
        self.unresolved = 0
        self.warnings: list[tuple[str, str]] = []
        self.dry_run = False

    def as_dict(self) -> dict:
        """Return the JSON-ready dict of counters."""
        return {"added": self.added, "changed": self.changed,
                "deleted": self.deleted, "same": self.same,
                "scanned": self.scanned, "dirty": self.dirty,
                "refs": self.refs, "edges": self.edges,
                "unresolved": self.unresolved}


def default_db_path(root: str) -> str:
    """Return ``<root>/.codegraph/codegraph.db``."""
    return os.path.join(root, ".codegraph", "codegraph.db")


def _prepare_root(root: str) -> None:
    """Validate the root and create ``.codegraph/``."""
    if not os.path.isdir(root):
        raise UnsafeRoot("not a directory: %s" % root)
    directory = os.path.join(root, ".codegraph")
    if not os.path.isdir(directory):
        os.makedirs(directory, exist_ok=True)


def write_gitignore(root: str) -> None:
    """Create ``.codegraph/.gitignore`` so the DB never enters git (M-6)."""
    directory = os.path.join(root, ".codegraph")
    write_text_if_absent(os.path.join(directory, ".gitignore"),
                         "*\n!.gitignore\n")


def init_index(root: str, db_path: str | None = None, *, force: bool = False,
               excludes: tuple[str, ...] = (), include_tests: bool = True,
               max_file_bytes: int = 2 * 1024 * 1024,
               unsafe_root: bool = False, gitignore: bool = True) -> UpdateReport:
    """Build a full index for ``root``."""
    if is_unsafe_root(root) and not unsafe_root:
        raise UnsafeRoot("refusing to index sensitive root: %s" % root)
    _prepare_root(root)
    if gitignore:
        write_gitignore(root)
    path = db_path or default_db_path(root)
    if os.path.exists(path) and not force:
        try:
            probe = db.connect(path, readonly=True)
            try:
                db.check_schema(probe)
                ok = True
            finally:
                probe.close()
        except Exception:
            ok = False
        if ok:
            return update_index(root, path, excludes=excludes,
                                include_tests=include_tests,
                                max_file_bytes=max_file_bytes)
    if force and os.path.exists(path):
        _check_existing_root(con_path=path, root=root)
        for suffix in ("", "-wal", "-shm"):
            target = path + suffix
            if os.path.exists(target):
                os.remove(target)
    con = db.connect(path, check=False)
    try:
        db.create_schema(con)
        db.ensure_indexes(con)
        _write_meta(con, root, path, full=True)
        files, warnings = scan(root, excludes=excludes, include_tests=include_tests,
                               max_file_bytes=max_file_bytes)
        report = UpdateReport()
        report.scanned = len(files)
        report.warnings.extend(warnings)
        with db.transaction(con):
            for scanned in files:
                result = _extract(scanned, max_file_bytes)
                _insert_file(con, scanned, result)
                report.added += 1
            db.write_meta(con, "include_tests", 1 if include_tests else 0)
            db.write_meta(con, "extract_generation", 1)
        with db.transaction(con):
            resolved = resolve_all(con)
            _cleanup_orphans(con)
            db.write_meta(con, "resolve_generation", 1)
            db.write_meta(con, "build_state", "ready")
            db.write_meta(con, "last_full_at", iso_now())
            db.write_meta(con, "last_update_at", iso_now())
        report.edges = resolved.edges
        report.unresolved = resolved.unresolved
        report.refs = resolved.refs_seen
    finally:
        con.close()
    return report


def _check_existing_root(*, con_path: str, root: str) -> None:
    """Refuse to delete a database that belongs to a different root."""
    if not os.path.exists(con_path):
        return
    try:
        con = db.connect(con_path, readonly=True)
    except Exception:
        return
    try:
        meta = db.read_meta(con)
    finally:
        con.close()
    other = meta.get("root_realpath")
    if other and os.path.normcase(other) != os.path.normcase(os.path.realpath(root)):
        raise UnsafeRoot("database belongs to another root: %s" % other)


def _write_meta(con, root: str, path: str, *, full: bool) -> None:
    """Write the schema/root/version meta keys."""
    values = {
        "schema_version": db.SCHEMA_VERSION,
        "engine_version": db.ENGINE_VERSION,
        "root_abspath": os.path.abspath(root),
        "root_realpath": os.path.realpath(root),
        "path_style": "posix",
        "fts_tokenizer": "unicode61/separators",
        "python_version": "%d.%d.%d" % sys.version_info[:3],
        "extract_generation": 1,
        "resolve_generation": 1,
        "last_update_at": iso_now(),
    }
    if full:
        values["created_at"] = iso_now()
        values["last_full_at"] = iso_now()
        values["build_state"] = "building"
    for key, value in values.items():
        db.write_meta(con, key, value)


def _extract(scanned: ScannedFile, max_file_bytes: int):
    """Run the extractor for one scanned file."""
    return extract_file(scanned.relpath, scanned.content, scanned.module,
                        scanned.package, bool(scanned.is_package),
                        bool(scanned.is_test), max_file_bytes=max_file_bytes)


def _insert_file(con, scanned: ScannedFile, result) -> int:
    """Write files + nodes + imports + bindings + refs for one file."""
    file_id = db.upsert_file(con, scanned)
    con.execute("UPDATE files SET parse_ok=?, parse_error=?, n_lines=? WHERE id=?",
                (result.parse_ok, result.parse_error, result.n_lines, file_id))
    key_to_id: dict[str, int] = {}
    for node in result.nodes:
        parent_id = key_to_id.get(node.parent_key) if node.parent_key else None
        cur = con.execute(
            "INSERT INTO nodes(file_id, key, kind, name, qualname, dotted, module,"
            " lineno, end_lineno, col, signature, returns, params, decorators,"
            " bases, keywords, doc, is_public, is_async, is_static, is_classmethod,"
            " is_property, is_overload, is_conditional, is_shadowed, is_test,"
            " n_lines, parent_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?,?,?,?)",
            (file_id, node.key, node.kind, node.name, node.qualname,
             node.dotted, node.module, node.lineno, node.end_lineno,
             node.col, node.signature, node.returns, node.params,
             node.decorators, node.bases, node.keywords, node.doc,
             node.is_public, node.is_async, node.is_static,
             node.is_classmethod, node.is_property, node.is_overload,
             node.is_conditional, node.is_shadowed, node.is_test,
             node.n_lines, parent_id))
        key_to_id[node.key] = int(cur.lastrowid)
    import_ids = []
    for record in result.imports:
        cur = con.execute(
            "INSERT INTO imports(file_id, lineno, col, kind, level, module,"
            " resolved_module, names, is_type_checking, is_guarded, is_optional,"
            " is_literal, is_implicit, resolution, unresolved_code, hops)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (file_id, record.lineno, record.col, record.kind, record.level,
             record.module, record.resolved_module, record.names,
             record.is_type_checking, record.is_guarded, record.is_optional,
             record.is_literal, record.is_implicit, record.resolution,
             record.unresolved_code, record.hops))
        import_ids.append(int(cur.lastrowid))
    for binding in result.bindings:
        target_id = key_to_id.get(binding.target_key) if binding.target_key else None
        import_id = None
        if binding.import_index is not None and binding.import_index < len(import_ids):
            import_id = import_ids[binding.import_index]
        con.execute(
            "INSERT INTO bindings(file_id, scope, name, kind, target_node_id,"
            " target_module, target_name, import_id, lineno, is_type_checking)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (file_id, binding.scope, binding.name, binding.kind, target_id,
             binding.target_module, binding.target_name, import_id,
             binding.lineno, binding.is_type_checking))
    for ref in result.refs:
        src_id = key_to_id.get(ref.src_key)
        if src_id is None:
            continue
        con.execute(
            "INSERT INTO refs(file_id, src_node_id, kind, raw, head, tail, depth,"
            " recv_kind, lineno, col, is_conditional, in_type_checking, flags)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (file_id, src_id, ref.kind, ref.raw, ref.head, ref.tail, ref.depth,
             ref.recv_kind, ref.lineno, ref.col, ref.is_conditional,
             ref.in_type_checking, ref.flags))
    return file_id


def _inserted_node_ids(con, file_id: int):
    """Return (key, id) pairs for one file's nodes."""
    rows = con.execute("SELECT key, id FROM nodes WHERE file_id=?", (file_id,))
    return [(row[0], int(row[1])) for row in rows]


def update_index(root: str, db_path: str | None = None, *, check_only: bool = False,
                 fast: bool = False, resolve_all_refs: bool = False,
                 prune: bool = True, resolve_limit: int = 2_000_000,
                 excludes: tuple[str, ...] = (), include_tests: bool = True,
                 max_file_bytes: int = 2 * 1024 * 1024) -> UpdateReport:
    """Incrementally update the index for ``root`` (sha256 diff)."""
    path = db_path or default_db_path(root)
    if not os.path.exists(path):
        raise DBMissing("index not found: %s (run init)" % path)
    con = db.connect(path, check=False)
    try:
        db.check_schema(con)
        db.ensure_indexes(con)
        report = UpdateReport()
        report.dry_run = check_only
        files, warnings = scan(root, excludes=excludes, include_tests=include_tests,
                               max_file_bytes=max_file_bytes)
        report.warnings.extend(warnings)
        report.scanned = len(files)
        existing = {row["relpath"]: row for row in con.execute(
            "SELECT id, relpath, sha256, size, mtime_ns, module, package FROM files")}
        by_path = {f.relpath: f for f in files}
        added = [f for f in files if f.relpath not in existing]
        deleted = [row for relpath, row in existing.items() if relpath not in by_path]
        changed = []
        same = 0
        for scanned in files:
            old = existing.get(scanned.relpath)
            if old is None:
                continue
            if fast and old["size"] == scanned.size and old["mtime_ns"] == scanned.mtime_ns:
                same += 1
                continue
            if old["sha256"] != scanned.sha256:
                changed.append(scanned)
            else:
                same += 1
        report.added, report.changed, report.deleted, report.same = (
            len(added), len(changed), len(deleted), same)
        if check_only:
            report.dry_run = True
            return report
        extractions = {f.relpath: _extract(f, max_file_bytes)
                       for f in added + changed}
        generation = db.meta_int(con, "extract_generation", 1)
        resolve_generation = db.meta_int(con, "resolve_generation", 1)
        dirty = _snapshot_dirty(con, deleted, changed, added, extractions)
        with db.transaction(con):
            for row in deleted:
                if prune:
                    con.execute("DELETE FROM nodes WHERE file_id=?", (int(row["id"]),))
                    con.execute("DELETE FROM files WHERE id=?", (int(row["id"]),))
            for scanned in changed:
                file_id = db.file_id_for(con, scanned.relpath)
                if file_id is not None:
                    con.execute("DELETE FROM nodes WHERE file_id=?", (file_id,))
                    con.execute("DELETE FROM imports WHERE file_id=?", (file_id,))
                    con.execute("DELETE FROM bindings WHERE file_id=?", (file_id,))
                _insert_file(con, scanned, extractions[scanned.relpath])
            for scanned in added:
                _insert_file(con, scanned, extractions[scanned.relpath])
            for scanned in files:
                old = existing.get(scanned.relpath)
                if old is not None and old["mtime_ns"] != scanned.mtime_ns:
                    con.execute("UPDATE files SET mtime_ns=? WHERE relpath=?",
                                (scanned.mtime_ns, scanned.relpath))
            generation += 1
            db.write_meta(con, "build_state", "building")
            db.write_meta(con, "include_tests", 1 if include_tests else 0)
            db.write_meta(con, "resolve_limit", resolve_limit)
            db.write_meta(con, "extract_generation", generation)
        with db.transaction(con):
            dirty = _filter_existing(con, dirty)
            if resolve_generation != generation - 1:
                dirty = None
            if resolve_all_refs:
                dirty = None
            resolved = resolve_all(con, dirty_files=dirty, full=resolve_all_refs,
                                   limit_nodes=resolve_limit)
            _cleanup_orphans(con)
            db.write_meta(con, "resolve_generation", generation)
            db.write_meta(con, "build_state", "ready")
            db.write_meta(con, "resolve_degraded", 1 if resolved.degraded else 0)
            db.write_meta(con, "last_update_at", iso_now())
            db.write_meta(con, "last_full_at", iso_now())
        report.dirty = len(dirty) if dirty is not None else len(existing) + len(added)
        report.refs = resolved.refs_seen
        report.edges = resolved.edges
        report.unresolved = resolved.unresolved
    finally:
        con.close()
    return report


def _filter_existing(con, dirty) -> list[int]:
    """Keep only file ids that still exist in the files table."""
    if not dirty:
        return []
    out = []
    values = sorted(set(int(value) for value in dirty))
    for start in range(0, len(values), 400):
        part = values[start:start + 400]
        marks = ",".join("?" for _ in part)
        for row in con.execute("SELECT id FROM files WHERE id IN (%s)" % marks, part):
            out.append(int(row[0]))
    return out


def _snapshot_dirty(con, deleted, changed, added, extractions) -> list[int]:
    """Collect dirty file ids before T1 rewrites the graph (M-1)."""
    dirty: set[int] = set()
    for scanned in changed + added:
        file_id = db.file_id_for(con, scanned.relpath)
        if file_id is not None:
            dirty.add(file_id)
    deleted_ids = [int(row["id"]) for row in deleted]
    for file_id in deleted_ids:
        dirty.add(file_id)
    changed_modules = set()
    for scanned in changed + added:
        changed_modules.add(scanned.module)
        for ancestor in package_chain(scanned.module, bool(scanned.is_package)):
            changed_modules.add(ancestor)
            init = con.execute("SELECT id FROM files WHERE module=? AND is_package=1",
                               (ancestor,)).fetchone()
            if init is not None:
                dirty.add(int(init[0]))
    changed_names: set[str] = set()
    for scanned in changed:
        file_id = db.file_id_for(con, scanned.relpath)
        if file_id is None:
            continue
        old_names = {row[0] for row in con.execute(
            "SELECT name FROM nodes WHERE file_id=?", (file_id,))}
        new_names = {node.name for node in extractions[scanned.relpath].nodes}
        changed_names |= old_names ^ new_names
    for row in deleted:
        for name_row in con.execute("SELECT name FROM nodes WHERE file_id=?",
                                    (int(row["id"]),)):
            changed_names.add(name_row[0])
    if changed_modules:
        marks = ",".join("?" for _ in changed_modules)
        params = list(changed_modules)
        for row in con.execute(
                "SELECT DISTINCT file_id FROM imports WHERE resolved_module IN (%s)"
                % marks, params):
            dirty.add(int(row[0]))
        for row in con.execute(
                "SELECT DISTINCT file_id FROM imports WHERE target_file_id IN"
                " (SELECT id FROM files WHERE module IN (%s))" % marks, params):
            dirty.add(int(row[0]))
        dirty |= _reexport_dependents(con, changed_modules)
    if deleted_ids and changed_names:
        marks = ",".join("?" for _ in deleted_ids)
        for row in con.execute(
                "SELECT DISTINCT n.file_id FROM edges e"
                " JOIN nodes n ON n.id=e.src_node_id WHERE e.dst_node_id IN"
                " (SELECT id FROM nodes WHERE file_id IN (%s))" % marks, deleted_ids):
            dirty.add(int(row[0]))
    if changed_names:
        names = sorted(changed_names)
        chunk = 400
        for start in range(0, len(names), chunk):
            part = names[start:start + chunk]
            marks = ",".join("?" for _ in part)
            for row in con.execute(
                    "SELECT DISTINCT file_id FROM refs WHERE head IN (%s)"
                    " OR raw IN (%s)" % (marks, marks), part + part):
                dirty.add(int(row[0]))
    return sorted(dirty)


def _reexport_dependents(con, modules: set[str]) -> set[int]:
    """Files importing packages that contain the changed modules (4 hops)."""
    result: set[int] = set()
    frontier = {m for m in modules if m}
    for _hop in range(4):
        if not frontier:
            break
        next_frontier: set[str] = set()
        marks = ",".join("?" for _ in frontier)
        params = list(frontier)
        for row in con.execute(
                "SELECT DISTINCT file_id FROM imports WHERE resolved_module IN (%s)"
                % marks, params):
            result.add(int(row[0]))
        for row in con.execute(
                "SELECT DISTINCT resolved_module FROM imports WHERE resolved_module"
                " IN (%s)" % marks, params):
            if row[0]:
                next_frontier.add(row[0])
        frontier = next_frontier - frontier
    return result


def _cleanup_orphans(con) -> None:
    """Run the six orphan-cleanup statements after T2 (PLAN §9.5)."""
    con.execute("DELETE FROM edges WHERE dst_node_id NOT IN (SELECT id FROM nodes)")
    con.execute("DELETE FROM edges WHERE src_node_id NOT IN (SELECT id FROM nodes)")
    con.execute("DELETE FROM edges WHERE ref_id NOT IN (SELECT id FROM refs)")
    con.execute("DELETE FROM unresolved WHERE ref_id NOT IN (SELECT id FROM refs)")
    con.execute("DELETE FROM imports WHERE target_file_id IS NOT NULL AND"
                " target_file_id NOT IN (SELECT id FROM files)")
    con.execute("UPDATE imports SET target_file_id=NULL, resolution='unresolved',"
                " unresolved_code='R_TARGET_GONE' WHERE resolution IN"
                " ('module','package') AND target_file_id IS NULL")
    con.execute("DELETE FROM bindings WHERE target_node_id IS NOT NULL AND"
                " target_node_id NOT IN (SELECT id FROM nodes)")
