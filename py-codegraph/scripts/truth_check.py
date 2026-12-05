"""Validate the implementation against the verifier's truth.json (34 cases).

Usage::

    python3 scripts/truth_check.py [--fixtures PATH] [--out reports/truth-check.md]

The fixture tree is the verifier's oracle input
(``handoffs/🔎-검증-2-py-codegraph-감사/fixtures``): CPython 3.12 runtime
experiments captured as `truth.json`. Every expectation is re-evaluated here
against py-codegraph's own output.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from py_codegraph import db  # noqa: E402
from py_codegraph.indexer import init_index, update_index  # noqa: E402
from py_codegraph.query import open_index  # noqa: E402
from py_codegraph.status import status  # noqa: E402

DEFAULT_FIXTURES = ("/workspace/handoffs/🔎-검증-2-py-codegraph-감사/fixtures")
CHECK = {"pass": 0, "fail": 0, "rows": []}


def record(name: str, ok: bool, detail: str = "") -> None:
    """Remember one check outcome."""
    CHECK["pass" if ok else "fail"] += 1
    CHECK["rows"].append({"check": name, "ok": ok, "detail": detail})


def copy_py(source: str, target: str) -> None:
    """Copy only .py files, skipping caches."""
    for current, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in files:
            if not name.endswith(".py"):
                continue
            full = os.path.join(current, name)
            relative = os.path.relpath(full, source)
            destination = os.path.join(target, relative)
            parent = os.path.dirname(destination)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            shutil.copyfile(full, destination)


def indexed_copy(source: str) -> str:
    """Copy a corpus subtree into a temp dir and index it."""
    target = tempfile.mkdtemp(prefix="py-codegraph-truth-")
    copy_py(source, target)
    init_index(target)
    return target


def node_id(con, dotted: str):
    """Return the node id for a dotted path, or None."""
    row = con.execute("SELECT id FROM nodes WHERE dotted=? ORDER BY id LIMIT 1",
                      (dotted,)).fetchone()
    return int(row[0]) if row else None


def edge_set(con) -> set:
    """Return a set of (src dotted, dst dotted, kind, confidence, via)."""
    rows = con.execute(
        "SELECT s.dotted, d.dotted, e.kind, e.confidence, e.via FROM edges e"
        " JOIN nodes s ON s.id=e.src_node_id JOIN nodes d ON d.id=e.dst_node_id")
    return {(row[0], row[1], row[2], row[3], row[4]) for row in rows}


def check_cycles(corpus_root: str, truth: dict) -> None:
    """Cycle exit-equivalence and SCC membership expectations."""
    index = open_index(corpus_root, os.path.join(corpus_root, ".codegraph",
                                                 "codegraph.db"))
    try:
        report = index.cycles()
    finally:
        index.close()
    for expectation in truth["cycle_expectations"]:
        corpus = expectation["corpus"] + "/"
        under = [cycle for cycle in report["cycles"]
                 if any(module.startswith(corpus) for module in cycle["modules"])]
        actual_exit = 1 if under else 0
        record("cycle:%s:exit" % expectation["corpus"],
               actual_exit == expectation["expect_exit"],
               "expected %d got %d" % (expectation["expect_exit"], actual_exit))
        for module in expectation.get("must_contain_scc", []):
            relpath = module.replace(".", "/") + ".py"
            ok = any(relpath in cycle["modules"] for cycle in under)
            record("cycle:%s:scc:%s" % (expectation["corpus"], module), ok)


def check_edges(corpus_root: str, truth: dict) -> None:
    """Re-export, call, reference and annotation edge expectations."""
    con = db.connect(os.path.join(corpus_root, ".codegraph", "codegraph.db"),
                     readonly=True)
    try:
        edges = edge_set(con)
    finally:
        con.close()
    for expectation in truth["edge_expectations"]:
        src = expectation["src"]
        dst = expectation["dst"]
        alias = {"type-reference": ["annotation"],
                 "dynamic-resolved": ["call", "reference", "annotation"],
                 "dynamic": ["call", "reference"]}
        raw = expectation["kind"]
        kinds = alias.get(raw, raw.split("|"))
        if dst is None:
            ok = not any(item[0] == src and item[1] == "app.util.parse"
                         for item in edges)
            record("edge:%s:no-call" % src, ok)
            continue
        found = [item for item in edges
                 if item[0] == src and item[1] == dst and item[2] in kinds]
        record("edge:%s->%s" % (src, dst), bool(found),
               "kinds=%s" % [item[2] for item in found])
    for guard in truth["false_positive_guards"]:
        src = guard["src"]
        target = guard["must_not_target"]
        ok = not any(item[0] == src and item[1] == target for item in edges)
        record("false-positive:%s!->%s" % (src, target), ok)


def check_fts(corpus_root: str, truth: dict) -> None:
    """Every must-hit query hits; every hostile query is crash-free."""
    index = open_index(corpus_root, os.path.join(corpus_root, ".codegraph",
                                                 "codegraph.db"))
    try:
        for query in truth["fts_queries"]["must_hit"]:
            result = index.explore(query, limit=5)
            record("fts:hit:%s" % query, bool(result["hits"]))
        for query in truth["fts_queries"]["must_not_crash"]:
            try:
                index.explore(query, limit=5)
                record("fts:safe:%r" % query, True)
            except Exception as exc:  # noqa: BLE001
                record("fts:safe:%r" % query, False, str(exc))
    finally:
        index.close()


def check_orphans(fixtures: str, truth: dict) -> None:
    """Delete files, update, and verify no orphans survive."""
    expectation = truth["orphan_expectations"]
    source = os.path.join(fixtures, "corpus", expectation["corpus"])
    root = indexed_copy(source)
    try:
        os.remove(os.path.join(root, "user.py"))
        os.remove(os.path.join(root, "test_user.py"))
        update_index(root)
        report = status(root=root, db_path=os.path.join(root, ".codegraph",
                                                       "codegraph.db"))
        con = db.connect(os.path.join(root, ".codegraph", "codegraph.db"),
                         readonly=True)
        try:
            names = {row[0] for row in con.execute(
                "SELECT name FROM nodes")}
            files = {row[0] for row in con.execute("SELECT relpath FROM files")}
            dangling = con.execute(
                "SELECT count(*) FROM edges e LEFT JOIN nodes s ON s.id=e.dst_node_id"
                " LEFT JOIN nodes t ON t.id=e.src_node_id"
                " WHERE s.id IS NULL OR t.id IS NULL").fetchone()[0]
            fts = con.execute("SELECT count(*) FROM nodes_fts").fetchone()[0]
            nodes = con.execute("SELECT count(*) FROM nodes").fetchone()[0]
        finally:
            con.close()
        for name in expectation["must_disappear"]:
            ok = name not in names and name not in files
            record("orphans:gone:%s" % name, ok)
        for name in expectation["must_survive"]:
            record("orphans:kept:%s" % name, name in names)
        record("orphans:dangling-edges", dangling == 0, str(dangling))
        record("orphans:fts-rows", fts == nodes, "%d/%d" % (fts, nodes))
        record("orphans:status-strict", report["ok"],
               json.dumps([item["code"] for item in report["problems"]]))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def check_paths(fixtures: str, truth: dict) -> None:
    """Special-character paths are indexed verbatim with '/' separators.

    ``paths:no-backslash`` used to assert that no backslash appears anywhere,
    which also passed a scanner that mangled a legal POSIX file name
    (``a\\b.py`` → ``a/b.py``). The check now compares the indexed relpaths
    with the real on-disk relative paths, converting only the platform
    separator — so a literal backslash in a *name* stays intact and a bogus
    separator conversion fails.
    """
    expectation = truth["path_expectations"]
    source = os.path.join(fixtures, "corpus", expectation["corpus"])
    root = indexed_copy(source)
    try:
        con = db.connect(os.path.join(root, ".codegraph", "codegraph.db"),
                         readonly=True)
        try:
            files = [row[0] for row in con.execute("SELECT relpath FROM files")]
            nodes = [row[0] for row in con.execute(
                "SELECT key FROM nodes LIMIT 50")]
        finally:
            con.close()
        for relpath in expectation["must_index"]:
            record("paths:indexed:%s" % relpath, relpath in files)
        real = set()
        for current, dirs, names in os.walk(root):
            dirs[:] = [name for name in dirs if name != ".codegraph"]
            for name in names:
                if not name.endswith(".py"):
                    continue
                relative = os.path.relpath(os.path.join(current, name), root)
                if os.sep != "/":
                    relative = relative.replace(os.sep, "/")
                real.add(relative)
        extra = sorted(set(files) - real)
        missing = sorted(real - set(files))
        record("paths:no-backslash", not extra and not missing,
               "converted=%s missing=%s" % (extra[:3], missing[:3]))
        literal = expectation.get("backslash_filename_posix_only")
        if literal and os.sep == "/":
            record("paths:backslash-literal", literal in files, literal)
        record("paths:distinct-case",
               "CamelDir/Mixed.py" in files and "lower/mixed.py" in files)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def check_parse_errors(fixtures: str, truth: dict) -> None:
    """Unparsable files are recorded without failing the whole index."""
    expectation = truth["parse_error_expectations"]
    source = os.path.join(fixtures, "corpus", expectation["corpus"])
    root = indexed_copy(source)
    try:
        con = db.connect(os.path.join(root, ".codegraph", "codegraph.db"),
                         readonly=True)
        try:
            rows = {row[0]: int(row[1]) for row in con.execute(
                "SELECT relpath, parse_ok FROM files")}
        finally:
            con.close()
        for relpath in expectation["must_index"]:
            record("parse:indexed:%s" % relpath, relpath in rows and rows[relpath] == 1)
        for relpath in expectation["must_record_error"]:
            record("parse:failed:%s" % relpath, relpath in rows and rows[relpath] == 0)
        record("parse:init-survived", bool(rows), str(len(rows)))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main(argv=None) -> int:
    """Run every truth check and write the markdown report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", default=DEFAULT_FIXTURES)
    parser.add_argument("--out", default=os.path.join(ROOT, "reports",
                                                      "truth-check.md"))
    parser.add_argument("--json", default=os.path.join(ROOT, "reports",
                                                       "truth-check.json"))
    args = parser.parse_args(argv)
    truth_path = os.path.join(args.fixtures, "truth.json")
    with open(truth_path, encoding="utf-8") as handle:
        truth = json.load(handle)
    corpus_root = indexed_copy(os.path.join(args.fixtures, "corpus"))
    try:
        check_cycles(corpus_root, truth)
    finally:
        shutil.rmtree(corpus_root, ignore_errors=True)
    package_root = indexed_copy(os.path.join(args.fixtures, "corpus", "pkgfixture"))
    try:
        check_edges(package_root, truth)
        check_fts(package_root, truth)
    finally:
        shutil.rmtree(package_root, ignore_errors=True)
    check_orphans(args.fixtures, truth)
    check_paths(args.fixtures, truth)
    check_parse_errors(args.fixtures, truth)
    lines = ["# truth.json 검증 결과", "",
             "- 검사 %d건: **통과 %d / 실패 %d**"
             % (CHECK["pass"] + CHECK["fail"], CHECK["pass"], CHECK["fail"]),
             "- 입력: `%s/truth.json` (CPython 3.12 오라클 34/34 기반)" % args.fixtures,
             "", "| 검사 | 결과 | 비고 |", "|---|---|---|"]
    for row in CHECK["rows"]:
        lines.append("| %s | %s | %s |" % (row["check"],
                                           "PASS" if row["ok"] else "FAIL",
                                           row["detail"]))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    with open(args.json, "w", encoding="utf-8") as handle:
        json.dump(CHECK, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print("checks=%d pass=%d fail=%d" % (len(CHECK["rows"]), CHECK["pass"],
                                         CHECK["fail"]))
    return 0 if CHECK["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
