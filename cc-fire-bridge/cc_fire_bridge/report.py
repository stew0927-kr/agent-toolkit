"""report·status — 원장에서만 계산 (L9, 파일 스캔 없음)."""

from __future__ import annotations

from typing import Any, Mapping

from . import money
from .config import Config
from .ledger import Ledger
from .models import (REPORT_SCHEMA, STATUS_SCHEMA, STATUSES, now_ms, to_iso)


def _iso(ms: int | None) -> str | None:
    return to_iso(ms)


def build_report(ledger: Ledger, *, since_ms: int, task_id: str | None = None,
                 now: int | None = None) -> dict[str, Any]:
    now = now_ms() if now is None else int(now)
    attempts = ledger.list_attempts(since_ms=since_ms, task_id=task_id, limit=10000)
    by_status = {status: 0 for status in STATUSES}
    code_counts: dict[str, int] = {}
    cost_total = 0
    unsettled = 0
    tasks: dict[str, dict[str, Any]] = {}
    unconfirmed: list[dict[str, Any]] = []
    warnings: list[str] = []
    for attempt in attempts:
        by_status[attempt.status] = by_status.get(attempt.status, 0) + 1
        cost_total += int(attempt.cost_micros or 0)
        if attempt.budget_reservation_id and not attempt.budget_settled:
            unsettled += 1
        if attempt.error_code:
            code_counts[attempt.error_code] = code_counts.get(attempt.error_code, 0) + 1
        for warning in attempt.warnings:
            if warning not in warnings:
                warnings.append(warning)
        entry = tasks.setdefault(attempt.task_id, {
            "task_id": attempt.task_id,
            "title": "",
            "latest": None,
            "counts": {status: 0 for status in STATUSES},
        })
        entry["counts"][attempt.status] = entry["counts"].get(attempt.status, 0) + 1
        latest = entry["latest"]
        if latest is None or attempt.attempt_seq > latest["_seq"]:
            acceptance = ledger.acceptance_of(attempt.attempt_id)
            entry["latest"] = {
                "_seq": attempt.attempt_seq,
                "attempt_id": attempt.attempt_id,
                "status": attempt.status,
                "mode": attempt.mode,
                "at": _iso(attempt.created_ms),
                "at_ms": attempt.created_ms,
                "cost_usd": money.format_micros(int(attempt.cost_micros or 0)),
                "cost_micros": int(attempt.cost_micros or 0),
                "acceptance_overall": acceptance.overall,
                "error_code": attempt.error_code,
            }
        if attempt.status == "unconfirmed":
            unconfirmed.append({
                "attempt_id": attempt.attempt_id,
                "task_id": attempt.task_id,
                "mode": attempt.mode,
                "created_at": _iso(attempt.created_ms),
                "age_min": (now - attempt.created_ms) // 60_000,
                "next": "cfb collect --attempt … --from-file … 또는 cfb reconcile --resolve",
            })
    for entry in tasks.values():
        latest = entry.get("latest")
        if latest:
            latest.pop("_seq", None)
            try:
                snapshot = ledger.task_snapshot(attempts_task_fp(ledger, entry["task_id"]))
                entry["title"] = snapshot.get("title", "")
            except Exception:
                entry["title"] = ""
    chain = ledger.verify_chain()
    config = getattr(ledger, "config", None)
    limits = {"task_hour": 0, "account_hour": 0, "per_task": None,
              "per_account": None}
    if config is not None:
        since_hour = now - config.limits.window_sec * 1000
        task_hour, account_hour = ledger.count_calls(task_id=task_id or "",
                                                     since_ms=since_hour)
        limits = {"task_hour": task_hour, "account_hour": account_hour,
                  "per_task": config.limits.per_task_per_hour,
                  "per_account": config.limits.per_account_per_hour}
    unconfirmed.sort(key=lambda item: item["created_at"] or "")
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": _iso(now),
        "window": {"since": _iso(since_ms), "until": _iso(now)},
        "root": {"path": config.repo.path if config else "",
                 "root_id": (config and _root_id(config)) or ""},
        "totals": {
            "by_status": by_status,
            "attempts": len(attempts),
            "live": sum(by_status[s] for s in ("planned", "fired", "collected",
                                               "unconfirmed")),
            "unconfirmed": by_status.get("unconfirmed", 0),
            "blocked": by_status.get("blocked", 0),
            "failed": by_status.get("failed", 0),
            "collected": by_status.get("collected", 0),
            "cost_micros": cost_total,
            "cost_usd": money.format_micros(cost_total),
            "unsettled": unsettled,
        },
        "tasks": list(tasks.values()),
        "unconfirmed": unconfirmed,
        "blocked_codes": code_counts,
        "chain": {"ok": chain.ok, "events": chain.events, "head": chain.head,
                  "anchor_status": chain.anchor_status,
                  "first_bad_id": chain.first_bad_id},
        "limits": limits,
        "warnings": warnings,
    }


def attempts_task_fp(ledger: Ledger, task_id: str) -> str:
    attempt = ledger.latest_attempt(task_id)
    if attempt is None:
        raise KeyError(task_id)
    return attempt.task_fp


def _root_id(config: Config) -> str:
    from .paths import root_id
    repo = config.repo_real()
    return root_id(repo) if repo is not None else ""


def render_markdown(report: Mapping[str, Any]) -> str:
    totals = report["totals"]
    lines = [f"# cc-fire-bridge 보고 — {report['generated_at']}", ""]
    lines.append(f"기간: {report['window']['since']} ~ {report['window']['until']}")
    lines.append("")
    lines.append(f"- 시도 {totals['attempts']}건 · 비용 ${totals['cost_usd']}")
    lines.append("- 상태: " + ", ".join(
        f"{k} {v}" for k, v in totals["by_status"].items() if v))
    lines.append(f"- 미확인 {totals['unconfirmed']} · 차단 {totals['blocked']} · "
                 f"미정산 예약 {totals['unsettled']}")
    lines.append(f"- 체인: {'정상' if report['chain']['ok'] else '손상'} "
                 f"({report['chain']['events']} events, anchor "
                 f"{report['chain']['anchor_status']})")
    lines.append("")
    lines.append("| 시각 | 작업 | 시도 | 모드 | 상태 | 비용 | 수용 | 코드 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for task in report["tasks"]:
        latest = task.get("latest") or {}
        lines.append("| " + " | ".join(
            _cell(value) for value in (
                latest.get("at") or "", task["task_id"],
                latest.get("attempt_id") or "", latest.get("mode") or "-",
                latest.get("status") or "", latest.get("cost_usd") or "0.00",
                latest.get("acceptance_overall") or "not_run",
                latest.get("error_code") or "")) + " |")
    lines.append("")
    if report["unconfirmed"]:
        lines.append("## 다음 할 일")
        lines.append("")
        for item in report["unconfirmed"][:10]:
            lines.append(f"- 미확인 {item['attempt_id']} ({item['age_min']}분) — "
                         f"{item['next']}")
    else:
        lines.append("## 다음 할 일")
        lines.append("")
        lines.append("- 미확인 시도가 없습니다. `cfb fire --task …`로 다음 작업을 시작하세요.")
    return "\n".join(lines) + "\n"


def _cell(value: Any) -> str:
    text = str(value).replace("|", "\\|").replace("\n", " ")
    return text


def build_status(ledger: Ledger, config: Config, *, now: int | None = None) -> dict[str, Any]:
    now = now_ms() if now is None else int(now)
    counts = {status: 0 for status in STATUSES}
    live: list[dict[str, Any]] = []
    warnings: list[str] = []
    for attempt in ledger.list_attempts(limit=1000):
        counts[attempt.status] = counts.get(attempt.status, 0) + 1
        if attempt.status in ("planned", "fired", "unconfirmed"):
            live.append({"attempt_id": attempt.attempt_id,
                         "task_id": attempt.task_id,
                         "status": attempt.status,
                         "age_min": (now - attempt.updated_ms) // 60_000})
            for warning in attempt.warnings:
                if warning not in warnings:
                    warnings.append(warning)
    chain = ledger.verify_chain(limit=1000)
    if not chain.ok:
        warnings.append("CFB-D004")
    since_hour = now - config.limits.window_sec * 1000
    task_hour, account_hour = ledger.count_calls(task_id="", since_ms=since_hour)
    status = {
        "schema": STATUS_SCHEMA,
        "ledger": {"db": str(ledger.db), "root": config.repo.path,
                   "root_id": _root_id(config),
                   "schema_version": int(ledger.meta("schema_version") or 0),
                   "wal": _wal(ledger), "events": chain.events,
                   "chain_ok": chain.ok,
                   "anchor_status": chain.anchor_status},
        "config": {"path": str(config.path), "sha256": config.sha256,
                   "mode": config.bridge.default_mode, "repo": config.repo.path,
                   "token_env": config.cloud.token_env,
                   "budget": {"enabled": config.budget.enabled,
                              "model": config.budget.model,
                              "db": config.budget.db},
                   "journal": {"enabled": config.journal.enabled}},
        "counts": {**counts, "total": sum(counts.values())},
        "live": live,
        "limits": {"task_hour": task_hour, "account_hour": account_hour,
                   "per_task": config.limits.per_task_per_hour,
                   "per_account": config.limits.per_account_per_hour},
        "warnings": warnings,
        "next_action": "",
    }
    status["next_action"] = next_action(status)
    return status


def _wal(ledger: Ledger) -> bool:
    try:
        mode = ledger._con.execute("PRAGMA journal_mode").fetchone()[0]
    except Exception:
        return False
    return str(mode).lower() == "wal"


def next_action(status: Mapping[str, Any]) -> str:
    counts = status.get("counts") or {}
    if counts.get("unconfirmed"):
        return "cfb reconcile — 미확인 시도를 먼저 종결하세요"
    live = status.get("live") or []
    if any(item.get("status") == "fired" and item.get("age_min", 0) >= 24 * 60
           for item in live):
        return "cfb collect --attempt … — 오래된 실행의 증거를 수집하세요"
    if not (status.get("ledger") or {}).get("chain_ok", True):
        return "cfb doctor — 체인이 손상되었습니다. 백업부터"
    if counts.get("planned"):
        return "cfb reconcile — planned 상태가 남아 있습니다"
    return "cfb fire --task … — 다음 작업을 시작할 수 있습니다"
