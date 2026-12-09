"""리포트 (§10): text/markdown/json + 마스킹 + 원자적 쓰기.

미리보기는 **데이터**다. `sanitize_preview`를 거친 값만 포맷별 렌더로 나간다.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import StoreError
from .models import (
    MAX_PREVIEW_CHARS, PREVIEW_BANNER, TOOL_VERSION, Decision,
    FindingRow, GateResult, Prior, RulePack, ScanStats, TraceSummary,
    redact, sanitize_preview, sanitize_text,
)

REPORT_SCHEMA = "hobble-report/1"
LIMITS = (
    "정규식 기반 — 의미 기반 미탐이 있습니다(measured evidence로 보완하세요)",
    "prior는 원문 인용(illustrative)이며 우리 측정이 아닙니다",
    "이 도구는 판정하지 않습니다 — 결정은 decide로 남깁니다",
    PREVIEW_BANNER,
)


@dataclass(frozen=True)
class ReportData:
    schema: str
    generated_at: str | None
    root: str
    tool_version: str
    ledger: Mapping[str, Any]
    summary: Mapping[str, Any]
    findings: tuple[Mapping[str, Any], ...]
    decisions: tuple[Mapping[str, Any], ...]
    evidence: tuple[Mapping[str, Any], ...]
    gate: Mapping[str, Any]
    limits: tuple[str, ...] = LIMITS

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": self.schema,
            "root": self.root,
            "tool_version": self.tool_version,
            "ledger": dict(self.ledger),
            "summary": dict(self.summary),
            "findings": list(self.findings),
            "decisions": list(self.decisions),
            "evidence": list(self.evidence),
            "gate": dict(self.gate),
            "limits": list(self.limits),
        }
        if self.generated_at is not None:
            out["generated_at"] = self.generated_at
        return out


def escape_md(text: str) -> str:
    return (text.replace("`", "\\u0060").replace("|", "\\u007c")
            .replace("\n", " ").replace("\r", " "))


def _load_stats(con: sqlite3.Connection) -> tuple[Mapping[str, Any], str | None]:
    row = con.execute(
        "SELECT stats_json, finished_at FROM runs WHERE command='scan' "
        "AND status='completed' ORDER BY finished_at DESC LIMIT 1").fetchone()
    if row is None:
        return {}, None
    try:
        return json.loads(row["stats_json"] or "{}"), row["finished_at"]
    except json.JSONDecodeError:
        return {}, row["finished_at"]


def _prior_maps(pack: RulePack | None) -> tuple[dict[str, Any], dict[str, str]]:
    if pack is None:
        return {}, {}
    priors = {rid: rule.prior for rid, rule in pack.rules.items() if rule.prior}
    advice = {rid: rule.advice for rid, rule in pack.rules.items()}
    return priors, advice


def _safe_path(value: str) -> str:
    """파일 경로·결정자 같은 식별 문자열의 제어문자·ESC·BEL·bidi를 중화한다.

    미리보기와 같은 중화 규칙을 쓰되 **자르지는 않는다**(경로가 잘리면 동일성이 깨진다).
    """
    return sanitize_text(value)


def build_report(con: sqlite3.Connection, *, now: str, gate: GateResult,
                 rules_hash: str, timestamp: bool = True,
                 pack: RulePack | None = None,
                 include_previews: bool = True) -> ReportData:
    from . import ledger

    rows = ledger.current_findings(con, include_stale=True)
    latest = ledger.latest_decisions(con)
    stats, scan_finished = _load_stats(con)
    priors, advice = _prior_maps(pack)

    findings: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: (r.rule_id, r.file_path, r.line_start,
                                           r.finding_id)):
        decision = latest.get(row.finding_id)
        item: dict[str, Any] = {
            "finding_id": row.finding_id,
            "rule_id": row.rule_id,
            "file_path": _safe_path(row.file_path),
            "line_start": row.line_start,
            "line_end": row.line_end,
            "col_start": row.col_start,
            "col_end": row.col_end,
            "confidence": row.confidence.value,
            "recommendation": _recommendation_for(row.rule_id, pack),
            "status": row.status.value,
            "occurrences": row.occurrences,
            "target_model": row.target_model,
            "stale": row.stale_since is not None,
            "snippet_hash": row.snippet_hash,
            "advice": advice.get(row.rule_id, ""),
            "decision_id": None if decision is None else decision.decision_id,
        }
        if include_previews:
            item["preview"] = sanitize_preview(row.snippet_preview)
        prior = priors.get(row.rule_id)
        if prior is not None:
            item["prior"] = prior.to_dict()
        findings.append(item)

    decisions: list[dict[str, Any]] = []
    decisions_by_id: dict[str, Decision] = {}
    for finding_id, decision in latest.items():
        decisions_by_id[decision.decision_id] = decision
    for decision in sorted(decisions_by_id.values(),
                           key=lambda d: (d.finding_id, d.decided_at, d.decision_id)):
        decisions.append({
            "decision_id": decision.decision_id,
            "finding_id": decision.finding_id,
            "action": decision.action.value,
            "reason": sanitize_text(decision.reason),
            "eval_verdict": None if decision.eval_verdict is None
            else decision.eval_verdict.value,
            "decided_by": _safe_path(decision.decided_by),
            "decided_at": decision.decided_at,
            "supersedes_id": decision.supersedes_id,
            "defer_until": decision.defer_until,
        })

    evidence: list[dict[str, Any]] = []
    for row in con.execute(
            "SELECT * FROM trace_summaries ORDER BY created_at DESC, trace_id DESC "
            "LIMIT 5").fetchall():
        evidence.append({
            "trace_id": row["trace_id"],
            "format": row["format"],
            "strength": row["strength"],
            "calls": int(row["calls"]),
            "duplicate_ratio": float(row["duplicate_ratio"]),
            "reviewer_ratio": float(row["reviewer_ratio"]),
            "early_stops": int(row["early_stops"]),
            "runs_without_clock": int(row["runs_without_clock"]),
            "file_name": row["file_name"],
        })

    by_confidence = {"high": 0, "medium": 0, "low": 0}
    by_status = {"open": 0, "kept": 0, "measuring": 0, "removed": 0, "deferred": 0}
    stale = 0
    for row in rows:
        if row.stale_since is not None:
            stale += 1
            continue
        by_confidence[row.confidence.value] += 1
        by_status[row.status.value] += 1
    summary = {
        "findings": len(rows),
        "by_confidence": by_confidence,
        "by_status": by_status,
        "stale": stale,
        "guards_suppressed": int(stats.get("guards_suppressed", 0) or 0),
        "skipped": dict(sorted((stats.get("skip_reasons") or {}).items())),
        "last_scan_at": scan_finished,
        "files_scanned": int(stats.get("files_scanned", 0) or 0),
        "partial_scan": bool(stats.get("partial_scan", False)),
    }
    data = ReportData(
        schema=REPORT_SCHEMA,
        generated_at=now if timestamp else None,
        root=str(ledger.read_meta(con, "root") or ""),
        tool_version=TOOL_VERSION,
        ledger={"schema_version": int(ledger.read_meta(con, "schema_version") or 1),
                "rules_hash": rules_hash,
                "chain": gate.chain},
        summary=summary,
        findings=tuple(findings),
        decisions=tuple(decisions),
        evidence=tuple(evidence),
        gate=gate.to_dict(),
    )
    return data


def _recommendation_for(rule_id: str, pack: RulePack | None) -> str:
    if pack is not None and rule_id in pack.rules:
        return pack.rules[rule_id].recommendation.value
    return "measure"


def _fmt_prior(prior: Mapping[str, Any] | None) -> str:
    if not prior:
        return ""
    bits = []
    if prior.get("cost_delta_pct") is not None:
        bits.append(f"cost {prior['cost_delta_pct']:+g}%")
    if prior.get("quality"):
        bits.append(str(prior["quality"]))
    body = ", ".join(bits) if bits else "no numeric prior"
    return f"{body} ({prior.get('label', '')})"


def render_text(data: ReportData) -> str:
    lines: list[str] = []
    head = f"hobble-audit report · root={data.root}"
    if data.generated_at:
        head += f" · generated {data.generated_at}"
    lines.append(head)
    lines.append(f"ledger schema={data.ledger.get('schema_version')} tool={data.tool_version} "
                 f"rules_hash={(data.ledger.get('rules_hash') or '')[:12]}")
    lines.append("")
    summary = data.summary
    by_conf = summary.get("by_confidence", {})
    by_status = summary.get("by_status", {})
    skipped = summary.get("skipped", {})
    skip_text = ", ".join(f"{k}={v}" for k, v in skipped.items() if v) or "none"
    lines.append(f"scan {summary.get('last_scan_at') or '없음'} · "
                 f"{summary.get('files_scanned', 0)} files · skipped: {skip_text}")
    lines.append(f"findings {summary.get('findings', 0)} "
                 f"(high {by_conf.get('high', 0)} · medium {by_conf.get('medium', 0)} · "
                 f"low {by_conf.get('low', 0)}) · stale {summary.get('stale', 0)}")
    lines.append("")
    for level in ("high", "medium", "low"):
        block = [f for f in data.findings
                 if f["confidence"] == level and not f.get("stale")]
        if not block:
            continue
        lines.append(level.upper())
        for item in block:
            preview = item.get("preview", "")
            lines.append(f"  {item['rule_id']:<18} {item['file_path']}:{item['line_start']}"
                         f"  「{preview}」")
            prior_text = _fmt_prior(item.get("prior"))
            if prior_text:
                lines.append(f"                    prior: {prior_text}")
            if item.get("advice"):
                lines.append(f"                    advice: {item['advice']}")
        lines.append("")
    stale_items = [f for f in data.findings if f.get("stale")]
    if stale_items:
        lines.append("STALE (결정 없이 사라진 후보 — 파일 수정·삭제·ignore 변경)")
        for item in stale_items:
            preview = item.get("preview", "")
            lines.append(f"  {item['rule_id']:<18} {item['file_path']}:{item['line_start']}"
                         f"  「{preview}」")
        lines.append("")
    if data.decisions:
        lines.append("DECISIONS")
        for dec in data.decisions:
            lines.append(
                f"  {dec['decision_id']:<12} {dec['action']:<8} "
                f"{dec['finding_id']}  eval={dec['eval_verdict'] or '-'}  "
                f"by={dec['decided_by']}  {dec['decided_at'][:10]}")
        lines.append("")
    if data.evidence:
        lines.append("EVIDENCE")
        for ev in data.evidence:
            lines.append(
                f"  trace {ev['trace_id']} ({ev['format']}, {ev['strength']}): "
                f"dup {ev['duplicate_ratio'] * 100:.1f}% · "
                f"reviewer {ev['reviewer_ratio'] * 100:.1f}% · "
                f"early {ev['early_stops']}")
        lines.append("")
    gate = data.gate
    reason_text = " · ".join(f"{r['code']} {r['message']}" for r in gate.get("reasons", [])
                             if r["severity"] != "notice") or "이유 없음"
    lines.append(f"gate: {gate.get('verdict')} ({gate.get('exit_code')}) — {reason_text}")
    lines.append("")
    lines.append(PREVIEW_BANNER)
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return escape_md(text)


def render_markdown(data: ReportData) -> str:
    out: list[str] = []
    title = "# hobble-audit 보고서"
    out.append(title)
    out.append("")
    meta = f"- 루트: `{escape_md(data.root)}`"
    if data.generated_at:
        meta += f"\n- 생성: {data.generated_at}"
    meta += f"\n- 규칙 해시: `{(data.ledger.get('rules_hash') or '')[:16]}`"
    out.append(meta)
    out.append("")
    out.append("## 요약")
    out.append("")
    out.append("| 규칙 | high | medium | low | 결정 | 가드 억제 |")
    out.append("|---|---:|---:|---:|---:|---:|")
    per_rule: dict[str, dict[str, int]] = {}
    for item in data.findings:
        entry = per_rule.setdefault(item["rule_id"], {"high": 0, "medium": 0, "low": 0})
        entry[item["confidence"]] += 1
    decided = {d["finding_id"] for d in data.decisions}
    for rule_id in sorted(per_rule):
        entry = per_rule[rule_id]
        decided_count = sum(1 for f in data.findings
                            if f["rule_id"] == rule_id and f["finding_id"] in decided)
        out.append(f"| {rule_id} | {entry['high']} | {entry['medium']} | "
                   f"{entry['low']} | {decided_count} | "
                   f"{data.summary.get('guards_suppressed', 0)} |")
    out.append("")
    out.append("## 후보")
    out.append("")
    out.append("| 파일:줄 | 규칙 | 신뢰도 | 권고 | 미리보기 | prior |")
    out.append("|---|---|---|---|---|---|")
    for item in data.findings:
        if item.get("stale"):
            continue
        preview = f"`{_cell(item.get('preview', ''))}`" if "preview" in item else "(생략)"
        prior_text = _cell(_fmt_prior(item.get("prior"))) or "-"
        out.append(f"| `{_cell(item['file_path'])}:{item['line_start']}` | "
                   f"{item['rule_id']} | {item['confidence']} | "
                   f"{item['recommendation']} | {preview} | {prior_text} |")
    out.append("")
    out.append("## stale")
    out.append("")
    stale_items = [item for item in data.findings if item.get("stale")]
    if stale_items:
        out.append("| 파일:줄 | 규칙 | 신뢰도 | 미리보기 |")
        out.append("|---|---|---|---|")
        for item in stale_items:
            preview = f"`{_cell(item.get('preview', ''))}`" if "preview" in item else "(생략)"
            out.append(f"| `{_cell(item['file_path'])}:{item['line_start']}` | "
                       f"{item['rule_id']} | {item['confidence']} | {preview} |")
    else:
        out.append("stale 후보 없음.")
    out.append("")
    out.append("## 실측 증거")
    out.append("")
    if data.evidence:
        out.append("| trace | 형식 | 강도 | 중복 | 리뷰어 | 조기종료 |")
        out.append("|---|---|---|---:|---:|---:|")
        for ev in data.evidence:
            out.append(f"| {ev['trace_id']} | {ev['format']} | {ev['strength']} | "
                       f"{ev['duplicate_ratio'] * 100:.1f}% | "
                       f"{ev['reviewer_ratio'] * 100:.1f}% | {ev['early_stops']} |")
    else:
        out.append("측정 없음 — `evidence`를 실행하세요.")
    out.append("")
    out.append("## 결정")
    out.append("")
    if data.decisions:
        out.append("| id | finding | 행동 | eval | 사유 | 결정자 | 시각 |")
        out.append("|---|---|---|---|---|---|---|")
        for dec in data.decisions:
            reason = _cell(redact(dec["reason"])[:200])
            out.append(f"| {dec['decision_id']} | {dec['finding_id']} | "
                       f"{dec['action']} | {dec['eval_verdict'] or '-'} | "
                       f"{reason} | {dec['decided_by']} | {dec['decided_at']} |")
    else:
        out.append("결정 없음.")
    out.append("")
    out.append("## 게이트")
    out.append("")
    gate = data.gate
    out.append(f"**{gate.get('verdict')}** (exit {gate.get('exit_code')})")
    out.append("")
    if gate.get("reasons"):
        out.append("| 코드 | 심각도 | finding | 메시지 |")
        out.append("|---|---|---|---|")
        for reason in gate["reasons"]:
            out.append(f"| {reason['code']} | {reason['severity']} | "
                       f"{reason.get('finding_id') or '-'} | {_cell(reason['message'])} |")
    out.append("")
    out.append("## 한계")
    out.append("")
    for line in LIMITS:
        out.append(f"- {line}")
    return "\n".join(out) + "\n"


def render_json(data: ReportData) -> str:
    return json.dumps(data.to_dict(), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def write_atomic(path: Path, text: str) -> None:
    path = Path(path)
    parent = path.parent if str(path.parent) else Path(".")
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StoreError(f"출력 디렉터리를 만들 수 없습니다: {parent}",
                         code="HA-S003") from exc
    fd = -1
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".hobble-", suffix=".tmp", dir=str(parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fd = -1
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(3):
            try:
                os.replace(tmp_name, path)
                tmp_name = ""
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep((0.05, 0.15, 0.4)[attempt])
    except OSError as exc:
        raise StoreError(f"리포트를 쓸 수 없습니다: {path} — {exc}", code="HA-S003") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:  # pragma: no cover
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
