"""budgetctl CLI.

전역 옵션 `--db`, `--json`, `--timezone`과 서브커맨드
init/status/doctor/selftest/version/limit/price/gate/settle/void/fail/ok/kill/unkill/drift.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Sequence

from . import __version__
from .errors import (
    EXIT_DENIED,
    EXIT_INTEGRITY,
    EXIT_OK,
    EXIT_SELFTEST,
    EXIT_SIGINT,
    BudgetError,
    InternalError,
    UsageError,
)
from .ledger import DEFAULT_TIMEZONE, BudgetLedger
from .money import format_usd, parse_usd


class _ArgumentParser(argparse.ArgumentParser):
    """argparse 오류를 내부 오류(exit 2)와 충돌하지 않는 사용법 오류(exit 1)로 바꾼다."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(f"{message} (도움말: {self.prog} --help)", code="BC-U001")


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if reconf is None:
            continue
        try:
            if stream is sys.stdin:
                reconf(encoding="utf-8", errors="replace")
            else:
                reconf(encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            pass


def _add_global_options(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    d_db = argparse.SUPPRESS if suppress else str(Path.home() / ".budgetctl" / "ledger.db")
    d_json = argparse.SUPPRESS if suppress else False
    d_tz = argparse.SUPPRESS if suppress else DEFAULT_TIMEZONE
    parser.add_argument("--db", default=d_db, help="SQLite 원장 경로 (기본 ~/.budgetctl/ledger.db)")
    parser.add_argument("--json", action="store_true", default=d_json, help="JSON 출력")
    parser.add_argument("--timezone", default=d_tz, help=f"일/월 창 기준 시간대 (기본 {DEFAULT_TIMEZONE})")


def build_parser() -> argparse.ArgumentParser:
    root = _ArgumentParser(prog="budgetctl", description="AI budget ledger & gate")
    root.add_argument("--version", action="version", version="budgetctl %s" % __version__)
    _add_global_options(root, suppress=False)
    sub = root.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)

    for name in ("init", "status", "selftest", "doctor", "version"):
        p = sub.add_parser(name)
        _add_global_options(p, suppress=True)

    p_lim = sub.add_parser("limit")
    _add_global_options(p_lim, suppress=True)
    p_lim.add_argument("--scope", choices=("global", "job", "model", "session"), default="global")
    p_lim.add_argument("--key", default="global")
    p_lim.add_argument("--window", choices=("day", "month", "rolling", "total"), default="day")
    p_lim.add_argument("--window-sec", type=int, default=0, help="rolling 창 길이(초, 최소 1)")
    p_lim.add_argument("--max-usd", default=None, help="금액 상한(USD). 생략하면 기존 값 유지")
    p_lim.add_argument("--max-calls", type=int, default=None, help="호출 횟수 상한(1 이상). 생략하면 기존 값 유지")
    p_lim.add_argument("--clear-max-usd", action="store_true", help="금액 상한 해제")
    p_lim.add_argument("--clear-max-calls", action="store_true", help="호출 횟수 상한 해제")

    p_price = sub.add_parser("price")
    _add_global_options(p_price, suppress=True)
    price_sub = p_price.add_subparsers(dest="price_command", required=True, parser_class=_ArgumentParser)
    p_price_set = price_sub.add_parser("set", help="모델 단가를 DB 단가표에 저장")
    _add_global_options(p_price_set, suppress=True)
    p_price_set.add_argument("model")
    p_price_set.add_argument("--in", dest="in_usd", required=True, help="입력 100만 토큰당 USD")
    p_price_set.add_argument("--out", dest="out_usd", required=True, help="출력 100만 토큰당 USD")
    p_price_list = price_sub.add_parser("list", help="내장 시드 + DB 단가표")
    _add_global_options(p_price_list, suppress=True)

    p_gate = sub.add_parser("gate")
    _add_global_options(p_gate, suppress=True)
    p_gate.add_argument("--job", required=True)
    p_gate.add_argument("--model", required=True)
    p_gate.add_argument("--est-usd", default=None)
    p_gate.add_argument("--est-nano", type=int, default=None)
    p_gate.add_argument("--input-tokens", type=int, default=0)
    p_gate.add_argument("--output-tokens", type=int, default=0)
    p_gate.add_argument("--session", default="")
    p_gate.add_argument("--idem-key", default=None)
    p_gate.add_argument("--ttl", type=float, default=None, help="예약 TTL 초 (1~86400)")

    p_settle = sub.add_parser("settle")
    _add_global_options(p_settle, suppress=True)
    p_settle.add_argument("reservation_id")
    p_settle.add_argument("--actual-usd", default=None)
    p_settle.add_argument("--actual-nano", type=int, default=None)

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

    # 3. DB identity refuses a foreign DB (application_id=0, user_version=1)
    import sqlite3

    with tempfile.TemporaryDirectory() as tmp:
        foreign = Path(tmp) / "journal.db"
        c = sqlite3.connect(str(foreign))
        c.execute("PRAGMA user_version = 1")
        c.execute("CREATE TABLE journal (x INT)")
        c.commit()
        c.close()
        try:
            BudgetLedger(foreign).init_db()
        except BudgetError as exc:
            assert exc.code == "BC-S404", exc
        else:  # pragma: no cover
            raise AssertionError("foreign DB was initialized")
    checks.append("S03 PASS: foreign DB rejected (BC-S404)")
    return checks


def _emit(payload: dict[str, Any], *, as_json: bool, text: str) -> None:
    print(json.dumps(payload, ensure_ascii=False) if as_json else text)


def _print_error(exc: BudgetError, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False))
    else:
        print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)


def _wants_json(argv: Sequence[str] | None) -> bool:
    tokens = list(sys.argv[1:] if argv is None else argv)
    return "--json" in tokens


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    as_json = _wants_json(argv)
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        _print_error(exc, as_json=as_json)
        return exc.exit_code
    except SystemExit as exc:  # --help / --version
        return int(exc.code or EXIT_OK)

    ledger = BudgetLedger(args.db, timezone_name=getattr(args, "timezone", DEFAULT_TIMEZONE))

    try:
        if args.command == "version":
            out = {"version": __version__}
            print(json.dumps(out) if args.json else f"budgetctl {__version__}")
            return EXIT_OK

        if args.command == "selftest":
            try:
                checks = _run_selftest()
            except AssertionError as exc:
                payload = {"ok": False, "checks": [], "error": str(exc) or "assertion failed"}
                print(json.dumps(payload, ensure_ascii=False) if args.json else f"selftest FAILED: {exc}")
                return EXIT_SELFTEST
            print(json.dumps({"ok": True, "checks": checks}, ensure_ascii=False) if args.json else "\n".join(checks))
            return EXIT_OK

        if args.command == "doctor":
            result = ledger.doctor()
            result["db"] = str(args.db)
            result["python"] = sys.version.split()[0]
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                for check in result["checks"]:
                    line = f"[{check['status']}] {check['id']} {check['name']}"
                    if check["detail"]:
                        line += f": {check['detail']}"
                    print(line)
                print("ok" if result["ok"] else "doctor FAILED")
            return EXIT_OK if result["ok"] else EXIT_INTEGRITY

        if args.command == "init":
            state = ledger.init_db()
            _emit(
                {"ok": True, "db": str(args.db), "state": state},
                as_json=args.json,
                text=("already initialized: " if state == "already_initialized" else "initialized: ") + str(args.db),
            )
            return EXIT_OK

        if args.command == "limit":
            if args.max_usd is not None and args.clear_max_usd:
                raise UsageError("--max-usd와 --clear-max-usd는 함께 쓸 수 없습니다", code="BC-U001")
            if args.max_calls is not None and args.clear_max_calls:
                raise UsageError("--max-calls와 --clear-max-calls는 함께 쓸 수 없습니다", code="BC-U001")
            max_nano: Any = ... if args.max_usd is None else parse_usd(args.max_usd)
            if args.clear_max_usd:
                max_nano = None
            max_calls: Any = ... if args.max_calls is None else args.max_calls
            if args.clear_max_calls:
                max_calls = None
            ledger.set_limit(
                scope_type=args.scope,
                scope_key=args.key,
                window_type=args.window,
                window_sec=args.window_sec,
                max_nano=max_nano,
                max_calls=max_calls,
            )
            _emit({"ok": True, "scope": args.scope, "key": args.key, "window": args.window}, as_json=args.json, text="limit updated")
            return EXIT_OK

        if args.command == "price":
            if args.price_command == "set":
                in_nano = parse_usd(args.in_usd)
                out_nano = parse_usd(args.out_usd)
                ledger.set_price(args.model, in_nano, out_nano)
                _emit(
                    {
                        "ok": True,
                        "model": args.model.strip(),
                        "input_nano_per_1m": in_nano,
                        "output_nano_per_1m": out_nano,
                    },
                    as_json=args.json,
                    text=f"price set: {args.model.strip()} in={args.in_usd}/1M out={args.out_usd}/1M",
                )
                return EXIT_OK
            entries = ledger.list_prices()
            if args.json:
                print(json.dumps({"prices": entries}, ensure_ascii=False))
            else:
                for row in entries:
                    print(
                        f"{row['model']}\tin={format_usd(row['input_nano_per_1m'])}"
                        f"\tout={format_usd(row['output_nano_per_1m'])}\t[{row['source']}]"
                    )
            return EXIT_OK

        if args.command == "gate":
            if args.est_usd is not None and args.est_nano is not None:
                raise UsageError("--est-usd와 --est-nano는 함께 쓸 수 없습니다", code="BC-U001")
            est = parse_usd(args.est_usd) if args.est_usd is not None else args.est_nano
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
            _emit(
                dec.to_dict(),
                as_json=args.json,
                text=f"{dec.code}: {dec.reason} ({dec.reservation_id or '-'})",
            )
            return EXIT_OK if dec.allowed else EXIT_DENIED

        if args.command == "settle":
            if args.actual_usd is not None and args.actual_nano is not None:
                raise UsageError("--actual-usd와 --actual-nano는 함께 쓸 수 없습니다", code="BC-U001")
            if args.actual_usd is None and args.actual_nano is None:
                raise UsageError("--actual-usd 또는 --actual-nano가 필요합니다", code="BC-U001")
            actual = args.actual_nano if args.actual_nano is not None else parse_usd(args.actual_usd)
            res = ledger.settle(args.reservation_id, actual_nano=actual)
            for warning in res.get("warnings", []):
                print(f"warning: {warning}", file=sys.stderr)
            _emit(res, as_json=args.json, text=f"settled {args.reservation_id}")
            return EXIT_OK

        if args.command == "void":
            res = ledger.void(args.reservation_id)
            _emit(res, as_json=args.json, text=f"void {args.reservation_id}")
            return EXIT_OK

        if args.command == "fail":
            res = ledger.record_failure(
                job=args.job,
                model=args.model,
                threshold=args.threshold,
                cooldown_sec=args.cooldown_sec,
                error=args.error,
            )
            _emit(res, as_json=args.json, text=f"failures={res['failures']}")
            return EXIT_OK

        if args.command == "ok":
            res = ledger.record_ok(job=args.job, model=args.model)
            _emit(res, as_json=args.json, text="cooldown reset")
            return EXIT_OK

        if args.command == "kill":
            ledger.kill(args.scope, args.reason)
            _emit({"ok": True, "scope": args.scope}, as_json=args.json, text=f"killed {args.scope}")
            return EXIT_OK

        if args.command == "unkill":
            ledger.unkill(args.scope)
            _emit({"ok": True, "scope": args.scope}, as_json=args.json, text=f"unkilled {args.scope}")
            return EXIT_OK

        if args.command == "drift":
            res = ledger.drift(job=args.job, model=args.model)
            _emit(
                res,
                as_json=args.json,
                text=f"count={res['count']} p50={res['p50_ratio']} p90={res['p90_ratio']}",
            )
            return EXIT_OK

        if args.command == "status":
            res = ledger.status()
            _emit(
                res,
                as_json=args.json,
                text=f"limits={len(res['limits'])} kills={len(res['kill_switches'])} reservations={res['reservations']}",
            )
            return EXIT_OK

        raise UsageError(f"알 수 없는 명령입니다: {args.command}", code="BC-U001")

    except BudgetError as exc:
        _print_error(exc, as_json=args.json)
        return exc.exit_code
    except KeyboardInterrupt:
        return EXIT_SIGINT
    except Exception as exc:  # noqa: BLE001 - CLI 계약상 traceback을 내보내지 않는다
        internal = InternalError(f"예상 못 한 오류: {type(exc).__name__}: {exc}", code="BC-X001")
        _print_error(internal, as_json=args.json)
        return internal.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
