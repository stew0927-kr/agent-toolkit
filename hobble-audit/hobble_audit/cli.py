"""CLI (§11): argparse·9명령+version·오류→종료 코드.

`sys.argv`/`sys.stdin`/`sys.stdout`을 만지는 유일한 모듈이다.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import doctor as doctor_mod
from . import eval_cmp, gate as gate_mod, ledger, paths, report, scanner
from . import selftest as selftest_mod
from . import trace as trace_mod
from .errors import (
    EXIT_BLOCK, EXIT_OK, EXIT_SIGINT, EXIT_USAGE, EXIT_WARN, HobbleError,
    InputError, InternalError, LedgerError, StoreError, UsageError,
    ValidationError,
)
from .models import (
    DEFAULT_MAX_DEPTH, DEFAULT_MAX_FILE_BYTES, DEFAULT_MAX_FILES,
    DEFAULT_MAX_LINE_CHARS, ENV_ACTOR, ENV_DB, ENV_RULES, MAX_MAX_DEPTH,
    MAX_MAX_FILE_BYTES, MAX_MAX_FILES, MAX_MAX_LINE_CHARS, MAX_PATH_CHARS,
    MAX_WINDOW, TOOL_VERSION,
    Action, Decision, EvalVerdict, Finding, FileKind, GateResult, Policy,
    ScanStats, Verdict, iso_utc, sanitize_preview, utc_now,
)
from .rules import KNOWN_RULES, load_rules

CLI_SCHEMA = "hobble-cli/1"
SCAN_SCHEMA = "hobble-scan/1"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message, hint="--help를 확인하세요")


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--db", default=default, metavar="PATH",
                        help="원장 경로(기본 <root>/.hobble/ledger.db)")
    parser.add_argument("--root", default=default, metavar="PATH",
                        help="하네스 표면 루트")
    parser.add_argument("--rules", default=default, metavar="PATH",
                        help="규칙 팩 경로")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="hobble-audit", allow_abbrev=False,
                     description="하네스 구조 감사: 정적 후보 + 트레이스 증거 + "
                                 "결정 원장 + eval 게이트")
    parser.add_argument("--db", default=None, metavar="PATH")
    parser.add_argument("--root", default=None, metavar="PATH")
    parser.add_argument("--rules", default=None, metavar="PATH")
    parser.add_argument("--json", action="store_true", help="기계 판독 JSON 출력")
    parser.add_argument("--quiet", action="store_true", help="경고 출력 억제")
    parser.add_argument("--verbose", action="store_true", help="상세 출력")
    parser.add_argument("--version", action="store_true", help="버전 출력")
    parser.add_argument("--allow-root-mismatch", action="store_true",
                        help="읽기 전용 명령에서 원장 루트 불일치 허용")
    parser.add_argument("--no-previews", action="store_true",
                        help="리포트/JSON에서 preview를 빼고 snippet_hash만 남긴다")
    parser.add_argument("--allow-fenced-text", action="store_true",
                        help="텍스트 규칙이 펜스 블록을 스캔하게 한다")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="원장 생성/검증", allow_abbrev=False)
    _add_common(p, suppress=True)

    p = sub.add_parser("scan", help="하네스 표면 스캔", allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("--scope", action="append", default=None, metavar="PATH")
    p.add_argument("--include", action="append", default=None, metavar="GLOB")
    p.add_argument("--target-model", default=None, metavar="NAME")
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--out", default=None, metavar="PATH")
    p.add_argument("--init", action="store_true", dest="auto_init")
    p.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    p.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES)
    p.add_argument("--max-depth", type=int, default=DEFAULT_MAX_DEPTH)
    p.add_argument("--max-line-chars", type=int, default=DEFAULT_MAX_LINE_CHARS)
    p.add_argument("--follow-symlinks", action="store_true")
    p.add_argument("--allow-cp949", action="store_true")
    p.add_argument("--include-tests", action="store_true")
    p.add_argument("--show-guards", action="store_true")
    p.add_argument("--no-timestamp", action="store_true")

    p = sub.add_parser("evidence", help="트레이스 실측 증거", allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("--trace", required=True, metavar="PATH")
    p.add_argument("--format", choices=("auto", "neutral", "claude-code"),
                   default="auto")
    p.add_argument("--window", type=int, default=5)
    p.add_argument("--max-events", type=int, default=None)
    p.add_argument("--on-invalid", choices=("error", "skip"), default="error")
    p.add_argument("--max-skip", type=int, default=0)
    p.add_argument("--allow-empty", action="store_true")
    p.add_argument("--init", action="store_true", dest="auto_init")
    p.add_argument("--out", default=None, metavar="PATH")

    p = sub.add_parser("decide", help="finding에 결정 기록", allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("finding_id", metavar="FINDING_ID")
    p.add_argument("--action", required=True,
                   choices=("keep", "remove", "measure", "defer"))
    p.add_argument("--reason", required=True)
    p.add_argument("--eval-before", default=None, metavar="PATH")
    p.add_argument("--eval-after", default=None, metavar="PATH")
    p.add_argument("--tolerance", action="append", default=None,
                   metavar="METRIC=SPEC")
    p.add_argument("--until", default=None, metavar="YYYY-MM-DD")
    p.add_argument("--by", default=None)
    p.add_argument("--target-model", default=None)

    p = sub.add_parser("gate", help="원장만 읽는 CI 판정", allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("--strict", action="store_true")
    p.add_argument("--max-scan-age-days", type=int, default=7)
    p.add_argument("--measure-max-days", type=int, default=30)
    p.add_argument("--enforce-measure-age", action="store_true")
    p.add_argument("--full-chain", action="store_true")
    p.add_argument("--expect-head", default=None, metavar="HASH")
    p.add_argument("--record", action="store_true")

    p = sub.add_parser("report", help="리포트 생성", allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("--format", choices=("text", "md", "json"), default="text")
    p.add_argument("--out", default=None, metavar="PATH")
    p.add_argument("--no-timestamp", action="store_true")
    p.add_argument("--strict", action="store_true")

    p = sub.add_parser("export-ledger", help="원장 JSONL 내보내기",
                       allow_abbrev=False)
    _add_common(p, suppress=True)
    p.add_argument("--out", required=True, metavar="PATH")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--no-timestamp", action="store_true")
    p.add_argument("--head-file", default=None, metavar="PATH")
    p.add_argument("--expect-head", default=None, metavar="HASH")

    p = sub.add_parser("doctor", help="설치·원장·규칙 자가 진단", allow_abbrev=False)
    _add_common(p, suppress=True)

    p = sub.add_parser("selftest", help="내장 자기 검증 S01~S10",
                       allow_abbrev=False)
    p.add_argument("--keep", action="store_true")

    sub.add_parser("version", help="버전 출력", allow_abbrev=False)

    # 전역 출력 플래그를 서브파서에서도 받는다(SUPPRESS라 전역값을 덮지 않는다).
    for name, sp in sub.choices.items():
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="기계 판독 JSON 출력")
        sp.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS,
                        help="경고 출력 억제")
        sp.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS,
                        help="상세 출력")
        sp.add_argument("--no-previews", dest="no_previews", action="store_true",
                        default=argparse.SUPPRESS,
                        help="preview 없이 snippet_hash만")
        sp.add_argument("--allow-root-mismatch", dest="allow_root_mismatch",
                        action="store_true", default=argparse.SUPPRESS,
                        help="읽기 전용 명령에서 원장 루트 불일치 허용")
    return parser


def _reconfigure_streams() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover - 환경
            pass


def _arg(args: argparse.Namespace, name: str, default: Any = None) -> Any:
    return getattr(args, name, default)


def _emit(args: argparse.Namespace, command: str, data: Mapping[str, Any],
          text: str | None = None) -> int:
    if _arg(args, "json"):
        payload = {"ok": True, "command": command, "schema": CLI_SCHEMA,
                   "data": data}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str))
    elif text:
        print(text)
    return EXIT_OK


def _fail(args: argparse.Namespace, command: str, exc: HobbleError) -> int:
    if _arg(args, "json"):
        payload = {"ok": False, "command": command, "schema": CLI_SCHEMA,
                   "error": exc.to_dict()}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str))
    else:
        print(f"hobble-audit: {exc.code}: {exc.message}", file=sys.stderr)
        if exc.hint:
            print(f"  hint: {exc.hint}", file=sys.stderr)
        if _arg(args, "verbose") and exc.detail:
            print(f"  detail: {json.dumps(exc.detail, ensure_ascii=False, default=str)}",
                  file=sys.stderr)
    return exc.exit_code


def _new_run_id(command: str, root: Path) -> str:
    import hashlib
    import time
    nonce = os.urandom(8).hex()
    started = utc_now()
    digest = hashlib.sha256(
        f"{command}|{root}|{started}|{os.getpid()}|{nonce}".encode("utf-8")).hexdigest()
    return "r" + digest[:20], started


def _policy_from_args(args: argparse.Namespace) -> Policy:
    root_raw = _arg(args, "root") or os.getcwd()
    root = paths.resolve_root(root_raw)
    db_path = paths.resolve_db_path(_arg(args, "db"), root,
                                    env={ENV_DB: os.environ.get(ENV_DB, "")})
    rules = _arg(args, "rules")
    scope = tuple(_arg(args, "scope") or ())
    for entry in scope:
        if ".." in Path(entry).parts:
            raise ValidationError(f"--scope가 루트 밖을 가리킵니다: {entry}",
                                  code="HA-V008")
    max_bytes = _arg(args, "max_file_bytes", DEFAULT_MAX_FILE_BYTES)
    if max_bytes > MAX_MAX_FILE_BYTES:
        max_bytes = MAX_MAX_FILE_BYTES
    max_files = _arg(args, "max_files", DEFAULT_MAX_FILES)
    if max_files > MAX_MAX_FILES:
        max_files = MAX_MAX_FILES
    max_depth = _arg(args, "max_depth", DEFAULT_MAX_DEPTH)
    if max_depth > MAX_MAX_DEPTH:
        max_depth = MAX_MAX_DEPTH
    max_line = _arg(args, "max_line_chars", DEFAULT_MAX_LINE_CHARS)
    if max_line > MAX_MAX_LINE_CHARS:
        max_line = MAX_MAX_LINE_CHARS
    return Policy(
        root=root,
        db_path=db_path,
        scope=scope,
        target_model=_arg(args, "target_model"),
        rules_path=Path(rules).expanduser() if rules else None,
        include=tuple(_arg(args, "include") or ()),
        max_file_bytes=max_bytes,
        max_files=max_files,
        max_depth=max_depth,
        max_line_chars=max_line,
        follow_symlinks=bool(_arg(args, "follow_symlinks", False)),
        allow_cp949=bool(_arg(args, "allow_cp949", False)),
        include_tests=bool(_arg(args, "include_tests", False)),
        show_guards=bool(_arg(args, "show_guards", False)),
        allow_fenced_text=bool(_arg(args, "allow_fenced_text", False)),
        trace_format=_arg(args, "format", "auto") if _arg(args, "command") == "evidence"
        else "auto",
        window=_arg(args, "window", 5) or 5,
        max_trace_events=_arg(args, "max_events") or 500_000,
        strict=bool(_arg(args, "strict", False)),
        max_scan_age_days=_arg(args, "max_scan_age_days", 7),
        enforce_measure_age=bool(_arg(args, "enforce_measure_age", False)),
        measure_max_days=_arg(args, "measure_max_days", 30),
        full_chain=bool(_arg(args, "full_chain", False)),
        include_previews=not bool(_arg(args, "no_previews", False)),
        allow_root_mismatch=bool(_arg(args, "allow_root_mismatch", False)),
    )


def _check_root_match(con: sqlite3.Connection, policy: Policy,
                      *, allow: bool = False) -> None:
    stored = ledger.read_meta(con, "root")
    if stored and not allow:
        stored_norm = os.path.normcase(os.path.realpath(stored))
        root_norm = os.path.normcase(os.path.realpath(str(policy.root)))
        if stored_norm != root_norm:
            raise ValidationError(
                f"원장 루트가 다릅니다: 원장={stored} / --root={policy.root}",
                code="HA-V004", hint="새 루트에는 새 --db를 지정하세요")


def _pack_for(args: argparse.Namespace, policy: Policy):
    rules = _arg(args, "rules")
    return load_rules(Path(rules).expanduser() if rules else policy.rules_path,
                      root=policy.root,
                      env={ENV_RULES: os.environ.get(ENV_RULES, "")})


def _scan_payload(result, *, timestamp: bool = True,
                  include_previews: bool = True) -> dict[str, Any]:
    payload = {
        "schema": SCAN_SCHEMA,
        "run_id": result.run_id,
        "root": str(result.root),
        "findings": [f.to_dict(include_preview=include_previews)
                     for f in result.findings],
        "stats": result.stats.to_dict(),
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "warnings": list(result.warnings),
    }
    if not timestamp:
        payload.pop("started_at", None)
        payload.pop("finished_at", None)
    return payload


# --------------------------------------------------------------------------
# 명령
# --------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    pack = _pack_for(args, policy)
    result = ledger.initialize(policy.db_path, root=policy.root,
                               rules_hash=pack.sha256, now=utc_now())
    data = {"db_path": str(result.db_path), "created": result.created,
            "schema_version": result.schema_version, "root": str(result.root),
            "rules_hash": result.rules_hash}
    text = (f"ledger {result.db_path} "
            f"({'created' if result.created else 'exists'}) schema={result.schema_version}")
    return _emit(args, "init", data, text)


def cmd_scan(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    pack = _pack_for(args, policy)
    if _arg(args, "out") and _arg(args, "format") == "md":
        raise UsageError("scan --format md는 지원하지 않습니다(리포트는 report)",
                         hint="--format text|json")
    if not policy.db_path.exists():
        if _arg(args, "auto_init"):
            ledger.initialize(policy.db_path, root=policy.root,
                              rules_hash=pack.sha256, now=utc_now())
        else:
            raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001",
                              hint="`hobble-audit init` 또는 scan --init")
    con = ledger.open_ledger(policy.db_path)
    run_id, started = _new_run_id("scan", policy.root)
    try:
        _check_root_match(con, policy)
        with ledger.transaction(con):
            ledger.record_run_start(con, run_id=run_id, command="scan",
                                    root=str(policy.root),
                                    args_json=json.dumps({"scope": list(policy.scope),
                                                          "include": list(policy.include)}),
                                    rules_hash=pack.sha256, started_at=started)
        try:
            result = scanner.scan(policy.root, pack, policy, run_id=run_id,
                                  now=utc_now(), started_at=started)
        except BaseException as exc:
            with ledger.transaction(con):
                ledger.record_run_end(con, run_id=run_id, status="failed",
                                      exit_code=1 if not isinstance(exc, HobbleError)
                                      else exc.exit_code,
                                      stats_json=json.dumps({"error": type(exc).__name__}),
                                      finished_at=utc_now())
            raise
        with ledger.transaction(con):
            ledger.upsert_findings(con, run_id=run_id,
                                   findings=list(result.findings), now=result.finished_at)
            ledger.mark_stale(con, run_id=run_id, now=result.finished_at,
                              scanned_paths=result.stats.observed_paths,
                              partial=result.stats.partial_scan)
            ledger.record_run_end(con, run_id=run_id, status="completed", exit_code=0,
                                  stats_json=json.dumps(result.stats.to_dict()),
                                  finished_at=result.finished_at)
            for key, value in (("last_scan_run_id", run_id),
                               ("last_scan_at", result.finished_at),
                               ("last_scan_partial", "1" if result.stats.partial_scan else "0"),
                               ("ignore_hash", result.stats.ignore_hash),
                               ("rules_hash", pack.sha256)):
                ledger.write_meta(con, key, value, now=result.finished_at)
            ledger.append_audit(con, run_id=run_id, event_type="scan",
                                subject_id=run_id,
                                payload={"findings": len(result.findings),
                                         "files_scanned": result.stats.files_scanned,
                                         "guards_suppressed": result.stats.guards_suppressed,
                                         "pairs_skipped": result.stats.pairs_skipped},
                                now=result.finished_at)
    finally:
        con.close()
    if _arg(args, "out"):
        payload = _scan_payload(result, timestamp=not bool(_arg(args, "no_timestamp")),
                                include_previews=policy.include_previews)
        report.write_atomic(Path(_arg(args, "out")),
                            json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":"), indent=2) + "\n")
    data = {"run_id": result.run_id,
            "findings": [f.to_dict(include_preview=policy.include_previews)
                        for f in result.findings],
            "stats": result.stats.to_dict(),
            "warnings": list(result.warnings)}
    stats = result.stats
    text = (f"scan {result.run_id} · files {stats.files_scanned}/"
            f"{stats.files_seen} · findings {len(result.findings)} "
            f"(guards suppressed {stats.guards_suppressed})")
    if stats.skip_reasons:
        text += "\n  skipped: " + ", ".join(f"{k}={v}" for k, v in
                                           sorted(stats.skip_reasons.items()))
    if result.findings:
        for f in result.findings[:20]:
            shown_path = sanitize_preview(f.file_path, max_chars=MAX_PATH_CHARS)
            tail = (f"{f.snippet_hash[:12]}" if not policy.include_previews
                    else sanitize_preview(f.snippet, max_chars=60))
            text += (f"\n  {f.rule_id:<18} {shown_path}:{f.line_start} "
                     f"[{f.confidence.value}] {tail}")
    return _emit(args, "scan", data, text)


def cmd_evidence(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    window = _arg(args, "window", policy.window)
    if isinstance(window, bool) or not isinstance(window, int) \
            or not (1 <= window <= MAX_WINDOW):
        raise ValidationError(
            f"--window는 1~{MAX_WINDOW} 정수입니다(현재 {window!r})",
            code="HA-V015",
            hint="SQLite CHECK 오류로 새지 않도록 호출 전에 거부합니다")
    policy = policy.with_(window=window)
    trace_path = Path(os.path.expanduser(_arg(args, "trace"))).resolve()
    if not trace_path.is_file():
        raise InputError(f"트레이스가 없습니다: {trace_path}", code="HA-S001")
    if not policy.db_path.exists():
        if _arg(args, "auto_init"):
            pack = _pack_for(args, policy)
            ledger.initialize(policy.db_path, root=policy.root,
                              rules_hash=pack.sha256, now=utc_now())
        else:
            raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001",
                              hint="`hobble-audit init` 또는 evidence --init")
    con = ledger.open_ledger(policy.db_path)
    run_id, started = _new_run_id("evidence", policy.root)
    try:
        _check_root_match(con, policy)
        with ledger.transaction(con):
            ledger.record_run_start(con, run_id=run_id, command="evidence",
                                    root=str(policy.root),
                                    args_json=json.dumps({"trace": str(trace_path)}),
                                    rules_hash=None, started_at=started)
        stats = trace_mod.TraceStats()
        try:
            events = list(trace_mod.iter_events(
                trace_path, policy, stats=stats,
                on_invalid=_arg(args, "on_invalid", "error"),
                max_skip=_arg(args, "max_skip", 0),
                allow_empty=bool(_arg(args, "allow_empty"))))
        except BaseException as exc:
            with ledger.transaction(con):
                ledger.record_run_end(con, run_id=run_id, status="failed",
                                      exit_code=getattr(exc, "exit_code", 1),
                                      stats_json=json.dumps(stats.to_dict()),
                                      finished_at=utc_now())
            raise
        summary = trace_mod.summarize_trace(events, window=policy.window,
                                            fmt=policy.trace_format if
                                            policy.trace_format != "auto" else "neutral",
                                            file_name=trace_path.name,
                                            file_sha256=stats.sha256)
        with ledger.transaction(con):
            record = ledger.record_trace(con, summary, run_id=run_id, now=utc_now())
            ledger.record_run_end(con, run_id=run_id, status="completed", exit_code=0,
                                  stats_json=json.dumps(stats.to_dict()),
                                  finished_at=utc_now())
    finally:
        con.close()
    if _arg(args, "out"):
        report.write_atomic(Path(_arg(args, "out")),
                            json.dumps(summary.to_dict(), ensure_ascii=False,
                                       sort_keys=True, indent=2) + "\n")
    data = {"trace_id": summary.trace_id, "summary": summary.to_dict(),
            "warnings": list(summary.warnings), "unchanged": record.unchanged}
    text = trace_mod.format_summary(summary)
    if record.unchanged:
        text += "\n  (같은 트레이스 재기록 — 원장 변화 없음)"
    return _emit(args, "evidence", data, text)


def _parse_until(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"--until 형식 오류: {value}", code="HA-V012",
                              hint="YYYY-MM-DD(UTC 날짜)") from exc
    today = date.fromisoformat(utc_now()[:10])
    if parsed < today:
        raise ValidationError(f"--until이 이미 지난 날짜입니다: {value} (UTC)",
                              code="HA-V012")
    return parsed.isoformat()


def cmd_decide(args: argparse.Namespace) -> int:
    import hashlib

    policy = _policy_from_args(args)
    finding_id = str(_arg(args, "finding_id") or "")
    if not (len(finding_id) == 16 and all(c in "0123456789abcdef" for c in finding_id)):
        raise UsageError(f"finding id 형식 오류: {finding_id!r}",
                         hint="16자리 16진수")
    action = Action(_arg(args, "action"))
    reason = (str(_arg(args, "reason") or "")).strip()
    if not (8 <= len(reason) <= 500):
        raise ValidationError("--reason은 8~500자입니다", code="HA-V012")
    by = _arg(args, "by") or os.environ.get(ENV_ACTOR) or "local"
    if not (1 <= len(by) <= 64):
        raise ValidationError("--by는 1~64자입니다", code="HA-V012")
    tolerances = eval_cmp.parse_tolerance_map(_arg(args, "tolerance"))
    before_path = _arg(args, "eval_before")
    after_path = _arg(args, "eval_after")
    if (before_path is None) != (after_path is None):
        raise ValidationError("--eval-before와 --eval-after는 함께 줘야 합니다",
                              code="HA-V011")
    before = eval_cmp.load_eval(Path(os.path.expanduser(before_path))) \
        if before_path else None
    after = eval_cmp.load_eval(Path(os.path.expanduser(after_path))) \
        if after_path else None
    comparison = None
    if before is not None and after is not None:
        comparison = eval_cmp.compare_evals(before, after, tolerances=tolerances)
    defer_until = None
    if action is Action.DEFER:
        until = _arg(args, "until")
        if not until:
            raise ValidationError("defer에는 --until이 필요합니다", code="HA-V012",
                                  hint="YYYY-MM-DD(UTC)")
        defer_until = _parse_until(until)
    if action is Action.REMOVE:
        if before is None or after is None:
            raise ValidationError("remove에는 eval before/after가 모두 필요합니다",
                                  code="HA-V011",
                                  hint="--eval-before a.json --eval-after b.json")
        if before.sha256 == after.sha256:
            raise ValidationError("before와 after가 같은 측정입니다(sha256 동일)",
                                  code="HA-V014",
                                  hint="서로 다른 두 측정이 필요합니다")
        if eval_cmp.identical_metrics(before, after):
            raise ValidationError(
                "before와 after의 지표 값이 완전히 같습니다(같은 측정)",
                code="HA-V014",
                hint="같은 러너를 두 번 돌렸다면 한 번의 측정일 뿐입니다")
        assert comparison is not None
        if comparison.verdict not in (EvalVerdict.IMPROVED, EvalVerdict.EQUIVALENT):
            raise ValidationError(
                f"remove에는 improved/equivalent 측정이 필요합니다"
                f"(현재 {comparison.verdict.value})", code="HA-V011")
    if not policy.db_path.exists():
        raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001")
    con = ledger.open_ledger(policy.db_path)
    try:
        _check_root_match(con, policy)
        finding = ledger.get_finding(con, finding_id)
        if finding is None:
            raise ValidationError(f"원장에 없는 finding id: {finding_id}",
                                  code="HA-V013")
        latest = ledger._latest_for(con, finding_id)
        before_json = None if before is None else eval_cmp.report_json(before)
        after_json = None if after is None else eval_cmp.report_json(after)
        delta_json = None if comparison is None else eval_cmp.comparison_json(comparison)
        if latest is not None and latest.action is action and latest.reason == reason \
                and latest.eval_before_json == before_json \
                and latest.eval_after_json == after_json:
            data = {"decision_id": latest.decision_id, "action": action.value,
                    "finding_id": finding_id,
                    "eval_verdict": None if latest.eval_verdict is None
                    else latest.eval_verdict.value,
                    "supersedes_id": latest.supersedes_id, "unchanged": True}
            return _emit(args, "decide", data,
                         f"decision {latest.decision_id} (unchanged)")
        decision_id = "d" + hashlib.sha256(
            f"{finding_id}|{action.value}|{utc_now()}|{os.urandom(6).hex()}".encode()
            ).hexdigest()[:19]
        decision = Decision(
            decision_id=decision_id, finding_id=finding_id, action=action,
            reason=reason, rule_id=finding.rule_id,
            snippet_hash=finding.snippet_hash,
            target_model=_arg(args, "target_model"),
            eval_before_json=before_json, eval_after_json=after_json,
            eval_delta_json=delta_json,
            eval_verdict=None if comparison is None else comparison.verdict,
            decided_by=by, decided_at=utc_now(),
            supersedes_id=None if latest is None else latest.decision_id,
            defer_until=defer_until)
        ledger.insert_decision(con, decision, now=decision.decided_at)
    finally:
        con.close()
    data = {"decision_id": decision.decision_id, "action": action.value,
            "finding_id": finding_id,
            "eval_verdict": None if decision.eval_verdict is None
            else decision.eval_verdict.value,
            "supersedes_id": decision.supersedes_id, "unchanged": False}
    text = (f"decision {decision.decision_id} {action.value} {finding_id}"
            + (f" eval={decision.eval_verdict.value}" if decision.eval_verdict else ""))
    return _emit(args, "decide", data, text)


def _gate_policy(args: argparse.Namespace, policy: Policy,
                 rules_hash: str | None, ignore_hash: str | None,
                 *, custom_rules: bool = False) -> gate_mod.GatePolicy:
    return gate_mod.GatePolicy(
        strict=policy.strict,
        max_scan_age_days=policy.max_scan_age_days,
        measure_max_days=policy.measure_max_days,
        enforce_measure_age=policy.enforce_measure_age,
        full_chain=policy.full_chain,
        rules_hash=rules_hash,
        expect_head=_arg(args, "expect_head"),
        ignore_hash=ignore_hash,
        custom_rules=custom_rules)


def _uses_root_override(pack) -> bool:
    """`<root>/rules/patterns.json` 오버라이드가 실제로 선택됐는가(§5)."""
    return any(str(w).startswith("rules-override")
               for w in getattr(pack, "warnings", ()) or ())


def cmd_gate(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    if not policy.db_path.exists():
        raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001")
    rules_hash = None
    custom_rules = False
    try:
        pack = _pack_for(args, policy)
        rules_hash = pack.sha256
        custom_rules = _uses_root_override(pack)
    except HobbleError as exc:
        if not _arg(args, "quiet"):
            print(f"hobble-audit: 경고: 규칙 팩을 읽지 못했습니다({exc.code})",
                  file=sys.stderr)
    ignore_hash = paths.ignore_hash(policy.root)
    if _arg(args, "record"):
        con = ledger.open_ledger(policy.db_path)
    else:
        con = ledger.open_ledger(policy.db_path, readonly=True)
    try:
        _check_root_match(con, policy, allow=policy.allow_root_mismatch)
        result = gate_mod.evaluate_gate(con, policy=_gate_policy(args, policy,
                                                                 rules_hash, ignore_hash,
                                                                 custom_rules=custom_rules),
                                        now=utc_now())
        if _arg(args, "record"):
            with ledger.transaction(con):
                ledger.append_audit(con, run_id=None, event_type="gate",
                                    subject_id=result.verdict.value,
                                    payload={"verdict": result.verdict.value,
                                             "exit_code": result.exit_code,
                                             "reasons": [r.code for r in result.reasons]},
                                    now=result.checked_at)
    finally:
        con.close()
    text_lines = [f"gate: {result.verdict.value} ({result.exit_code})"]
    for reason in result.reasons:
        text_lines.append(f"  {reason.code} [{reason.severity}] {reason.message}"
                          + (f" — {reason.finding_id}" if reason.finding_id else ""))
    data = result.to_dict()
    if _arg(args, "json"):
        print(json.dumps({"ok": True, "command": "gate", "schema": CLI_SCHEMA,
                          "data": data}, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")))
    else:
        print("\n".join(text_lines))
    return result.exit_code


def cmd_report(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    if not policy.db_path.exists():
        raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001")
    rules_hash = None
    pack = None
    try:
        pack = _pack_for(args, policy)
        rules_hash = pack.sha256
    except HobbleError:
        pack = None
    con = ledger.open_ledger(policy.db_path, readonly=True)
    try:
        _check_root_match(con, policy, allow=policy.allow_root_mismatch)
        result = gate_mod.evaluate_gate(
            con, policy=_gate_policy(args, policy, rules_hash,
                                     paths.ignore_hash(policy.root),
                                     custom_rules=_uses_root_override(pack)),
            now=utc_now())
        data = report.build_report(con, now=utc_now(), gate=result,
                                   rules_hash=rules_hash or "",
                                   timestamp=not bool(_arg(args, "no_timestamp")),
                                   pack=pack,
                                   include_previews=policy.include_previews)
    finally:
        con.close()
    fmt = _arg(args, "format", "text")
    if fmt == "json":
        rendered = report.render_json(data)
    elif fmt == "md":
        rendered = report.render_markdown(data)
    else:
        rendered = report.render_text(data)
    out = _arg(args, "out")
    if out:
        report.write_atomic(Path(os.path.expanduser(out)), rendered)
    if _arg(args, "json"):
        print(json.dumps({"ok": True, "command": "report", "schema": CLI_SCHEMA,
                          "data": {"report": data.to_dict()}},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    elif not out:
        sys.stdout.write(rendered)
        if not rendered.endswith("\n"):
            sys.stdout.write("\n")
    else:
        print(f"report {out} ({fmt})")
    return EXIT_OK


def cmd_export_ledger(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    if not policy.db_path.exists():
        raise LedgerError(f"원장이 없습니다: {policy.db_path}", code="HA-L001")
    out = Path(os.path.expanduser(_arg(args, "out")))
    expect_head = _arg(args, "expect_head")
    head_file = _arg(args, "head_file")
    con = ledger.open_ledger(policy.db_path)
    try:
        # export는 새 `export` 감사 이벤트를 덧붙인다. 그래서 기대 head는 **내보내기 전**
        # 체인의 머리와 대조해야 한다(안 그러면 매번 달라져 항상 실패한다).
        previous = ledger.verify_chain(con, limit=None).head
        expected = expect_head
        if head_file and Path(head_file).is_file():
            stored = Path(head_file).read_text(encoding="utf-8").strip()
            if stored:
                if expected is not None and expected != stored:
                    raise StoreError(
                        f"--expect-head와 --head-file이 다릅니다: "
                        f"{expected} vs {stored}", code="HA-S003")
                expected = stored
        if expected is not None and previous is not None and expected != previous:
            data = {"path": str(out), "records": 0, "sha256": "",
                    "chain_head": previous, "verified": False}
            _emit(args, "export-ledger", data,
                  f"export 실패: 원장 머리가 기대값과 다릅니다\n"
                  f"  기대 {expected}\n  실제 {previous}")
            return 1
        result = ledger.export_jsonl(con, out, now=utc_now())
    finally:
        con.close()
    verified: bool | None = None
    if _arg(args, "verify"):
        verified, _head = ledger.verify_export(out)
    if head_file:
        report.write_atomic(Path(head_file), (result.chain_head or "") + "\n")
    data = {"path": str(result.path), "records": result.records,
            "sha256": result.sha256, "chain_head": result.chain_head,
            "verified": verified}
    text = (f"export {result.path} · records {result.records} "
            f"· head {result.chain_head}")
    if verified is not None:
        text += f"\n  verify: {'ok' if verified else 'FAILED'}"
    code = _emit(args, "export-ledger", data, text)
    if verified is False:
        return 1
    return code


def cmd_doctor(args: argparse.Namespace) -> int:
    policy = _policy_from_args(args)
    checks = doctor_mod.run_doctor(root=policy.root, db_path=policy.db_path,
                                   rules_path=policy.rules_path)
    exit_code = doctor_mod.doctor_exit(checks)
    text = doctor_mod.render_checks(checks, verbose=bool(_arg(args, "verbose")))
    data = {"checks": [{"id": c.id, "title": c.title, "status": c.status.value,
                        "detail": c.detail, "hint": c.hint} for c in checks],
            "summary": {s: sum(1 for c in checks if c.status.value == s)
                        for s in ("PASS", "WARN", "FAIL", "SKIP")}}
    _emit(args, "doctor", data, text)
    return exit_code


def cmd_selftest(args: argparse.Namespace) -> int:
    cases = selftest_mod.run_selftest(keep=bool(_arg(args, "keep")))
    exit_code = selftest_mod.selftest_exit(cases)
    text = selftest_mod.render_cases(cases, verbose=True)
    data = {"cases": [{"id": c.id, "title": c.title, "ok": c.ok,
                       "detail": c.detail} for c in cases],
            "summary": {"passed": sum(1 for c in cases if c.ok),
                        "total": len(cases)}}
    _emit(args, "selftest", data, text)
    return exit_code


def cmd_version(args: argparse.Namespace) -> int:
    return _emit(args, "version", {"version": TOOL_VERSION},
                 f"hobble-audit {TOOL_VERSION}")


_COMMANDS = {
    "init": cmd_init,
    "scan": cmd_scan,
    "evidence": cmd_evidence,
    "decide": cmd_decide,
    "gate": cmd_gate,
    "report": cmd_report,
    "export-ledger": cmd_export_ledger,
    "doctor": cmd_doctor,
    "selftest": cmd_selftest,
    "version": cmd_version,
}


def main(argv: Sequence[str] | None = None) -> int:
    _reconfigure_streams()
    parser = build_parser()
    command = "cli"
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except UsageError as exc:
        dummy = argparse.Namespace(json="--json" in (argv or sys.argv))
        return _fail(dummy, command, exc)
    command = getattr(args, "command", None) or ("version" if args.version else "cli")
    if getattr(args, "version", False) or command == "version":
        return cmd_version(args)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_OK
    handler = _COMMANDS.get(args.command)
    if handler is None:  # pragma: no cover - argparse가 막는다
        return _fail(args, command, UsageError(f"알 수 없는 명령: {args.command}"))
    try:
        return handler(args)
    except HobbleError as exc:
        return _fail(args, command, exc)
    except KeyboardInterrupt:
        print("hobble-audit: 중단되었습니다(SIGINT)", file=sys.stderr)
        return EXIT_SIGINT
    except sqlite3.Error as exc:
        return _fail(args, command, LedgerError(f"SQLite 오류: {exc}", code="HA-L005"))
    except OSError as exc:
        return _fail(args, command, StoreError(f"파일 오류: {exc}", code="HA-S001"))
    except Exception as exc:  # noqa: BLE001 - 마지막 방어선
        if getattr(args, "verbose", False):
            traceback.print_exc()
        return _fail(args, command,
                     InternalError(f"내부 오류: {type(exc).__name__}: {exc}"))
