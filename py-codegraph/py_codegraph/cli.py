"""Command-line interface and exit-code mapping (PLAN §12)."""

from __future__ import annotations

__all__ = ["main", "build_parser"]

import argparse
import os
import sqlite3
import sys

from . import __version__, db
from .affected import format_text as affected_text
from .codes import exit_for
from .cycles import format_text as cycles_text
from .errors import CodeGraphError, DBMissing, UsageError
from .indexer import init_index, update_index
from .query import format_explore, format_json, open_index
from .status import format_text as status_text
from .status import status as status_report
from .util import emit, resolve_root

MIN_PYTHON = (3, 10)


_RAW_ARGV: list[str] = []


def _positive_int(text: str) -> int:
    """argparse type for limits that must be >= 1 (audit PC-02/03/04).

    ``0`` and negative values used to be accepted and then silently clamped
    (``--depth -1`` became 1) or produced an empty, successful result set
    (``--max-results 0``), which a caller reads as "nothing is affected".
    """
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("expected an integer: %r" % (text,))
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1: %d" % value)
    return value


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that hints how to pass queries starting with '-'."""

    def error(self, message: str) -> None:
        """Add the ``--`` hint to argument errors for a dash query."""
        hint = " (put '--' before a query that starts with '-')"
        dash = [item for item in _RAW_ARGV[1:]
                if item.startswith("-") and item not in ("-", "--")]
        if message.startswith("unrecognized arguments"):
            message += hint
        elif dash and "required: query" in message:
            message += hint
        super().error(message)


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse tree for every subcommand."""
    parser = _Parser(prog="py-codegraph")
    parser.add_argument("--version", action="version", version="py-codegraph %s" % __version__)
    subparsers = parser.add_subparsers(dest="command")

    def common(name: str, help_text: str) -> argparse.ArgumentParser:
        """Create one subparser with the shared output options."""
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--root")
        sub.add_argument("--db")
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--quiet", action="store_true")
        sub.add_argument("--verbose", action="store_true")
        sub.add_argument("--no-color", action="store_true")
        return sub

    init = common("init", "build a full index")
    init.add_argument("path", nargs="?", default=None)
    init.add_argument("--force", action="store_true")
    init.add_argument("--exclude", action="append", default=[])
    init.add_argument("--no-tests", action="store_true")
    init.add_argument("--max-file-bytes", type=_positive_int,
                      default=2 * 1024 * 1024)
    init.add_argument("--unsafe-root", action="store_true")
    init.add_argument("--no-gitignore", action="store_true")

    update = common("update", "incremental update")
    update.add_argument("path", nargs="?", default=None)
    update.add_argument("--check-only", action="store_true")
    update.add_argument("--fast", action="store_true")
    update.add_argument("--resolve-all", action="store_true")
    update.add_argument("--no-prune", action="store_true")
    update.add_argument("--resolve-limit", type=_positive_int, default=2_000_000)
    update.add_argument("--no-tests", action="store_true")
    update.add_argument("--exclude", action="append", default=[])

    explore = common("explore", "search the graph")
    explore.add_argument("query")
    explore.add_argument("--limit", type=_positive_int, default=10)
    explore.add_argument("--kind")
    explore.add_argument("--file")
    explore.add_argument("--budget", type=int, default=1500)
    explore.add_argument("--no-imports", action="store_true")
    explore.add_argument("--require-hit", action="store_true")

    cycles = common("cycles", "circular imports")
    cycles.add_argument("--include-type-checking", action="store_true")
    cycles.add_argument("--include-dynamic", action="store_true")
    cycles.add_argument("--include-implicit-package", action="store_true")
    cycles.add_argument("--ignore-package-init", action="store_true")
    cycles.add_argument("--max-report", type=int, default=50)

    affected = common("affected", "reverse impact set")
    affected.add_argument("targets", nargs="+")
    affected.add_argument("--depth", type=_positive_int, default=None)
    affected.add_argument("--tests-only", action="store_true")
    affected.add_argument("--exact-only", action="store_true")
    affected.add_argument("--include-possible", action="store_true")
    affected.add_argument("--runtime-only", action="store_true")
    affected.add_argument("--no-implicit-package", action="store_true")
    affected.add_argument("--explain", action="store_true")
    affected.add_argument("--require-dependents", action="store_true")
    affected.add_argument("--max-results", type=_positive_int, default=5000)
    affected.add_argument("--package", action="store_true")
    affected.add_argument("--strict", action="store_true",
                          help="exit 1 when the index is degraded or the result is truncated")

    status = common("status", "freshness and invariants")
    status.add_argument("--strict", action="store_true")
    status.add_argument("--deep", action="store_true",
                        help="hash every file (content hashing is now the default)")
    status.add_argument("--repair", action="store_true")
    status.add_argument("--vacuum", action="store_true")
    status.add_argument("--orphans", action="store_true")
    status.add_argument("--strict-parse", action="store_true")

    mcp = common("mcp-serve", "stdio MCP server")
    mcp.add_argument("--framing", choices=["auto", "ndjson"], default="auto")
    mcp.add_argument("--log-level", default="info")
    mcp.add_argument("path", nargs="?", default=None)
    return parser


def _root_and_db(args) -> tuple[str, str]:
    """Resolve the project root and database path from arguments."""
    base = getattr(args, "path", None) or getattr(args, "root", None)
    root = resolve_root(base, explicit=base is not None)
    path = args.db or os.path.join(root, ".codegraph", "codegraph.db")
    return root, path


def main(argv=None) -> int:
    """Run the CLI and return a process exit code."""
    # Windows 기본 파이프 인코딩(cp1252 등)에서 한글 출력이 죽지 않게 한다.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    if sys.version_info < MIN_PYTHON:
        sys.stderr.write("py-codegraph: E_PY_VERSION: Python 3.10+ required\n")
        return 5
    parser = build_parser()
    raw = list(argv) if argv is not None else list(sys.argv[1:])
    _RAW_ARGV[:] = raw
    args = parser.parse_args(raw)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    try:
        return _dispatch(args)
    except CodeGraphError as exc:
        return _fail(args, exc.code, str(exc.detail), exc.exit_code)
    except sqlite3.OperationalError as exc:
        return _fail(args, "E_DB_CORRUPT", str(exc), 3)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001
        if getattr(args, "verbose", False):
            import traceback
            traceback.print_exc()
        return _fail(args, "E_INTERNAL", "%s: %s" % (type(exc).__name__, exc), 3)


def _fail(args, code: str, detail: str, exit_code: int | None = None) -> int:
    """Report one failure on stderr (and JSON stdout when requested)."""
    if getattr(args, "json", False):
        emit(format_json({"ok": False, "error": {"code": code, "detail": detail}}))
    sys.stderr.write("py-codegraph: %s: %s\n" % (code, detail))
    return exit_code if exit_code is not None else exit_for(code)


def _dispatch(args) -> int:
    """Run the selected subcommand."""
    command = args.command
    if command == "init":
        return _cmd_init(args)
    if command == "update":
        return _cmd_update(args)
    if command == "explore":
        return _cmd_explore(args)
    if command == "cycles":
        return _cmd_cycles(args)
    if command == "affected":
        return _cmd_affected(args)
    if command == "status":
        return _cmd_status(args)
    if command == "mcp-serve":
        return _cmd_mcp(args)
    raise UsageError("unknown command: %s" % command)


def _cmd_init(args) -> int:
    """Index a project from scratch."""
    base = args.path or args.root
    root = resolve_root(base, explicit=base is not None)
    report = init_index(root, args.db, force=args.force,
                        excludes=tuple(args.exclude),
                        include_tests=not args.no_tests,
                        max_file_bytes=args.max_file_bytes,
                        unsafe_root=args.unsafe_root,
                        gitignore=not args.no_gitignore)
    payload = {"ok": True, "command": "init", "root": root,
               "report": report.as_dict()}
    if args.json:
        emit(format_json(payload))
    elif not args.quiet:
        emit("py-codegraph init · %d files indexed (%d added, %d edges)\n"
             % (report.scanned, report.added, report.edges))
    return 0


def _cmd_update(args) -> int:
    """Apply an incremental update."""
    base = args.path or args.root
    root = resolve_root(base, explicit=base is not None)
    report = update_index(root, args.db, check_only=args.check_only,
                          fast=args.fast, resolve_all_refs=args.resolve_all,
                          prune=not args.no_prune,
                          resolve_limit=args.resolve_limit,
                          excludes=tuple(args.exclude),
                          include_tests=not args.no_tests)
    payload = {"ok": True, "command": "update", "root": root,
               "check_only": args.check_only, "report": report.as_dict()}
    changed = report.added or report.changed or report.deleted
    if args.json:
        emit(format_json(payload))
    elif not args.quiet:
        emit("py-codegraph update · added %d changed %d deleted %d same %d\n"
             % (report.added, report.changed, report.deleted, report.same))
    if args.check_only and changed:
        return 1
    return 0


def _cmd_explore(args) -> int:
    """Search the graph."""
    root, path = _root_and_db(args)
    _require_db(path)
    if args.file:
        from .util import normalize_path
        args.file = normalize_path(root, args.file)
    index = open_index(root, path)
    try:
        result = index.explore(args.query, limit=args.limit, kind=args.kind,
                               file=args.file, budget=args.budget,
                               include_imports=not args.no_imports)
        if index.stale:
            sys.stderr.write("py-codegraph: W_STALE_EDGES: run update\n")
        for warning in index.warnings:
            sys.stderr.write("py-codegraph: %s\n" % warning)
    finally:
        index.close()
    if args.json:
        emit(format_json(result))
    elif not args.quiet:
        emit(format_explore(result))
    if args.require_hit and not result["hits"]:
        return 1
    return 0


def _cmd_cycles(args) -> int:
    """Detect circular imports."""
    root, path = _root_and_db(args)
    _require_db(path)
    index = open_index(root, path)
    try:
        report = index.cycles(include_type_checking=args.include_type_checking,
                              include_dynamic=args.include_dynamic,
                              include_implicit_package=args.include_implicit_package,
                              max_report=args.max_report)
    finally:
        index.close()
    found = report["total"] > 0 and not (
        args.ignore_package_init and report["counts"]["hard"] == 0)
    payload = {"ok": not found, "cycles": report["cycles"],
               "counts": report["counts"], "self_imports": report["self_imports"],
               "truncated": report["truncated"]}
    if args.json:
        emit(format_json(payload))
    elif not args.quiet:
        emit(cycles_text(report, ignore_package_init=args.ignore_package_init))
    return 1 if found else 0


def _cmd_affected(args) -> int:
    """Compute the reverse impact set."""
    root, path = _root_and_db(args)
    _require_db(path)
    index = open_index(root, path)
    try:
        result = index.affected(args.targets, depth=args.depth,
                                tests_only=args.tests_only,
                                exact_only=args.exact_only,
                                include_possible=args.include_possible,
                                runtime_only=args.runtime_only,
                                include_implicit_package=not args.no_implicit_package,
                                explain=args.explain, package=args.package,
                                max_results=args.max_results)
        degraded = index.degraded
    finally:
        index.close()
    if result["ambiguous"]:
        sys.stderr.write("py-codegraph: W_AMBIGUOUS_NAME: multiple targets\n")
    payload = {"ok": True, "targets": result["targets"], "tests": result["tests"],
               "sources": result["sources"], "possible": result["possible"],
               "truncated": result["truncated"], "ambiguous": result["ambiguous"]}
    if args.json:
        emit(format_json(payload))
    elif not args.quiet:
        emit(affected_text(result))
    if args.require_dependents and not (result["tests"] or result["sources"]):
        return 1
    if args.strict:
        # A degraded resolve (refs beyond the resolution limit) or a truncated
        # result must not look like a clean "nothing is affected" answer
        # (audit P-5 / PC-02).
        if degraded:
            sys.stderr.write("py-codegraph: W_RESOLVE_DEGRADED: impact set may be incomplete\n")
            return 1
        if result["truncated"]:
            return 1
    return 0


def _cmd_status(args) -> int:
    """Report freshness, invariants and cycles."""
    root, path = _root_and_db(args)
    report = status_report(root=root, db_path=path, strict=args.strict,
                           deep=args.deep, repair=args.repair,
                           vacuum=args.vacuum, orphans=args.orphans,
                           strict_parse=args.strict_parse)
    if args.json:
        emit(format_json(dict(report, command="status")))
    elif not args.quiet:
        emit(status_text(report, show_orphans=args.orphans))
    errors = [item for item in report["problems"] if item["severity"] == "error"]
    if args.strict and errors:
        return 1
    return 0


def _cmd_mcp(args) -> int:
    """Start the stdio MCP server."""
    from .mcp import serve
    root, path = _root_and_db(args)
    return serve(root, path, framing=args.framing,
                 log_level=getattr(args, "log_level", "info"),
                 verbose=getattr(args, "verbose", False))


def _require_db(path: str) -> None:
    """Raise E_DB_MISSING when the index file is absent."""
    if not os.path.exists(path):
        raise DBMissing("index not found: %s (run init)" % path)
    _ = db.SCHEMA_VERSION
    _ = __version__
