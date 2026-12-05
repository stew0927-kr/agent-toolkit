"""Read-only health checks (D01~D20).  ``--fix`` only repairs run state (S23)."""

from __future__ import annotations

import json

from .errors import RunJournalError
from .models import TERMINAL_RUN_STATES, TERMINAL_STEP_STATES, DoctorCheck, DoctorReport, Step


def _check(checks: list[DoctorCheck], cid: str, name: str, ok: bool,
           detail: str = "", code: str | None = None) -> DoctorCheck:
    item = DoctorCheck(id=cid, name=name, ok=ok, detail=detail, code=code if not ok else None)
    checks.append(item)
    return item


def run_doctor(journal, *, fix: bool = False) -> DoctorReport:
    store = journal.store
    conn = store.connect()
    checks: list[DoctorCheck] = []
    warnings: list[str] = []
    fixed: list[str] = []
    now = journal.clock.wall()

    # D01 user_version
    version = store.user_version(conn)
    _check(checks, "D01", "user_version", version == 1, f"user_version={version}",
           "RJ-E204")

    # D02 / D03 integrity
    ok, detail = store.integrity_check(conn)
    _check(checks, "D02", "integrity_check", ok, detail, "RJ-E410")
    ok, detail = store.foreign_key_check(conn)
    _check(checks, "D03", "foreign_key_check", ok, detail, "RJ-E411")

    # D04 journal mode
    row = conn.execute("PRAGMA journal_mode").fetchone()
    mode = str(row[0]).lower() if row else "?"
    if mode != "wal":
        warnings.append("W008")
    _check(checks, "D04", "journal_mode=wal", mode == "wal", f"journal_mode={mode}")

    # D05 / D06 chain + anchor
    report = store.verify_chain(conn)
    _check(checks, "D05", "hash chain", report.ok,
           f"events={report.events} head={report.head[:8]}",
           report.code or "RJ-E402")
    if report.anchor_status in ("truncated", "rewritten"):
        _check(checks, "D06", "anchor", False,
               f"anchor {report.anchor_status} seq={report.anchor_seq}",
               "RJ-E405" if report.anchor_status == "truncated" else "RJ-E406")
    else:
        _check(checks, "D06", "anchor", True, f"status={report.anchor_status}")

    # D07 anchor usable
    if store.anchor is None:
        warnings.append("W015")
        _check(checks, "D07", "anchor configured", True, "disabled (W015)")
    else:
        data = store.anchor.read()
        writable = store.anchor.path.parent.exists()
        _check(checks, "D07", "anchor file", writable,
               "anchor=" + ("present" if data else "missing"))

    # D08 generation invariants
    problems: list[str] = []
    rows = conn.execute("SELECT * FROM v_current_steps").fetchall()
    for r in rows:
        if r["state"] == "RUNNING":
            if not (r["lease_token"] and r["owner"] and r["lease_expires_at"]):
                problems.append(f"{r['run_id']}/{r['step_id']}: RUNNING without lease")
        generations = store.all_generations(conn, r["run_id"], r["step_id"])
        gens = [int(g["generation"]) for g in generations]
        if gens and gens != list(range(1, len(gens) + 1)):
            problems.append(f"{r['run_id']}/{r['step_id']}: generation gap {gens}")
        live = [g for g in generations if g["state"] not in TERMINAL_STEP_STATES]
        if len(live) > 1:
            problems.append(f"{r['run_id']}/{r['step_id']}: {len(live)} live generations")
    _check(checks, "D08", "generation invariants (I3/I4)", not problems,
           "; ".join(problems), "RJ-E404")

    # D09 approval invariants
    problems = []
    for r in rows:
        if r["state"] == "WAITING_APPROVAL":
            if r["approval_deadline"] is None or r["approval_state"] != "PENDING":
                problems.append(f"{r['run_id']}/{r['step_id']}: WAITING without deadline")
            if r["lease_token"] is not None:
                problems.append(f"{r['run_id']}/{r['step_id']}: WAITING holds a lease")
        if r["approval_state"] == "EXPIRED" and r["state"] not in ("DEAD_LETTER", "CANCELED"):
            problems.append(f"{r['run_id']}/{r['step_id']}: EXPIRED but {r['state']}")
    _check(checks, "D09", "approval invariants (I5/I10)", not problems,
           "; ".join(problems), "RJ-E404")

    # D10 intents <-> steps (I8)
    problems = []
    for intent in conn.execute("SELECT * FROM intents").fetchall():
        step = conn.execute(
            "SELECT * FROM v_current_steps WHERE run_id=? AND step_id=?",
            (intent["run_id"], intent["step_id"])).fetchone()
        if step is None:
            continue
        if intent["state"] == "INTENT" and step["state"] in TERMINAL_STEP_STATES:
            if not int(step["may_have_run"]):
                problems.append(f"{intent['idempotency_key']}: INTENT terminal without may_have_run")
        if intent["state"] == "CONFIRMED" and step["state"] == "PENDING":
            problems.append(f"{intent['idempotency_key']}: CONFIRMED with PENDING current")
    _check(checks, "D10", "intents <-> steps (I8)", not problems,
           "; ".join(problems), "RJ-E404")

    # D11 last_event pointers
    mismatches = store.step_chain_mismatch(conn)
    _check(checks, "D11", "step last_event pointers", not mismatches,
           "; ".join(f"{m[0]}: {m[1]}" for m in mismatches), "RJ-E404")

    # D12 expired leases (information)
    expired = conn.execute(
        "SELECT COUNT(*) AS c FROM v_current_steps WHERE state='RUNNING'"
        " AND lease_expires_at <= ?", (now,)).fetchone()["c"]
    _check(checks, "D12", "expired leases", True, f"expired={expired}")

    # D13 expired unswept approvals
    late = conn.execute(
        "SELECT COUNT(*) AS c FROM v_current_steps WHERE state='WAITING_APPROVAL'"
        " AND approval_deadline <= ?", (now,)).fetchone()["c"]
    if int(late):
        warnings.append("W009")
    _check(checks, "D13", "unswept approvals", True, f"expired_unswept={late}")

    # D14 closed generations but open run
    repaired_runs: list[str] = []
    for run in conn.execute("SELECT * FROM runs WHERE state IN ('ACTIVE','PAUSED_FOR_APPROVAL')"
                            ).fetchall():
        steps = store.current_steps(conn, run["run_id"])
        if steps and all(s["state"] in TERMINAL_STEP_STATES for s in steps):
            if fix:
                def act(c, run_id=run["run_id"]):
                    changed = journal._recompute_run(c, run_id, now, "doctor", "doctor_fix")
                    if changed:
                        store.append_event(c, ts=now, run_id=run_id, kind="doctor_fix",
                                           actor=None, detail={"check": "D14"})
                    return changed
                try:
                    if journal._tx(act):
                        repaired_runs.append(run["run_id"])
                        fixed.append("D14:" + run["run_id"])
                except RunJournalError:
                    pass
            else:
                repaired_runs.append(run["run_id"])
    _check(checks, "D14", "closed steps in open run", not repaired_runs,
           "; ".join(repaired_runs) + (" (fixed)" if fix and fixed else ""))

    # D15 INCOMPLETE runs
    incomplete = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE state='INCOMPLETE'"
                              ).fetchone()["c"]
    if int(incomplete):
        warnings.append("W006")
    _check(checks, "D15", "INCOMPLETE runs", True, f"count={incomplete}")

    # D16 uncertain / may_have_run
    uncertain: list[str] = []
    for r in conn.execute("SELECT * FROM v_current_steps").fetchall():
        intent = store.get_intent(conn, r["idempotency_key"])
        step = Step.from_row(r, intent)
        if step is None:
            continue
        if step.effect(now) == "UNCERTAIN":
            uncertain.append(f"{r['run_id']}/{r['step_id']}#{r['generation']}")
    _check(checks, "D16", "UNCERTAIN generations", True,
           ("needs resolution: " + ", ".join(uncertain)) if uncertain else "none")

    # D17 dead letters
    dead = conn.execute("SELECT COUNT(*) AS c FROM v_current_steps WHERE state='DEAD_LETTER'"
                        ).fetchone()["c"]
    _check(checks, "D17", "DEAD_LETTER generations", True, f"count={dead}")

    # D18 clock jump
    meta = store.meta(conn)
    try:
        last = float(meta.get("clock_last_wall", now))
    except ValueError:
        last = now
    if abs(now - last) > 5.0:
        warnings.append("W001")
    _check(checks, "D18", "clock", True, f"delta={round(now - last, 3)}s")

    # D19 size
    try:
        size = store.path.stat().st_size
        wal = store.path.with_name(store.path.name + "-wal")
        size += wal.stat().st_size if wal.exists() else 0
    except OSError:
        size = 0
    _check(checks, "D19", "db size", True,
           f"{size} bytes" + (" (>100MB)" if size >= 100 * 1024 * 1024 else ""))

    # D20 runs without steps / long RUNNING without hard_deadline
    problems = []
    for run in conn.execute("SELECT * FROM runs").fetchall():
        steps = store.current_steps(conn, run["run_id"])
        if not steps and run["state"] in ("ACTIVE", "PAUSED_FOR_APPROVAL"):
            problems.append(f"{run['run_id']}: no steps")
        for s in steps:
            if s["state"] == "RUNNING" and s["hard_deadline"] is None:
                started = s["started_at"] or now
                if now - float(started) > 86400:
                    problems.append(f"{run['run_id']}/{s['step_id']}: long RUNNING without max-step")
    _check(checks, "D20", "run hygiene", True,
           "; ".join(problems) if problems else "ok")

    ok = all(c.ok for c in checks)
    return DoctorReport(ok=ok, checks=checks, warnings=warnings, fixed=fixed,
                        chain=report.to_dict())
