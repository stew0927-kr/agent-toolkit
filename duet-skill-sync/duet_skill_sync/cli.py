"""CLI (§10): argparse·8명령+version·오류→종료 코드. sys.*·print는 이 모듈에만."""
from __future__ import annotations

import argparse
import calendar
import json
import os
import secrets
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import doctor as doctor_mod
from . import selftest as selftest_mod
from . import bundler, drift as drift_mod, exporter, ledger, linter, models, parser, paths
from . import text as text_mod
from .errors import (
    DssError, ERROR_TABLE, EXIT_BLOCK, EXIT_OK, EXIT_SIGINT, EXIT_USAGE, EXIT_WARN,
    InputError, InternalError, LedgerError, PolicyError, UsageError, ValidationError,
    exit_for,
)
from .models import (
    DB_DIRNAME, DB_FILENAME, SCHEMA_CLI, SCHEMA_INIT, SCHEMA_LINT, SCHEMA_STATUS,
    SCHEMA_DRIFT, SCHEMA_BUNDLE, SCHEMA_DOCTOR, SCHEMA_SELFTEST, TOOL_NAME,
    TOOL_VERSION, DriftState, ExportFormat, ExportOptions, GateMode, Policy, Severity,
    Target,
)

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent / "data" / "policy.default.json"
ENV_DB = "DSS_DB"
ENV_RULES = "DSS_RULES"
ENV_ACTOR = "DSS_ACTOR"

COMMANDS = ("init", "lint", "export", "bundle", "drift", "status", "doctor", "selftest")
SHARED_OPTIONS = ("root", "db", "rules", "now", "json", "quiet", "verbose",
                  "no_previews", "set")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError("DSS-U001", detail=str(message))


def _add_shared(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    default: Any = argparse.SUPPRESS if suppress else None
    parser.add_argument("--root", default=default, metavar="PATH",
                        help="표면 루트(기본 현재 디렉터리)")
    parser.add_argument("--db", default=default, metavar="PATH",
                        help="원장 경로(기본 <root>/.duet-skill-sync/ledger.db)")
    parser.add_argument("--rules", default=default, metavar="PATH", help="규칙 팩 경로")
    parser.add_argument("--now", default=default, metavar="ISO8601|EPOCH",
                        help="판정·기록 시각(재현용)")
    flag = argparse.SUPPRESS if suppress else False
    parser.add_argument("--json", action="store_true", default=flag, help="JSON 출력")
    parser.add_argument("--quiet", action="store_true", default=flag, help="진행·경고 억제")
    parser.add_argument("--verbose", action="store_true", default=flag, help="상세 출력")
    parser.add_argument("--no-previews", action="store_true", default=flag,
                        help="preview 대신 snippet_hash만")
    parser.add_argument("--set", action="append", default=(argparse.SUPPRESS if suppress
                                                           else None),
                        metavar="KEY=VALUE", help="정책 값 덮어쓰기")


def build_parser() -> argparse.ArgumentParser:
    top = _Parser(prog=TOOL_NAME, allow_abbrev=False,
                  description="로컬 규칙 → Duet-ready 스킬·붙여넣기 텍스트: "
                              "토큰 낭비 18규칙 린트·대상 4종 export·해시 드리프트")
    _add_shared(top, suppress=False)
    top.add_argument("--version", action="store_true", help="버전 출력")
    sub = top.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="원장 생성/검증", allow_abbrev=False)
    _add_shared(p, suppress=True)

    p = sub.add_parser("lint", help="표면 린트", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--scope", action="append", default=None, metavar="PATH")
    p.add_argument("--include", action="append", default=None, metavar="GLOB")
    p.add_argument("--fail-on", default=None, choices=["error", "warn", "info", "none"])
    p.add_argument("--show-guards", action="store_true", default=False)
    p.add_argument("--format", default="text", choices=["text", "json", "md"])
    p.add_argument("--out", default=None, metavar="PATH")
    p.add_argument("--no-db", action="store_true", default=False)
    p.add_argument("--max-file-bytes", default=None, type=int)
    p.add_argument("--allow-cp949", action="store_true", default=False)
    p.add_argument("--include-tests", action="store_true", default=False)
    p.add_argument("--no-timestamp", action="store_true", default=False)

    p = sub.add_parser("export", help="대상별 붙여넣기 텍스트", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--target", required=False, default=None,
                   choices=[str(t) for t in Target])
    p.add_argument("--channel", default=None)
    p.add_argument("--skill", action="append", default=None)
    p.add_argument("--format", default="text", choices=["text", "md", "json"])
    p.add_argument("--out", default=None)
    p.add_argument("--clipboard-text", action="store_true", default=False)
    p.add_argument("--max-chars", default=None, type=int)
    p.add_argument("--lint-gate", default="error", choices=["off", "error", "warn"])
    p.add_argument("--allow-local-only", action="store_true", default=False)
    p.add_argument("--strip-controls", action="store_true", default=False)
    p.add_argument("--include-text", action="store_true", default=False)
    p.add_argument("--no-timestamp", action="store_true", default=False)
    p.add_argument("--no-record", action="store_true", default=False)

    p = sub.add_parser("bundle", help="업로드용 묶음", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--out", default=None)
    p.add_argument("--plan", action="store_true", default=False)
    p.add_argument("--dry-run", action="store_true", default=False)
    p.add_argument("--include", action="append", default=None)
    p.add_argument("--exclude", action="append", default=None)
    p.add_argument("--target", default="claude-ai", choices=[str(t) for t in Target])
    p.add_argument("--lint-gate", default="error", choices=["off", "error", "warn"])
    p.add_argument("--allow-local-only", action="store_true", default=False)
    p.add_argument("--force", action="store_true", default=False)
    p.add_argument("--no-timestamp", action="store_true", default=False)

    p = sub.add_parser("drift", help="원본 드리프트", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--target", action="append", default=None)
    p.add_argument("--fail-on", default=None)
    p.add_argument("--allow-drift", action="store_true", default=False)
    p.add_argument("--max-age-days", default=None, type=int)
    p.add_argument("--format", default="text", choices=["text", "json", "md"])
    p.add_argument("--out", default=None)
    p.add_argument("--no-record", action="store_true", default=False)

    p = sub.add_parser("status", help="한 화면 상태", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--format", default="text", choices=["text", "json", "md"])
    p.add_argument("--out", default=None)
    p.add_argument("--no-db", action="store_true", default=False)

    p = sub.add_parser("doctor", help="자기 상태 검사", allow_abbrev=False)
    _add_shared(p, suppress=True)

    p = sub.add_parser("selftest", help="자기 증명", allow_abbrev=False)
    _add_shared(p, suppress=True)
    p.add_argument("--keep", action="store_true", default=False)
    return top


# ── 공통 해석 ────────────────────────────────────────────────────────
def _reconfigure_streams() -> None:
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover
            pass


def parse_now(raw: str | None) -> int:
    if not raw:
        return int(time.time())
    text = str(raw).strip()
    if text.isdigit():
        return int(text)
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise UsageError("DSS-U001", detail=f"--now {text[:20]}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _set_pairs(raw_values: Sequence[str] | None, policy: Policy) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    for item in raw_values or ():
        if "=" not in str(item):
            raise UsageError("DSS-U001", detail="--set KEY=VALUE")
        key, value = str(item).split("=", 1)
        current = policy.get(key, _MISSING)
        if current is _MISSING:
            raise UsageError("DSS-U001", detail=f"--set {key}")
        if isinstance(current, bool):
            low = value.lower()
            if low not in ("true", "false"):
                raise UsageError("DSS-U001", detail=f"--set {key} boolean")
            pairs.append((key, low == "true"))
        elif isinstance(current, int):
            try:
                pairs.append((key, int(value)))
            except ValueError as exc:
                raise UsageError("DSS-U001", detail=f"--set {key} integer") from exc
        elif isinstance(current, float):
            try:
                pairs.append((key, float(value)))
            except ValueError as exc:
                raise UsageError("DSS-U001", detail=f"--set {key} number") from exc
        elif isinstance(current, list):
            try:
                pairs.append((key, json.loads(value)))
            except ValueError as exc:
                raise UsageError("DSS-U001", detail=f"--set {key} list") from exc
        else:
            if key.endswith("fail_on") and value not in ("error", "warn", "info"):
                raise UsageError("DSS-U001", detail=f"--set {key} error|warn|info")
            pairs.append((key, value))
    return pairs


_MISSING = object()


class Ctx:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.command = getattr(args, "command", None) or "?"
        self.root = paths.canonical_root(_opt(args, "root") or os.getcwd())
        self.now = parse_now(_opt(args, "now"))
        self.json = bool(_opt(args, "json"))
        self.quiet = bool(_opt(args, "quiet"))
        self.verbose = bool(_opt(args, "verbose"))
        self.no_previews = bool(_opt(args, "no_previews"))
        self.policy = self._build_policy()
        db_raw = _opt(args, "db") or os.environ.get(ENV_DB)
        if db_raw:
            self.db = paths.check_db_path(Path(os.path.expanduser(str(db_raw))))
        else:
            self.db = paths.check_db_path(self.root / DB_DIRNAME / DB_FILENAME)
        rules_raw = _opt(args, "rules") or os.environ.get(ENV_RULES)
        self.rules_path = Path(os.path.expanduser(str(rules_raw))) if rules_raw else None
        self.warnings: list[str] = []
        self.run_id: str | None = None
        ledger.set_actor(os.environ.get(ENV_ACTOR))

    def _build_policy(self) -> Policy:
        try:
            raw = json.loads(DEFAULT_POLICY_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:  # pragma: no cover
            raise ValidationError("DSS-V001", detail=f"policy: {exc}") from exc
        base = models.policy_from_raw(raw)
        pairs = _set_pairs(_opt(self.args, "set"), base)
        if getattr(self.args, "allow_cp949", False):
            pairs.append(("lint.allow_cp949", True))
        if getattr(self.args, "include_tests", False):
            pairs.append(("lint.include_tests", True))
        if getattr(self.args, "max_file_bytes", None):
            pairs.append(("lint.max_file_bytes", int(self.args.max_file_bytes)))
        if getattr(self.args, "allow_local_only", False):
            pairs.append(("guards.allow_local_only", True))
        return base.with_overrides(pairs) if pairs else base


def _opt(args: argparse.Namespace, name: str) -> Any:
    return getattr(args, name, None)


_ACTIVE: dict[str, Any] = {}


def _new_run_id(now: int) -> str:
    return f"run-{int(now)}-{secrets.token_hex(6)}"


def _load_pack(ctx: Ctx):
    if ctx.rules_path is not None:
        if ctx.rules_path.is_dir():
            raise InputError("DSS-E011", detail=str(ctx.rules_path))
        if not ctx.rules_path.exists():
            raise InputError("DSS-E001", detail=str(ctx.rules_path))
    return linter.load_rulepack(ctx.rules_path)


def _surface(ctx: Ctx, include: Sequence[str] = ()):
    limits = ctx.policy.limits()
    scope = tuple(getattr(ctx.args, "scope", None) or ())
    return parser.parse_surface(ctx.root, policy=ctx.policy, include=include, limits=limits,
                                scope=scope)


def _run_lint(ctx: Ctx, surface, pack):
    waivers = surface.duet.waivers if surface.duet is not None else ()
    result = linter.lint_surface(surface, pack, policy=ctx.policy, now=ctx.now,
                                 waivers=waivers,
                                 collect_guards=bool(getattr(ctx.args, "show_guards", False)))
    return result, waivers


def _out_path(ctx: Ctx, raw: str | None, *, allow_dir: bool = False) -> Path | None:
    if not raw:
        return None
    return paths.check_out_path(Path(os.path.expanduser(str(raw))), allow_dir=allow_dir)


def _open_db(ctx: Ctx, *, readonly: bool = False) -> sqlite3.Connection:
    if not Path(ctx.db).is_file():
        raise LedgerError("DSS-D001", detail=str(ctx.db))
    con = ledger.connect(Path(ctx.db), readonly=readonly)
    try:
        # `init`만 식별을 검사하면, 남의 DB·미래 스키마·다른 루트의 원장에 **먼저 쓰고**
        # 나중에 알게 된다. 쓰기 전에 fail-closed로 막는다(§2.4 D001/D002/D003/D007).
        identity = ledger.check_identity(con)
        if identity.state == "empty":
            raise LedgerError("DSS-D001", detail=str(ctx.db))
        if identity.state == "future":
            raise LedgerError("DSS-D002", detail=str(identity.user_version))
        if identity.state == "not_ours":
            raise LedgerError("DSS-D003", detail=str(ctx.db))
        if identity.state == "corrupt":
            raise LedgerError("DSS-D008", detail=identity.detail)
        stored_root = ledger.read_meta(con, "root_id")
        current_root = paths.root_id(ctx.root)
        if stored_root and stored_root != current_root:
            raise LedgerError("DSS-D007",
                              detail=f"{stored_root} != {current_root}")
    except BaseException:
        con.close()
        raise
    return con


def _begin(ctx: Ctx, con: sqlite3.Connection, command: str) -> str:
    ctx.run_id = _new_run_id(ctx.now)
    ledger.record_run_start(con, run_id=ctx.run_id, command=command,
                            root=str(ctx.root), args_json=_args_json(ctx.args),
                            tool_version=TOOL_VERSION, now=ctx.now,
                            root_id=paths.root_id(ctx.root))
    _ACTIVE["db"] = str(ctx.db)
    _ACTIVE["run_id"] = ctx.run_id
    _ACTIVE["now"] = ctx.now
    return ctx.run_id


def _finish(ctx: Ctx, con: sqlite3.Connection, status: str, code: int) -> None:
    if ctx.run_id is None:
        return
    ledger.record_run_end(con, run_id=ctx.run_id, status=status, exit_code=code,
                          stats_json="{}", now=ctx.now)
    _ACTIVE.clear()


def _close_running(args: argparse.Namespace | None, status: str = "failed",
                  exit_code: int = EXIT_BLOCK) -> None:
    """예외로 끝난 실행의 `runs` 행을 닫는다(§10.7). 원래 오류를 덮지 않는다.

    정상 종료는 명령이 `_finish`로 직접 닫고(`_ACTIVE`가 비워진다), 여기까지 온 것은
    오류로 끝난 실행이다. 계약(§2.2)은 일반 오류를 `failed`/해당 종료코드로, KeyboardInterrupt를
    `interrupted`/130으로 닫는다고 정한다.
    """
    if not _ACTIVE:
        return
    db = Path(str(_ACTIVE.get("db", "")))
    run_id = str(_ACTIVE.get("run_id", ""))
    now = int(_ACTIVE.get("now", 0))
    _ACTIVE.clear()
    if not run_id or not db.is_file():
        return
    try:
        con = ledger.connect(db)
        try:
            ledger.record_run_end(con, run_id=run_id, status=status,
                                  exit_code=exit_code, stats_json="{}", now=now)
        finally:
            con.close()
    except Exception:  # noqa: BLE001  # pragma: no cover
        pass


def _args_json(args: argparse.Namespace) -> str:
    payload = {k: v for k, v in vars(args).items()
               if k in ("command", "target", "channel", "format", "fail_on", "skills",
                        "skill", "out", "lint_gate", "allow_local_only", "strip_controls",
                        "no_record", "max_age_days", "allow_drift", "show_guards",
                        "no_db", "allow_cp949", "include_tests", "plan", "dry_run")
               and v is not None}
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


# ── 출력 ─────────────────────────────────────────────────────────────
def _emit(ctx: Ctx, data: Mapping[str, Any] | None, text: str) -> None:
    if ctx.json:
        envelope = {"ok": True, "command": ctx.command, "schema": SCHEMA_CLI,
                    "data": data if data is not None else {}}
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return
    if text:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _fail(args: argparse.Namespace | None, command: str, exc: DssError) -> int:
    as_json = bool(args is not None and getattr(args, "json", False))
    code = exc.exit_code
    if as_json:
        envelope = {"ok": False, "command": command, "schema": SCHEMA_CLI,
                    "error": exc.as_dict()}
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    else:
        sys.stderr.write(f"{exc.code}: {exc.message}\n")
        if exc.hint:
            sys.stderr.write(f"힌트: {exc.hint}\n")
    return code


# ── 명령 ─────────────────────────────────────────────────────────────
def cmd_init(ctx: Ctx) -> int:
    from .paths import root_id as compute_root_id
    pack = _load_pack(ctx)
    result = ledger.initialize(Path(ctx.db), root=ctx.root, rulepack_hash=pack.sha256,
                               policy_hash=ctx.policy.sha256, now=ctx.now)
    data = {"schema": SCHEMA_INIT, "db_path": str(result.db_path),
            "created": result.created, "schema_version": result.schema_version,
            "root": result.root, "root_id": result.root_id,
            "rulepack_hash": pack.sha256}
    text = (f"원장 {'생성' if result.created else '확인'}: {result.db_path}\n"
            f"root {result.root} ({result.root_id})\n"
            f"schema {result.schema_version} · rulepack {pack.sha256[:12]}")
    _emit(ctx, data, text)
    return EXIT_OK


def cmd_lint(ctx: Ctx) -> int:
    include = tuple(ctx.args.include or ())
    surface = _surface(ctx, include)
    pack = _load_pack(ctx)
    result, waivers = _run_lint(ctx, surface, pack)
    if getattr(ctx.args, "fail_on", None):
        mode = ctx.args.fail_on
        code = 0 if mode == "none" else linter.exit_for_lint(
            result.summary, fail_on=Severity("warn" if mode == "warn" else mode))
        result = models.LintResult(**{**result.__dict__, "exit_code": code})
    persisted = False
    if not getattr(ctx.args, "no_db", False):
        con = _open_db(ctx)
        try:
            run_id = _begin(ctx, con, "lint")
            snapshot_id = ledger.record_snapshot(con, surface, run_id=run_id, now=ctx.now,
                                                 rulepack_hash=pack.sha256,
                                                 policy_hash=ctx.policy.sha256)
            ledger.upsert_sources(con, surface, snapshot_id=snapshot_id, now=ctx.now)
            ledger.record_lint(con, result, snapshot_id=snapshot_id, run_id=run_id,
                               now=ctx.now, waivers=waivers)
            ledger.append_audit(con, run_id=run_id, event_type="lint",
                                subject_id=result.snapshot_id,
                                payload={"snapshot_id": result.snapshot_id,
                                         "errors": result.summary.errors,
                                         "warnings": result.summary.warnings,
                                         "exit_code": result.exit_code}, now=ctx.now)
            status = "ok" if result.exit_code == 0 else ("warn" if result.exit_code == 1
                                                         else "blocked")
            _finish(ctx, con, status, result.exit_code)
            persisted = True
        finally:
            con.close()
    data = _lint_data(ctx, result, persisted)
    _emit(ctx, data, _lint_text(ctx, result))
    out_raw = getattr(ctx.args, "out", None)
    if out_raw:
        text_mod.atomic_write_text(_out_path(ctx, out_raw), _lint_text(ctx, result))
    return result.exit_code


def _lint_data(ctx: Ctx, result, persisted: bool) -> Mapping[str, Any]:
    s = result.summary
    skipped: dict[str, int] = {}
    for skip in s.skipped:
        skipped[str(skip.reason)] = skipped.get(str(skip.reason), 0) + 1
    findings = []
    for finding in result.findings:
        entry = {
            "finding_id": finding.finding_id, "rule_id": finding.rule_id,
            "severity": str(finding.severity), "file": finding.file_path,
            "line_start": finding.line_start, "line_end": finding.line_end,
            "col_start": finding.col_start, "col_end": finding.col_end,
            "unit_kind": str(finding.unit_kind), "unit_key": finding.unit_key,
            "signal_ids": list(finding.signal_ids), "snippet_hash": finding.snippet_hash,
            "occurrences": finding.occurrences, "fix": finding.fix,
            "waived": finding.waived,
        }
        if not ctx.no_previews:
            entry["preview"] = finding.preview
        findings.append(entry)
    data: dict[str, Any] = {
        "schema": SCHEMA_LINT,
        "snapshot_id": result.snapshot_id,
        "root_id": result.root_id,
        "rulepack_hash": result.rulepack_hash,
        "policy_hash": result.policy_hash,
        "partial": result.partial,
        "summary": {
            "errors": s.errors, "warnings": s.warnings, "infos": s.infos,
            "waived": s.waived, "guards_suppressed": s.guards_suppressed,
            "files": s.files, "bytes": s.bytes, "units": s.units,
            "skipped": [{"reason": k, "count": v} for k, v in sorted(skipped.items())],
            "pairs_skipped": s.pairs_skipped,
        },
        "findings": findings,
        "exit_code": result.exit_code,
        "persisted": persisted,
    }
    if getattr(ctx.args, "show_guards", False):
        data["guards"] = [{"signal_id": g.signal_id, "guard_id": g.guard_id,
                           "effect": g.effect, "file": g.file_path, "line": g.line}
                          for g in result.guards]
    return data


def _lint_text(ctx: Ctx, result) -> str:
    lines = []
    for finding in result.findings:
        preview = "" if ctx.no_previews else f"  {finding.preview}"
        waived = " (waived)" if finding.waived else ""
        lines.append(f"{finding.rule_id} {finding.severity}{waived} "
                     f"{finding.file_path}:{finding.line_start}{preview}")
    s = result.summary
    lines.append(f"error {s.errors} · warn {s.warnings} · info {s.infos} · "
                 f"waived {s.waived} · 억제 {s.guards_suppressed} · units {s.units}")
    return "\n".join(lines)


def cmd_export(ctx: Ctx) -> int:
    if not getattr(ctx.args, "target", None):
        raise UsageError("DSS-U001", detail="--target")
    target = Target(ctx.args.target)
    fmt = ExportFormat(ctx.args.format)
    if getattr(ctx.args, "clipboard_text", False) and fmt is ExportFormat.MD:
        raise UsageError("DSS-U002", detail="--clipboard-text + --format md")
    channel = getattr(ctx.args, "channel", None)
    if channel and target is not Target.DUET_CHANNEL:
        raise UsageError("DSS-U002", detail=f"--channel + --target {target}")
    max_chars = getattr(ctx.args, "max_chars", None)
    if max_chars is not None and int(max_chars) < 1:
        raise UsageError("DSS-U001", detail="--max-chars")
    surface = _surface(ctx)
    pack = _load_pack(ctx)
    result, waivers = _run_lint(ctx, surface, pack)
    options = ExportOptions(
        target=target, fmt=fmt, channel=channel,
        skills=tuple(ctx.args.skill) if getattr(ctx.args, "skill", None) else None,
        lint_gate=GateMode(ctx.args.lint_gate),
        max_chars=max_chars,
        strip_controls=bool(getattr(ctx.args, "strip_controls", False)),
        allow_local_only=bool(getattr(ctx.args, "allow_local_only", False)),
        redact_secrets=True,
        include_text_in_json=bool(getattr(ctx.args, "include_text", False)),
        no_timestamp=bool(getattr(ctx.args, "no_timestamp", False)),
    )
    if getattr(ctx.args, "clipboard_text", False):
        units = exporter.build_units(surface, target, options=options, policy=ctx.policy)
        if len(units) != 1:
            raise UsageError("DSS-U002", detail=f"clipboard units {len(units)}")
    run_id = _new_run_id(ctx.now)
    result = exporter.export(surface, options, policy=ctx.policy, lint=result,
                             now=ctx.now, run_id=run_id)
    out_path = getattr(ctx.args, "out", None)
    write_path = None
    if out_path and not result.blocked:
        write_path = str(_out_path(ctx, out_path))
    if not getattr(ctx.args, "no_record", False):
        con = _open_db(ctx)
        try:
            run_id = _begin(ctx, con, "export")
            snapshot_id = ledger.record_snapshot(con, surface, run_id=run_id, now=ctx.now,
                                                 rulepack_hash=pack.sha256,
                                                 policy_hash=ctx.policy.sha256)
            ledger.upsert_sources(con, surface, snapshot_id=snapshot_id, now=ctx.now)
            export_id = ledger.record_export(con, result, snapshot_id=snapshot_id,
                                             run_id=run_id, now=ctx.now, fmt=str(fmt),
                                             out_path=write_path)
            result = models.ExportResult(**{**result.__dict__, "export_id": export_id})
            ledger.append_audit(con, run_id=run_id, event_type="export",
                                subject_id=result.export_id,
                                payload={"target": str(target), "blocked": result.blocked,
                                         "chars": result.chars,
                                         "redactions": result.redactions},
                                now=ctx.now)
            _finish(ctx, con, "blocked" if result.blocked else "ok",
                    2 if result.blocked else 0)
        finally:
            con.close()
    if result.blocked:
        raise PolicyError("DSS-P001", detail=result.block_reason or "")
    if write_path:
        text_mod.atomic_write_text(Path(write_path), result.text)
    data = _export_data(ctx, result, options)
    body = result.text
    if getattr(ctx.args, "clipboard_text", False):
        _emit(ctx, data, body.rstrip("\n"))
    elif ctx.json:
        _emit(ctx, data, "")
    elif write_path:
        _emit(ctx, data, f"{write_path} ({result.chars}자, {result.lines}줄)")
    else:
        _emit(ctx, data, body.rstrip("\n"))
    return EXIT_OK


def _export_data(ctx: Ctx, result, options: ExportOptions) -> Mapping[str, Any]:
    include_text = bool(getattr(ctx.args, "include_text", False))
    if ctx.json and not getattr(ctx.args, "out", None):
        include_text = True
    data = dict(exporter.compose_json(result, include_text=include_text))
    data["format"] = str(options.fmt)
    data["schema"] = "dss-export/1"
    if not include_text:
        for unit in data.get("units", []):
            unit.pop("text", None)
    return data


def cmd_bundle(ctx: Ctx) -> int:
    surface = _surface(ctx)
    pack = _load_pack(ctx)
    lint_result, _waivers = _run_lint(ctx, surface, pack)
    plan = bundler.plan_bundle(surface, policy=ctx.policy, lint=lint_result,
                               include=tuple(ctx.args.include or ()),
                               exclude=tuple(ctx.args.exclude or ()))
    if getattr(ctx.args, "plan", False):
        table = _plan_table(plan)
        _emit(ctx, {"schema": SCHEMA_BUNDLE, "plan": {
            "keep": [{"name": n, "reason": r} for n, r in plan.keep],
            "merge": [{"name": n, "into": i, "reason": r} for n, i, r in plan.merge],
            "drop": [{"name": n, "reason": r} for n, r in plan.drop]},
            "lint": _lint_findings_summary(lint_result)}, table)
        return EXIT_OK
    if not exporter.lint_gate_passed(lint_result, GateMode(ctx.args.lint_gate)):
        raise PolicyError("DSS-P001", detail=f"린트 ERROR {lint_result.summary.errors}건")
    out_dir = _out_path(ctx, ctx.args.out, allow_dir=True) or (ctx.root / "duet-bundle")
    dry_run = bool(getattr(ctx.args, "dry_run", False))
    result = bundler.build_bundle(surface, out_dir, plan=plan, lint=lint_result,
                                  policy=ctx.policy, force=bool(ctx.args.force),
                                  dry_run=dry_run, now=ctx.now,
                                  no_timestamp=bool(getattr(ctx.args, "no_timestamp", False)))
    if not dry_run:
        con = _open_db(ctx)
        try:
            run_id = _begin(ctx, con, "bundle")
            snapshot_id = ledger.record_snapshot(con, surface, run_id=run_id, now=ctx.now,
                                                 rulepack_hash=pack.sha256,
                                                 policy_hash=ctx.policy.sha256)
            ledger.upsert_sources(con, surface, snapshot_id=snapshot_id, now=ctx.now)
            ledger.record_bundle(con, result, snapshot_id=snapshot_id, run_id=run_id,
                                 now=ctx.now)
            ledger.append_audit(con, run_id=run_id, event_type="bundle",
                                subject_id=result.bundle_id,
                                payload={"skills": result.skills,
                                         "dropped": result.dropped,
                                         "total_bytes": result.total_bytes}, now=ctx.now)
            _finish(ctx, con, "ok", 0)
        finally:
            con.close()
    data = {"schema": SCHEMA_BUNDLE, "bundle_id": result.bundle_id,
            "out_dir": str(result.out_dir), "manifest_path": str(result.manifest_path),
            "manifest_sha256": result.manifest_sha256,
            "files": [{"path": e.rel_path, "sha256": e.sha256, "bytes": e.bytes}
                      for e in result.files],
            "skills": result.skills, "dropped": result.dropped,
            "merged": [{"name": n, "into": i} for n, i, _r in plan.merge],
            "total_bytes": result.total_bytes, "blocked": result.blocked,
            "block_reason": result.block_reason,
            "lint": _lint_findings_summary(lint_result)}
    _emit(ctx, data, _bundle_text(result, plan))
    return EXIT_OK


def _lint_findings_summary(lint_result) -> Mapping[str, Any]:
    s = lint_result.summary
    return {"errors": s.errors, "warnings": s.warnings, "infos": s.infos,
            "waived": s.waived}


def _plan_table(plan) -> str:
    rows = []
    for name, reason in plan.keep:
        rows.append((name, "keep", reason))
    for name, into, reason in plan.merge:
        rows.append((name, f"merge → {into}", reason))
    for name, reason in plan.drop:
        rows.append((name, "drop", reason))
    order = {"keep": 0, "merge": 1, "drop": 2}
    rows.sort(key=lambda r: (order[r[1].split()[0]], r[0].casefold()))
    width = max([len(r[0]) for r in rows] + [5])
    lines = [f"{'skill'.ljust(width)}  keep/merge/drop  이유"]
    for name, action, reason in rows:
        lines.append(f"{name.ljust(width)}  {action.ljust(15)}  {reason}")
    return "\n".join(lines)


def _bundle_text(result, plan) -> str:
    lines = [f"묶음: {result.out_dir}",
             f"유지 {len(plan.keep)} / 병합 {len(plan.merge)} / 제외 {len(plan.drop)}",
             f"manifest {result.manifest_sha256[:12]} · {result.total_bytes} bytes"]
    for entry in result.files:
        lines.append(f"  {entry.rel_path}  {entry.bytes}B")
    return "\n".join(lines)


def cmd_drift(ctx: Ctx) -> int:
    surface = _surface(ctx)
    raw_targets = list(ctx.args.target or [str(Target.CLAUDE_AI)])
    try:
        targets = [Target(t) for t in raw_targets]
    except ValueError as exc:
        raise UsageError("DSS-U001", detail=f"--target {str(exc)[:40]}") from exc
    fail_on = [DriftState.CHANGED]
    if getattr(ctx.args, "fail_on", None):
        try:
            fail_on = [DriftState(x.strip()) for x in str(ctx.args.fail_on).split(",")
                       if x.strip()]
        except ValueError as exc:
            raise UsageError("DSS-U001", detail=f"--fail-on {str(exc)[:40]}") from exc
        if not fail_on:
            raise UsageError("DSS-U001", detail="--fail-on")
    max_age = getattr(ctx.args, "max_age_days", None)
    if max_age is not None and int(max_age) < 0:
        raise UsageError("DSS-U001", detail="--max-age-days")
    con = _open_db(ctx)
    try:
        run_id = _begin(ctx, con, "drift")
        tracked = ledger.tracked_units(con, targets=targets)
        result = drift_mod.evaluate_drift(surface, tracked, now=ctx.now,
                                         policy=ctx.policy, targets=targets,
                                         fail_on=fail_on,
                                         max_age_days=getattr(ctx.args, "max_age_days", None))
        if not getattr(ctx.args, "no_record", False):
            for entry in result.entries:
                ledger.append_drift(con, entry, now=ctx.now)
        ledger.append_audit(con, run_id=run_id, event_type="drift",
                            subject_id="drift",
                            payload={"counts": dict(result.counts),
                                     "exit_code": result.exit_code}, now=ctx.now)
        code = 0 if getattr(ctx.args, "allow_drift", False) else result.exit_code
        _finish(ctx, con, "warn" if code else "ok", code)
        if not tracked:
            ctx.warnings.append("DSS-W004")
    finally:
        con.close()
    data = {"schema": SCHEMA_DRIFT, "checked_at": result.checked_at,
            "max_age_days": int(ctx.policy.get("drift.max_age_days", 30)
                                if getattr(ctx.args, "max_age_days", None) is None
                                else ctx.args.max_age_days),
            "counts": dict(result.counts),
            "entries": [{"unit_kind": str(e.unit_kind), "unit_key": e.unit_key,
                         "target": str(e.target), "state": str(e.state),
                         "source_rel_path": e.source_rel_path,
                         "tracked_sha256": e.tracked_sha256,
                         "current_sha256": e.current_sha256,
                         "tracked_export_sha256": e.tracked_export_sha256,
                         "last_export_at": e.last_export_at, "age_days": e.age_days,
                         "detail": dict(e.detail)} for e in result.entries],
            "exit_code": code}
    text = _drift_text(ctx, result)
    out_raw = getattr(ctx.args, "out", None)
    if out_raw:
        text_mod.atomic_write_text(_out_path(ctx, out_raw), text)
    _emit(ctx, data, text)
    if not ctx.quiet:
        for code_name in ctx.warnings:
            sys.stderr.write(f"{code_name}\n")
    return code


def _drift_text(ctx: Ctx, result) -> str:
    counts = result.counts
    lines = [" ".join(f"{k} {counts.get(k, 0)}" for k in
                      ("tracked", "changed", "stale", "orphaned", "untracked"))]
    for entry in result.entries:
        location = entry.source_rel_path or "—"
        age = f"({entry.age_days}일 전 export)" if entry.age_days is not None else ""
        lines.append(f"{entry.state}  {entry.unit_kind}  {entry.unit_key}  {location}  {age}".strip())
    return "\n".join(lines)


def cmd_status(ctx: Ctx) -> int:
    if getattr(ctx.args, "no_db", False):
        surface = _surface(ctx)
        data = _status_empty(ctx, surface)
        _emit(ctx, data, _status_text(ctx, data))
        return EXIT_OK
    con = _open_db(ctx, readonly=True)
    try:
        snapshot = ledger.status_snapshot(con, targets=[Target(t) for t in Target])
    finally:
        con.close()
    data = {"schema": SCHEMA_STATUS}
    data.update(snapshot)
    if snapshot.get("chain", {}).get("state") == "broken":
        # JSON은 **봉투 1개**가 계약이다(§10.5). 상태를 먼저 내보내면 파서가 두 번째 객체를
        # 읽지 않아 오류를 놓치거나 첫 객체를 성공으로 오해한다.
        if not ctx.json:
            _emit(ctx, data, _status_text(ctx, data))
        raise LedgerError("DSS-D004", detail=str(snapshot["chain"].get("broken_at")))
    _emit(ctx, data, _status_text(ctx, data))
    return EXIT_OK


def _status_empty(ctx: Ctx, surface) -> Mapping[str, Any]:
    return {
        "schema": SCHEMA_STATUS, "root": str(ctx.root), "root_id": surface.root_id,
        "db_path": str(ctx.db), "schema_version": models.SCHEMA_VERSION,
        "tool_version": TOOL_VERSION, "rulepack_hash": "",
        "sources": {"files": len(surface.sources),
                    "bytes": sum(d.bytes_len for d in surface.sources),
                    "skills": len(surface.skills), "rules": len(surface.rules),
                    "channels": len(surface.channels)},
        "chain": {"state": "absent", "checked": 0, "head": "", "broken_at": None},
        "last_snapshot": None, "last_lint": None,
        "finding_delta": {"new": 0, "resolved": 0, "persisting": 0},
        "last_export": None, "last_bundle": None,
        "drift": {"tracked": 0, "changed": 0, "stale": 0, "orphaned": 0, "untracked": 0},
    }


def _status_text(ctx: Ctx, data: Mapping[str, Any]) -> str:
    sources = data.get("sources") or {}
    chain = data.get("chain") or {}
    lines = [f"{TOOL_NAME} {TOOL_VERSION} · root {data.get('root')} "
             f"({str(data.get('root_id', ''))[:8]})",
             f"원장 {data.get('db_path')} · schema {data.get('schema_version')} · "
             f"chain {chain.get('state')} ({chain.get('checked')} events, "
             f"head {str(chain.get('head') or '')[:4]}…)"]
    snap = data.get("last_snapshot")
    lines.append("마지막 스냅샷  " + (f"{snap['snapshot_id']}  {snap['created_at']}  "
                                    f"{snap['sources']}파일 {snap['bytes']}B"
                                    if snap else "—"))
    lint = data.get("last_lint")
    delta = data.get("finding_delta") or {}
    lines.append("마지막 린트    " + (f"error {lint['errors']} · warn {lint['warnings']} · "
                                    f"info {lint['infos']} · waived {lint['waived']}   "
                                    f"(새 {delta.get('new')} / 해소 {delta.get('resolved')})"
                                    if lint else "—"))
    exp = data.get("last_export")
    lines.append("마지막 export  " + (f"{exp['target']} · {exp['chars']}자 · "
                                    f"{exp['created_at']}" if exp else "—"))
    bundle = data.get("last_bundle")
    lines.append("마지막 묶음    " + (f"{bundle['out_dir']} · {bundle['skills']}스킬 · "
                                    f"{bundle['created_at']}" if bundle else "—"))
    drift = data.get("drift") or {}
    lines.append("드리프트       " + " · ".join(f"{k} {drift.get(k, 0)}" for k in
                                             ("changed", "orphaned", "tracked", "untracked")))
    return "\n".join(lines)


def cmd_doctor(ctx: Ctx) -> int:
    result = doctor_mod.run_doctor(ctx.root, db_path=Path(ctx.db),
                                   rules_path=ctx.rules_path, policy=ctx.policy,
                                   now=ctx.now)
    data = {"schema": SCHEMA_DOCTOR, "checks": result.checks,
            "summary": result.summary, "exit_code": result.exit_code}
    lines = [f"{c['id']} {c['status'].upper()} {c['detail']}" for c in result.checks]
    lines.append(f"PASS {result.summary['pass']} · WARN {result.summary['warn']} · "
                 f"FAIL {result.summary['fail']}")
    _emit(ctx, data, "\n".join(lines))
    return result.exit_code


def cmd_selftest(ctx: Ctx) -> int:
    result = selftest_mod.run_selftest(policy=ctx.policy, keep=bool(ctx.args.keep),
                                       now=ctx.now)
    data = {"schema": SCHEMA_SELFTEST, "cases": result.cases,
            "summary": result.summary, "exit_code": result.exit_code}
    if getattr(ctx.args, "keep", False) and result.kept_path:
        data["kept_path"] = result.kept_path
    lines = [f"{c['id']} {c['status'].upper()} {c['detail']}" for c in result.cases]
    lines.append(f"PASS {result.summary['pass']} · FAIL {result.summary['fail']}")
    if getattr(ctx.args, "keep", False) and result.kept_path:
        lines.append(f"남긴 경로: {result.kept_path}")
    _emit(ctx, data, "\n".join(lines))
    return result.exit_code


# ── version·help ─────────────────────────────────────────────────────
def _emit_version(args: argparse.Namespace | None) -> int:
    as_json = bool(args is not None and getattr(args, "json", False))
    if as_json:
        sys.stdout.write(json.dumps({"ok": True, "command": "version",
                                     "schema": SCHEMA_CLI, "data": {
                                         "version": TOOL_VERSION,
                                         "tool": TOOL_NAME}}, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(f"{TOOL_NAME} {TOOL_VERSION}\n")
    return EXIT_OK


DISPATCH = {
    "init": cmd_init,
    "lint": cmd_lint,
    "export": cmd_export,
    "bundle": cmd_bundle,
    "drift": cmd_drift,
    "status": cmd_status,
    "doctor": cmd_doctor,
    "selftest": cmd_selftest,
}


def main(argv: Sequence[str] | None = None) -> int:
    _reconfigure_streams()
    args: argparse.Namespace | None = None
    close_status, close_code = "failed", EXIT_BLOCK
    try:
        parser_obj = build_parser()
        args = parser_obj.parse_args(argv)
        if getattr(args, "version", False):
            return _emit_version(args)
        command = getattr(args, "command", None)
        if not command:
            parser_obj.print_help(sys.stdout)
            return EXIT_OK
        if command not in DISPATCH:  # pragma: no cover
            raise UsageError("DSS-U001", detail=str(command))
        ctx = Ctx(args)
        return DISPATCH[command](ctx)
    except DssError as exc:
        close_status, close_code = "failed", exc.exit_code
        return _fail(args, getattr(args, "command", None) or "?", exc)
    except KeyboardInterrupt:
        close_status, close_code = "interrupted", EXIT_SIGINT
        return EXIT_SIGINT
    except SystemExit as exc:  # argparse --help/--version
        close_status, close_code = "ok", EXIT_OK
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_OK
    except sqlite3.Error as exc:
        close_status, close_code = "failed", EXIT_BLOCK
        return _fail(args, getattr(args, "command", None) or "?",
                     InternalError("DSS-D005", detail=str(exc)))
    except OSError as exc:
        close_status, close_code = "failed", EXIT_USAGE
        return _fail(args, getattr(args, "command", None) or "?",
                     InputError("DSS-E009", detail=str(exc)))
    except RecursionError:
        close_status, close_code = "failed", EXIT_BLOCK
        return _fail(args, getattr(args, "command", None) or "?", PolicyError("DSS-P007"))
    except Exception as exc:  # noqa: BLE001
        close_status, close_code = "failed", EXIT_BLOCK
        if args is not None and getattr(args, "verbose", False):
            traceback.print_exc(file=sys.stderr)
        return _fail(args, getattr(args, "command", None) or "?",
                     InternalError("DSS-X001", detail=str(exc)))
    finally:
        _close_running(args, close_status, close_code)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
