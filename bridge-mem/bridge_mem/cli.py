"""CLI — 8개 서브커맨드 + version(§10)."""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any, Sequence

from . import __version__
from .constants import (DEFAULT_CANDIDATES, DEFAULT_CHAIN_DEPTH, DEFAULT_DB,
                        DEFAULT_LIMIT, DEFAULT_MAX_CHARS, DEFAULT_MAX_RULES,
                        DEFAULT_RAW_CHARS, DEFAULT_RAW_SLOTS, DEFAULT_RRF_K,
                        DEFAULT_TZ, DEFAULT_VECTOR_SCAN_LIMIT, DEFAULT_WINDOW,
                        MAX_CHAIN_DEPTH, MAX_DETAIL_CHARS, MAX_MAX_CHARS,
                        MAX_MAX_RULES, MAX_RAW_CHARS, MAX_RRF_K, MAX_WINDOW,
                        MIN_MAX_CHARS)
from .doctor import run_doctor
from .errors import (BridgeMemError, EXIT_INTERRUPTED, EXIT_OK, EXIT_SELFTEST,
                     InternalError, UsageError)
from .fts import TOKENIZERS
from .ids import is_ulid
from .inputio import read_text_file
from .jsonio import dumps, loads_strict
from .memory import Memory
from .render import DEFAULT_PREAMBLE
from .models import NoteInput, SearchResult, Warning
from .selftest import selftest_summary
from .store import init_db
from .text import normalize_line_separators, scrub_controls
from .timeutil import (default_zone_fallback, format_ts, parse_ts, zone_for)
from .vector import parse_vector

_KIND3 = {"observation": "obs", "rule": "rule", "decision": "dec"}

_ALLOWED_JSON_KEYS = {"summary", "detail", "kind", "session_id", "ts", "source_ref",
                      "vector", "rule_source", "rule_topic"}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse 기본 exit 2를 exit 1로
        raise UsageError(message=message, code="BM-U001",
                         hint=self.format_usage().strip())


def _globals(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--db", default=default, help="SQLite file path")
    parser.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS if suppress else False,
                        help="emit one JSON line")
    parser.add_argument("--tz", default=argparse.SUPPRESS if suppress else DEFAULT_TZ,
                        help="IANA timezone for display (default Asia/Seoul)")
    parser.add_argument("--quiet", action="store_true",
                        default=argparse.SUPPRESS if suppress else False,
                        help="suppress warnings on stderr")
    parser.add_argument("--verbose", action="store_true",
                        default=argparse.SUPPRESS if suppress else False,
                        help="diagnostics on stderr")
    parser.add_argument("--timing", action="store_true",
                        default=argparse.SUPPRESS if suppress else False,
                        help="add measured timing to JSON output")
    parser.add_argument("--immutable", action="store_true",
                        default=argparse.SUPPRESS if suppress else False,
                        help=("open a read-only snapshot (read-only media); recent commits "
                              "in -wal may be invisible"))
    parser.add_argument("--version", action="version",
                        version=f"bridge-mem {__version__}")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="bridge-mem", allow_abbrev=False,
                     description="Minimal agent memory: chained notes, BM25+cosine RRF")
    _globals(parser)
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)

    p_init = sub.add_parser("init", parents=[_parent()], allow_abbrev=False)
    p_init.add_argument("--fts-tokenizer", choices=list(TOKENIZERS), default=None)
    p_init.add_argument("--embedding-dim", type=int, default=None)
    p_init.add_argument("--no-fts", action="store_true")
    p_init.add_argument("--testing-clock", action="store_true")
    p_init.add_argument("--reset", action="store_true")
    p_init.add_argument("--yes", action="store_true")

    p_add = sub.add_parser("add", parents=[_parent()], allow_abbrev=False)
    p_add.add_argument("--summary", default=None)
    p_add.add_argument("--from-json", default=None, dest="from_json")
    p_add.add_argument("--detail", default=None)
    p_add.add_argument("--detail-file", default=None, dest="detail_file")
    p_add.add_argument("--kind", default="observation")
    p_add.add_argument("--session", default=None)
    p_add.add_argument("--ts", default=None)
    p_add.add_argument("--source-ref", default=None, dest="source_ref")
    p_add.add_argument("--vector", default=None)
    p_add.add_argument("--id", default=None, dest="note_id")
    p_add.add_argument("--expect-tail", default=None, dest="expect_tail")
    p_add.add_argument("--dedupe", action="store_true")
    p_add.add_argument("--redact", action="store_true")
    p_add.add_argument("--rule-source", choices=["user", "imported"], default="user",
                       dest="rule_source")
    p_add.add_argument("--rule-topic", default=None, dest="rule_topic")
    p_add.add_argument("--atomic", action="store_true")
    p_add.add_argument("--continue-on-error", action="store_true",
                       dest="continue_on_error")

    p_chain = sub.add_parser("chain", parents=[_parent()], allow_abbrev=False)
    p_chain.add_argument("id", nargs="?", default=None)
    p_chain.add_argument("--tail", action="store_true")
    p_chain.add_argument("--before", type=int, default=None)
    p_chain.add_argument("--after", type=int, default=0)
    p_chain.add_argument("--format", choices=["table", "json", "prompt"], default="table")

    p_search = sub.add_parser("search", parents=[_parent()], allow_abbrev=False)
    p_search.add_argument("query", nargs="?", default=None)
    p_search.add_argument("--vector", default=None)
    p_search.add_argument("--limit", type=int, default=None)
    p_search.add_argument("--candidates", type=int, default=None)
    p_search.add_argument("--rrf-k", type=int, default=None, dest="rrf_k")
    p_search.add_argument("--chain-depth", type=int, default=None, dest="chain_depth")
    p_search.add_argument("--max-chars", type=int, default=None, dest="max_chars")
    p_search.add_argument("--max-tokens", type=int, default=None, dest="max_tokens")
    p_search.add_argument("--raw-slots", type=int, default=None, dest="raw_slots")
    p_search.add_argument("--raw-chars", type=int, default=None, dest="raw_chars")
    p_search.add_argument("--max-rules", type=int, default=None, dest="max_rules")
    p_search.add_argument("--no-rules", action="store_true", dest="no_rules")
    p_search.add_argument("--order", choices=["desc", "asc"], default="desc")
    p_search.add_argument("--kind", default=None, dest="kind")
    p_search.add_argument("--session", default=None)
    p_search.add_argument("--since", default=None)
    p_search.add_argument("--until", default=None)
    p_search.add_argument("--vector-scan-limit", type=int, default=None,
                          dest="vector_scan_limit")
    p_search.add_argument("--no-render", action="store_true", dest="no_render")
    p_search.add_argument("--no-preamble", action="store_true", dest="no_preamble")
    p_search.add_argument("--no-source", action="store_true", dest="no_source")

    p_render = sub.add_parser("render", parents=[_parent()], allow_abbrev=False)
    p_render.add_argument("id", nargs="?", default=None)
    p_render.add_argument("--ids", default=None)
    p_render.add_argument("--before", type=int, default=0)
    p_render.add_argument("--after", type=int, default=0)
    p_render.add_argument("--max-chars", type=int, default=None, dest="max_chars")
    p_render.add_argument("--max-tokens", type=int, default=None, dest="max_tokens")
    p_render.add_argument("--raw-chars", type=int, default=None, dest="raw_chars")
    p_render.add_argument("--max-rules", type=int, default=None, dest="max_rules")
    p_render.add_argument("--no-rules", action="store_true", dest="no_rules")
    p_render.add_argument("--no-preamble", action="store_true", dest="no_preamble")
    p_render.add_argument("--no-source", action="store_true", dest="no_source")
    p_render.add_argument("--order", choices=["desc", "asc"], default="desc")

    sub.add_parser("stats", parents=[_parent()], allow_abbrev=False)

    p_doctor = sub.add_parser("doctor", parents=[_parent()], allow_abbrev=False)
    p_doctor.add_argument("--fix", action="store_true")
    p_doctor.add_argument("--deep", action="store_true")

    sub.add_parser("selftest", parents=[_parent()], allow_abbrev=False)

    sub.add_parser("version", parents=[_parent()], allow_abbrev=False)
    return parser


def _parent() -> argparse.ArgumentParser:
    parent = _Parser(add_help=False, allow_abbrev=False)
    _globals(parent, suppress=True)
    return parent


def _reconfigure() -> None:
    # M-8: Windows에서 기본 newline=None은 `\n`을 `\r\n`으로 번역한다.
    # stdout/stderr는 계약상 `\n` 1개여야 하므로 newline을 고정한다.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, ValueError, OSError):
            pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass


def _db_path(args: argparse.Namespace) -> str:
    raw = getattr(args, "db", None) or os.environ.get("BRIDGE_MEM_DB") or DEFAULT_DB
    return os.path.abspath(os.path.expanduser(raw))


def _tz(args: argparse.Namespace):
    name = getattr(args, "tz", None) or DEFAULT_TZ
    zone, message = zone_for(name)
    # M-7: 기본 시간대(Asia/Seoul)의 고정 오프셋 폴백은 정상 동작이다 — 경고하지 않는다.
    if message and not getattr(args, "quiet", False) and not default_zone_fallback(name, message):
        sys.stderr.write(f"bridge-mem: BM-W117: {message}\n")
    return zone


def _warnings(items: Sequence[Warning], args: argparse.Namespace) -> None:
    if getattr(args, "quiet", False):
        return
    for item in items:
        sys.stderr.write(f"bridge-mem: {item.code}: {item.message}\n")


def _out(text: str) -> None:
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(dumps(payload) + "\n")


def _error(exc: BridgeMemError, *, json_mode: bool, args: argparse.Namespace | None) -> int:
    if json_mode:
        _emit({"ok": False, "error": exc.to_dict()})
    else:
        sys.stderr.write(f"bridge-mem: {exc.code}: {exc.message}\n")
        if exc.hint:
            sys.stderr.write(f"  hint: {exc.hint}\n")
    return exc.exit_code


def _read_stdin() -> str:
    data = sys.stdin.read()
    if not data or not data.strip():
        raise UsageError(message="stdin is empty or not a pipe", code="BM-U012")
    return data


def _check_range(value: int | None, low: int, high: int, name: str) -> int | None:
    if value is None:
        return None
    if not low <= int(value) <= high:
        raise UsageError(message=f"{name} must be {low}..{high}", code="BM-U009")
    return int(value)


def _budget(mode: str, args: argparse.Namespace) -> int:
    max_chars = _check_range(getattr(args, "max_chars", None), MIN_MAX_CHARS,
                             MAX_MAX_CHARS, "--max-chars")
    budget = max_chars if max_chars is not None else DEFAULT_MAX_CHARS
    tokens = _check_range(getattr(args, "max_tokens", None), 1, 200000, "--max-tokens")
    if tokens is not None:
        raw_chars = tokens * 3
        clamped = min(max(raw_chars, MIN_MAX_CHARS), MAX_MAX_CHARS)
        if clamped != raw_chars and not getattr(args, "quiet", False):
            sys.stderr.write(
                f"bridge-mem: BM-W118: --max-tokens {tokens} clamped to {clamped} chars\n")
        budget = min(budget, clamped) if max_chars is not None else clamped
    return int(budget)


def _stdio_sources(args: argparse.Namespace) -> int:
    count = 0
    count += 1 if getattr(args, "summary", None) == "-" else 0
    count += 1 if getattr(args, "vector", None) == "-" else 0
    count += 1 if getattr(args, "from_json", None) == "-" else 0
    return count


# --------------------------------------------------------------------- 명령
def _cmd_init(args: argparse.Namespace) -> int:
    if args.reset and not args.yes:
        raise UsageError(message="--reset requires --yes", code="BM-U010")
    if getattr(args, "immutable", False):
        raise UsageError(message="init writes a database; --immutable is for read-only commands",
                         code="BM-U002")
    if args.embedding_dim is not None and not 1 <= args.embedding_dim <= 8192:
        raise UsageError(message="--embedding-dim must be 1..8192", code="BM-U003")
    path = _db_path(args)
    result = init_db(path, tokenizer=args.fts_tokenizer, allow_no_fts=args.no_fts,
                     embedding_dim=args.embedding_dim,
                     testing_clock=args.testing_clock, reset=args.reset,
                     clock=None)
    if getattr(args, "json", False):
        _emit({"ok": True, "path": result.path, "created": result.created,
               "reason": result.reason, "schema_version": result.schema_version,
               "fingerprint": result.fingerprint, "fts_enabled": result.fts_enabled,
               "tokenizer": result.tokenizer, "backup_path": result.backup_path})
    else:
        state = "created" if result.created else "already initialized"
        extra = " fts=off" if not result.fts_enabled else f" tokenizer={result.tokenizer}"
        _out(f"{state} {result.path}{extra}")
        if result.backup_path:
            _out(f"backup {result.backup_path}")
    return EXIT_OK


def _load_json_inputs(text: str, *, tz) -> list[NoteInput]:
    notes: list[NoteInput] = []
    stripped = text.strip()
    if not stripped:
        raise UsageError(message="batch input is empty", code="BM-U008")
    objects: list[Any] = []
    try:
        parsed = loads_strict(stripped)
        objects = parsed if isinstance(parsed, list) else [parsed]
    except ValueError:
        for line_number, line in enumerate(stripped.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                objects.append(loads_strict(line))
            except ValueError as exc:
                raise UsageError(message=f"invalid JSON on line {line_number}",
                                 code="BM-U008") from exc
    if not objects:
        raise UsageError(message="batch input is empty", code="BM-U008")
    for obj in objects:
        if not isinstance(obj, dict):
            raise UsageError(message="each batch line must be an object", code="BM-U008")
        unknown = set(obj) - _ALLOWED_JSON_KEYS
        if unknown:
            raise UsageError(message="unknown keys: " + ", ".join(sorted(unknown)),
                             code="BM-U008")
        if "summary" not in obj:
            raise UsageError(message="batch line is missing 'summary'", code="BM-U008")
        payload = dict(obj)
        if isinstance(payload.get("ts"), str):
            # M-4: 배치의 오프셋 없는 ts도 단건 `--ts`와 같은 --tz로 해석한다.
            payload["ts"] = parse_ts(payload["ts"], tz=tz, now_ms=int(time.time() * 1000))
        notes.append(NoteInput(**payload))
    return notes


def _build_note(args: argparse.Namespace, tz) -> NoteInput:
    if args.detail is not None and args.detail_file is not None:
        raise UsageError(message="--detail and --detail-file are exclusive", code="BM-U002")
    detail = args.detail
    if args.detail_file:
        content = read_text_file(args.detail_file,
                                 max_bytes=MAX_DETAIL_CHARS * 4 + 4,
                                 kind="detail")
        if len(content) > MAX_DETAIL_CHARS + 1:
            raise UsageError(message="detail is too long", code="BM-E106")
        detail = content
    summary = args.summary
    if summary == "-":
        summary = _read_stdin()
    if summary is None:
        raise UsageError(message="--summary is required", code="BM-U001")
    vector = parse_vector(args.vector) if args.vector else None
    ts = None
    if args.ts:
        ts = parse_ts(args.ts, tz=tz, now_ms=int(time.time() * 1000))
    return NoteInput(summary=summary, detail=detail, kind=args.kind,
                     session_id=args.session, ts=ts, source_ref=args.source_ref,
                     vector=vector, rule_source=args.rule_source,
                     rule_topic=args.rule_topic)


def _cmd_add(args: argparse.Namespace) -> int:
    if _stdio_sources(args) > 1:
        raise UsageError(message="only one stdin source per request", code="BM-U011")
    if args.summary is None and args.from_json is None:
        raise UsageError(message="--summary or --from-json is required", code="BM-U001")
    if args.summary is not None and args.from_json is not None:
        raise UsageError(message="--summary and --from-json are exclusive", code="BM-U002")
    if args.atomic and args.continue_on_error:
        raise UsageError(message="--atomic and --continue-on-error are exclusive",
                         code="BM-U002")
    if getattr(args, "immutable", False):
        raise UsageError(message="add writes; --immutable is for read-only commands",
                         code="BM-U002")
    tz = _tz(args)
    path = _db_path(args)
    immutable = bool(getattr(args, "immutable", False))
    with Memory(path, tz=tz, immutable=immutable) as mem:
        if args.from_json is not None:
            text = _read_stdin() if args.from_json == "-" else read_text_file(args.from_json)
            notes = _load_json_inputs(text, tz=tz)
            result = mem.add_batch(notes, atomic=not args.continue_on_error,
                                   dedupe=args.dedupe,
                                   continue_on_error=args.continue_on_error,
                                   redact=args.redact)
            warnings = [w for added in result.added for w in added.warnings]
            _warnings(warnings, args)
            if getattr(args, "json", False):
                _emit({"ok": not result.errors,
                       "added": [{"id": a.id, "created": a.created, "kind": a.kind,
                                  "prev_id": a.prev_id, "chain_len": a.chain_len,
                                  "dedupe_hit": a.dedupe_hit}
                                 for a in result.added],
                       "errors": list(result.errors), "committed": result.committed})
            else:
                _out(f"added {len(result.added)} notes committed={result.committed}")
                for error in result.errors:
                    sys.stderr.write(f"bridge-mem: line {error['line']}: "
                                     f"{error['code']}: {error['message']}\n")
            return EXIT_OK if (result.added or not result.errors) else 1
        note = _build_note(args, tz)
        prev_id = None
        expect_empty = args.expect_tail == "none"
        if args.expect_tail not in (None, "none"):
            prev_id = args.expect_tail
        if prev_id is not None and not is_ulid(prev_id):
            prev_id = mem.resolve_id(prev_id)
        add_result = mem.add(note, note_id=args.note_id, dedupe=args.dedupe,
                             redact=args.redact, prev_id=prev_id,
                             expect_empty=expect_empty)
        _warnings(add_result.warnings, args)
        if getattr(args, "json", False):
            _emit({"ok": True, "id": add_result.id, "created": add_result.created,
                   "kind": add_result.kind, "prev_id": add_result.prev_id,
                   "content_hash": add_result.content_hash,
                   "chain_len": add_result.chain_len,
                   "dedupe_hit": add_result.dedupe_hit,
                   "rule_source": note.rule_source,
                   "warnings": [{"code": w.code, "message": w.message}
                                for w in add_result.warnings]})
        else:
            _out(f"added {add_result.id} kind={add_result.kind} "
                 f"prev={add_result.prev_id or 'none'} chars={len(note.summary)}")
    return EXIT_OK


def _chain_entries(window, tz) -> list[dict[str, Any]]:
    out = []
    for entry in window.entries:
        out.append({"id": entry.note.id, "distance": entry.distance,
                    "ts": entry.note.ts,
                    "ts_iso": format_ts(entry.note.ts, tz),
                    "kind": entry.note.kind, "session_id": entry.note.session_id,
                    "summary": entry.note.summary,
                    "source_ref": entry.note.source_ref,
                    "has_detail": entry.note.detail is not None})
    return out


def _display_summary(text: str) -> str:
    """터미널 출력용 한 줄 요약 — 제어문자·유니코드 줄 구분자를 정리한다(L-7)."""
    normalized = normalize_line_separators(scrub_controls(text))
    return " / ".join(part.strip() for part in normalized.split("\n") if part.strip())


def _cmd_chain(args: argparse.Namespace) -> int:
    tz = _tz(args)
    if args.tail and args.id:
        raise UsageError(message="ID and --tail are exclusive", code="BM-U002")
    before = _check_range(args.before, 0, MAX_WINDOW, "--before")
    after = _check_range(args.after, 0, MAX_WINDOW, "--after")
    before = DEFAULT_WINDOW if before is None else before
    with Memory(_db_path(args), tz=tz,
                immutable=bool(getattr(args, "immutable", False))) as mem:
        if args.tail:
            tails = mem.tail(count=1)
            if not tails:
                _warnings(mem.integrity_warnings(), args)
                if getattr(args, "json", False):
                    _emit({"ok": True, "center": None, "before": [], "after": [],
                           "entries": []})
                else:
                    _out("empty chain")
                return EXIT_OK
            note_id = tails[-1].id
        else:
            if not args.id:
                raise UsageError(message="ID or --tail is required", code="BM-U001")
            note_id = mem.resolve_id(args.id)
        _warnings(mem.integrity_warnings(), args)
        window = mem.chain(note_id, before=before, after=after)
        if args.format == "json" or getattr(args, "json", False):
            entries = _chain_entries(window, tz)
            _emit({"ok": True, "center": window.center.id,
                   "before": [note.id for note in window.before],
                   "after": [note.id for note in window.after],
                   "entries": entries})
        elif args.format == "prompt":
            lines = []
            for index, entry in enumerate(window.entries, start=1):
                note = entry.note
                session = f" s:{note.session_id}" if note.session_id else ""
                summary = _display_summary(note.summary)
                lines.append(f"[{index}] {format_ts(note.ts, tz)} "
                             f"{_KIND3.get(note.kind, note.kind[:3])}{session}: {summary}")
            _out("\n".join(lines))
        else:
            lines = []
            for entry in window.entries:
                note = entry.note
                raw = " detail" if note.detail else ""
                lines.append(f"{entry.distance:+d}  {format_ts(note.ts, tz)}  "
                             f"{_KIND3.get(note.kind, note.kind[:3]):3s}  "
                             f"{note.id}  {_display_summary(note.summary)}{raw}")
            _out("\n".join(lines))
    return EXIT_OK


def _search_kwargs(args: argparse.Namespace, tz, *, now_ms: int | None = None) -> dict[str, Any]:
    kinds = None
    if args.kind:
        kinds = [part.strip() for part in args.kind.split(",") if part.strip()]
    limit = _check_range(args.limit, 1, 100, "--limit")
    candidates = _check_range(args.candidates, 1, 1000, "--candidates")
    rrf_k = _check_range(args.rrf_k, 1, MAX_RRF_K, "--rrf-k")
    depth = _check_range(args.chain_depth, 0, MAX_CHAIN_DEPTH, "--chain-depth")
    raw_slots = _check_range(args.raw_slots, 0, 100, "--raw-slots")
    raw_chars = _check_range(args.raw_chars, 0, MAX_RAW_CHARS, "--raw-chars")
    max_rules = _check_range(args.max_rules, 0, MAX_MAX_RULES, "--max-rules")
    scan_limit = _check_range(args.vector_scan_limit, 1, 1_000_000,
                              "--vector-scan-limit")
    effective_limit = limit if limit is not None else DEFAULT_LIMIT
    effective_candidates = candidates if candidates is not None else DEFAULT_CANDIDATES
    effective_slots = raw_slots if raw_slots is not None else DEFAULT_RAW_SLOTS
    effective_slots = min(effective_slots, effective_limit)
    if candidates is not None and candidates < effective_limit:
        raise UsageError(message="--candidates must be >= --limit", code="BM-U009")
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    kwargs: dict[str, Any] = {
        "limit": effective_limit,
        "candidates": max(effective_candidates, effective_limit),
        "rrf_k": rrf_k if rrf_k is not None else DEFAULT_RRF_K,
        "chain_depth": depth if depth is not None else DEFAULT_CHAIN_DEPTH,
        "max_chars": _budget("search", args),
        "order": args.order,
        "raw_slots": effective_slots,
        "raw_chars": raw_chars if raw_chars is not None else DEFAULT_RAW_CHARS,
        "max_rules": max_rules if max_rules is not None else DEFAULT_MAX_RULES,
        "include_rules": not args.no_rules,
        "vector_scan_limit": scan_limit if scan_limit is not None else DEFAULT_VECTOR_SCAN_LIMIT,
        # M-5: --no-source는 Source 줄만 끄고 selected/context 구분은 유지한다.
        "show_source": not args.no_source,
    }
    if kinds:
        kwargs["kinds"] = kinds
    if args.session:
        kwargs["session"] = args.session
    if args.since:
        kwargs["since_ms"] = parse_ts(args.since, tz=tz, now_ms=now)
    if args.until:
        kwargs["until_ms"] = parse_ts(args.until, tz=tz, now_ms=now)
    return kwargs


def _render_dict(result) -> dict[str, Any]:
    return {
        "text": result.text, "chars": result.chars, "est_tokens": result.est_tokens,
        "budget_chars": result.budget_chars, "order": result.order,
        "blocks": [{"note_id": block.note_id, "role": block.role,
                    "raw": block.raw, "chars": block.chars}
                   for block in result.blocks],
        "pinned": list(result.pinned), "pinned_imported": list(result.pinned_imported),
        "selected": list(result.selected), "context": list(result.context),
        "over_budget": result.over_budget,
        "over_budget_rules": result.over_budget_rules,
        "over_budget_reason": result.over_budget_reason,
        "truncated_rules": list(result.truncated_rules),
        "truncated_details": list(result.truncated_details),
        "warnings": [{"code": w.code, "message": w.message} for w in result.warnings],
    }


def _search_dict(result: SearchResult) -> dict[str, Any]:
    return {
        "ok": True, "query": result.query, "terms": list(result.terms),
        "order": result.order,
        "channels": {"bm25": result.channels.bm25,
                     "cosine": result.channels.cosine,
                     "like": result.channels.like,
                     "candidates": result.channels.candidates,
                     "scanned_vectors": result.channels.scanned_vectors,
                     "like_terms": list(result.channels.like_terms)},
        "ranked": [{"id": item.note.id, "rrf": item.rrf,
                    "channel_ranks": item.channel_ranks,
                    "channel_scores": item.channel_scores,
                    "ts": item.note.ts, "kind": item.note.kind,
                    "session_id": item.note.session_id,
                    "summary": item.note.summary}
                   for item in result.ranked],
        "selected": list(result.selected), "context": list(result.context),
        "pinned": [{"id": rule.note.id, "duplicates": rule.duplicates}
                   for rule in result.pinned],
        "pinned_imported": [{"id": rule.note.id, "duplicates": rule.duplicates}
                            for rule in result.pinned_imported],
        "render": None if result.render is None else _render_dict(result.render),
        "warnings": [{"code": w.code, "message": w.message} for w in result.warnings],
    }


def _cmd_search(args: argparse.Namespace) -> int:
    if not args.query:
        raise UsageError(message="QUERY is required", code="BM-U001")
    if _stdio_sources(args) > 1:
        raise UsageError(message="only one stdin source per request", code="BM-U011")
    started = time.perf_counter()
    tz = _tz(args)
    vector = parse_vector(args.vector) if args.vector else None
    kwargs = _search_kwargs(args, tz)
    preamble = None if args.no_preamble else DEFAULT_PREAMBLE
    with Memory(_db_path(args), tz=tz,
                immutable=bool(getattr(args, "immutable", False))) as mem:
        result = mem.search(args.query, vector=vector, preamble=preamble, **kwargs)
        _warnings(result.warnings, args)
        if getattr(args, "json", False):
            payload = _search_dict(result)
            if args.no_render:
                payload["render"] = None
            if getattr(args, "timing", False):
                payload["timing"] = {"ms": round((time.perf_counter() - started) * 1000, 3)}
            _emit(payload)
        else:
            if result.render is not None and not args.no_render:
                sys.stdout.write(result.render.text)
            else:
                _out(f"{len(result.ranked)} hits")
    return EXIT_OK


def _cmd_render(args: argparse.Namespace) -> int:
    if args.id and args.ids:
        raise UsageError(message="ID and --ids are exclusive", code="BM-U002")
    if not args.id and not args.ids:
        raise UsageError(message="ID or --ids is required", code="BM-U001")
    started = time.perf_counter()
    tz = _tz(args)
    ids = [part.strip() for part in args.ids.split(",") if part.strip()] if args.ids else [args.id]
    if len(ids) > 100:
        raise UsageError(message="at most 100 ids", code="BM-U009")
    before = _check_range(args.before, 0, MAX_WINDOW, "--before")
    after = _check_range(args.after, 0, MAX_WINDOW, "--after")
    max_rules = _check_range(args.max_rules, 0, MAX_MAX_RULES, "--max-rules")
    preamble = None if args.no_preamble else DEFAULT_PREAMBLE
    kwargs: dict[str, Any] = {
        "max_chars": _budget("render", args),
        "order": args.order, "preamble": preamble,
        "show_source": not args.no_source,
        "max_rules": max_rules if max_rules is not None else DEFAULT_MAX_RULES,
        "include_rules": not args.no_rules,
    }
    if args.raw_chars is not None:
        kwargs["raw_chars"] = _check_range(args.raw_chars, 0, MAX_RAW_CHARS, "--raw-chars")
    with Memory(_db_path(args), tz=tz,
                immutable=bool(getattr(args, "immutable", False))) as mem:
        result = mem.render(ids, before=before or 0, after=after or 0, **kwargs)
        _warnings(result.warnings, args)
        text = result.text
        if getattr(args, "json", False):
            payload: dict[str, Any] = {"ok": True, "render": _render_dict(result)}
            if getattr(args, "timing", False):
                payload["timing"] = {"ms": round((time.perf_counter() - started) * 1000, 3)}
            _emit(payload)
        else:
            sys.stdout.write(text)
    return EXIT_OK


def _cmd_stats(args: argparse.Namespace) -> int:
    tz = _tz(args)
    with Memory(_db_path(args), tz=tz,
                immutable=bool(getattr(args, "immutable", False))) as mem:
        report = mem.stats()
        _warnings(report.warnings, args)
        if getattr(args, "json", False):
            _emit({"ok": True, "db": report.db, "bytes": report.bytes,
                   "bytes_wal": report.bytes_wal,
                   "schema_version": report.schema_version, "fts": report.fts,
                   "tokenizer": report.tokenizer, "notes": report.notes,
                   "kinds": report.kinds, "sessions": report.sessions,
                   "first_ts": report.first_ts, "last_ts": report.last_ts,
                   "chains": report.chains, "vectors": report.vectors,
                   "text": report.text, "duplicates": report.duplicates,
                   "warnings": [{"code": w.code, "message": w.message}
                                for w in report.warnings]})
        else:
            kinds = report.kinds
            lines = [
                f"db         {report.db}  ({report.bytes // 1024} KiB, "
                f"wal {report.bytes_wal // 1024} KiB)",
                f"schema     {report.schema_version}  fts={'on' if report.fts else 'off'}"
                f"  tokenizer={report.tokenizer}",
                f"notes      {report.notes}  obs={kinds.get('observation', 0)} "
                f"rule={kinds.get('rule', 0)} dec={kinds.get('decision', 0)}"
                f"  sessions={report.sessions}",
                f"chain      heads={report.chains['heads']}  "
                f"longest={report.chains['longest']}",
                f"vectors    {report.vectors['notes']} "
                f"({int(report.vectors['coverage'] * 100)}%) "
                f"dim={report.vectors['dim']}",
                f"text       avg summary={report.text['avg_summary_chars']}자 "
                f"with detail={report.text['with_detail']}",
            ]
            _out("\n".join(lines))
    return EXIT_OK


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(_db_path(args), fix=args.fix, deep=args.deep)
    _warnings(report.warnings, args)
    if getattr(args, "json", False):
        _emit({"ok": report.ok, "failed": report.failed, "warned": report.warned,
               "fixed": report.fixed,
               "checks": [{"id": check.id, "title": check.title,
                           "severity": check.severity, "detail": check.detail,
                           "fixable": check.fixable} for check in report.checks],
               "warnings": [{"code": w.code, "message": w.message}
                            for w in report.warnings]})
    else:
        for check in report.checks:
            _out(f"{check.id} {check.severity:5s} {check.title}: {check.detail}")
        _out(f"failed={report.failed} warned={report.warned} fixed={report.fixed}")
    return EXIT_OK if report.ok else 6


def _cmd_selftest(args: argparse.Namespace) -> int:
    passed, failed, cases = selftest_summary()
    if getattr(args, "json", False):
        _emit({"ok": failed == 0, "passed": passed, "failed": failed, "skipped": 0,
               "cases": [{"id": case.id, "title": case.title,
                          "status": case.status, "ms": case.ms} for case in cases]})
    else:
        for case in cases:
            _out(f"{case.id} {case.status} {case.ms}ms {case.title}"
                 + (f" — {case.detail}" if getattr(args, "verbose", False)
                    or case.status != "pass" else ""))
        _out(f"passed={passed} failed={failed}")
    return EXIT_OK if failed == 0 else EXIT_SELFTEST


def _cmd_version(args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        _emit({"ok": True, "version": __version__})
    else:
        _out(f"bridge-mem {__version__}")
    return EXIT_OK


_COMMANDS = {
    "init": _cmd_init,
    "add": _cmd_add,
    "chain": _cmd_chain,
    "search": _cmd_search,
    "render": _cmd_render,
    "stats": _cmd_stats,
    "doctor": _cmd_doctor,
    "selftest": _cmd_selftest,
    "version": _cmd_version,
}


def main(argv: Sequence[str] | None = None) -> int:
    _reconfigure()
    argv = list(sys.argv[1:] if argv is None else argv)
    argv_json = "--json" in argv
    parser: argparse.ArgumentParser | None = None
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
    except UsageError as exc:
        return _error(exc, json_mode=argv_json, args=None)
    except SystemExit:
        raise
    json_mode = argv_json or bool(getattr(args, "json", False))
    try:
        if not getattr(args, "command", None):
            raise UsageError(message="a command is required", code="BM-U001",
                             hint=(parser.format_usage().strip() if parser else None))
        handler = _COMMANDS[args.command]
        return handler(args)
    except BrokenPipeError:
        # m-14: 파이프 소비자가 먼저 닫아도 "내부 오류"가 되지 않는다.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return EXIT_OK
    except BridgeMemError as exc:
        return _error(exc, json_mode=json_mode, args=args)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except SystemExit:
        raise
    except Exception as exc:  # traceback은 절대 내지 않는다
        return _error(InternalError(message=f"{type(exc).__name__}: {exc}",
                                    code="BM-X001"),
                      json_mode=json_mode, args=args)
