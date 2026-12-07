"""circuit-guard CLI — 12+ 명령, 종료 코드 0/1/2/3/4/5/6/7/8."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Sequence

from . import __version__
from .bench import run_bench
from .doctor import exit_code as doctor_exit
from .doctor import run_doctor
from .errors import ConfigError, ConfigIssue, GuardError, UsageError
from .guard import Guard
from .jsonio import atomic_replace, dumps, line
from .outcome import Outcome
from .policy import (BreakerPolicy, BulkheadPolicy, GuardConfig, RetryPolicy, config_as_dict,
                     load as load_config, validate_name)
from .selftest import run_selftest

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_FAILURE = 2
EXIT_OPEN = 3
EXIT_BULKHEAD = 4
EXIT_TIMEOUT = 5
EXIT_UNKNOWN = 6
EXIT_INTERNAL = 7
EXIT_SELFTEST = 8


# --------------------------------------------------------------------- argparse
class _Parser(argparse.ArgumentParser):
    """Usage errors follow this tool's contract (exit 1), not argparse's 2."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)


def _common(parent: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    """전역 옵션. 하위 파서에서는 SUPPRESS 기본값으로 루트 값을 덮어쓰지 않는다."""
    default = argparse.SUPPRESS if suppress else None
    flag = argparse.SUPPRESS if suppress else False
    parent.add_argument("--db", default=default, help="DB 경로")
    parent.add_argument("--config", default=default, help="설정 JSON 경로")
    parent.add_argument("--json", action="store_true", default=flag, help="정규 JSON 출력")
    parent.add_argument("--quiet", action="store_true", default=flag, help="성공 출력 생략")
    parent.add_argument("--no-color", action="store_true", default=flag, help="색 없음")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="circuit-guard", description="외부 호출 보호 레이어")
    parser.add_argument("--version", action="version", version=f"circuit-guard {__version__}")
    _common(parser)
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="기존 스크립트 감싸기")
    _common(p_run, suppress=True)
    p_run.add_argument("--name", required=True)
    p_run.add_argument("--timeout", type=float, default=None)
    p_run.add_argument("--slow-after", dest="slow_after", type=float, default=None)
    p_run.add_argument("--max-elapsed", dest="max_elapsed", type=float, default=None)
    p_run.add_argument("--retry", type=int, default=1)
    p_run.add_argument("--retry-base", dest="retry_base", type=float, default=0.25)
    p_run.add_argument("--retry-max", dest="retry_max", type=float, default=5.0)
    p_run.add_argument("--jitter", default="full")
    p_run.add_argument("--retry-after-max", dest="retry_after_max", type=float, default=30.0)
    p_run.add_argument("--idempotent", action="store_true")
    p_run.add_argument("--allow-unsafe-retry", dest="allow_unsafe_retry", action="store_true")
    p_run.add_argument("--no-retry-budget", dest="no_retry_budget", action="store_true")
    p_run.add_argument("--bulkhead", type=int, default=None)
    p_run.add_argument("--queue", type=int, default=None)
    p_run.add_argument("--queue-wait", dest="queue_wait", type=float, default=None)
    p_run.add_argument("--bulkhead-mode", dest="bulkhead_mode", default=None,
                       choices=("local", "lease"))
    p_run.add_argument("--lease-ttl", dest="lease_ttl", type=float, default=None)
    p_run.add_argument("--expect-exit", dest="expect_exit", default="0")
    p_run.add_argument("--ignore-exit", dest="ignore_exit", default="")
    p_run.add_argument("--if-open", dest="if_open", default="skip", choices=("skip", "fail"))
    p_run.add_argument("--if-unknown", dest="if_unknown", default=None, choices=("deny", "allow"))
    p_run.add_argument("--capture", action="store_true")
    p_run.add_argument("--quiet-child", dest="quiet_child", action="store_true",
                       help="자식 출력을 버린다(기본은 그대로 흐름통과)")
    p_run.add_argument("--capture-limit", dest="capture_limit", type=int, default=65536)
    p_run.add_argument("--dry-run", dest="dry_run", action="store_true")
    p_run.add_argument("cmd", nargs=argparse.REMAINDER)

    p_status = sub.add_parser("status", help="상태 조회")
    _common(p_status, suppress=True)
    p_status.add_argument("names", nargs="*")
    p_status.add_argument("--history", type=int, default=0)

    p_list = sub.add_parser("list", help="이름 목록")
    _common(p_list, suppress=True)

    p_trip = sub.add_parser("trip", help="서킷 열기")
    _common(p_trip, suppress=True)
    p_trip.add_argument("name")
    p_trip.add_argument("--duration", type=float, default=None)
    p_trip.add_argument("--force", action="store_true")
    p_trip.add_argument("--reason", default="")

    p_reset = sub.add_parser("reset", help="서킷 초기화")
    _common(p_reset, suppress=True)
    p_reset.add_argument("name")
    p_reset.add_argument("--keep-window", dest="keep_window", action="store_true")

    for verb in ("disable", "enable"):
        p = sub.add_parser(verb, help=f"{verb} 서킷")
        _common(p, suppress=True)
        p.add_argument("name")

    p_events = sub.add_parser("events", help="이벤트 조회")
    _common(p_events, suppress=True)
    p_events.add_argument("name", nargs="?")
    p_events.add_argument("--limit", type=_bounded_int(0, "--limit"), default=20,
                          help="0 = 전체")
    p_events.add_argument("--kind", default=None)

    p_doctor = sub.add_parser("doctor", help="점검")
    _common(p_doctor, suppress=True)
    p_doctor.add_argument("--fix", action="store_true")

    p_bench = sub.add_parser("bench", help="오버헤드 측정")
    _common(p_bench, suppress=True)
    p_bench.add_argument("--store", default="sqlite", choices=("sqlite", "memory"))
    p_bench.add_argument("--mode", default="permit", choices=("permit", "record", "invoke"))
    p_bench.add_argument("--calls", type=_bounded_int(1, "--calls"), default=2000)
    p_bench.add_argument("--workers", type=_bounded_int(1, "--workers"), default=1)

    p_self = sub.add_parser("selftest", help="내장 시나리오")
    _common(p_self, suppress=True)
    p_self.add_argument("--scenario", default=None)

    p_export = sub.add_parser("export", help="내보내기")
    _common(p_export, suppress=True)
    p_export.add_argument("--format", default="json", choices=("json", "jsonl", "csv"))
    p_export.add_argument("--out", default="-")
    p_export.add_argument("--since", default=None)
    p_export.add_argument("--limit", type=_bounded_int(1, "--limit"), default=10000)

    p_prune = sub.add_parser("prune", help="오래된 이벤트 정리")
    _common(p_prune, suppress=True)
    p_prune.add_argument("--older-than", dest="older_than",
                         type=_bounded_float(0.0, "--older-than"), default=90.0)
    p_prune.add_argument("--yes", action="store_true",
                         help="--older-than 0 처럼 전부 지우는 호출을 확인한다")
    p_prune.add_argument("--vacuum", action="store_true")

    p_config = sub.add_parser("config", help="설정")
    _common(p_config, suppress=True)
    p_config.add_argument("action", choices=("show", "validate"))

    return parser


# ----------------------------------------------------------------------- 공통
def _emit(args: argparse.Namespace, payload: dict[str, Any], human: str = "") -> None:
    if getattr(args, "json", False):
        sys.stdout.write(dumps(payload) + "\n")
        return
    if human and not getattr(args, "quiet", False):
        sys.stdout.write(human.rstrip("\n") + "\n")


def _open_guard(args: argparse.Namespace) -> Guard:
    config: GuardConfig = GuardConfig()
    if getattr(args, "config", None):
        config, issues = load_config(args.config)
        if issues:
            raise ConfigError(issues)
    return Guard.open(config, db=getattr(args, "db", None))


def _parse_ints(text: str) -> frozenset[int]:
    values = set()
    for chunk in str(text or "").replace(" ", "").split(","):
        if not chunk:
            continue
        try:
            values.add(int(chunk))
        except ValueError as exc:
            raise UsageError(f"--expect-exit/--ignore-exit: {chunk}") from exc
    return frozenset(values)


def _bounded_float(minimum: float, name: str, *, strict: bool = False):
    """argparse type for a float with a lower bound (audit CIG-01/CIG-06)."""
    def parse(text: str) -> float:
        try:
            value = float(text)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(f"{name}: {text}")
        if value != value or value in (float("inf"), float("-inf")):
            raise argparse.ArgumentTypeError(f"{name}: {text}")
        if value < minimum or (strict and value == minimum):
            raise argparse.ArgumentTypeError(
                f"{name} must be {'>' if strict else '>='} {minimum:g}")
        return value
    return parse


def _bounded_int(minimum: int, name: str):
    """argparse type for an int with a lower bound (audit CIG-06/T93)."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(f"{name}: {text}")
        if value < minimum:
            raise argparse.ArgumentTypeError(f"{name} must be >= {minimum}")
        return value
    return parse


def _exit_for(result: Any, if_open: str = "skip") -> int:
    outcome = result.outcome
    if outcome in (Outcome.SUCCESS, Outcome.IGNORED):
        return EXIT_OK
    if outcome == Outcome.REJECTED_OPEN:
        return EXIT_FAILURE if if_open == "fail" else EXIT_OPEN
    if outcome == Outcome.REJECTED_BULKHEAD:
        return EXIT_BULKHEAD
    if outcome == Outcome.TIMEOUT:
        return EXIT_TIMEOUT
    if outcome == Outcome.UNKNOWN:
        return EXIT_UNKNOWN
    return EXIT_FAILURE


def _human_run(result: Any, policy: BreakerPolicy, if_open_fails: bool = False) -> str:
    window = result.window
    stats = ""
    if window is not None:
        stats = f"calls={window.calls} fail={window.failures} slow={window.slows}"
    tag = {
        Outcome.SUCCESS: "OK  ", Outcome.IGNORED: "OK  ", Outcome.FAILURE: "FAIL",
        Outcome.TIMEOUT: "SLOW", Outcome.REJECTED_OPEN: "SKIP",
        Outcome.REJECTED_BULKHEAD: "FULL", Outcome.UNKNOWN: "HOLD",
    }.get(result.outcome, "????")
    parts = [tag, result.name, f"{result.duration:.2f}s", f"attempt {result.attempts}",
             f"state={result.state}"]
    if result.outcome == Outcome.REJECTED_OPEN:
        retry = "" if result.retry_after is None else f"retry in {result.retry_after:.1f}s"
        # `--if-open fail` counts as a failure; the text must not read like a
        # skip or the operator cannot tell the two exit codes apart (CIG-06).
        if if_open_fails:
            return f"FAIL  {result.name}  circuit open (not called)  {retry}".rstrip()
        return f"SKIP  {result.name}  circuit open        {retry}".rstrip()
    if result.outcome == Outcome.REJECTED_BULKHEAD:
        return f"FULL  {result.name}  bulkhead full       ({result.reason})"
    if result.outcome == Outcome.UNKNOWN:
        return f"HOLD  {result.name}  state unknown ({result.reason}) — not called"
    if result.outcome == Outcome.TIMEOUT:
        return f"SLOW  {result.name}  {result.duration:.2f}s  attempt {result.attempts}  state={result.state}  ({result.reason})"
    return "  ".join(parts) + (f"  {stats}" if stats else "")


def _dry_run(guard: Guard, name: str) -> tuple[str, int, float | None]:
    now = guard.clock.wall()
    with guard.store.transaction():
        row = guard.store.read_breaker(name)
    if row is None:
        return "closed", EXIT_OK, None
    if row.state == "forced_open":
        return "forced_open", EXIT_OPEN, None
    if row.state == "disabled":
        return "disabled", EXIT_OK, None
    if row.state == "open":
        if row.open_until is not None and now < row.open_until:
            return "open", EXIT_OPEN, max(0.0, row.open_until - now)
        return "half_open_probe", EXIT_OK, None
    if row.state == "half_open":
        if row.probe_expires_at is not None and row.probe_expires_at > now:
            return "probe_in_flight", EXIT_OPEN, max(0.0, row.probe_expires_at - now)
        return "half_open_probe", EXIT_OK, None
    return row.state, EXIT_OK, None


# --------------------------------------------------------------------- 명령들
def _cmd_run(args: argparse.Namespace) -> int:
    argv = list(args.cmd)
    while argv and argv[0] == "--":
        argv.pop(0)
    if not argv:
        raise UsageError("`--` 뒤에 실행할 명령이 필요합니다")
    problem = validate_name(args.name)
    if problem:
        raise ConfigError(ConfigIssue("CG-E111", "--name", problem))
    guard = _open_guard(args)
    try:
        if args.dry_run:
            state, code, retry_after = _dry_run(guard, args.name)
            payload = {"schema": "circuit-guard.run/1", "name": args.name,
                       "dry_run": True, "state": state, "called": False, "attempts": 0,
                       "outcome": "dry_run", "exit_code": code,
                       "retry_after_s": retry_after, "deadline": None,
                       "bulkhead": {"running": 0, "queued": 0, "stuck": 0}, "warnings": []}
            human = (f"DRY   {args.name}  state={state}"
                     + (f"  retry in {retry_after:.1f}s" if retry_after else ""))
            _emit(args, payload, human)
            return code
        policy = guard.config.policy_for(args.name)
        # A timeout shorter than the configured slow_after used to be rejected
        # (CG-E103) for the most common invocation: `--timeout 1` (audit CIG-04).
        # When only --timeout is given, the slow threshold follows it.
        slow_after = args.slow_after
        auto_slow_after = False
        if slow_after is None and args.timeout is not None and policy.slow_after is not None \
                and policy.slow_after >= args.timeout:
            slow_after = max(0.001, args.timeout / 2.0)
            auto_slow_after = True
        retry = RetryPolicy(
            max_attempts=args.retry, base_delay=args.retry_base, max_delay=args.retry_max,
            jitter=args.jitter, retry_after_max=args.retry_after_max,
            idempotent=args.idempotent, allow_unsafe_retry=args.allow_unsafe_retry,
            budget_enabled=not args.no_retry_budget,
        )
        configured_bulkhead = guard.config.bulkhead_for(args.name)
        bulkhead = BulkheadPolicy(
            limit=args.bulkhead if args.bulkhead is not None else configured_bulkhead.limit,
            queue=args.queue if args.queue is not None else configured_bulkhead.queue,
            queue_wait=(args.queue_wait if args.queue_wait is not None
                        else configured_bulkhead.queue_wait),
            mode=args.bulkhead_mode or configured_bulkhead.mode,
            lease_ttl=(args.lease_ttl if args.lease_ttl is not None
                       else configured_bulkhead.lease_ttl),
        )
        result = guard.run_process(
            args.name, argv, timeout=args.timeout, max_elapsed=args.max_elapsed,
            retry=retry, capture=args.capture, capture_limit=args.capture_limit,
            expect_exit=_parse_ints(args.expect_exit) or frozenset({0}),
            ignore_exit=_parse_ints(args.ignore_exit), bulkhead=bulkhead,
            slow_after=slow_after, unknown=args.if_unknown,
            passthrough=(not getattr(args, "quiet_child", False)
                         and not getattr(args, "json", False)),
        )
        if auto_slow_after:
            result = result.add_warning("CG-W103")
        payload = result.as_dict()
        payload.update(guard.last_run_meta())
        _emit(args, payload, _human_run(result, policy, args.if_open == "fail"))
        code = _exit_for(result, args.if_open)
        if result.outcome in (Outcome.SUCCESS, Outcome.IGNORED) and not args.quiet:
            pass
        return code
    finally:
        guard.close(wait=False)


def _cmd_status(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        names = args.names or [None]
        breaker_dicts: list[dict[str, Any]] = []
        for name in names:
            for status in guard.status(name):
                dict_ = status.as_dict()
                if args.history:
                    dict_["history"] = [e.as_dict() for e in guard.events(status.name, args.history)]
                breaker_dicts.append(dict_)
        if not breaker_dicts and args.names:
            _emit(args, {"schema": "circuit-guard.status/1", "db": getattr(guard.store, "path", ""),
                         "now": guard.clock.wall(), "breakers": []},
                  "이름을 찾을 수 없습니다")
            return EXIT_USAGE
        payload = {"schema": "circuit-guard.status/1",
                   "db": getattr(guard.store, "path", ""), "now": guard.clock.wall(),
                   "breakers": breaker_dicts}
        header = f"{'NAME':<16}{'STATE':<12}{'CALLS':>6}{'FAIL':>6}{'SLOW':>6}{'FAIL%':>7}{'SLOW%':>7}{'OPEN-FOR':>10}{'TRIPS':>7}  LAST"
        rows = [header]
        for item in breaker_dicts:
            window = item["window"] or {"calls": 0, "failures": 0, "slows": 0,
                                        "fail_rate": 0.0, "slow_rate": 0.0}
            remaining = "-" if item["open_remaining_s"] is None else f"{item['open_remaining_s']:.1f}s"
            last = item["last"]
            last_text = "-" if last["outcome"] is None else f"{last['outcome']} {last['duration_s']:.2f}s"
            rows.append(f"{item['name']:<16}{item['state']:<12}{window['calls']:>6}"
                        f"{window['failures']:>6}{window['slows']:>6}"
                        f"{window['fail_rate'] * 100:>6.1f}%{window['slow_rate'] * 100:>6.1f}%"
                        f"{remaining:>10}{item['trip_count']:>7}  {last_text}")
        _emit(args, payload, "\n".join(rows) if breaker_dicts else "서킷이 없습니다")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_list(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        names = [status.name for status in guard.status()]
        _emit(args, {"schema": "circuit-guard.list/1", "names": names},
              "\n".join(names) if names else "(없음)")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_trip(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        row = guard.trip(args.name, duration=args.duration, force=args.force, reason=args.reason)
        _emit(args, {"schema": "circuit-guard.trip/1", "name": row.name, "state": row.state,
                     "open_until": row.open_until, "reason": row.reason},
              f"TRIP  {row.name}  state={row.state}"
              + ("" if row.open_until is None else f"  until={row.open_until:.1f}"))
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_reset(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        row = guard.reset(args.name, keep_window=args.keep_window)
        _emit(args, {"schema": "circuit-guard.reset/1", "name": row.name, "state": row.state},
              f"RESET  {row.name}  state={row.state}")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_state(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        if args.command == "disable":
            row = guard.disable(args.name)
        else:
            row = guard.enable(args.name)
        _emit(args, {"schema": "circuit-guard.state/1", "name": row.name, "state": row.state},
              f"{args.command.upper()}  {row.name}  state={row.state}")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_events(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        events = guard.events(args.name, args.limit, args.kind)
        payload = {"schema": "circuit-guard.events/1",
                   "events": [e.as_dict() for e in events]}
        human = "\n".join(
            f"{e.ts:.3f}  {e.name or '-':<16}{e.kind:<12}{e.from_state or '-':>10} -> "
            f"{e.to_state or '-':<10}{e.code or ''}  {e.detail or ''}" for e in events)
        _emit(args, payload, human or "(이벤트 없음)")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_doctor(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        report = run_doctor(guard, fix=args.fix)
        human = "\n".join(
            f"{'ok ' if c['ok'] else 'FAIL'} {c['name']:<18}{c['detail']}" for c in report["checks"])
        if report["warnings"]:
            human += "\nWARN " + ", ".join(report["warnings"])
        if report["fixed"]:
            human += "\nFIXED " + ", ".join(report["fixed"])
        _emit(args, report, human)
        return doctor_exit(report)
    finally:
        guard.close(wait=False)


def _cmd_bench(args: argparse.Namespace) -> int:
    report = run_bench(store=args.store, mode=args.mode, calls=args.calls, workers=args.workers)
    human = (f"{report['mode']:<7}{report['store']:<7} calls={report['calls']} "
             f"p50={report['p50_us']:.1f}us p95={report['p95_us']:.1f}us "
             f"p99={report['p99_us']:.1f}us  {report['ops_per_s']:.0f} ops/s")
    _emit(args, report, human)
    return EXIT_OK


def _cmd_selftest(args: argparse.Namespace) -> int:
    report = run_selftest(args.scenario)
    if not report["total"]:
        raise UsageError(f"시나리오 없음: {args.scenario}")
    human = "\n".join(
        f"{'PASS' if s['ok'] else 'FAIL'}  {s['id']}  {s['name']}"
        + ("" if s["ok"] else f"  ({s['detail']})") for s in report["scenarios"])
    human += f"\n{report['passed']}/{report['total']} 통과"
    if report.get("stuck_at"):
        human += f"\n교착: {report['stuck_at']} — 남은 시나리오는 실행하지 않았습니다"
    _emit(args, report, human)
    # 출력을 지금 파이프로 내보낸다. 인터프리터 종료 단계에서 무언가 막혀도
    # (그러면 프로세스가 끝나지 않아 버퍼가 통째로 사라진다) 결과가 로그에 남는다.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    if report.get("stuck_at"):
        # The scenario that blocked left threads behind; returning normally
        # would hang again in interpreter shutdown waiting for them.
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(EXIT_SELFTEST)
    return EXIT_OK if report["failed"] == 0 else EXIT_SELFTEST


def _cmd_export(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        events = guard.events(None, args.limit)
        rows = [e.as_dict() for e in events]
        if args.since:
            from datetime import datetime, timezone
            try:
                cutoff = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc).timestamp()
            except ValueError as exc:
                raise UsageError(f"--since 형식: {args.since}") from exc
            rows = [r for r in rows if r["ts"] >= cutoff]
        if args.format == "jsonl":
            text = "\n".join(line(r) for r in rows)
        elif args.format == "csv":
            fields = ["ts", "name", "kind", "from_state", "to_state", "code", "detail"]
            out = [",".join(fields)]
            for row in rows:
                values = []
                for key in fields:
                    value = row.get(key)
                    text_value = "" if value is None else str(value)
                    values.append('"' + text_value.replace('"', '""') + '"')
                out.append(",".join(values))
            text = "\n".join(out)
        else:
            text = dumps({"schema": "circuit-guard.export/1", "events": rows}, indent=2)
        if args.out in ("-", None):
            sys.stdout.write(text + "\n")
        else:
            parent = os.path.dirname(os.path.abspath(args.out))
            try:
                if parent:
                    os.makedirs(parent, exist_ok=True)
                tmp = args.out + ".tmp"
                with open(tmp, "w", encoding="utf-8") as handle:
                    handle.write(text + "\n")
                atomic_replace(tmp, args.out)
            except OSError as exc:
                raise UsageError(f"--out 경로에 쓸 수 없습니다: {args.out} ({exc})") from exc
            if not args.quiet:
                sys.stdout.write(f"{args.out} ({len(rows)} events)\n")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_prune(args: argparse.Namespace) -> int:
    guard = _open_guard(args)
    try:
        if args.older_than <= 0 and not getattr(args, "yes", False):
            # `--older-than -5` used to delete every event (cutoff = now + 5d).
            # Even 0 is a full purge, so it needs an explicit --yes (CIG-01).
            raise UsageError("--older-than 0은 모든 이벤트를 지웁니다. --yes를 붙이세요")
        removed = guard.store.prune(args.older_than, guard.clock.wall())
        if args.vacuum and hasattr(guard.store, "vacuum"):
            guard.store.vacuum()
        _emit(args, {"schema": "circuit-guard.prune/1", "removed": removed,
                     "older_than_days": args.older_than},
              f"PRUNE  {removed} events")
        return EXIT_OK
    finally:
        guard.close(wait=False)


def _cmd_config(args: argparse.Namespace) -> int:
    config, issues = load_config(args.config)
    if args.action == "validate":
        payload = {"schema": "circuit-guard.config/1", "ok": not issues,
                   "issues": [i.as_dict() for i in issues]}
        human = "OK" if not issues else "\n".join(
            f"{i.code}  {i.key}  {i.message}" for i in issues)
        _emit(args, payload, human)
        return EXIT_OK if not issues else EXIT_USAGE
    payload = {"schema": "circuit-guard.config/1", "config": config_as_dict(config),
               "issues": [i.as_dict() for i in issues]}
    _emit(args, payload, dumps(config_as_dict(config), indent=2))
    return EXIT_OK if not issues else EXIT_USAGE


COMMANDS = {
    "run": _cmd_run, "status": _cmd_status, "list": _cmd_list, "trip": _cmd_trip,
    "reset": _cmd_reset, "disable": _cmd_state, "enable": _cmd_state, "events": _cmd_events,
    "doctor": _cmd_doctor, "bench": _cmd_bench, "selftest": _cmd_selftest,
    "export": _cmd_export, "prune": _cmd_prune, "config": _cmd_config,
}


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")   # cp949 콘솔 보호
        except Exception:
            pass
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except UsageError as exc:
        # `--calls 0` 같은 경계, 필수 인자 누락: argparse의 2가 아니라 CG 계약의 1.
        sys.stderr.write(f"{exc.code}: {exc.message}\n")
        return exc.exit_code
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE
    handler = COMMANDS.get(args.command)
    if handler is None:
        raise UsageError(f"알 수 없는 명령: {args.command}")
    try:
        return int(handler(args))
    except GuardError as exc:
        payload = {"schema": "circuit-guard.error/1", "code": exc.code,
                   "message": exc.message}
        if isinstance(exc, ConfigError):
            payload["issues"] = [i.as_dict() for i in exc.issues]
        if getattr(args, "json", False):
            sys.stdout.write(dumps(payload) + "\n")
        else:
            sys.stderr.write(f"{exc.code}: {exc.message}\n")
        return exc.exit_code
    except KeyboardInterrupt:
        sys.stderr.write("중단되었습니다 (130)\n")
        return 130
    except Exception as exc:   # noqa: BLE001 - 내부 오류는 7
        if getattr(args, "json", False):
            sys.stdout.write(dumps({"schema": "circuit-guard.error/1", "code": "CG-E900",
                                    "message": repr(exc)}) + "\n")
        else:
            sys.stderr.write(f"CG-E900: {exc!r}\n")
        return EXIT_INTERNAL


if __name__ == "__main__":   # pragma: no cover
    raise SystemExit(main())
