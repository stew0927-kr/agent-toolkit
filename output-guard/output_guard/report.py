"""Report rendering: JSON (§8.3), table (§8.2), Markdown (§8.4)."""

from __future__ import annotations

import datetime as dt

from .errors import Issue, Severity, Stage, jsonable

STAGE_LABEL = {Stage.SCHEMA: "format", Stage.VALUES: "values", Stage.CONTRACT: "contract"}
STATUS_LABEL = {"pass": "PASS", "warn": "WARN", "review": "REVIEW", "fail": "BLOCK",
                "skipped": "SKIP", "error": "ERROR"}
SEVERITY_LABEL = {Severity.ERROR: "ERROR", Severity.REVIEW: "REVIEW", Severity.WARN: "WARN",
                  Severity.INFO: "INFO"}


def _now(options: dict) -> str:
    tz = options.get("tzinfo") or dt.timezone(dt.timedelta(hours=9))
    return dt.datetime.now(tz).isoformat(timespec="seconds")


def build_report(verdict, *, meta: dict | None = None, options: dict | None = None,
                 claims_source: str | None = None, version: str = "1.0.0") -> dict:
    meta = meta or {}
    options = options or {}
    report = {
        "tool": "output-guard",
        "version": version,
    }
    if not options.get("no_timestamp"):
        report["generated_at"] = meta.get("generated_at") or _now(options)
    report.update({
        "decision": verdict.decision,
        "exit_code": verdict.exit_code,
        "blocked_by": list(verdict.blocked_by),
        "review": jsonable(verdict.review),
        "inputs": meta.get("inputs", {}),
        "options": {
            "fail_on": options.get("fail_on", "error"),
            "strict": bool(options.get("strict", False)),
            "date_granularity": options.get("date_granularity", "day"),
        },
        "claims_source": claims_source or meta.get("claims_source")
        or _claims_source(verdict),
        "stages": {stage.value: verdict.stages[stage].to_dict() for stage in Stage
                   if stage in verdict.stages},
        "stats": jsonable(dict(verdict.stats)),
    })
    if "prose_skipped" not in report["stats"]:
        values = verdict.stages.get(Stage.VALUES)
        report["stats"]["prose_skipped"] = (values.stats.get("prose_skipped", 0) if values else 0)
    limit = int(options.get("max_issues", 200) or 200)
    _truncate(report, limit)
    return report


def _claims_source(verdict) -> str:
    values = verdict.stages.get(Stage.VALUES)
    if values is None:
        return "none"
    return values.stats.get("claims_source", "none")


def _truncate(report: dict, limit: int) -> None:
    total = sum(len(stage["issues"]) for stage in report["stages"].values())
    if total <= limit:
        return
    kept: list[tuple[str, dict]] = []
    seen_codes: set[str] = set()
    # first pass: one issue per code (B14)
    for stage_name, stage in report["stages"].items():
        for issue in stage["issues"]:
            if issue["code"] not in seen_codes:
                seen_codes.add(issue["code"])
                kept.append((stage_name, issue))
                if len(kept) >= limit:
                    break
        if len(kept) >= limit:
            break
    # second pass: fill remaining from the deterministic order
    if len(kept) < limit:
        chosen = {(s, i["code"], i.get("pointer", ""), i.get("message", "")) for s, i in kept}
        for stage_name, stage in report["stages"].items():
            for issue in stage["issues"]:
                key = (stage_name, issue["code"], issue.get("pointer", ""), issue.get("message", ""))
                if key in chosen:
                    continue
                kept.append((stage_name, issue))
                chosen.add(key)
                if len(kept) >= limit:
                    break
            if len(kept) >= limit:
                break
    for stage_name, stage in report["stages"].items():
        stage["issues"] = [issue for name, issue in kept if name == stage_name]
    report["issues_truncated"] = True


def render_table(verdict, *, meta: dict | None = None, report: dict | None = None,
                 max_issues: int = 200) -> str:
    meta = meta or {}
    report = report or build_report(verdict, meta=meta, options={"no_timestamp": True})
    head = "output-guard 1.0.0"
    bits = []
    for key in ("schema", "input"):
        item = meta.get("inputs", {}).get(key)
        if item:
            bits.append(f"{key}:{item.get('path', '')}")
    sources = meta.get("inputs", {}).get("sources") or []
    if sources:
        bits.append("source:" + ",".join(str(s.get("path", "")) for s in sources))
    lines = [(head + "  " + "  ".join(bits)).strip()]
    for stage in Stage:
        result = verdict.stages.get(stage)
        if result is None:
            continue
        label = STAGE_LABEL[stage]
        status = STATUS_LABEL.get(result.status, result.status)
        if stage is Stage.SCHEMA:
            detail = f"{result.stats.get('nodes', 0)} nodes, {len(result.by_severity(Severity.ERROR))} errors"
        elif stage is Stage.VALUES:
            detail = (f"{result.stats.get('claims', 0)} claims, {result.stats.get('matched', 0)} matched, "
                      f"{result.stats.get('failed', 0)} failed, {result.stats.get('reviewed', 0)} review")
            if result.status == "skipped":
                detail = "skipped (" + (result.skipped_reason or "-") + ")"
        else:
            detail = f"{result.stats.get('rules', 0)} rules, {result.stats.get('failed', 0)} failed"
            if result.status == "skipped":
                detail = "skipped (" + (result.skipped_reason or "-") + ")"
        lines.append(f"  {label:<10}{status:<8}{detail}")
        shown = 0
        for issue in sorted(result.issues, key=Issue.sort_key):
            if issue.severity is Severity.INFO:
                continue
            if shown >= max_issues:
                lines.append("            … 이슈가 더 있습니다(--max-issues)")
                break
            pointer = issue.pointer or ""
            rule = f" rule={issue.rule_id}" if issue.rule_id else ""
            lines.append(f"            {issue.code}  {pointer}{rule}  {issue.message}".rstrip())
            if issue.evidence:
                evidence = issue.evidence
                span = evidence.get("span")
                token = evidence.get("token") or evidence.get("raw_token") or ""
                extra = ""
                if span:
                    extra = f" ({span[0]}–{span[1]})"
                if token:
                    lines.append(f"                   evidence: \"{token}\"{extra}")
            if issue.hint:
                lines.append(f"                   hint: {issue.hint}")
            shown += 1
    reasons = verdict.review.get("reasons") or []
    lines.append(f"  verdict  {verdict.decision}   exit={verdict.exit_code}"
                 + (f"   review: {', '.join(reasons)}" if reasons else ""))
    return "\n".join(lines)


def render_markdown(verdict, *, meta: dict | None = None, report: dict | None = None) -> str:
    report = report or build_report(verdict, meta=meta, options={"no_timestamp": True})
    lines = ["# output-guard 리포트", "",
             f"- 판정: **{verdict.decision}** (exit {verdict.exit_code})"]
    if verdict.review.get("required"):
        lines.append(f"- 사람 확인 필요: {', '.join(verdict.review.get('reasons', []))}")
    lines.append(f"- claims_source: {report.get('claims_source')}")
    lines.append("")
    lines.append("| 단계 | 상태 | 건수 |")
    lines.append("|---|---|---|")
    for stage in Stage:
        stage_report = report["stages"].get(stage.value)
        if not stage_report:
            continue
        lines.append(f"| {STAGE_LABEL[stage]} | {STATUS_LABEL.get(stage_report['status'], stage_report['status'])} | {len(stage_report['issues'])} |")
    lines.append("")
    lines.append("## 실패·확인 항목")
    lines.append("")
    for stage in Stage:
        stage_report = report["stages"].get(stage.value)
        if not stage_report:
            continue
        for issue in stage_report["issues"]:
            pointer = issue.get("pointer") or ""
            rule = f" (rule={issue['rule_id']})" if issue.get("rule_id") else ""
            lines.append(f"- `{issue['code']}` {pointer}{rule} — {issue['message']}")
            evidence = issue.get("evidence") or {}
            if evidence.get("token"):
                lines.append(f"  - 근거: `{evidence['token']}`")
    lines.append("")
    lines.append("## 입력 해시")
    lines.append("")
    for name, item in (report.get("inputs") or {}).items():
        if isinstance(item, dict) and "sha256" in item:
            lines.append(f"- {name}: `{item['sha256'][:16]}…` ({item.get('bytes', 0)} bytes)")
        elif isinstance(item, list):
            for entry in item:
                lines.append(f"- {name}: `{entry.get('path')}` `{str(entry.get('sha256', ''))[:16]}…`")
    lines.append("")
    lines.append("> 값 대조는 날조 방지기이며, 귀속 정확성을 증명하지 않습니다. REVIEW는 사람 확인 큐로 보내세요.")
    return "\n".join(lines)
