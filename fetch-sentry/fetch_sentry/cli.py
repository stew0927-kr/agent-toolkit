"""argparse·명령 디스패치·파일/네트워크 경계·text/md/json 렌더·종료 코드."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import detector as D
from . import extractor as E
from . import ledger as L
from . import policy as P
from .models import (
    ACCEPTABLE, DEFAULT_UA, AcceptSpec, BaselineState, Contract, FSError,
    InputError, InternalError, Item, LedgerError, NetworkError, RawDoc, Report, Severity,
    StoreError, TargetError, UsageError, Verdict, format_ts, now_utc, parse_ts,
    redact_url, sha256_hex, verdict_for,
)

SCHEMA = "fs-cli/1"
_JOURNAL_SCHEMA = "fs-journal/1"

PREVIEW_ESCAPE = re.compile(
    "[\x00-\x1f\x7f-\x9f"
    "\u061c"
    "\u200b-\u200f\ufeff"
    "\u202a-\u202e\u2066-\u2069"
    "\U000e0000-\U000e007f]"
)
_PREVIEW_SECRET = re.compile(
    r"\b(sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}|[A-Fa-f0-9]{32,})\b"
)


# ---------------------------------------------------------------------------
# 스트림·오류·출력
# ---------------------------------------------------------------------------
def _setup_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):        # pragma: no cover
            pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:                   # type: ignore[override]
        raise UsageError(message, code="FS-U001", hint=self.format_usage().strip())


def sanitize_preview(text: str, *, limit: int = 160) -> str:
    """제어·bidi·zero-width 이스케이프 + 개행 접기 + 시크릿 마스킹 + 160자 절단."""
    if not text:
        return ""
    value = PREVIEW_ESCAPE.sub(lambda m: f"\\x{ord(m.group(0)):02x}"
                               if ord(m.group(0)) < 256 else f"\\u{ord(m.group(0)):04x}",
                               text)
    value = value.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    value = value.replace("\u00a0", " ")
    value = value.replace("![", "!\\[").replace("](", "]\\(")
    value = value.replace("<", "\\<").replace(">", "\\>").replace("`", "\\`")
    value = _PREVIEW_SECRET.sub("<redacted>", value)
    if len(value) > limit:
        value = value[:limit] + "…"
    return value


def write_atomic(path: Path, data: str | bytes, *, newline: str = "\n",
                 mode: int = 0o600) -> None:
    if isinstance(data, str):
        payload = data.replace("\r\n", "\n").replace("\r", "\n")
        if newline != "\n":
            payload = payload.replace("\n", newline)
        raw = payload.encode("utf-8")
    else:
        raw = data
    try:
        L._write_atomic_bytes(Path(path), raw, mode=mode)
    except StoreError:
        raise
    except OSError as exc:                                   # pragma: no cover
        raise StoreError(f"cannot write {path}: {exc}", code="FS-S008") from exc


def _emit_error(err: FSError, *, as_json: bool, verbose: bool) -> int:
    if as_json:
        payload = {
            "schema": SCHEMA, "ok": False, "command": _CURRENT_COMMAND[0],
            "exit": int(err.exit_code),
            "error": {"kind": err.kind, "code": err.code, "message": err.message,
                      "where": err.where, "hint": err.hint,
                      "partial_report": None},
        }
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        where = f" {err.where}" if err.where else ""
        sys.stderr.write(f"fetch-sentry: {err.code}{where}: {err.message}\n")
        if err.hint and not _QUIET[0]:
            sys.stderr.write(f"  hint: {err.hint}\n")
    if verbose:
        import traceback
        traceback.print_exc()
    return int(err.exit_code)


_CURRENT_COMMAND = ["fetch-sentry"]
_QUIET = [False]
_VERBOSE = [False]


# ---------------------------------------------------------------------------
# 렌더
# ---------------------------------------------------------------------------
_COLORS = {"OK": "\x1b[32m", "EMPTY": "\x1b[31m", "PARTIAL": "\x1b[31m",
           "BLOCKED_PAGE": "\x1b[31m", "DRIFT": "\x1b[33m", "SUSPECT": "\x1b[33m",
           "POLICY": "\x1b[31m", "INTEGRITY": "\x1b[31m"}
_RESET = "\x1b[0m"


def _banner(report: Report, color: bool) -> str:
    text = f"{str(report.verdict):<10}"
    if color:
        return _COLORS.get(str(report.verdict), "") + text + _RESET
    return text


def render_text(report: Report, *, quiet: bool = False, color: bool = False) -> str:
    lines: list[str] = []
    lines.append(f"fetch-sentry  {report.target or '-'}  (contract {report.contract})")
    lines.append("")
    metrics = report.metrics
    count = metrics.item_count if metrics else 0
    expected = metrics.expected_min if metrics else 0
    run = f"run #{report.run_id}" if report.run_id else "run -"
    lines.append(f"  {_banner(report, color)} {count} items  (min {expected})"
                 f"     {run}  seq {report.seq if report.seq is not None else '-'}")
    if metrics and metrics.methods:
        parts = [f"{name} {value}/{count}" for name, value in sorted(metrics.methods.items())
                 if name != "_items"]
        if parts:
            lines.append("  method    " + "  ".join(parts))
    if report.metrics and report.metrics.last_ok_at:
        lines.append(f"  baseline  {report.metrics.last_ok_at} "
                     f"({report.metrics.baseline_age_hours}h ago)")
    if report.verdict is not Verdict.OK:
        why = _why(report)
        if why:
            lines.append(f"  why       {why}")
    lines.append("")
    if report.findings:
        lines.append("  findings")
        for finding in report.findings[:10]:
            flag = " (accepted)" if finding.accepted else ""
            lines.append(f"            {finding.code} {finding.severity} "
                         f"{finding.sub_code:<14} {sanitize_preview(finding.detail, limit=120)}"
                         f"{flag}")
        if len(report.findings) > 10:
            lines.append(f"            … +{len(report.findings) - 10} more")
    else:
        lines.append("  findings  none")
    if report.warnings:
        lines.append("  warnings  " + ", ".join(report.warnings[:8]))
    else:
        lines.append("  warnings  none")
    if report.needs_attention:
        lines.append("  attention true")
    if report.snapshot_path:
        lines.append("")
        lines.append(f"  snapshot  {report.snapshot_path}")
    if report.replayed:
        lines.append("  replay    same input already recorded")
    if report.dry_run:
        lines.append("  dry-run   nothing was recorded")
    return "\n".join(lines) + "\n"


def _why(report: Report) -> str:
    metrics = report.metrics
    if metrics is None:
        return ""
    if report.verdict is Verdict.EMPTY:
        return (f"item_count {metrics.item_count}, anchor_count {metrics.anchor_count} — "
                "anchors matched but no required field filled")
    if report.verdict is Verdict.PARTIAL:
        parts = [f"{field} {count} missing"
                 for field, count in sorted(metrics.missing_by_field.items())]
        return ", ".join(parts)
    if report.verdict is Verdict.BLOCKED_PAGE:
        return "reachability check failed — retry is not the fix"
    if report.dry_run:
        return "preview only"
    return ""


def render_markdown(report: Report, *, quiet: bool = False) -> str:
    metrics = report.metrics
    count = metrics.item_count if metrics else 0
    expected = metrics.expected_min if metrics else 0
    lines = [f"# fetch-sentry — {report.target}", "",
             f"- verdict: **{report.verdict}** (exit {report.exit})",
             f"- contract: `{report.contract}`",
             f"- items: {count} (min {expected})",
             f"- run: {report.run_id} (seq {report.seq})", ""]
    if report.findings:
        lines.append("| code | severity | sub | field | detail |")
        lines.append("|---|---|---|---|---|")
        for finding in report.findings:
            lines.append(f"| {finding.code} | {finding.severity} | {finding.sub_code} | "
                         f"{finding.field or '-'} | {sanitize_preview(finding.detail)} |")
    else:
        lines.append("No findings.")
    if report.warnings:
        lines.append("")
        lines.append("Warnings: " + ", ".join(report.warnings))
    return "\n".join(lines) + "\n"


def _report_payload(report: Report, *, no_timestamp: bool) -> dict[str, Any]:
    data = report.to_json()
    if no_timestamp:
        data["generated_at"] = None
    return data


def _emit_report(report: Report, *, fmt: str, out: Path | None, json_mode: bool,
                 quiet: bool = False, no_timestamp: bool = False) -> None:
    if json_mode or fmt == "json":
        payload = {"schema": SCHEMA, "ok": int(report.exit) == 0, "command": "check",
                   "exit": int(report.exit),
                   "data": _report_payload(report, no_timestamp=no_timestamp)}
        text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
    elif fmt == "journal":
        text = json.dumps(_journal(report), ensure_ascii=False) + "\n"
    elif fmt == "md":
        text = render_markdown(report, quiet=quiet)
    else:
        color = (not json_mode) and getattr(sys.stdout, "isatty", lambda: False)() \
            and not os.environ.get("NO_COLOR")
        text = render_text(report, quiet=quiet, color=color)
    if out is not None:
        write_atomic(out, text)
    else:
        sys.stdout.write(text)


def _journal(report: Report) -> dict[str, Any]:
    return {
        "schema": _JOURNAL_SCHEMA,
        "run": report.target,
        "run_id": report.run_id,
        "at": report.generated_at,
        "verdict": str(report.verdict),
        "exit": int(report.exit),
        "codes": list(report.codes),
        "body_sha256": report.source.get("body_sha256"),
        "item_count": report.metrics.item_count if report.metrics else 0,
        "step": "collect",
        "intent": f"{report.target} 1회 수집",
        "complete": f"{report.verdict}: {report.primary_code or '-'}",
    }


def _print_json(command: str, exit_code: int, data: Mapping[str, Any]) -> None:
    payload = {"schema": SCHEMA, "ok": int(exit_code) == 0, "command": command,
               "exit": int(exit_code), "data": dict(data)}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=1) + "\n")


# ---------------------------------------------------------------------------
# 경계
# ---------------------------------------------------------------------------
def _guard_network(url: str | None, *, allow_network_flag: bool = True) -> bool:
    if url is None:
        return False
    if os.environ.get("FS_OFFLINE") == "1":
        raise NetworkError("offline mode (FS_OFFLINE=1) refuses --url", code="FS-N002",
                           hint="use --html or --file")
    return True


def _root(args: argparse.Namespace) -> Path:
    raw = getattr(args, "root", None) or os.environ.get("FS_ROOT") or "."
    return Path(os.path.realpath(os.path.abspath(os.path.expanduser(str(raw)))))


def _db(args: argparse.Namespace) -> Path:
    return L.resolve_db_path(getattr(args, "db", None), _root(args))


def _require_reason(args: argparse.Namespace, flag: str) -> str:
    reason = getattr(args, "reason", None)
    if not reason or len(reason.strip()) < 20:
        raise UsageError(f"{flag} requires --reason of 20+ characters", code="FS-U007",
                         hint="say why the exception is needed")
    return reason.strip()


def _policy(args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    overrides = [item for item in (getattr(args, "set", None) or [])]
    allow_high = bool(getattr(args, "allow_high_limits", False))
    if allow_high:
        _require_reason(args, "--allow-high-limits")
    policy, digest = P.load_policy(getattr(args, "policy", None), overrides,
                                   root=_root(args), allow_high_limits=allow_high)
    if getattr(args, "allow_private", False):
        _require_reason(args, "--allow-private")
        policy["network"]["allow_private"] = True
    if getattr(args, "allow_insecure", False):
        _require_reason(args, "--allow-insecure")
        policy["network"]["verify_tls"] = False
    return policy, digest


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------
def _load_contract_for(args: argparse.Namespace, db: Path, target: str,
                       policy: Mapping[str, Any]) -> tuple[Contract, bool]:
    """(contract, mismatch_with_registered). 계약 파일이 없으면 원장의 등록 계약을 쓴다."""
    path = getattr(args, "contract", None)
    if path:
        contract = P.load_contract(path, root=_root(args),
                                   allow_high_limits=bool(
                                       getattr(args, "allow_high_limits", False)))
        info = L.contract_json_for_target(db, target) if db.exists() else None
        mismatch = bool(info is not None and info[1] != contract.sha256)
        return contract, mismatch
    info = L.contract_json_for_target(db, target) if db.exists() else None
    if info is None:
        raise TargetError(f"target {target!r} is not registered", code="FS-T001",
                          hint="init --register NAME --contract FILE")
    contract = P.load_contract_text(info[0], source_path=target)
    return contract, contract.sha256 != info[1]


def _obtain(args: argparse.Namespace, contract: Contract, policy: Mapping[str, Any],
            db: Path, *, now: str) -> tuple[RawDoc, dict[str, Any], list[str]]:
    warnings: list[str] = []
    meta: dict[str, Any] = {"called": False}
    root = _root(args)
    limits = P.limits_of(policy)
    url = getattr(args, "url", None)
    if url:
        _guard_network(url, allow_network_flag=True)
        scheme, port, host, _path = E.validate_url(url)
        allow_private = bool(P.get(policy, "network.allow_private", False))
        allowed_host, host_sub, _detail = P.host_allowed(
            host, policy, addresses=E._host_addresses(host, port),
            allow_private=allow_private)
        if not allowed_host:
            raw = RawDoc(body=None, sha256="", mode="url", source=redact_url(url),
                         status=None, error=f"policy:{host_sub}",
                         warnings=tuple(warnings))
            meta["called"] = False
            return raw, meta, warnings
        robots_policy = getattr(args, "robots", None) or contract.robots.value
        decision_allowed = True
        if robots_policy == "off":
            _require_reason(args, "--robots off")
            warnings.append("robots_off")
        elif robots_policy in ("strict", "warn"):
            decision_allowed, robots_warnings, robots_error = _robots_gate(
                db, url, policy, now,
                persist=not (getattr(args, "dry_run", False)
                             or getattr(args, "no_record", False)))
            warnings.extend(robots_warnings)
            if not decision_allowed and robots_policy == "strict":
                raw = RawDoc(body=None, sha256="", mode="url", source=redact_url(url),
                             status=None, error=f"policy:{robots_error or 'robots'}",
                             warnings=tuple(warnings))
                meta["called"] = False
                return raw, meta, warnings
            if not decision_allowed:
                warnings.append("robots_overridden")
                meta["robots_denied"] = True
        ua = str(P.get(policy, "network.user_agent", DEFAULT_UA))
        row = L.get_robots(db, host, ua) if db.exists() else None
        if row is None and not getattr(args, "dry_run", False) \
                and not getattr(args, "no_record", False):
            row = L.ensure_robots_row(db, host, ua, now)
        try:
            L.touch_host(db, host, ua, now,
                         float(P.get(policy, "network.min_interval_s", 2.0)),
                         row.crawl_delay if row is not None else None)
        except Exception as exc:                             # RateLimited
            if getattr(exc, "wait_s", None) is not None:
                raw = RawDoc(body=None, sha256="", mode="url", source=redact_url(url),
                             status=None, error="policy:min_interval",
                             warnings=tuple(warnings))
                meta["called"] = False
                return raw, meta, warnings
            raise
        allow_private = bool(P.get(policy, "network.allow_private", False))
        raw = E.fetch_url(url, policy=policy, contract=contract, allow_network=True,
                          robots=None, limits=limits, allow_private=allow_private)
        meta["called"] = raw.body is not None or raw.status is not None
        meta["requested_url"] = redact_url(url)
        return raw, meta, warnings
    if getattr(args, "html", None):
        source = args.html
        if source == "-":
            body = sys.stdin.buffer.read()
            raw = RawDoc(body=body, sha256=sha256_hex(body), mode="html",
                         source="<stdin>", content_type="text/html",
                         bytes_raw=len(body), bytes_body=len(body))
        else:
            path = E.resolve_input(source, root,
                                   allow_outside=bool(getattr(args,
                                                              "allow_outside_root", False)))
            if path.resolve() == _db(args).resolve():
                raise UsageError("input file is the ledger itself", code="FS-U001",
                                 hint="pass --html/--file for the page, --db for the ledger")
            if getattr(args, "allow_outside_root", False):
                _require_reason(args, "--allow-outside-root")
                warnings.append("outside_root")
            raw = E.read_local_file(path, limits=limits,
                                    expect_sha256=getattr(args, "expect_sha256", None))
            raw = RawDoc(**{**{f: getattr(raw, f) for f in raw.__slots__},
                            "mode": "html"})
        meta["called"] = False
        return raw, meta, warnings
    if getattr(args, "file", None):
        if getattr(args, "allow_outside_root", False):
            _require_reason(args, "--allow-outside-root")
            warnings.append("outside_root")
        path = E.resolve_input(args.file, root,
                               allow_outside=bool(getattr(args, "allow_outside_root",
                                                          False)))
        if path.resolve() == _db(args).resolve():
            # 자기 원장을 입력으로 판정하지 않는다(바이트가 SQLite 파일이다).
            raise UsageError("input file is the ledger itself", code="FS-U001",
                             hint="pass --html/--file for the page, --db for the ledger")
        raw = E.read_local_file(path, limits=limits,
                                expect_sha256=getattr(args, "expect_sha256", None))
        meta["called"] = False
        return raw, meta, warnings
    raise UsageError("one of --url/--html/--file is required", code="FS-U001")


def _robots_gate(db: Path, url: str, policy: Mapping[str, Any], now: str,
                 *, persist: bool = True) -> tuple[bool, list[str], str | None]:
    """robots 캐시·획득·판정. 반환: (allowed, warnings, sub_code)."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    scheme = (parts.scheme or "https").lower()
    ua = str(P.get(policy, "network.user_agent", DEFAULT_UA))
    warnings: list[str] = []
    row = L.get_robots(db, host, ua) if db.exists() else None
    text: str | None = None
    rules = None
    try:
        if row is not None and parse_ts(row.expires_at) > parse_ts(now):
            rules = P.RobotsRules(rules=row.rules, crawl_delay=row.crawl_delay,
                                  allow_all=row.allow_all,
                                  disallow_all=row.disallow_all)
        if rules is None:
            fetched = E.fetch_robots(host, scheme, policy=policy, allow_network=True,
                                     allow_private=bool(P.get(policy,
                                                              "network.allow_private", False)),
                                     now=now)
            text = fetched.text
            rules = fetched.rules
            if fetched.error:
                warnings.append(f"robots_{fetched.error}")
            ttl = int(P.get(policy, "network.robots_ttl_h", 24))
            import datetime as _dt
            expires = format_ts(parse_ts(now) + _dt.timedelta(hours=ttl))
            if persist and L.robots_table_present(db):
                L.put_robots(db, L.RobotsRow(
                    host=host[:255], ua=ua[:200], fetched_at=now, expires_at=expires,
                    http_status=fetched.http_status, body_sha256=fetched.body_sha256,
                    allow_all=rules.allow_all, disallow_all=rules.disallow_all,
                    crawl_delay=rules.crawl_delay, rules=rules.rules,
                    last_fetch_at=row.last_fetch_at if row else None,
                    error=fetched.error))
            else:
                # dry-run·no-record·원장 없는 체크아웃: 원장에 쓰지 않는다(경고만).
                warnings.append("robots_cache_skipped")
        allowed = P.allows(rules, url, ua, percent_encode=bool(
            P.get(policy, "robots.percent_encode", True)))
        if text is not None:
            _cross_allowed, cross_warnings = _crosscheck(text, url, ua, policy, allowed)
            warnings.extend(cross_warnings)
            allowed = _cross_allowed
        if not allowed:
            return False, warnings, "robots"
        return True, warnings, None
    except FSError:
        raise
    except Exception:                                        # pragma: no cover
        return True, warnings + ["robots_skipped"], None


def _crosscheck(text: str, url: str, ua: str, policy: Mapping[str, Any],
                ours: bool) -> tuple[bool, list[str]]:
    import urllib.robotparser
    parser = urllib.robotparser.RobotFileParser()
    try:
        parser.parse(text.splitlines())
        theirs = bool(parser.can_fetch(ua, url))
    except Exception:                                        # pragma: no cover
        return ours, []
    if theirs == ours:
        return ours, []
    if P.get(policy, "robots.crosscheck", "restrictive") == "rfc":
        return ours, ["robots_disagreement"]
    return (theirs and ours), ["robots_disagreement"]


def _value_stats(items: Sequence[Item], contract: Contract) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for name, spec in contract.fields.items():
        if spec.type not in ("money", "number"):
            continue
        numbers: list[float] = []
        units: list[str] = []
        norms: set[str] = set()
        last: str | None = None
        for item in items:
            value = item.values.get(name)
            if value is None or value.absent or not value.norm:
                continue
            norms.add(value.norm)
            if value.unit:
                units.append(value.unit)
            try:
                numbers.append(float(value.norm.split(":", 1)[1]))
            except (ValueError, IndexError):
                continue
            last = value.norm.split(":", 1)[1]
        if not numbers:
            continue
        entry: dict[str, Any] = {"min": min(numbers), "max": max(numbers),
                                 "distinct": len(norms), "last": last,
                                 "unit": units[0] if units else None}
        stats[name] = entry
    return stats


def _field_presence(items: Sequence[Item], contract: Contract) -> dict[str, float]:
    out: dict[str, float] = {}
    total = max(len(items), 1)
    for spec in contract.required_fields:
        filled = sum(1 for item in items
                     if item.values.get(spec.name) is not None
                     and not item.values[spec.name].absent)
        out[spec.name] = round(filled / total, 6)
    return out


def cmd_check(args: argparse.Namespace) -> int:
    target = getattr(args, "target", None)
    if not target:
        raise UsageError("--target is required", code="FS-C001", hint="--target NAME")
    modes = [bool(getattr(args, "url", None)), bool(getattr(args, "html", None)),
             bool(getattr(args, "file", None))]
    if sum(modes) != 1:
        raise UsageError("exactly one of --url/--html/--file is required",
                         code="FS-U001")
    if getattr(args, "strict_values", False) and getattr(args, "accept", None):
        raise UsageError("--strict-values and --accept are mutually exclusive",
                         code="FS-U006")
    if getattr(args, "record_once", False) and getattr(args, "no_record", False):
        raise UsageError("--record-once and --no-record are mutually exclusive",
                         code="FS-U006")
    if sum(1 for flag in ("record_once", "no_record", "dry_run")
           if getattr(args, flag, False)) > 1:
        raise UsageError("--record-once/--no-record/--dry-run are mutually exclusive",
                         code="FS-U006", hint="pick one")
    if getattr(args, "no_record", False) and getattr(args, "expect_head", None):
        raise UsageError("--no-record cannot be used with --expect-head",
                         code="FS-U001")
    accept = _accept_specs(args)
    root = _root(args)
    db = _db(args)
    policy, policy_sha = _policy(args)
    limits = P.limits_of(policy)
    signals = P.load_signals(policy, root)
    dry_run = bool(getattr(args, "dry_run", False))
    no_record = bool(getattr(args, "no_record", False))
    now = format_ts(now_utc())
    started = now

    if not dry_run and not no_record and not db.exists():
        L.initialize(db, root=root, policy_default_sha=policy_sha)

    contract, contract_mismatch = _load_contract_for(args, db, target, policy)
    if not dry_run and not no_record:
        contract_id = L.register_contract(db, contract, now=now)
        if not contract_mismatch:
            L.register_target(db, name=target, contract_id=contract_id, now=now,
                              url=(redact_url(args.url) if getattr(args, "url", None) else None),
                              force=False)
        # 계약이 바뀌었으면 대상을 따라 바꾸지 않는다(운영 결정: `init --force-register`).
        # 판정은 계속하고 F021(contract_sha) exit 20으로 알린다(§7.21).
    _CURRENT_COMMAND[0] = "check"

    raw, meta, warnings = _obtain(args, contract, policy, db, now=now)
    reference = getattr(args, "reference_date", None)
    ref_date = None
    if reference:
        import datetime as _dt
        try:
            ref_date = _dt.date.fromisoformat(reference)
        except ValueError as exc:
            raise UsageError(f"--reference-date is not a date: {reference}",
                             code="FS-U001") from exc

    encoding: str | None = None
    doc: Any = None
    if raw.body is not None:
        try:
            text, encoding, decode_warnings = E.decode_body(
                raw.body, raw.content_type,
                allow_cp949=bool(getattr(args, "allow_cp949", False)))
        except InputError:
            raise
        warnings.extend(decode_warnings)
        if contract.kind.value in ("json", "csv"):
            parsed = E.parse_json(text)
            if contract.kind.value == "csv":
                records, csv_warnings = E.parse_csv(text, contract)
                warnings.extend(csv_warnings)
                doc = records
            else:
                doc = E.json_records(parsed, contract)
        else:
            doc = E.parse_html(text, limits=limits, kind=contract.kind)
            warnings.extend(doc.warnings)

    # 강신호 선판정 → 차단이면 추출하지 않는다(§2.1 ⑤)
    strong, blocked = D.judge_signatures(raw, doc, contract, signals, policy)
    result = None
    if not blocked and doc is not None and raw.body is not None:
        result = E.extract(raw, doc, contract, limits, policy, reference=ref_date)

    baseline = BaselineState.empty()
    previous: tuple[Any, ...] = ()
    chain_ok = True
    ledger_missing = False
    head_mismatch = False
    if not no_record:
        if db.exists():
            baseline = L.load_baseline(db, target)
            previous = L.recent_runs(db, target, int(P.get(policy, "values.freeze_runs", 4)))
            if getattr(args, "expect_head", None) or not dry_run:
                chain = L.verify_chain(db, expect_head=getattr(args, "expect_head", None))
                chain_ok = chain.ok
                head_mismatch = chain.reason == "head_mismatch"
        else:
            ledger_missing = True
            warnings.append("ledger_missing")
    ctx = D.RunContext(baseline=baseline, previous_runs=tuple(previous),
                       chain_ok=chain_ok and not head_mismatch,
                       ledger_missing=ledger_missing, now=now_utc())

    report = D.judge(result, raw, contract, ctx, signals, policy, accept,
                     bool(getattr(args, "strict_values", False)), dom=doc,
                     expect_sha256=getattr(args, "expect_sha256", None),
                     expect_head_ok=not head_mismatch,
                     contract_sha_mismatch=contract_mismatch,
                     head_mismatch=head_mismatch)
    if meta.get("robots_denied"):
        if bool(P.get(policy, "severity.policy_warn_is_exit16", True)):
            extra = D.make_finding(
                "F018", "disallow",
                "robots.txt disallows this path (robots=warn overrode the block)",
                evidence_ref="policy:robots", policy_key="robots")
            findings = tuple(report.findings) + (extra,)
            exit_code, primary, codes = D.choose_exit(findings)
            report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                               "findings": findings, "exit": exit_code,
                               "verdict": verdict_for(int(exit_code)),
                               "primary_code": primary, "codes": codes})
    report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                       "target": target,
                       "generated_at": None if getattr(args, "no_timestamp", False) else now,
                       "dry_run": dry_run,
                       "warnings": tuple(dict.fromkeys(
                           list(report.warnings) + warnings)),
                       "seq": None,
                       "source": {
                           "mode": raw.mode,
                           "url": raw.source if raw.mode == "url" else None,
                           "final_url": raw.final_url,
                           "http_status": raw.status,
                           "bytes": raw.bytes_body,
                           "truncated": raw.truncated,
                           "body_sha256": raw.sha256 or None,
                           "called": bool(meta.get("called", False)),
                       }})

    # --accept 검증(수용 불가 코드는 이미 걸러졌다)
    if getattr(args, "no_record", False):
        report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                           "warnings": tuple(dict.fromkeys(
                               list(report.warnings) + ["unrecorded"]))})
        _emit_report(report, fmt=_fmt(args), out=_out(args, root),
                     json_mode=getattr(args, "json", False),
                     quiet=_QUIET[0], no_timestamp=getattr(args, "no_timestamp", False))
        return int(report.exit)

    run_id: int | None = None
    chain_head: str | None = None
    replayed = False
    if not dry_run and not chain_ok:
        report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                           "warnings": tuple(dict.fromkeys(
                               list(report.warnings) + ["chain_refused"]))})
        _emit_report(report, fmt=_fmt(args), out=_out(args, root),
                     json_mode=getattr(args, "json", False), quiet=_QUIET[0],
                     no_timestamp=getattr(args, "no_timestamp", False))
        return int(report.exit)
    if not dry_run:
        if getattr(args, "record_once", False) and raw.sha256:
            existing = L.find_run_by_input(db, target, raw.sha256, contract.sha256)
            if existing is not None:
                replay = L.record_replay(db, run_id=existing, verdict=str(report.verdict),
                                         at=now, expect_head=getattr(args, "expect_head", None))
                run_id = existing
                chain_head = replay.chain_head
                replayed = True
        if run_id is None:
            record = _run_record(args, target, contract, policy_sha, raw, report,
                                 result, baseline, ctx, started=started, now=now,
                                 encoding=encoding)
            outcome = L.record_run(db, record,
                                   expect_head=getattr(args, "expect_head", None),
                                   chain_tail=int(P.get(policy, "limits.chain_verify_tail", 50)))
            run_id = outcome.run_id
            chain_head = outcome.chain_head
            report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                               "seq": outcome.seq})

    snapshot_path = None
    want_snapshot = getattr(args, "save_snapshot", None)
    policy_mode = contract.snapshot
    if want_snapshot is None and policy_mode in ("on-fail", "always"):
        if policy_mode == "always" or int(report.exit) != 0:
            want_snapshot = str(P.get(policy, "snapshot.dir", "./.fetch-sentry/snapshots"))
    if want_snapshot and raw.body is not None:
        root_dir = Path(want_snapshot)
        if not root_dir.is_absolute():
            root_dir = root / root_dir
        snapshot_root = Path(os.path.abspath(str(root_dir)))
        rel = f"{raw.sha256[:16]}.{_ext_for(raw.content_type)}"
        if dry_run:
            snapshot_path = str(Path(want_snapshot) / rel)
        else:
            outcome = L.register_snapshot(
                db, run_id=run_id or 0, snapshot_root=snapshot_root, root=root,
                body=raw.body, sha256=raw.sha256, content_type=raw.content_type,
                policy=policy, now=now, target=target, seq=report.seq,
                url=report.source.get("url"), contract=contract.label)
            snapshot_path = str(outcome.path)
            with L.closing(L.connect(db)) as audit_conn:
                L.append_audit(audit_conn, at=now, kind="snapshot", run_id=run_id,
                               subject=outcome.rel_path,
                               detail={"bytes": len(raw.body)}, now_id=now)

    report = Report(**{**{f: getattr(report, f) for f in report.__slots__},
                       "run_id": run_id, "recorded": run_id is not None,
                       "replayed": replayed, "chain_head": chain_head,
                       "snapshot_path": snapshot_path,
                       "dry_run": dry_run})
    _emit_report(report, fmt=_fmt(args), out=_out(args, root),
                 json_mode=getattr(args, "json", False), quiet=_QUIET[0],
                 no_timestamp=getattr(args, "no_timestamp", False))
    return int(report.exit)


def _ext_for(content_type: str | None) -> str:
    return L._ext_for(content_type)


def _fmt(args: argparse.Namespace) -> str:
    return getattr(args, "format", None) or "text"


def _out(args: argparse.Namespace, root: Path) -> Path | None:
    raw = getattr(args, "out", None)
    if not raw:
        return None
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = Path.cwd() / path
    resolved = Path(os.path.abspath(str(path)))
    root_resolved = Path(os.path.realpath(str(root)))
    try:
        inside = os.path.commonpath([os.path.normcase(str(resolved)),
                                     os.path.normcase(str(root_resolved))])
    except ValueError:
        inside = ""
    # 접두사 비교는 `root/sub`와 `root/subx`를 구분하지 못한다 — `commonpath`를 쓴다(§12.3).
    if inside != os.path.normcase(str(root_resolved)):
        if not getattr(args, "allow_outside_root", False):
            raise UsageError("--out is outside --root", code="FS-S010",
                             hint="write inside --root or pass --allow-outside-root")
    return resolved


def _accept_specs(args: argparse.Namespace) -> tuple[AcceptSpec, ...]:
    codes = getattr(args, "accept", None) or []
    reason = getattr(args, "reason", None) or ""
    if not codes:
        return ()
    if len(codes) > 10:
        raise UsageError("--accept may be given at most 10 times", code="FS-U004")
    if len(set(codes)) != len(codes):
        raise UsageError("duplicate --accept code", code="FS-U004")
    for code in codes:
        if code not in ACCEPTABLE:
            raise UsageError(f"{code} cannot be accepted", code="FS-U004",
                             hint="only 12/14/15 codes can be accepted")
    if len(reason.strip()) < 40:
        raise UsageError("--accept requires --reason of 40+ characters",
                         code="FS-U005", hint="say what you verified")
    return tuple(AcceptSpec(code=code, reason=reason.strip()) for code in codes)


def _run_record(args: argparse.Namespace, target: str, contract: Contract,
                policy_sha: str, raw: RawDoc, report: Report, result: Any,
                baseline: BaselineState, ctx: D.RunContext, *, started: str,
                now: str, encoding: str | None) -> L.RunRecord:
    findings = []
    for finding in report.findings:
        findings.append(L.FindingRow(
            finding_id=finding.finding_id, code=finding.code,
            exit_code=int(finding.exit), severity=str(finding.severity),
            sub_code=finding.sub_code, field=finding.field,
            item_index=finding.item_index, detail=finding.detail,
            evidence_ref=finding.evidence_ref, policy_key=finding.policy_key,
            accepted=finding.accepted, accept_reason=finding.accept_reason))
    extracts: list[L.ExtractRow] = []
    if result is not None:
        for item in result.items:
            for name, value in item.values.items():
                extracts.append(L.ExtractRow(
                    item_index=item.index, item_key=item.key, field=name,
                    value=value.raw or "", value_norm=value.norm, unit=value.unit,
                    method=str(value.method), absent=value.absent,
                    invalid=value.invalid))
    metrics = report.metrics
    block_count = sum(1 for f in report.findings if f.severity is Severity.BLOCK)
    warn_count = sum(1 for f in report.findings if f.severity is Severity.WARN)
    info_count = sum(1 for f in report.findings if f.severity is Severity.INFO)
    accepted_count = sum(1 for f in report.findings if f.accepted)
    update = None
    if int(report.exit) == 0 and result is not None:
        update = L.BaselineUpdate(
            set_at=now, set_by_run_id=0, item_count=metrics.item_count,
            anchor_hash=result.anchor_hash, structure_sha256=result.structure_sha256,
            item_keys=result.anchors.item_keys,
            field_presence=_field_presence(result.items, contract),
            value_stats=_value_stats(result.items, contract))
    return L.RunRecord(
        target=target, contract_sha256=contract.sha256, policy_sha256=policy_sha,
        started_at=started, finished_at=now, elapsed_ms=_elapsed_ms(),
        mode=raw.mode, source=raw.source[:2048], final_url=raw.final_url,
        http_status=raw.status, redirect_count=raw.redirects,
        content_type=raw.content_type, encoding=encoding,
        bytes_raw=raw.bytes_raw, bytes_body=raw.bytes_body,
        body_sha256=raw.sha256 or None, truncated=raw.truncated,
        item_count=metrics.item_count if metrics else 0,
        anchor_count=metrics.anchor_count if metrics else 0,
        anchor_hash=result.anchor_hash if result else None,
        structure_sha256=result.structure_sha256 if result else None,
        item_keys=result.anchors.item_keys if result else (),
        methods=metrics.methods if metrics else {},
        fields_missing=metrics.fields_missing if metrics else 0,
        verdict=str(report.verdict), exit_code=int(report.exit),
        primary_code=report.primary_code,
        codes=report.codes, block_count=block_count, warn_count=warn_count,
        info_count=info_count, accepted_count=accepted_count,
        baseline_run_id=baseline.last_ok_run_id if baseline.present else None,
        baseline_item_count=baseline.item_count if baseline.present else None,
        count_delta_ratio=metrics.count_delta_ratio if metrics else None,
        anchor_jaccard=metrics.anchor_jaccard if metrics else None,
        consecutive_fail=metrics.consecutive_fail if metrics else 0,
        consecutive_suspect=metrics.consecutive_suspect if metrics else 0,
        consecutive_empty=(baseline.consecutive_empty + 1 if int(report.exit) == 11 else 0),
        needs_attention=report.needs_attention,
        same_content=False, integrity_blocked=report.integrity_blocked,
        args={"target": target, "mode": raw.mode,
              "source": raw.source if raw.mode != "url" else redact_url(raw.source),
              "sha256": raw.sha256 or None,
              "sets": [entry.split("=", 1)[0] for entry in
                       (getattr(args, "set", None) or [])]},
        warnings=report.warnings, error_code=None,
        extracts=tuple(extracts), findings=tuple(findings), update_baseline=update)


_START = [0.0]


def _elapsed_ms() -> int:
    return max(0, int((time.monotonic() - _START[0]) * 1000))


# ---------------------------------------------------------------------------
# init / baseline / history / verify-chain / version
# ---------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    root = _root(args)
    db = _db(args)
    policy, policy_sha = _policy(args)
    result = L.initialize(db, root=root, policy_default_sha=policy_sha)
    contract_label = None
    if getattr(args, "register", None):
        if not getattr(args, "contract", None):
            raise UsageError("--register requires --contract", code="FS-U001")
        contract = P.load_contract(args.contract, root=root)
        now = format_ts(now_utc())
        contract_id = L.register_contract(db, contract, now=now)
        target_id = L.register_target(db, name=args.register, contract_id=contract_id,
                                      now=now, force=bool(getattr(args,
                                                                  "force_register", False)))
        contract_label = f"{args.register} -> {contract.label}#{target_id}"
    data = {"created": result.created, "path": str(result.path),
            "schema_version": result.schema_version, "policy_sha256": policy_sha,
            "contract": contract_label}
    if getattr(args, "json", False):
        _print_json("init", 0, data)
    else:
        state = "created" if result.created else "already present"
        sys.stdout.write(f"ledger {state}: {result.path} (schema {result.schema_version})\n")
        if contract_label:
            sys.stdout.write(f"registered {contract_label}\n")
    return 0


def cmd_baseline(args: argparse.Namespace) -> int:
    action = getattr(args, "baseline_action", None) or "show"
    db = _db(args)
    target = getattr(args, "target", None)
    if not target:
        raise UsageError("--target is required", code="FS-C001")
    _CURRENT_COMMAND[0] = "baseline"
    if action == "show":
        state = L.load_baseline(db, target)
        data = {
            "target": target, "present": state.present, "set_at": state.set_at,
            "item_count": state.item_count, "anchor_hash": state.anchor_hash,
            "structure_sha256": state.structure_sha256,
            "last_ok_at": state.last_ok_at, "consecutive_fail": state.consecutive_fail,
            "consecutive_suspect": state.consecutive_suspect,
            "consecutive_empty": state.consecutive_empty,
            "total_runs": state.total_runs, "reset_at": state.reset_at,
            "reset_count": state.reset_count,
            "value_stats": dict(state.value_stats),
            "field_presence": dict(state.field_presence),
        }
        if getattr(args, "json", False) or _fmt(args) == "json":
            _print_json("baseline", 0, data)
        elif state.present:
            sys.stdout.write(f"{target}  baseline set {state.set_at}  "
                             f"{state.item_count} items\n")
            sys.stdout.write(f"  last OK {state.last_ok_at}  "
                             f"fail {state.consecutive_fail}  "
                             f"suspect {state.consecutive_suspect}\n")
        else:
            sys.stdout.write(f"{target}  no baseline\n")
        return 0
    now = format_ts(now_utc())
    reason = getattr(args, "reason", None) or ""
    if action == "set":
        if len(reason.strip()) < 40:
            raise UsageError("baseline set requires --reason of 40+ characters",
                             code="FS-U005")
        from_run = getattr(args, "from_run", None)
        if from_run is None:
            last = L.history(db, target=target, last=1).rows
            if not last:
                raise LedgerError("no runs for this target", code="FS-L020",
                                  hint="run check first")
            from_run = _run_id_for_seq(db, target, last[0].seq)
        _assert_settable(db, target, int(from_run))
        L.set_baseline_from_run(db, target, run_id=int(from_run), at=now,
                                reason=reason.strip(),
                                rebuild=bool(getattr(args, "rebuild", False)))
        if getattr(args, "json", False):
            _print_json("baseline", 0, {"target": target, "set_from_run": int(from_run)})
        else:
            sys.stdout.write(f"baseline set for {target} from run {from_run}\n")
        return 0
    if action == "reset":
        if len(reason.strip()) < 40:
            raise UsageError("baseline reset requires --reason of 40+ characters",
                             code="FS-U005")
        L.reset_baseline(db, target, at=now, reason=reason.strip())
        if getattr(args, "json", False):
            _print_json("baseline", 0, {"target": target, "reset": True})
        else:
            sys.stdout.write(f"baseline counters reset for {target}\n")
        return 0
    raise UsageError(f"unknown baseline action {action!r}", code="FS-U001")


def _run_id_for_seq(db: Path, target: str, seq: int) -> int:
    with L.closing(L.connect(db, readonly=True)) as conn:
        row = conn.execute(
            "SELECT r.run_id FROM fetch_runs r JOIN fetch_targets t USING (target_id)"
            " WHERE t.name=? AND r.seq=?", (target, int(seq))).fetchone()
        if row is None:
            raise LedgerError(f"run seq {seq} not found", code="FS-L001")
        return int(row[0])


def _assert_settable(db: Path, target: str, run_id: int) -> None:
    with L.closing(L.connect(db, readonly=True)) as conn:
        row = conn.execute("SELECT * FROM fetch_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise LedgerError(f"run {run_id} not found", code="FS-L001")
        findings = conn.execute(
            "SELECT code, accepted FROM fetch_findings WHERE run_id=?", (run_id,)).fetchall()
    blocking = [f["code"] for f in findings
                if not f["accepted"] and f["code"] not in ACCEPTABLE]
    if int(row["exit_code"]) == 0:
        return
    if blocking or not findings:
        if int(row["exit_code"]) not in (12, 14, 15):
            raise LedgerError(
                f"run {run_id} exited {row['exit_code']}; baseline set refuses failures",
                code="FS-L021", hint="fix the collection first")
    if blocking:
        raise LedgerError(
            f"run {run_id} has non-acceptable findings: {', '.join(sorted(blocking))}",
            code="FS-L021")


def cmd_history(args: argparse.Namespace) -> int:
    _CURRENT_COMMAND[0] = "history"
    db = _db(args)
    target = getattr(args, "target", None)
    if not target:
        raise UsageError("--target is required", code="FS-C001")
    if getattr(args, "last_artifact", False):
        table = L.history(db, target=target, last=1)
        if table.artifact is None:
            if getattr(args, "json", False) or _fmt(args) == "json":
                _print_json("history", 0, {"target": target, "artifact": None,
                                           "warnings": ["no_artifact"]})
            else:
                sys.stdout.write("(none)\n")
            return 0
        path = table.artifact
        root = _root(args)
        if not ((root / path).exists() or Path(path).exists()):
            # 행은 있는데 파일이 없다 — "산출물 1건 열기"(G10)가 실패하는 경우다(§10.7).
            raise StoreError(f"registered snapshot is missing: {path}", code="FS-L022",
                             hint="run doctor (D10)")
        if getattr(args, "json", False) or _fmt(args) == "json":
            _print_json("history", 0, {"target": target,
                                       "artifact": {"path": path}})
        else:
            sys.stdout.write(path + "\n")
        return 0
    table = L.history(db, target=target, last=int(getattr(args, "last", 20) or 20),
                      drift=bool(getattr(args, "drift", False)),
                      accepted=bool(getattr(args, "accepted", False)))
    data = {
        "target": target, "contract": table.contract,
        "runs": [{"seq": row.seq, "at": row.at, "mode": row.mode,
                  "http_status": row.http_status, "items": row.item_count,
                  "anchors": row.anchor_count, "exit": row.exit_code,
                  "verdict": row.verdict, "primary": row.primary_code,
                  "codes": list(row.codes), "elapsed_ms": row.elapsed_ms,
                  "consecutive_fail": row.consecutive_fail,
                  "needs_attention": row.needs_attention,
                  "same_content": row.same_content} for row in table.rows],
        "baseline": ({"present": table.baseline.present,
                      "set_at": table.baseline.set_at,
                      "item_count": table.baseline.item_count,
                      "last_ok_at": table.baseline.last_ok_at,
                      "consecutive_fail": table.baseline.consecutive_fail,
                      "consecutive_suspect": table.baseline.consecutive_suspect}
                     if table.baseline else None),
        "drift": ({"count_ratio": table.drift.count_ratio,
                   "anchor_jaccard": table.drift.anchor_jaccard,
                   "structure_changed": table.drift.structure_changed}
                  if table.drift else None),
        "accepted": [{"seq": seq, "code": code, "sub_code": sub, "reason": reason}
                     for seq, code, sub, reason in table.accepted],
    }
    if getattr(args, "json", False) or _fmt(args) == "json":
        _print_json("history", 0, data)
        return 0
    text = _render_history_text(table, drift=bool(getattr(args, "drift", False)))
    out = _out(args, _root(args))
    if out is not None:
        write_atomic(out, text)
    else:
        sys.stdout.write(text)
    return 0


def _render_history_text(table: L.HistoryTable, *, drift: bool) -> str:
    lines: list[str] = []
    lines.append(f"{table.target}  contract {table.contract}  last {len(table.rows)} runs")
    header = ("  seq  at(Z)                 mode  http  items  exit  verdict       "
              "primary  ms    flag")
    lines.append(header)
    for row in table.rows:
        flag = "ATTENTION" if row.needs_attention else ("SAME" if row.same_content else "")
        lines.append(
            f"{row.seq:5d}  {row.at}  {row.mode:<4}  "
            f"{(row.http_status if row.http_status is not None else '-'):>4}  "
            f"{row.item_count:>5}  {row.exit_code:>4}  {row.verdict:<13} "
            f"{(row.primary_code or '-'):<7}  {row.elapsed_ms:<5d} {flag}".rstrip())
    lines.append("")
    if table.baseline and table.baseline.present:
        lines.append(f"  baseline {table.baseline.item_count} items  "
                     f"set {table.baseline.set_at}  last OK {table.baseline.last_ok_at}")
        lines.append(f"  fail streak {table.baseline.consecutive_fail}   "
                     f"suspect streak {table.baseline.consecutive_suspect}")
    else:
        lines.append("  baseline none")
    if drift and table.drift is not None:
        lines.append(f"  drift count_ratio {table.drift.count_ratio}  "
                     f"structure_changed {table.drift.structure_changed}")
        for seq, field, missing in table.field_missing[:10]:
            lines.append(f"    seq {seq}  {field}  missing {missing}")
    if table.artifact:
        lines.append(f"  artifact {table.artifact}")
    return "\n".join(lines) + "\n"


def cmd_verify_chain(args: argparse.Namespace) -> int:
    _CURRENT_COMMAND[0] = "verify-chain"
    db = _db(args)
    result = L.verify_chain(db, expect_head=getattr(args, "expect_head", None),
                            tail=getattr(args, "tail", None))
    data = {"present": result.present, "ok": result.ok, "head": result.head,
            "checked": result.checked, "broken_at": result.broken_at,
            "reason": result.reason}
    if getattr(args, "json", False):
        _print_json("verify-chain", 0 if result.ok else 20, data)
    else:
        if not result.present:
            sys.stdout.write("no ledger (nothing to verify)\n")
        elif result.ok:
            sys.stdout.write(f"chain OK  head {result.head}  checked {result.checked}\n")
        else:
            sys.stdout.write(f"chain BROKEN at {result.broken_at} ({result.reason})\n")
    return 0 if result.ok else 20


def cmd_version(args: argparse.Namespace) -> int:
    from .models import SCHEMA_VERSION, TOOL_VERSION
    text = f"fetch-sentry {TOOL_VERSION} (schema {SCHEMA_VERSION})"
    if getattr(args, "json", False):
        _print_json("version", 0, {"version": TOOL_VERSION,
                                   "schema_version": SCHEMA_VERSION})
    else:
        sys.stdout.write(text + "\n")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    from . import selftest as S
    _CURRENT_COMMAND[0] = "selftest"
    checks = S.run_selftest(root=_root(args))
    failed = [check for check in checks if check.status == "FAIL"]
    if getattr(args, "json", False):
        _print_json("selftest", 0 if not failed else 1,
                    {"checks": [check.to_json() for check in checks]})
    else:
        for check in checks:
            sys.stdout.write(f"{check.status:<4} {check.id}  {check.detail}\n")
        sys.stdout.write(f"\n{len(checks) - len(failed)}/{len(checks)} passed\n")
    if failed:
        raise InternalError(
            f"selftest failed: {', '.join(c.id for c in failed)}", code="FS-X010")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import doctor as Doc
    _CURRENT_COMMAND[0] = "doctor"
    checks = Doc.run_doctor(_db(args), root=_root(args),
                            fix_chain_len=bool(getattr(args, "fix_chain_len", False)),
                            fix_policy_sha=bool(getattr(args, "fix_policy_sha", False)),
                            reason=getattr(args, "reason", None))
    code = Doc.exit_for_checks(checks)
    if getattr(args, "json", False):
        _print_json("doctor", code, {"checks": [check.to_json() for check in checks]})
    else:
        for check in checks:
            sys.stdout.write(f"{check.status:<4} {check.id}  {check.detail}\n")
        sys.stdout.write(f"\n{sum(1 for c in checks if c.status == 'PASS')}/{len(checks)} pass\n")
    return code


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------
def _add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--db", default=default, help="ledger path")
    parser.add_argument("--root", default=default, help="path root")
    parser.add_argument("--policy", default=default, help="policy JSON")
    parser.add_argument("--set", dest="set", action="append", default=default,
                        metavar="K=V", help="policy override")
    parser.add_argument("--json", action="store_true", default=default)
    parser.add_argument("--no-timestamp", dest="no_timestamp", action="store_true",
                        default=default)
    parser.add_argument("--quiet", action="store_true", default=default)
    parser.add_argument("--verbose", action="store_true", default=default)
    parser.add_argument("--no-color", dest="no_color", action="store_true",
                        default=default)
    parser.add_argument("--allow-private", dest="allow_private", action="store_true",
                        default=default)
    parser.add_argument("--allow-outside-root", dest="allow_outside_root",
                        action="store_true", default=default)
    parser.add_argument("--allow-cp949", dest="allow_cp949", action="store_true",
                        default=default)
    parser.add_argument("--allow-insecure", dest="allow_insecure", action="store_true",
                        default=default)
    parser.add_argument("--allow-high-limits", dest="allow_high_limits",
                        action="store_true", default=default)
    parser.add_argument("--robots", choices=("strict", "warn", "off"), default=default)
    parser.add_argument("--reason", default=default)
    parser.add_argument("--reference-date", dest="reference_date", default=default)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="fetch-sentry",
                     description="contract gate for web collection (stdlib only)")
    parser.add_argument("--version", action="store_true",
                        help="print version and exit")
    _add_common(parser, suppress=False)
    sub = parser.add_subparsers(dest="command")

    init = sub.add_parser("init", help="create/identify the ledger")
    _add_common(init, suppress=True)
    init.add_argument("--register", default=None)
    init.add_argument("--contract", default=None)
    init.add_argument("--force-register", dest="force_register", action="store_true",
                      default=None)

    check = sub.add_parser("check", help="judge one document against a contract")
    _add_common(check, suppress=True)
    group = check.add_mutually_exclusive_group()
    group.add_argument("--url", default=None)
    group.add_argument("--html", default=None)
    group.add_argument("--file", default=None)
    check.add_argument("--target", default=None)
    check.add_argument("--contract", default=None)
    check.add_argument("--expect-sha256", dest="expect_sha256", default=None)
    check.add_argument("--expect-head", dest="expect_head", default=None)
    check.add_argument("--save-snapshot", dest="save_snapshot", default=None)
    check.add_argument("--accept", action="append", default=None, metavar="CODE")
    check.add_argument("--record-once", dest="record_once", action="store_true",
                       default=None)
    check.add_argument("--no-record", dest="no_record", action="store_true", default=None)
    check.add_argument("--dry-run", dest="dry_run", action="store_true", default=None)
    check.add_argument("--strict-values", dest="strict_values", action="store_true",
                       default=None)
    check.add_argument("--format", choices=("text", "md", "json", "journal"),
                       default=None)
    check.add_argument("--out", default=None)
    check.add_argument("--max-redirects", dest="max_redirects", type=int, default=None)

    baseline = sub.add_parser("baseline", help="inspect or change the baseline")
    _add_common(baseline, suppress=True)
    baseline_sub = baseline.add_subparsers(dest="baseline_action")
    for name in ("show", "set", "reset"):
        item = baseline_sub.add_parser(name)
        _add_common(item, suppress=True)
        item.add_argument("--target", default=None)
        item.add_argument("--format", choices=("text", "json"), default=None)
        item.add_argument("--out", default=None)
        if name == "set":
            item.add_argument("--from-run", dest="from_run", type=int, default=None)
            item.add_argument("--rebuild", action="store_true", default=None)

    history = sub.add_parser("history", help="show recent runs")
    _add_common(history, suppress=True)
    history.add_argument("--target", default=None)
    history.add_argument("--last", type=int, default=None)
    history.add_argument("--drift", action="store_true", default=None)
    history.add_argument("--last-artifact", dest="last_artifact", action="store_true",
                         default=None)
    history.add_argument("--accepted", action="store_true", default=None)
    history.add_argument("--format", choices=("text", "md", "json"), default=None)
    history.add_argument("--out", default=None)

    verify = sub.add_parser("verify-chain", help="recompute the audit chain")
    _add_common(verify, suppress=True)
    verify.add_argument("--expect-head", dest="expect_head", default=None)
    verify.add_argument("--tail", type=int, default=None)

    selftest = sub.add_parser("selftest", help="run S01~S12")
    _add_common(selftest, suppress=True)

    doctor = sub.add_parser("doctor", help="run D01~D19")
    _add_common(doctor, suppress=True)
    doctor.add_argument("--fix-chain-len", dest="fix_chain_len", action="store_true",
                        default=None)
    doctor.add_argument("--fix-policy-sha", dest="fix_policy_sha", action="store_true",
                        default=None)

    version = sub.add_parser("version", help="print version")
    _add_common(version, suppress=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _setup_stdio()
    _START[0] = time.monotonic()
    parser = build_parser()
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        if args_list and args_list[0] == "--version":
            from .models import SCHEMA_VERSION, TOOL_VERSION
            sys.stdout.write(f"fetch-sentry {TOOL_VERSION} (schema {SCHEMA_VERSION})\n")
            return 0
        args = parser.parse_args(args_list)
        _QUIET[0] = bool(getattr(args, "quiet", False))
        _VERBOSE[0] = bool(getattr(args, "verbose", False))
        if getattr(args, "version", False):
            from .models import SCHEMA_VERSION, TOOL_VERSION
            sys.stdout.write(f"fetch-sentry {TOOL_VERSION} (schema {SCHEMA_VERSION})\n")
            return 0
        command = getattr(args, "command", None)
        if not command:
            parser.print_help()
            return 2
        _CURRENT_COMMAND[0] = command
        handler = _HANDLERS.get(command)
        if handler is None:                                  # pragma: no cover
            raise UsageError(f"unknown command {command!r}", code="FS-U001")
        return int(handler(args))
    except FSError as err:
        return _emit_error(err, as_json="--json" in args_list,
                           verbose=_VERBOSE[0])
    except KeyboardInterrupt:                                # pragma: no cover
        sys.stderr.write("fetch-sentry: interrupted\n")
        return 130
    except BrokenPipeError:                                  # pragma: no cover
        return 1
    except SystemExit as exc:                                # pragma: no cover
        return int(exc.code or 0)
    except Exception as exc:                                 # pragma: no cover
        error = InternalError(f"{type(exc).__name__}: {exc}", code="FS-X001",
                              hint="use --verbose for the traceback")
        return _emit_error(error, as_json="--json" in args_list, verbose=_VERBOSE[0])


_HANDLERS = {
    "init": cmd_init,
    "check": cmd_check,
    "baseline": cmd_baseline,
    "history": cmd_history,
    "verify-chain": cmd_verify_chain,
    "selftest": cmd_selftest,
    "doctor": cmd_doctor,
    "version": cmd_version,
}
