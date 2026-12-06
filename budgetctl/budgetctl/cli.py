"""budgetctl CLI (UTF-8 stdout, --db 전역 옵션, gate/settle/void/fail/ok/kill/unkill/status/drift/selftest/doctor)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Sequence

from .errors import (
    EXIT_DENIED,
    EXIT_OK,
    EXIT_SELFTEST,
    BudgetError,
)
from .ledger import BudgetLedger
from .money import format_usd, parse_usd


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is not None:
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _add_global_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d_db = argparse.SUPPRESS if suppress else str(Path.home() / ".budgetctl" / "ledger.db")
    d_json = argparse.SUPPRESS if suppress else False
    parser.add_argument("--db", default=d_db, help="SQLite 원장 경로")
    parser.add_argument("--json", action="store_true", default=d_json, help="JSON 출력")


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="budgetctl", description="AI budget ledger & gate")
    _add_global_options(root, suppress=False)
    sub = root.add_subparsers(dest="command", required=True)

    for name in ("init", "status", "selftest", "doctor", "version"):
        p = sub.add_parser(name)
        _add_global_options(p, suppress=True)

    p_lim = sub.add_parser("limit")
    _add_global_options(p_lim, suppress=True)
    p_lim.add_argument("--scope", choices=("global", "job", "model", "session"), default="global")
    p_lim.add_argument("--key", default="global")
    p_lim.add_argument("--window", choices=("day", "month", "rolling", "total"), default="day")
    p_lim.add_argument("--window-sec", type=int, default=0)
    p_lim.add_argument("--max-usd", default=None)
    p_lim.add_argument("--max-calls", type=int, default=None)

    p_gate = sub.add_parser("gate")
    _add_global_options(p_gate, suppress=True)
    p_gate.add_argument("--job", required=True)
    p_gate.add_argument("--model", required=True)
    p_gate.add_argument("--est-usd", default=None)
    p_gate.add_argument("--input-tokens", type=int, default=0)
    p_gate.add_argument("--output-tokens", type=int, default=0)
    p_gate.add_argument("--session", default="")
    p_gate.add_argument("--idem-key", default=None)
    p_gate.add_argument("--ttl", type=float, default=None)

    p_settle = sub.add_parser("settle")
    _add_global_options(p_settle, suppress=True)
    p_settle.add_argument("reservation_id")
    p_settle.add_argument("--actual-usd", required=True)

    p_void = sub.add_parser("void")
    _add_global_options(p_void, suppress=True)
    p_void.add_argument("reservation_id")

    p_fail = sub.add_parser("fail")
    _add_global_options(p_fail, suppress=True)
    p_fail.add_argument("--job", required=True)
    p_fail.add_argument("--model", default="")
    p_fail.add_argument("--threshold", type=int, default=3)
    p_fail.add_argument("--cooldown-sec", type=float, default=60.0)
    p_fail.add_argument("--error", default="")

    p_ok = sub.add_parser("ok")
    _add_global_options(p_ok, suppress=True)
    p_ok.add_argument("--job", required=True)
    p_ok.add_argument("--model", default="")

    p_kill = sub.add_parser("kill")
    _add_global_options(p_kill, suppress=True)
    p_kill.add_argument("--scope", default="global")
    p_kill.add_argument("--reason", default="")

    p_unkill = sub.add_parser("unkill")
    _add_global_options(p_unkill, suppress=True)
    p_unkill.add_argument("--scope", default="global")

    p_drift = sub.add_parser("drift")
    _add_global_options(p_drift, suppress=True)
    p_drift.add_argument("--job", default=None)
    p_drift.add_argument("--model", default=None)

    return root


def _run_selftest() -> list[str]:
    checks: list[str] = []
    # 1. Exact decimal arithmetic
    assert sum(parse_usd("0.1") for _ in range(10)) == parse_usd("1.00")
    assert parse_usd("0.1") + parse_usd("0.2") == parse_usd("0.3")
    checks.append("S01 PASS: exact integer-nanodollar arithmetic")

    # 2. Gate + settle + limit enforcement
    with tempfile.TemporaryDirectory() as tmp:
        lg = BudgetLedger(Path(tmp) / "test.db")
        lg.init_db()
        lg.set_limit(scope_type="global", scope_key="global", window_type="day", max_nano=parse_usd("1.00"))
        d1 = lg.gate(job="j1", model="test-model-a", est_nano=parse_usd("0.60"))
        assert d1.allowed and d1.reservation_id
        d2 = lg.gate(job="j1", model="test-model-a", est_nano=parse_usd("0.60"))
        assert not d2.allowed and d2.code == "BC-D003"
        lg.settle(d1.reservation_id, actual_nano=parse_usd("0.30"))
        d3 = lg.gate(job="j1", model="test-model-a", est_nano=parse_usd("0.60"))
        assert d3.allowed
    checks.append("S02 PASS: BEGIN IMMEDIATE gating & settle release")
    return checks


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    ledger = BudgetLedger(args.db)

    try:
        if args.command == "version":
            out = {"version": "0.1.0"}
            print(json.dumps(out) if args.json else "budgetctl 0.1.0")
            return EXIT_OK

        if args.command == "selftest":
            checks = _run_selftest()
            print(json.dumps({"ok": True, "checks": checks}, ensure_ascii=False) if args.json else "\n".join(checks))
            return EXIT_OK

        if args.command == "doctor":
            with tempfile.TemporaryDirectory() as tmp:
                probe = Path(tmp) / "probe.db"
                BudgetLedger(probe).init_db()
            msg = {"ok": True, "db": str(args.db), "python": sys.version.split()[0]}
            print(json.dumps(msg, ensure_ascii=False) if args.json else f"ok: {args.db}")
            return EXIT_OK

        if args.command == "init":
            ledger.init_db()
            print(json.dumps({"ok": True, "db": str(args.db)}) if args.json else f"initialized: {args.db}")
            return EXIT_OK

        if args.command == "limit":
            max_nano = parse_usd(args.max_usd) if args.max_usd is not None else None
            ledger.set_limit(
                scope_type=args.scope,
                scope_key=args.key,
                window_type=args.window,
                window_sec=args.window_sec,
                max_nano=max_nano,
                max_calls=args.max_calls,
            )
            print(json.dumps({"ok": True}) if args.json else "limit updated")
            return EXIT_OK

        if args.command == "gate":
            est = parse_usd(args.est_usd) if args.est_usd is not None else None
            dec = ledger.gate(
                job=args.job,
                model=args.model,
                est_nano=est,
                input_tokens=args.input_tokens,
                output_tokens=args.output_tokens,
                session=args.session,
                idem_key=args.idem_key,
                ttl_sec=args.ttl,
            )
            print(json.dumps(dec.to_dict(), ensure_ascii=False) if args.json else f"{dec.code}: {dec.reason} ({dec.reservation_id or '-'})")
            return EXIT_OK if dec.allowed else EXIT_DENIED

        if args.command == "settle":
            res = ledger.settle(args.reservation_id, actual_nano=parse_usd(args.actual_usd))
            print(json.dumps(res, ensure_ascii=False) if args.json else f"settled {args.reservation_id}")
            return EXIT_OK

        if args.command == "void":
            res = ledger.void(args.reservation_id)
            print(json.dumps(res, ensure_ascii=False) if args.json else f"void {args.reservation_id}")
            return EXIT_OK

        if args.command == "fail":
            res = ledger.record_failure(
                job=args.job,
                model=args.model,
                threshold=args.threshold,
                cooldown_sec=args.cooldown_sec,
                error=args.error,
            )
            print(json.dumps(res, ensure_ascii=False) if args.json else f"failures={res['failures']}")
            return EXIT_OK

        if args.command == "ok":
            res = ledger.record_ok(job=args.job, model=args.model)
            print(json.dumps(res, ensure_ascii=False) if args.json else "cooldown reset")
            return EXIT_OK

        if args.command == "kill":
            ledger.kill(args.scope, args.reason)
            print(json.dumps({"ok": True, "scope": args.scope}) if args.json else f"killed {args.scope}")
            return EXIT_OK

        if args.command == "unkill":
            ledger.unkill(args.scope)
            print(json.dumps({"ok": True, "scope": args.scope}) if args.json else f"unkilled {args.scope}")
            return EXIT_OK

        if args.command == "drift":
            res = ledger.drift(job=args.job, model=args.model)
            print(json.dumps(res, ensure_ascii=False) if args.json else f"count={res['count']} p50={res['p50_ratio']} p90={res['p90_ratio']}")
            return EXIT_OK

        if args.command == "status":
            res = ledger.status()
            print(json.dumps(res, ensure_ascii=False) if args.json else f"limits={len(res['limits'])} kills={len(res['kill_switches'])}")
            return EXIT_OK

    except BudgetError as exc:
        if args.json:
            print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False))
        else:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return exc.exit_code

    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
