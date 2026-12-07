"""집계와 렌더 (§10.4·§10.5·§11.9)."""
from __future__ import annotations

import statistics
from dataclasses import replace
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from .errors import PrefixGuardError, UsageError
from .models import (AnalysisResult, Cause, Finding, Gate, Reconciliation,
                     Severity, SessionSummary, Totals, gate_reasons)
from .pricing import NANO_PER_USD, nano_to_usd_text
from .snapshot import parse_ts
from .textsafe import escape_control, escape_md

TOOL_NAME = "prefix-guard"


def _pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return "%.1f%%" % (value * 100.0)


def _usd(nano: int | None) -> str:
    text = nano_to_usd_text(nano)
    return "n/a" if text is None else "$" + text


# ------------------------------------------------------------------ analyze

def analysis_to_dict(result: AnalysisResult, gate: Gate,
                     *, min_severity: Severity = Severity.INFO,
                     revealed: Sequence[Finding] | None = None) -> dict[str, Any]:
    totals = result.totals
    findings = list(result.findings if revealed is None else revealed)
    findings = [f for f in findings if f.severity.rank >= min_severity.rank]
    failed, reasons = gate_reasons(result, gate)
    return {
        "tool": TOOL_NAME, "version": _version(), "render_version": _render_version(),
        "run_id": result.run_id,
        "generated_at": result.finished_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input": {"name": result.input.name, "sha256": result.input.sha256,
                  "bytes": result.input.bytes, "records": result.input.records,
                  "skipped": result.input.skipped,
                  "blank_lines": result.input.blank_lines,
                  "invalid_usage": result.input.invalid_usage},
        "totals": {
            "sessions": totals.sessions, "requests": totals.requests,
            "pairs": totals.pairs, "hit_rate": totals.hit_rate,
            "hit_rate_mean": totals.hit_rate_mean, "hit_rate_p50": totals.hit_rate_p50,
            "breaks": totals.breaks, "by_cause": dict(totals.by_cause),
            "input_total": totals.input_total, "cached_read": totals.cached_read,
            "lost_tokens": totals.lost_tokens,
            "lost_usd": nano_to_usd_text(totals.lost_nano),
            "saved_usd": nano_to_usd_text(totals.saved_nano),
            "never_formed_tokens": totals.never_formed_tokens,
            "never_formed_usd": nano_to_usd_text(totals.never_formed_nano),
            "findings": dict(totals.findings_by_severity),
            "findings_suppressed": totals.findings_suppressed,
            "findings_hidden": totals.findings_hidden,
            "by_cause_lost": dict(totals.by_cause_lost),
            "skipped": totals.skipped,
            "invalid_usage": totals.invalid_usage,
            "reconciliation": dict(totals.reconciliation),
            "unknown_models": dict(totals.unknown_models),
        },
        "sessions": [summary.to_dict() for summary in result.by_session.values()],
        "findings": [f.to_dict() for f in findings],
        "gate": {"fail_on": gate.fail_on.value if gate.fail_on else None,
                 "max_loss_usd": nano_to_usd_text(gate.max_loss_nano),
                 "min_hit_rate": gate.min_hit_rate,
                 "failed": failed, "reasons": reasons},
        "warnings": list(result.warnings),
    }


def _version() -> str:
    from . import __version__
    return __version__


def _render_version() -> str:
    from .models import RENDER_VERSION
    return RENDER_VERSION


def _finding_line(item: Finding) -> str:
    where = ""
    if item.session_id:
        where = " %s#%s" % (escape_control(item.session_id, 64),
                            item.seq if item.seq is not None else "-")
    return "  %-9s %-7s %s  %s" % (item.rule_id, item.severity.value, where.strip(),
                                   escape_control(item.message))


def render_analysis_text(result: AnalysisResult, gate: Gate, *,
                         min_severity: Severity = Severity.INFO,
                         audit_name: str | None = None) -> str:
    totals = result.totals
    lines: list[str] = []
    head = "%s %s · run %s · %s (%d records, %d skipped)" % (
        TOOL_NAME, _version(), escape_control(result.run_id, 32),
        escape_control(result.input.name, 80),
        result.input.records, result.input.skipped)
    lines.append(head)
    lines.append("")
    lines.append("sessions %d · pairs %d · breaks %d"
                 % (totals.sessions, totals.pairs, totals.breaks))
    lines.append("hit rate   %s  (cached %d / input %d, valid usage %d/%d)"
                 % (_pct(totals.hit_rate), totals.cached_read, totals.input_total,
                    totals.requests - totals.invalid_usage, totals.requests))
    lost_text = _usd(totals.lost_nano)
    lines.append("lost       %d tokens · %s" % (totals.lost_tokens, lost_text))
    lines.append("saved      %s" % _usd(totals.saved_nano))
    lines.append("never formed %d tokens" % totals.never_formed_tokens)
    if totals.invalid_usage:
        lines.append("invalid usage %d (집계 제외)" % totals.invalid_usage)
    if totals.unknown_models:
        names = ", ".join(escape_control(name, 60)
                          for name in sorted(totals.unknown_models)[:4])
        lines.append("unknown price %s (토큰만 계산)" % names)
    lines.append("")
    if totals.by_cause:
        lines.append("by cause      pairs   lost tokens   lost USD")
        for cause, count in sorted(totals.by_cause.items(),
                                   key=lambda kv: (-kv[1], kv[0])):
            lines.append("  %-16s %4d %10d" % (cause, count,
                                              totals.by_cause_lost.get(cause, 0)))
    shown = [f for f in result.findings if f.severity.rank >= min_severity.rank]
    counts = {level.value: sum(1 for f in shown if f.severity is level)
              for level in (Severity.ERROR, Severity.WARNING, Severity.INFO)}
    lines.append("")
    lines.append("findings %d (error %d · warning %d · info %d)"
                 % (len(shown), counts["error"], counts["warning"], counts["info"]))
    if totals.findings_suppressed or totals.findings_hidden:
        lines.append("  (억제 %d건 · 숨김 %d건)" % (totals.findings_suppressed,
                                                 totals.findings_hidden))
    for item in shown[:40]:
        lines.append(_finding_line(item))
        if item.hint:
            lines.append("          hint: %s" % item.hint)
    if len(shown) > 40:
        lines.append("  … %d건 더" % (len(shown) - 40))
    lines.append("")
    failed, reasons = gate_reasons(result, gate)
    verdict = "실패" if failed else "통과"
    lines.append("gate: fail_on=%s → %s (exit %d)"
                 % (gate.fail_on.value if gate.fail_on else "none", verdict,
                    3 if failed else 0))
    if reasons:
        lines.append("  reasons: %s" % ", ".join(reasons))
    if result.warnings:
        lines.append("")
        for warning in result.warnings[:20]:
            lines.append("warning: %s" % warning)
    return "\n".join(lines) + "\n"


def render_analysis_md(result: AnalysisResult, gate: Gate, *,
                       min_severity: Severity = Severity.INFO) -> str:
    totals = result.totals
    lines = ["# prefix-guard report", "",
             "run `%s` · %s · %d records" % (escape_md(result.run_id, 32),
                                             escape_md(result.input.name, 80),
                                             result.input.records), "",             "| 항목 | 값 |", "|---|---:|",
             "| sessions | %d |" % totals.sessions,
             "| requests | %d |" % totals.requests,
             "| pairs | %d |" % totals.pairs,
             "| hit rate (weighted) | %s |" % _pct(totals.hit_rate),
             "| breaks | %d |" % totals.breaks,
             "| lost tokens | %d |" % totals.lost_tokens,
             "| lost | %s |" % _usd(totals.lost_nano),
             "| saved | %s |" % _usd(totals.saved_nano), "",
             "| cause | pairs |", "|---|---:|"]
    for cause, count in sorted(totals.by_cause.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append("| %s | %d |" % (cause, count))
    shown = [f for f in result.findings if f.severity.rank >= min_severity.rank]
    if shown:
        lines.extend(["", "| rule | severity | where | message |", "|---|---|---|---|"])
        for item in shown[:50]:
            where = "%s#%s" % (escape_md(item.session_id, 64), item.seq) \
                if item.session_id else "-"
            lines.append("| %s | %s | %s | %s |" % (item.rule_id, item.severity.value,
                                                    where, escape_md(item.message)))
    failed, _reasons = gate_reasons(result, gate)
    lines.extend(["", "gate: %s" % ("실패" if failed else "통과")])
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ report

def summarize(runs: Sequence[Any], *, since: str | None = None, until: str | None = None,
              by: str | None = None, top: int = 10, dedupe: bool = True,
              max_records: int = 2_000_000, include_partial: bool = False) -> dict[str, Any]:
    """감사 로그 런들을 집계한다(§10.4).

    `since`/`until`은 ISO8601 문자열 또는 datetime이다 — **파싱된 datetime**으로
    비교해 `+09:00` 같은 표기에서도 9시간 틀리지 않는다(감사 M6/A-16).
    """
    warnings: list[str] = []
    since_dt = _window_bound(since, "--since")
    until_dt = _window_bound(until, "--until")
    if since_dt is not None and until_dt is not None and until_dt < since_dt:
        raise UsageError("--until이 --since보다 빠릅니다", code="PG-U004")
    selected = [b for b in runs if include_partial or not b.incomplete]
    ignored = len(runs) - len(selected)
    if dedupe:
        latest: dict[str, Any] = {}
        for bundle in selected:
            key = bundle.run_id
            if key not in latest or bundle.finished_at >= latest[key].finished_at:
                latest[key] = bundle
        selected = list(latest.values())

    records: list[Mapping[str, Any]] = []
    rejected = 0
    for bundle in selected:
        for record in bundle.requests:
            if not _in_window(record, since_dt, until_dt):
                continue
            problem = _record_problem(record)
            if problem is not None:
                rejected += 1
                if len(warnings) < 20:
                    warnings.append("PG-S004: 감사 레코드를 검증하지 못해 제외했습니다 (%s)"
                                    % problem)
                continue
            records.append(record)
    if rejected > 20:
        warnings.append("PG-S004: 값이 손상된 감사 레코드 %d건을 제외했습니다" % rejected)

    requests = len(records)
    input_total = 0
    cached_read = 0
    valid = 0
    rates: list[float] = []
    breaks = 0
    by_cause: dict[str, int] = {}
    lost_tokens = 0
    lost_nano: int | None = 0
    saved_nano: int | None = 0
    never_formed = 0
    never_formed_nano: int | None = 0
    recon: dict[str, int] = {}
    groups: dict[str, dict[str, Any]] = {}

    for record in records[:max_records]:
        usage = record.get("usage") or {}
        if usage.get("valid"):
            valid += 1
            input_total += int(usage.get("input_total") or 0)
            cached_read += int(usage.get("cached_read") or 0)
            if usage.get("input_total"):
                rates.append(int(usage.get("cached_read") or 0) / int(usage["input_total"]))
        cause = record.get("cause")
        if cause:
            by_cause[str(cause)] = by_cause.get(str(cause), 0) + 1
            if cause != "ok":
                breaks += 1
            lost_tokens += int(record.get("lost") or 0)
            if record.get("lost_nano") is None:
                lost_nano = None
            elif lost_nano is not None:
                lost_nano += int(record["lost_nano"])
            if record.get("saved_nano") is None:
                saved_nano = None
            elif saved_nano is not None:
                saved_nano += int(record["saved_nano"])
            nf_tokens = int(record.get("never_formed") or 0)
            never_formed += nf_tokens
            if "never_formed_nano" not in record:
                if nf_tokens:                 # 옛 로그: 금액을 모른다(거짓 0 금지)
                    never_formed_nano = None
            elif record.get("never_formed_nano") is None:
                never_formed_nano = None
            elif never_formed_nano is not None:
                never_formed_nano += int(record["never_formed_nano"])
        key = str(record.get("reconciliation")) if record.get("reconciliation") else None
        if key:
            recon[key] = recon.get(key, 0) + 1
        if by:
            group = _group_key(record, by)
            slot = groups.setdefault(group, {"key": group, "requests": 0, "lost_tokens": 0,
                                             "lost_nano": 0, "lost_missing": False})
            slot["requests"] += 1
            slot["lost_tokens"] += int(record.get("lost") or 0)
            if record.get("lost_nano") is None:
                slot["lost_missing"] = True
            else:
                slot["lost_nano"] += int(record["lost_nano"])

    if lost_nano is None:
        warnings.append("PG-W005: 단가가 없어 금액을 낼 수 없는 레코드가 있습니다")
    if requests > max_records:
        warnings.append("PG-W006: p50은 %d건까지만 계산했습니다" % max_records)

    p50 = None
    if rates and requests <= max_records:
        p50 = statistics.median(rates)

    group_list = []
    for slot in sorted(groups.values(), key=lambda s: (-s["requests"], s["key"])):
        group_list.append({"key": slot["key"], "requests": slot["requests"],
                           "lost_tokens": slot["lost_tokens"],
                           "lost_usd": None if slot["lost_missing"]
                           else nano_to_usd_text(slot["lost_nano"])})
        if len(group_list) >= max(1, top):
            break

    return {
        "tool": TOOL_NAME, "version": _version(),
        "runs": len(selected), "runs_ignored_incomplete": ignored,
        "window": {"since": _iso_text(since_dt, since), "until": _iso_text(until_dt, until)},
        "totals": {"requests": requests, "valid_usage": valid,
                   "hit_rate": (cached_read / input_total) if input_total else None,
                   "hit_rate_mean": (sum(rates) / len(rates)) if rates else None,
                   "hit_rate_p50": p50,
                   "breaks": breaks, "by_cause": dict(by_cause),
                   "input_total": input_total, "cached_read": cached_read,
                   "lost_tokens": lost_tokens,
                   "lost_usd": nano_to_usd_text(lost_nano),
                   "saved_usd": nano_to_usd_text(saved_nano),
                   "never_formed_tokens": never_formed,
                   "never_formed_usd": nano_to_usd_text(never_formed_nano),
                   "reconciliation": recon},
        "group_by": by, "groups": group_list, "warnings": warnings,
    }


def _window_bound(value: str | datetime | None, name: str) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    try:
        return parse_ts(value)[0]
    except PrefixGuardError:
        raise UsageError("%s가 ISO8601이 아닙니다: %s" % (name, value), code="PG-U004")


def _iso_text(parsed: datetime | None, original: Any) -> Any:
    if parsed is None:
        return None
    if original is None:
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_problem(record: Mapping[str, Any]) -> str | None:
    """감사 레코드의 값 검증 — 숫자 자리에 비수치·음수·모순이 있으면 이유를 돌려준다.

    JSON은 멀쩡한데 값만 이상한 행(수기 편집·부분 손상·적대적 로그)을 그대로
    집계하지 않는다(감사 A-09).
    """
    usage = record.get("usage")
    if usage is not None:
        if not isinstance(usage, Mapping):
            return "usage가 객체가 아님"
        if not isinstance(usage.get("valid"), bool):
            return "usage.valid가 bool이 아님"
        numbers = {}
        for key in ("input_total", "cached_read"):
            value = usage.get(key)
            if value is None:
                numbers[key] = 0
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return "usage.%s=%r" % (key, value)
            numbers[key] = value
        if numbers["cached_read"] > numbers["input_total"] and usage.get("valid"):
            return "usage.cached_read가 input_total보다 큼"
    for key in ("lost", "never_formed"):
        value = record.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return "%s=%r" % (key, value)
    for key in ("lost_nano", "saved_nano", "never_formed_nano"):
        if key not in record:
            continue
        value = record.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return "%s=%r" % (key, value)
    cause = record.get("cause")
    if cause is not None and not isinstance(cause, str):
        return "cause=%r" % (cause,)
    return None


def _in_window(record: Mapping[str, Any], since: datetime | None,
               until: datetime | None) -> bool:
    if since is None and until is None:
        return True
    ts = record.get("ts")
    if not isinstance(ts, str):
        return True
    try:
        parsed = parse_ts(ts)[0]
    except PrefixGuardError:
        return True
    if since is not None and parsed < since:
        return False
    if until is not None and parsed > until:
        return False
    return True


def _group_key(record: Mapping[str, Any], by: str) -> str:
    if by == "cause":
        return str(record.get("cause") or "none")
    if by == "session":
        return str(record.get("session") or "?")
    if by == "model":
        return str(record.get("model") or "?")
    if by == "day":
        ts = str(record.get("ts") or "")
        return ts[:10] if len(ts) >= 10 else "?"
    return "?"


def render_report_text(data: Mapping[str, Any]) -> str:
    totals = data["totals"]
    lines = ["%s %s · runs %d (미완료 %d 제외)"
             % (TOOL_NAME, data["version"], data["runs"], data["runs_ignored_incomplete"]), ""]
    lines.append("requests    %d" % totals["requests"])
    lines.append("hit rate    %s (weighted)" % _pct(totals["hit_rate"]))
    lines.append("breaks      %d" % totals["breaks"])
    lines.append("lost        %d tokens · %s" % (totals["lost_tokens"],
                                                "$" + totals["lost_usd"]
                                                if totals["lost_usd"] else "n/a"))
    lines.append("saved       %s" % ("$" + totals["saved_usd"] if totals["saved_usd"] else "n/a"))
    lines.append("never formed %d tokens · %s" % (
        totals["never_formed_tokens"],
        "$" + totals["never_formed_usd"] if totals.get("never_formed_usd") else "n/a"))
    lines.append("")
    if totals["by_cause"]:
        lines.append("cause            requests")
        for cause, count in sorted(totals["by_cause"].items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append("  %-14s %6d" % (escape_control(cause, 40), count))
    if data.get("groups"):
        lines.extend(["", "group(%s)        requests   lost tokens   lost USD"
                      % escape_control(data["group_by"], 20)])
        for group in data["groups"]:
            lines.append("  %-14s %6d %8d   %s" % (escape_control(group["key"], 40),
                                                   group["requests"],
                                                   group["lost_tokens"],
                                                   "$" + group["lost_usd"]
                                                   if group["lost_usd"] else "n/a"))
    for warning in data.get("warnings", []):
        lines.append("warning: %s" % escape_control(warning))
    return "\n".join(lines) + "\n"


def render_report_md(data: Mapping[str, Any]) -> str:
    totals = data["totals"]
    lines = ["# prefix-guard audit report", "",
             "| 항목 | 값 |", "|---|---:|",
             "| runs | %d |" % data["runs"],
             "| requests | %d |" % totals["requests"],
             "| hit rate (weighted) | %s |" % _pct(totals["hit_rate"]),
             "| breaks | %d |" % totals["breaks"],
             "| lost | %s |" % ("$" + totals["lost_usd"] if totals["lost_usd"] else "n/a"),
             "| saved | %s |" % ("$" + totals["saved_usd"] if totals["saved_usd"] else "n/a"),
             "| never formed | %d tokens · %s |" % (
                 totals["never_formed_tokens"],
                 "$" + totals["never_formed_usd"]
                 if totals.get("never_formed_usd") else "n/a"),
             "", "| cause | requests |", "|---|---:|"]
    for cause, count in sorted(totals["by_cause"].items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append("| %s | %d |" % (escape_md(cause, 40), count))
    if data.get("groups"):
        lines.extend(["", "| %s | requests | lost USD |"
                      % escape_md(data["group_by"] or "group", 20),
                      "|---|---:|---:|"])
        for group in data["groups"]:
            lines.append("| %s | %d | %s |" % (escape_md(group["key"], 40),
                                               group["requests"],
                                               "$" + group["lost_usd"]
                                               if group["lost_usd"] else "n/a"))
    return "\n".join(lines) + "\n"
