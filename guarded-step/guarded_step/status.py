"""``guarded-step status`` — read-only report over verdict files and ledgers.

No ledger file is opened directly (design P3): the journal, budget and circuit
state are asked through their own CLIs. The verdict files under ``ctx/`` are the
adapter's own records.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

from .config import load_config, resolve_home
from .errors import GSError, verdict_of
from .status_alerts import compute_alerts
from .tools import Tools, resolve

SINCE_RE = re.compile(r"^(\d+)([smhd])$")
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_since(text: str) -> int:
    match = SINCE_RE.match(str(text).strip())
    if not match:
        raise GSError(f"--since 형식은 30m/24h/7d 다: {text!r}", code="GS-U015")
    return int(match.group(1)) * UNITS[match.group(2)]


def _load_verdicts(home: Path, since_s: int, run: str | None, step: str | None):
    entries = []
    ctx = home / "ctx"
    cutoff = time.time() - since_s
    if not ctx.is_dir():
        return entries
    for run_dir in sorted(ctx.iterdir()):
        if not run_dir.is_dir():
            continue
        if run and run_dir.name != run:
            continue
        for path in sorted(run_dir.glob("*.verdict.json")):
            try:
                if path.stat().st_mtime < cutoff:
                    continue
            except OSError:
                continue
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            sid = payload.get("step")
            if step and sid != step:
                continue
            entries.append({
                "run": payload.get("run") or run_dir.name,
                "step": sid,
                "exit": payload.get("exit"),
                "verdict": payload.get("verdict") or verdict_of(int(payload.get("exit") or 2)),
                "reason": payload.get("reason"),
                "at": path.stat().st_mtime,
                "file": str(path),
            })
    entries.sort(key=lambda item: item["at"])
    return entries


def _counts(entries) -> dict:
    counts: dict = {}
    for entry in entries:
        bucket = counts.setdefault(entry["step"], {})
        bucket[entry["verdict"]] = bucket.get(entry["verdict"], 0) + 1
    return counts


def _breaker_states(tools: Tools) -> list:
    result = tools.circuit(["status", "--json"])
    if result.code != 0 or not result.json:
        return []
    opened = []
    for item in result.json.get("breakers") or []:
        if isinstance(item, dict) and item.get("state") == "open":
            opened.append({"name": item.get("name"),
                           "open_remaining_s": item.get("open_remaining_s")})
    return opened


def _budget_state(tools: Tools) -> tuple[list, list, bool]:
    result = tools.budget(["--json", "status"])
    if result.code != 0 or not result.json:
        return [], [], False
    kills = [str((k or {}).get("scope_key", "")).replace("\x1f", ":")
             for k in result.json.get("kill_switches") or []]
    cools = [str((k or {}).get("scope_key", "")).replace("\x1f", ":")
             for k in result.json.get("active_cooldowns") or []]
    return kills, cools, True


def _dead_letters(tools: Tools, run: str | None) -> list:
    if not run:
        return []
    result = tools.journal(["--json", "inspect", run, "--held", "--limit", "200"])
    if result.code != 0 or not result.json:
        return []
    found = []
    for item in result.json.get("steps") or []:
        if isinstance(item, dict) and item.get("state") == "DEAD_LETTER":
            found.append({"run": run, "step": item.get("step_id"),
                          "generation": item.get("generation")})
    return found


def run_status(args) -> int:
    cfg = load_config(args.config, require=False)
    if args.home:
        cfg = replace(cfg, home=str(resolve_home(args.home, cfg.home)))
    home = Path(cfg.home or resolve_home(None, None))
    try:
        since_s = parse_since(args.since)
    except GSError as exc:
        if args.json:
            sys.stdout.write(json.dumps(exc.as_payload(), sort_keys=True) + "\n")
        else:
            sys.stderr.write(f"error [{exc.code}]: {exc.message}\n")
        return exc.exit_code

    specs = {}
    options = getattr(args, "tool_options", {}) or {}
    for name in ("run-journal", "circuit-guard"):
        spec = resolve(name, options=options, cfg_tools=cfg.tools)
        if spec is not None:
            specs[name] = spec

    entries = _load_verdicts(home, since_s, args.run, args.step)
    counts = _counts(entries)
    problems = []
    breakers = []
    kills: list = []
    cools: list = []
    dead = []
    if specs:
        bundle = Tools(specs, home=home, timeout=30.0,
                       circuit_config=cfg.circuit_config)
        breakers = _breaker_states(bundle)
        dead = _dead_letters(bundle, args.run)
        if cfg.needs_budget and "budgetctl" not in specs:
            spec = resolve("budgetctl", options=options, cfg_tools=cfg.tools)
            if spec is not None:
                specs["budgetctl"] = spec
        if "budgetctl" in specs:
            kills, cools, ok = _budget_state(bundle)
            if not ok:
                problems.append("budgetctl status 조회 실패")

    needs_human = [entry for entry in entries if entry["exit"] == 40]
    held = [entry for entry in entries if entry["exit"] == 20]
    alerts = compute_alerts(entries, cfg.status, dead_letters=dead)

    exit_code = 0
    if needs_human or dead:
        exit_code = 40
    elif breakers or kills or cools:
        exit_code = 20
    if problems:
        exit_code = 2

    payload = {
        "schema": "guarded-step.status/1",
        "since": args.since,
        "window_s": since_s,
        "exit": exit_code,
        "needs_human": needs_human,
        "held": held,
        "dead_letters": dead,
        "breakers_open": breakers,
        "kills": kills,
        "cooldowns": cools,
        "counts": counts,
        "alerts": alerts,
        "problems": problems,
    }
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write(f"status: {args.since} 창  runs={len({e['run'] for e in entries})}"
                         f"  records={len(entries)}\n")
        for step, bucket in sorted(counts.items()):
            parts = ", ".join(f"{k}={v}" for k, v in sorted(bucket.items()))
            sys.stdout.write(f"  {step:<24} {parts}\n")
        for item in dead:
            sys.stdout.write(f"  DEAD_LETTER {item['run']}/{item['step']} g{item['generation']}\n")
        for item in needs_human:
            sys.stdout.write(f"  NEEDS_HUMAN {item['run']}/{item['step']}  {item.get('reason') or ''}\n")
        for item in breakers:
            sys.stdout.write(f"  circuit open {item['name']} (retry in {item.get('open_remaining_s')}s)\n")
        for item in kills:
            sys.stdout.write(f"  kill switch {item}\n")
        for item in cools:
            sys.stdout.write(f"  cooldown {item}\n")
        if alerts:
            sys.stdout.write("alerts: " + ", ".join(f"{a['id']} {a['detail']}" for a in alerts) + "\n")
        if problems:
            sys.stdout.write("problems: " + "; ".join(problems) + "\n")
    return exit_code
