"""Human-readable rendering.  ASCII friendly for cp949 consoles (PX-05)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from .models import RunView, Step


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return (datetime.fromtimestamp(float(ts), tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def local(ts: float | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")


def clock_text(ts: float | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")


def short_hash(value: str | None) -> str:
    if not value:
        return "-"
    if value.startswith("sha256:"):
        value = value[7:]
    return value[:8]


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    rows = [["" if cell is None else str(cell) for cell in row] for row in rows]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], len(cell))
    fmt = "  ".join("{:<%d}" % w for w in widths)
    lines = [fmt.format(*headers).rstrip()]
    for row in rows:
        padded = list(row) + [""] * (len(headers) - len(row))
        lines.append(fmt.format(*padded[:len(headers)]).rstrip())
    return "\n".join(lines)


def effect_label(step: Step, now: float) -> str:
    effect = step.effect(now)
    if effect == "NONE" and step.intent_state == "VOID" and step.intent_resolved_by:
        return f"NONE (human-void by {step.intent_resolved_by})"
    if effect == "NONE" and not step.pure and step.intent_free:
        return "NONE (no-intent declared)"
    if effect == "APPLIED" and step.intent_resolved_by:
        return "APPLIED (human)"
    return effect


def render_inspect(view: RunView, *, chain: dict | None = None,
                   events: Sequence[dict] = (), now: float = 0.0,
                   generations: bool = False) -> str:
    run = view.run
    done = sum(1 for s in view.steps if s.state == "COMPLETED")
    lines = [
        f"run   {run.run_id}  {run.state}  planned {len(run.plan_steps)}  "
        f"done {done}  held {view.held}",
        f"      created {local(run.created_at)}  updated {local(run.updated_at)}",
        "",
    ]
    headers = ["STEP", "GEN", "STATE", "ATT", "EFFECT", "APPROVAL", "LEASE", "RESULT / ERROR"]
    rows = []
    for step in view.steps:
        lease = "-"
        if step.state == "RUNNING" and step.lease_expires_at:
            expired = float(step.lease_expires_at) <= now
            lease = ("expired " if expired else "") + clock_text(step.lease_expires_at)
        tail_parts = []
        if step.result_hash:
            tail_parts.append("sha256:" + short_hash(step.result_hash))
        if step.result_ref:
            tail_parts.append(step.result_ref)
        if step.error_code:
            tail_parts.append(step.error_code)
        if step.may_have_run:
            tail_parts.append("MAY-HAVE-RUN")
        rows.append([step.step_id, step.generation, step.state, step.attempt,
                     effect_label(step, now), step.approval_state, lease,
                     " ".join(tail_parts) or "-"])
    lines.append(table(headers, rows))
    if generations and view.generations:
        lines.append("")
        lines.append("generations:")
        grows = [["++" if g.generation == max(x.generation for x in view.generations
                                              if x.step_id == g.step_id) else "  ",
                  g.step_id, g.generation, g.state, g.attempt, g.error_code or "-",
                  local(g.finished_at)] for g in view.generations]
        lines.append(table(["CUR", "STEP", "GEN", "STATE", "ATT", "ERROR", "FINISHED"], grows))
    if view.warnings:
        lines.append("")
        for warning in view.warnings:
            lines.append(f"{warning}  see run-journal inspect --verify")
    if events:
        lines.append("")
        lines.append("events (newest first):")
        for event in events:
            lines.append(f"  {event['seq']:>5} {local(event['ts'])} {event['kind']:<24}"
                         f" {event.get('step_id') or '-'}")
    if chain is not None:
        lines.append("")
        state = "ok" if chain.get("ok") else f"FAILED({chain.get('code')})"
        lines.append(f"chain {state}  events {chain.get('events')}  "
                     f"head {short_hash(chain.get('head'))}  "
                     f"anchor seq {chain.get('anchor', {}).get('seq')}  "
                     f"{chain.get('anchor', {}).get('status')}")
        for problem in chain.get("problems", []):
            lines.append(f"  {problem}")
    return "\n".join(lines)


def dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2, default=str)
