"""Shared helpers for the test suite (stdlib unittest, no asserts)."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sqlite3
import tempfile

__all__ = ["temp_dir", "write", "write_bytes", "read", "run_main",
           "copy_tree", "quiet", "project", "index_files", "connect",
           "edges", "unresolved", "imports", "ref_rows", "table_rows"]


@contextlib.contextmanager
def temp_dir():
    """Yield a temporary directory that is removed afterwards."""
    path = tempfile.mkdtemp(prefix="pycodegraph-test-")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def write(root: str, relpath: str, text: str, encoding: str = "utf-8") -> str:
    """Write ``text`` to ``root/relpath`` (creating parent directories)."""
    full = os.path.join(root, relpath.replace("/", os.sep))
    parent = os.path.dirname(full)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(full, "w", encoding=encoding, newline="\n") as handle:
        handle.write(text)
    return full


def write_bytes(root: str, relpath: str, data: bytes) -> str:
    """Write raw bytes to ``root/relpath``."""
    full = os.path.join(root, relpath.replace("/", os.sep))
    parent = os.path.dirname(full)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(full, "wb") as handle:
        handle.write(data)
    return full


def read(root: str, relpath: str) -> str:
    """Read a UTF-8 text file under ``root``."""
    with open(os.path.join(root, relpath.replace("/", os.sep)),
              encoding="utf-8") as handle:
        return handle.read()


def quiet(func, *args, **kwargs):
    """Call ``func`` while capturing stdout/stderr; return (code, out, err)."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = func(*args, **kwargs)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


def run_main(argv):
    """Run ``py_codegraph.cli.main`` with captured streams."""
    from py_codegraph.cli import main
    return quiet(main, list(argv))


def copy_tree(source: str, dest: str) -> None:
    """Copy a directory tree for frozen fixtures."""
    for name in os.listdir(source):
        src = os.path.join(source, name)
        dst = os.path.join(dest, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


@contextlib.contextmanager
def project(files: dict, *, init: bool = True):
    """Create a temporary project from ``{relpath: text}`` and index it."""
    from py_codegraph.indexer import init_index
    with temp_dir() as root:
        for relpath, text in files.items():
            write(root, relpath, text)
        if init:
            init_index(root)
        yield root


def connect(root: str, readonly: bool = True):
    """Open the index connection for a project root."""
    from py_codegraph import db
    return db.connect(os.path.join(root, ".codegraph", "codegraph.db"),
                      readonly=readonly)


def table_rows(root: str, sql: str, params=()):
    """Run a query against the project index and return dict rows."""
    con = connect(root)
    try:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute(sql, params)]
    finally:
        con.close()


def edges(root: str, kind: str | None = None):
    """Return edges as (src_rel, src_name, dst_rel, dst_name, kind, conf, via)."""
    sql = ("SELECT sf.relpath AS srel, sn.name AS sname, df.relpath AS drel,"
           " dn.name AS dname, e.kind AS kind, e.confidence AS conf,"
           " e.via AS via FROM edges e"
           " JOIN nodes sn ON sn.id=e.src_node_id JOIN files sf ON sf.id=sn.file_id"
           " JOIN nodes dn ON dn.id=e.dst_node_id JOIN files df ON df.id=dn.file_id")
    params = ()
    if kind:
        sql += " WHERE e.kind=?"
        params = (kind,)
    sql += " ORDER BY sf.relpath, sn.lineno, dn.name"
    con = connect(root)
    try:
        con.row_factory = sqlite3.Row
        return [(row["srel"], row["sname"], row["drel"], row["dname"],
                 row["kind"], row["conf"], row["via"])
                for row in con.execute(sql, params)]
    finally:
        con.close()


def unresolved(root: str):
    """Return unresolved rows as (file, ref kind, raw, code)."""
    con = connect(root)
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT f.relpath, r.kind, r.raw, u.code FROM unresolved u"
            " JOIN refs r ON r.id=u.ref_id JOIN files f ON f.id=r.file_id"
            " ORDER BY f.relpath, r.lineno").fetchall()
        return [(row["relpath"], row["kind"], row["raw"], row["code"]) for row in rows]
    finally:
        con.close()


def imports(root: str):
    """Return import rows as dicts."""
    return table_rows(root, "SELECT f.relpath, i.kind, i.level, i.module,"
                            " i.resolved_module, i.resolution, i.unresolved_code,"
                            " i.is_type_checking, i.is_guarded, i.is_optional,"
                            " i.is_implicit, i.target_file_id, i.names"
                            " FROM imports i JOIN files f ON f.id=i.file_id"
                            " ORDER BY f.relpath, i.lineno")


def ref_rows(root: str, kind: str | None = None):
    """Return ref rows as dicts."""
    sql = ("SELECT f.relpath, r.kind, r.raw, r.head, r.tail, r.recv_kind,"
           " r.flags, r.src_node_id FROM refs r JOIN files f ON f.id=r.file_id")
    params = ()
    if kind:
        sql += " WHERE r.kind=?"
        params = (kind,)
    sql += " ORDER BY f.relpath, r.lineno"
    return table_rows(root, sql, params)
