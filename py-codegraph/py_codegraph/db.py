"""SQLite schema, connections and low-level writers (PLAN §4)."""

from __future__ import annotations

__all__ = [
    "SCHEMA_VERSION", "ENGINE_VERSION", "DDL_STATEMENTS", "TRIGGER_STATEMENTS",
    "connect", "create_schema", "ensure_indexes", "missing_indexes", "probe_fts5",
    "check_schema", "read_meta",
    "fts_doc_ids", "fts_doc_ids_ok",
    "write_meta", "meta_int", "transaction", "upsert_file", "file_id_for",
    "count", "fts_rebuild", "fts_integrity_check", "table_names",
]

import contextlib
import os
import sqlite3

from .errors import DBCorrupt, DBLocked, DBMissing, DBSchema, FTS5Unavailable
from .util import iso_now, quote_posix

SCHEMA_VERSION = 1
ENGINE_VERSION = "py-codegraph 0.1.0"

DDL_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS files (
  id            INTEGER PRIMARY KEY,
  relpath       TEXT NOT NULL UNIQUE,
  abspath       TEXT NOT NULL,
  sha256        TEXT NOT NULL,
  size          INTEGER NOT NULL,
  mtime_ns      INTEGER NOT NULL,
  encoding      TEXT NOT NULL,
  module        TEXT NOT NULL,
  package       TEXT NOT NULL,
  is_package    INTEGER NOT NULL DEFAULT 0,
  is_test       INTEGER NOT NULL DEFAULT 0,
  parse_ok      INTEGER NOT NULL,
  parse_error   TEXT,
  n_lines       INTEGER,
  indexed_at    TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS files_module ON files(module)",
    "CREATE INDEX IF NOT EXISTS files_package ON files(package)",
    """CREATE TABLE IF NOT EXISTS nodes (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  key           TEXT NOT NULL UNIQUE,
  kind          TEXT NOT NULL CHECK (kind IN
                  ('module','class','function','method','property','global','class_var')),
  name          TEXT NOT NULL,
  qualname      TEXT NOT NULL,
  dotted        TEXT NOT NULL,
  module        TEXT NOT NULL,
  parent_id     INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
  lineno        INTEGER NOT NULL,
  end_lineno    INTEGER,
  col           INTEGER,
  signature     TEXT,
  returns       TEXT,
  params        TEXT,
  decorators    TEXT,
  bases         TEXT,
  keywords      TEXT NOT NULL DEFAULT '',
  doc           TEXT,
  is_public     INTEGER NOT NULL DEFAULT 1,
  is_async      INTEGER NOT NULL DEFAULT 0,
  is_static     INTEGER NOT NULL DEFAULT 0,
  is_classmethod INTEGER NOT NULL DEFAULT 0,
  is_property   INTEGER NOT NULL DEFAULT 0,
  is_overload   INTEGER NOT NULL DEFAULT 0,
  is_conditional INTEGER NOT NULL DEFAULT 0,
  is_shadowed   INTEGER NOT NULL DEFAULT 0,
  is_test       INTEGER NOT NULL DEFAULT 0,
  n_lines       INTEGER
)""",
    "CREATE INDEX IF NOT EXISTS nodes_file     ON nodes(file_id)",
    "CREATE INDEX IF NOT EXISTS nodes_name     ON nodes(name)",
    "CREATE INDEX IF NOT EXISTS nodes_dotted   ON nodes(dotted)",
    "CREATE INDEX IF NOT EXISTS nodes_module_q ON nodes(module, qualname)",
    "CREATE INDEX IF NOT EXISTS nodes_parent   ON nodes(parent_id)",
    """CREATE TABLE IF NOT EXISTS imports (
  id             INTEGER PRIMARY KEY,
  file_id        INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  lineno         INTEGER NOT NULL,
  col            INTEGER,
  kind           TEXT NOT NULL CHECK (kind IN
                   ('import','from','star','dynamic','implicit_package')),
  level          INTEGER NOT NULL DEFAULT 0,
  module         TEXT NOT NULL DEFAULT '',
  resolved_module TEXT,
  names          TEXT NOT NULL DEFAULT '[]',
  is_type_checking INTEGER NOT NULL DEFAULT 0,
  is_guarded     INTEGER NOT NULL DEFAULT 0,
  is_optional    INTEGER NOT NULL DEFAULT 0,
  is_literal     INTEGER NOT NULL DEFAULT 1,
  is_implicit    INTEGER NOT NULL DEFAULT 0,
  resolution     TEXT NOT NULL,
  unresolved_code TEXT,
  target_file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
  hops           INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE INDEX IF NOT EXISTS imports_file   ON imports(file_id)",
    "CREATE INDEX IF NOT EXISTS imports_target ON imports(target_file_id)",
    "CREATE INDEX IF NOT EXISTS imports_module ON imports(resolved_module)",
    "CREATE INDEX IF NOT EXISTS imports_kind   ON imports(kind, is_type_checking)",
    """CREATE TABLE IF NOT EXISTS bindings (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  scope         TEXT NOT NULL,
  name          TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN
                  ('def','import_module','import_symbol','star','global','local')),
  target_node_id INTEGER REFERENCES nodes(id) ON DELETE SET NULL,
  target_module TEXT,
  target_name   TEXT,
  import_id     INTEGER REFERENCES imports(id) ON DELETE CASCADE,
  lineno        INTEGER,
  is_type_checking INTEGER NOT NULL DEFAULT 0
)""",
    "CREATE INDEX IF NOT EXISTS bindings_lookup ON bindings(file_id, scope, name)",
    "CREATE INDEX IF NOT EXISTS bindings_name   ON bindings(name)",
    "CREATE INDEX IF NOT EXISTS bindings_target ON bindings(target_node_id)",
    """CREATE TABLE IF NOT EXISTS refs (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  src_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL CHECK (kind IN
                  ('call','inherit','decorator','reference','annotation')),
  raw           TEXT NOT NULL,
  head          TEXT NOT NULL,
  tail          TEXT NOT NULL DEFAULT '',
  depth         INTEGER NOT NULL,
  recv_kind     TEXT NOT NULL CHECK (recv_kind IN
                  ('none','name','self','cls','super','call','subscript','expr')),
  lineno        INTEGER NOT NULL,
  col           INTEGER,
  is_conditional INTEGER NOT NULL DEFAULT 0,
  in_type_checking INTEGER NOT NULL DEFAULT 0,
  flags         TEXT NOT NULL DEFAULT ''
)""",
    "CREATE INDEX IF NOT EXISTS refs_src  ON refs(src_node_id)",
    "CREATE INDEX IF NOT EXISTS refs_raw  ON refs(raw)",
    "CREATE INDEX IF NOT EXISTS refs_head ON refs(head)",
    "CREATE INDEX IF NOT EXISTS refs_tail ON refs(tail)",
    "CREATE INDEX IF NOT EXISTS refs_file ON refs(file_id)",
    """CREATE TABLE IF NOT EXISTS edges (
  id            INTEGER PRIMARY KEY,
  ref_id        INTEGER NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
  src_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  dst_node_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL CHECK (kind IN
                  ('call','inherit','decorator','reference','annotation')),
  confidence    TEXT NOT NULL CHECK (confidence IN
                  ('exact','inferred','heuristic','ambiguous')),
  via           TEXT NOT NULL,
  hops          INTEGER NOT NULL DEFAULT 0,
  lineno        INTEGER NOT NULL
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS edges_unique ON edges(ref_id, dst_node_id, kind)",
    "CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst_node_id, kind)",
    "CREATE INDEX IF NOT EXISTS edges_src ON edges(src_node_id, kind)",
    """CREATE TABLE IF NOT EXISTS unresolved (
  id        INTEGER PRIMARY KEY,
  ref_id    INTEGER NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
  code      TEXT NOT NULL,
  detail    TEXT,
  lineno    INTEGER NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS unresolved_ref  ON unresolved(ref_id)",
    "CREATE INDEX IF NOT EXISTS unresolved_code ON unresolved(code)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
  name, qualname, keywords,
  content='nodes', content_rowid='id',
  tokenize="unicode61 remove_diacritics 2 separators '._:'"
)""",
]

TRIGGER_STATEMENTS = [
    """CREATE TRIGGER IF NOT EXISTS nodes_ai AFTER INSERT ON nodes BEGIN
  INSERT INTO nodes_fts(rowid, name, qualname, keywords)
  VALUES (new.id, new.name, new.qualname, new.keywords);
END""",
    """CREATE TRIGGER IF NOT EXISTS nodes_ad AFTER DELETE ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, name, qualname, keywords)
  VALUES ('delete', old.id, old.name, old.qualname, old.keywords);
END""",
    """CREATE TRIGGER IF NOT EXISTS nodes_au AFTER UPDATE ON nodes BEGIN
  INSERT INTO nodes_fts(nodes_fts, rowid, name, qualname, keywords)
  VALUES ('delete', old.id, old.name, old.qualname, old.keywords);
  INSERT INTO nodes_fts(rowid, name, qualname, keywords)
  VALUES (new.id, new.name, new.qualname, new.keywords);
END""",
]


def connect(path: str, *, readonly: bool = False, timeout_ms: int = 5000,
            check: bool = False):
    """Open the index database.

    Read-only connections use ``mode=ro``; write connections create the file
    and use WAL. ``check`` validates the schema against ``meta`` and the
    required tables (read-only connections can do this: only meta is read).

    A WAL database in a directory without write permission cannot be opened
    with ``mode=ro`` (SQLite needs the ``-shm`` file); the read-only path then
    falls back to ``immutable=1`` so that released, read-only indexes still
    answer queries.
    """
    abspath = os.path.abspath(path)
    if readonly and not os.path.exists(abspath):
        raise DBMissing("index not found: %s" % path)
    if not readonly:
        parent = os.path.dirname(abspath)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
    uri = "file:%s?mode=%s" % (quote_posix(abspath), "ro" if readonly else "rwc")
    con = _open_uri(uri, readonly, timeout_ms)
    if readonly:
        try:
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.OperationalError as exc:
            text = str(exc).lower()
            if "readonly" in text or "read-only" in text or "unable to open" in text:
                con.close()
                con = _open_uri(
                    "file:%s?mode=ro&immutable=1" % quote_posix(abspath),
                    True, timeout_ms)
            else:
                con.close()
                raise
    if check:
        try:
            check_schema(con)
        except BaseException:
            # A rejected index must not keep the file open: on Windows the
            # leaked handle locks the .db/.wal and the next call fails.
            con.close()
            raise
    return con


def _open_uri(uri: str, readonly: bool, timeout_ms: int):
    """Open one SQLite URI and apply the shared pragmas."""
    try:
        con = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000.0,
                              isolation_level=None)
    except sqlite3.OperationalError as exc:
        if not readonly and "unable to open" in str(exc).lower():
            raise DBMissing(str(exc)) from exc
        raise
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA busy_timeout = %d" % int(timeout_ms))
        if not readonly:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("PRAGMA synchronous = NORMAL")
            con.execute("PRAGMA temp_store = MEMORY")
    except sqlite3.OperationalError:
        con.close()
        raise
    return con


def probe_fts5(con) -> None:
    """Raise FTS5Unavailable when the SQLite build lacks FTS5."""
    try:
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.fts5_probe USING fts5(x)")
        con.execute("DROP TABLE IF EXISTS temp.fts5_probe")
    except sqlite3.OperationalError as exc:
        raise FTS5Unavailable("FTS5 is not available: %s" % exc) from exc


def create_schema(con) -> None:
    """Create every table, index, trigger and the FTS table."""
    probe_fts5(con)
    for statement in DDL_STATEMENTS:
        con.execute(statement)
    for statement in TRIGGER_STATEMENTS:
        con.execute(statement)


def ensure_indexes(con) -> list[str]:
    """Create any index added after a database was first built (A: PC-01).

    ``create_schema`` only runs on ``init``; an index introduced by a later
    version therefore has to be added to existing databases. Statements are
    idempotent (``IF NOT EXISTS``), so this is safe to call on every write
    connection. Returns the names of indexes that were missing.
    """
    created: list[str] = []
    existing = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    for statement in DDL_STATEMENTS:
        text = statement.lstrip()
        if not text.upper().startswith("CREATE INDEX"):
            continue
        parts = statement.split()
        try:
            name = parts[parts.index("EXISTS") + 1]
        except (ValueError, IndexError):  # pragma: no cover - malformed DDL
            continue
        if name in existing:
            continue
        con.execute(statement)
        created.append(name)
    return created


def missing_indexes(con) -> list[str]:
    """Return the index names from the current DDL that the database lacks."""
    existing = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    wanted: list[str] = []
    for statement in DDL_STATEMENTS:
        if not statement.lstrip().upper().startswith("CREATE INDEX"):
            continue
        parts = statement.split()
        try:
            wanted.append(parts[parts.index("EXISTS") + 1])
        except (ValueError, IndexError):  # pragma: no cover - malformed DDL
            continue
    return [name for name in wanted if name not in existing]


def table_names(con) -> set[str]:
    """Return the set of user table names in the database."""
    rows = con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {row[0] for row in rows}


def check_schema(con) -> None:
    """Raise DBSchema when the database was not created by this schema."""
    try:
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.DatabaseError as exc:
        text = str(exc).lower()
        if "not a database" in text or "malformed" in text or "corrupt" in text:
            raise DBCorrupt("not a py-codegraph database: %s" % exc) from exc
        raise DBSchema("not a py-codegraph database: %s" % exc) from exc
    if row is None:
        raise DBSchema("missing schema_version")
    try:
        version = int(row[0])
    except (TypeError, ValueError) as exc:
        raise DBSchema("bad schema_version: %r" % (row[0],)) from exc
    if version != SCHEMA_VERSION:
        raise DBSchema("schema_version %d != %d (run init --force)"
                       % (version, SCHEMA_VERSION))
    needed = {"files", "nodes", "imports", "bindings", "refs", "edges",
              "unresolved", "nodes_fts"}
    missing = needed - table_names(con)
    if missing:
        raise DBSchema("missing tables: %s" % ", ".join(sorted(missing)))


def read_meta(con) -> dict[str, str]:
    """Return the whole meta table as a dict."""
    try:
        rows = con.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.DatabaseError:
        return {}
    return {row[0]: row[1] for row in rows}


def write_meta(con, key: str, value) -> None:
    """Insert or replace one meta key."""
    con.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))


def meta_int(con, key: str, default: int = 0) -> int:
    """Read an integer meta value."""
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return default


@contextlib.contextmanager
def transaction(con):
    """Run a block inside ``BEGIN IMMEDIATE`` and commit or roll back."""
    try:
        con.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        raise DBLocked(str(exc)) from exc
    try:
        yield con
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        con.execute("COMMIT")


def file_id_for(con, relpath: str) -> int | None:
    """Return the ``files.id`` for a relpath, or None."""
    row = con.execute("SELECT id FROM files WHERE relpath=?", (relpath,)).fetchone()
    return None if row is None else int(row[0])


def upsert_file(con, scanned) -> int:
    """Update the files row in place (keeping its id) or insert a new one."""
    row = con.execute("SELECT id FROM files WHERE relpath=?",
                      (scanned.relpath,)).fetchone()
    now = iso_now()
    values = (scanned.abspath, scanned.sha256, scanned.size, scanned.mtime_ns,
              scanned.encoding, scanned.module, scanned.package,
              scanned.is_package, scanned.is_test, 1, None, None, now)
    if row is None:
        cur = con.execute(
            "INSERT INTO files(abspath, sha256, size, mtime_ns, encoding, module,"
            " package, is_package, is_test, parse_ok, parse_error, n_lines,"
            " indexed_at, relpath) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            values + (scanned.relpath,))
        return int(cur.lastrowid)
    con.execute(
        "UPDATE files SET abspath=?, sha256=?, size=?, mtime_ns=?, encoding=?,"
        " module=?, package=?, is_package=?, is_test=?, parse_ok=?, parse_error=?,"
        " n_lines=?, indexed_at=? WHERE id=?",
        values + (int(row[0]),))
    return int(row[0])


def count(con, table: str) -> int:
    """Return the row count of a table (table name is internal)."""
    row = con.execute("SELECT count(*) FROM %s" % table).fetchone()
    return int(row[0]) if row else 0


def fts_rebuild(con) -> None:
    """Rebuild the FTS index from the content table."""
    con.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')")


def fts_integrity_check(con) -> bool:
    """Return True when FTS and content table agree (rank-1 check)."""
    try:
        rows = con.execute(
            "INSERT INTO nodes_fts(nodes_fts, rank) VALUES('integrity-check', 1)").fetchall()
        return True
    except sqlite3.DatabaseError:
        return False


def fts_doc_ids(con) -> set[int]:
    """Return the document ids present in the FTS index (read-only).

    FTS5 keeps its document sizes in the ``nodes_fts_docsize`` shadow table, so
    comparing that id set with ``nodes.id`` gives a read-only integrity signal
    on ``mode=ro`` connections, where ``integrity-check`` is rejected.
    """
    rows = con.execute("SELECT id FROM nodes_fts_docsize")
    return {int(row[0]) for row in rows}


def fts_doc_ids_ok(con) -> bool:
    """Return True when FTS document ids and ``nodes.id`` agree (read-only)."""
    indexed = fts_doc_ids(con)
    nodes = {int(row[0]) for row in con.execute("SELECT id FROM nodes")}
    return indexed == nodes
