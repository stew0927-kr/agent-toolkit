"""현황판 — 최근 실행·지연·미이관·아웃박스를 한눈에.

Markdown은 사람이 읽고, JSON은 다른 도구가 읽는다. 두 출력은 같은 dict에서 나온다.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .errors import ConfigError, NotFoundError
from .ledger import Ledger
from .migration import (
    Policy,
    audit,
    evaluate_job,
    load_before,
    parse_before,
    summarize,
    worst_severity,
)
from .timeutil import display, humanize_sec, iso, parse_ts, resolve_tz, utcnow

SCHEMA = "cron-guard/board/v1"

ICONS = {
    "ok": "✅",
    "warn": "⚠️",
    "critical": "🛑",
    "info": "⏳",
    "disabled": "⏸",
}


def _duration_text(duration_ms: Optional[int]) -> str:
    if duration_ms is None:
        return "-"
    if duration_ms < 1000:
        return f"{duration_ms}ms"
    return humanize_sec(duration_ms / 1000)


def _short_path(path: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return str(path)


def _next_due(job: dict[str, Any], deadline_sec: int) -> Optional[str]:
    reference = parse_ts(job["last_success_at"]) or parse_ts(job["first_run_at"])
    if reference is None:
        return None
    return iso(reference + timedelta(seconds=deadline_sec))


def build_board(
    ledger: Ledger,
    *,
    now: Optional[Any] = None,
    tz_name: Optional[str] = "Asia/Seoul",
    policy: Optional[Policy] = None,
    plan_name: Optional[str] = None,
    before_path: Optional[str | Path] = None,
    recent: int = 3,
    include_disabled: bool = True,
) -> dict[str, Any]:
    moment = now or utcnow()
    policy = policy or Policy()
    tz = resolve_tz(tz_name)

    raw_jobs = ledger.list_jobs()
    jobs: list[dict[str, Any]] = []
    health_list = []
    for job in raw_jobs:
        if not job["enabled"]:
            if not include_disabled:
                continue
            health = evaluate_job(job, now=moment, policy=policy)
            state, severity = "DISABLED", "disabled"
            silence = None
        else:
            health = evaluate_job(
                job,
                now=moment,
                policy=policy,
                running_since=ledger.running_since(job["job_id"]),
            )
            health_list.append(health)
            state, severity = health.state, health.severity
            silence = health.silence_sec
        last_run = ledger.last_run(job["job_id"])
        jobs.append(
            {
                "job_id": job["job_id"],
                "name": job["name"],
                "enabled": bool(job["enabled"]),
                "schedule": job["schedule"],
                "owner": job["owner"],
                "state": state,
                "severity": severity,
                "deadline_sec": health.deadline_sec,
                "silence_sec": silence,
                "consecutive_failures": job["consecutive_failures"],
                "last_run_at": job["last_run_at"],
                "last_success_at": job["last_success_at"],
                "first_run_at": job["first_run_at"],
                "next_due_at": _next_due(job, health.deadline_sec),
                "done_line": job["done_line"],
                "disabled_reason": job["disabled_reason"],
                "last_run": {
                    "run_id": last_run["run_id"],
                    "status": last_run["status"],
                    "exit_code": last_run["exit_code"],
                    "started_at": last_run["started_at"],
                    "duration_ms": last_run["duration_ms"],
                    "done_line": last_run["done_line"],
                }
                if last_run
                else None,
            }
        )

    migration: Optional[dict[str, Any]] = None
    migration_error: Optional[str] = None
    try:
        snapshot = None
        active_plan = plan_name
        if before_path is not None:
            snapshot = load_before(before_path, default_tz=tz)
        else:
            plan = ledger.get_plan(plan_name) if plan_name else ledger.latest_plan()
            if plan is not None:
                active_plan = plan["name"]
                snapshot = parse_before(plan["before_json"], source_hint=plan["name"], default_tz=tz)
        if snapshot is not None:
            result = audit(
                ledger,
                snapshot,
                plan_name=active_plan,
                now=moment,
                policy=policy,
            )
            migration = {
                "plan": result.plan_name,
                "source": result.source,
                "captured_at": result.captured_at,
                "checked_legacy": result.checked_legacy,
                "retired": result.retired,
                "verdict": result.verdict,
                "exit_code": result.exit_code,
                "counts": result.count_by_code(),
                "gaps": [issue.as_dict() for issue in result.issues],
            }
        elif plan_name:
            raise NotFoundError(f"이관 플랜이 없습니다: {plan_name}")
    except (ConfigError, NotFoundError) as exc:
        migration_error = str(exc)

    counts = summarize(health_list)
    outbox_counts = ledger.count_outbox()
    oldest = ledger.pending_outbox_age(now=iso(moment))
    all_severities = [health.severity for health in health_list]
    if migration:
        all_severities.extend(issue["severity"] for issue in migration["gaps"])
    overall = worst_severity(all_severities) if all_severities else "ok"

    limit = max(int(recent) * max(1, len(jobs)), 10)
    recent_runs = [
        {
            "run_id": row["run_id"],
            "job_id": row["job_id"],
            "status": row["status"],
            "exit_code": row["exit_code"],
            "started_at": row["started_at"],
            "duration_ms": row["duration_ms"],
            "summary": row["summary"],
            "done_line": row["done_line"],
        }
        for row in ledger.list_runs(limit=min(limit, 100))
    ]

    return {
        "schema": SCHEMA,
        "generated_at": iso(moment),
        "timezone": tz_name or "Asia/Seoul",
        "db_path": _short_path(ledger.path),
        "version": __version__,
        "overall": overall,
        "counts": {
            **counts,
            "jobs": len(jobs),
            "enabled": len([job for job in jobs if job["enabled"]]),
            "disabled": len([job for job in jobs if not job["enabled"]]),
        },
        "jobs": jobs,
        "migration": migration,
        "migration_error": migration_error,
        "outbox": {
            "counts": outbox_counts,
            "oldest_pending_age_sec": oldest,
            "pending": outbox_counts["pending"] + outbox_counts["failed"],
            "dead": outbox_counts["dead"],
        },
        "recent_runs": recent_runs,
    }


def _fmt_ts(value: Optional[str], tz: Any) -> str:
    return display(value, tz)


def _age(value: Optional[str], moment: Any) -> str:
    stamp = parse_ts(value)
    if stamp is None:
        return "-"
    return humanize_sec((moment - stamp).total_seconds())


def render_markdown(board: dict[str, Any], *, tz_name: Optional[str] = None) -> str:
    tz = resolve_tz(tz_name or board.get("timezone"))
    moment = parse_ts(board["generated_at"])
    counts = board["counts"]
    lines: list[str] = []
    lines.append(f"# cron-guard 현황판")
    lines.append("")
    lines.append(
        f"기준 시각 **{_fmt_ts(board['generated_at'], tz)}** · 원장 `{board['db_path']}` · "
        f"v{board['version']}"
    )
    lines.append("")
    lines.append(
        f"작업 {counts['jobs']}개 (활성 {counts['enabled']} · 비활성 {counts['disabled']}) · "
        f"정상 {counts['ok']} · 경고 {counts['warn']} · 심각 {counts['critical']} · "
        f"아웃박스 대기 {board['outbox']['pending']} (오래된 것 {humanize_sec(board['outbox']['oldest_pending_age_sec'])})"
    )
    lines.append("")

    lines.append("## 작업")
    lines.append("")
    lines.append("| 상태 | job | 주기 | 마지막 성공 | 경과 | 기한 | 연속 실패 | 다음 기한 |")
    lines.append("|---|---|---|---|---|---|---:|---|")
    for job in board["jobs"]:
        icon = ICONS.get(job["severity"], "•")
        state = "비활성" if not job["enabled"] else job["state"]
        lines.append(
            "| {icon} {state} | `{job_id}` | {schedule} | {last} | {age} | {deadline} | {fail} | {next_due} |".format(
                icon=icon,
                state=_escape(state),
                job_id=job["job_id"],
                schedule=_escape(job["schedule"] or "-"),
                last=_fmt_ts(job["last_success_at"], tz),
                age=_age(job["last_success_at"], moment),
                deadline=humanize_sec(job["deadline_sec"]),
                fail=job["consecutive_failures"],
                next_due=_fmt_ts(job["next_due_at"], tz) if job["next_due_at"] else "-",
            )
        )
    if not board["jobs"]:
        lines.append("| | _등록된 작업 없음_ | | | | | | |")
    lines.append("")

    migration = board.get("migration")
    if migration:
        lines.append(f"## 이관 대조 — `{migration['plan'] or '-'}`")
        lines.append("")
        lines.append(
            f"출처 {migration['source'] or '-'} · 캡처 {migration['captured_at'] or '-'} · "
            f"대조 {migration['checked_legacy']}건 · 판정 **{migration['verdict']}** ({migration['exit_code']})"
        )
        if migration["retired"]:
            lines.append(f"의도적 폐기: {', '.join(migration['retired'])}")
        lines.append("")
        if migration["gaps"]:
            lines.append("| 갭 | 대상 | 새 작업 | 내용 |")
            lines.append("|---|---|---|---|")
            for gap in migration["gaps"]:
                target = gap.get("data", {}).get("legacy_id") or gap.get("job_id") or "-"
                new_job = gap.get("data", {}).get("new_job_id") or gap.get("job_id") or "-"
                lines.append(
                    f"| {_escape(gap['code'])} ({_escape(gap['severity'])}) | `{_escape(str(target))}` | "
                    f"`{_escape(str(new_job))}` | {_escape(gap['detail'])} |"
                )
        else:
            lines.append("갭 없음 — 끈 작업과 켠 작업이 모두 원장에 있습니다.")
        lines.append("")
    elif board.get("migration_error"):
        lines.append("## 이관 대조")
        lines.append("")
        lines.append(f"대조할 수 없습니다: {_escape(board['migration_error'])}")
        lines.append("")

    outbox = board["outbox"]
    lines.append("## 아웃박스")
    lines.append("")
    lines.append(
        " · ".join(
            f"{name} {outbox['counts'][name]}"
            for name in ("pending", "sending", "failed", "dead", "sent")
        )
    )
    if outbox["oldest_pending_age_sec"] is not None:
        lines.append("")
        lines.append(f"가장 오래된 대기: {humanize_sec(outbox['oldest_pending_age_sec'])} 전")
    lines.append("")

    lines.append("## 최근 실행")
    lines.append("")
    if board["recent_runs"]:
        lines.append("| 시각 | job | 상태 | exit | 소요 | 요약 |")
        lines.append("|---|---|---|---:|---:|---|")
        for run in board["recent_runs"][:10]:
            lines.append(
                f"| {_fmt_ts(run['started_at'], tz)} | `{run['job_id']}` | {_escape(run['status'])} | "
                f"{run['exit_code'] if run['exit_code'] is not None else '-'} | "
                f"{_duration_text(run['duration_ms'])} | {_escape((run['summary'] or '')[:80])} |"
            )
    else:
        lines.append("_실행 기록 없음_")
    lines.append("")
    return "\n".join(lines)


def render_json(board: dict[str, Any]) -> str:
    return json.dumps(board, ensure_ascii=False, indent=2, sort_keys=False)


def _escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")
