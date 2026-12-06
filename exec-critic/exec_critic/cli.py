"""Command-line interface (§14)."""

import argparse
import json
import os
import sys

from . import (TOOL_NAME, TOOL_VERSION, audit as audit_mod, canon,
               freeze as freeze_mod, ledger, qualify as qualify_mod, report,
               selftest as selftest_mod, verify as verify_mod)
from .errors import ECError, exit_code_for


def _common(parser):
    parser.add_argument("--json", nargs="?", const="-", default=None,
                        help="emit JSON (default: stdout)")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--no-color", action="store_true")
    return parser


def _bounded_int(minimum, maximum=None, name="value"):
    """argparse type for a bounded positive integer (audit EC-03)."""
    def parse(text):
        try:
            value = int(text)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError("%s must be an integer" % name)
        if value < minimum:
            raise argparse.ArgumentTypeError("%s must be >= %d" % (name, minimum))
        if maximum is not None and value > maximum:
            raise argparse.ArgumentTypeError("%s must be <= %d" % (name, maximum))
        return value
    return parse


def build_parser():
    parser = argparse.ArgumentParser(prog="exec-critic")
    parser.add_argument("--version", action="store_true")
    _common(parser)
    sub = parser.add_subparsers(dest="command")

    p = _common(sub.add_parser("qualify"))
    p.add_argument("--repo", required=True)
    p.add_argument("--bundle", required=True)
    p.add_argument("--base")
    p.add_argument("--repeat", type=_bounded_int(1, 20, "repeat"))
    p.add_argument("--plan-only", action="store_true")
    p.add_argument("--state-dir")
    p.add_argument("--sandbox-root")
    p.add_argument("--keep", action="store_true")

    p = _common(sub.add_parser("freeze"))
    p.add_argument("--repo", required=True)
    p.add_argument("--bundle", required=True)
    p.add_argument("--attempt", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--state-dir")
    p.add_argument("--no-run", action="store_true")
    p.add_argument("--qualification")
    p.add_argument("--max-rounds", type=_bounded_int(1, 100, "max-rounds"), default=5)
    p.add_argument("--sandbox-root")
    p.add_argument("--keep", action="store_true")

    p = _common(sub.add_parser("verify"))
    p.add_argument("--repo", required=True)
    p.add_argument("--bundle")
    p.add_argument("--attempt", required=True)
    p.add_argument("--state-dir")
    p.add_argument("--patch")
    p.add_argument("--timeout", type=_bounded_int(1, 86400, "timeout"))
    p.add_argument("--anchor")
    p.add_argument("--anchor-outside")
    p.add_argument("--allow-no-anchor", action="store_true")
    p.add_argument("--max-rounds", type=_bounded_int(1, 100, "max-rounds"))
    p.add_argument("--sandbox-root")
    p.add_argument("--keep", action="store_true")

    p = _common(sub.add_parser("status"))
    p.add_argument("--repo", required=True)
    p.add_argument("--attempt")
    p.add_argument("--state-dir")
    p.add_argument("--anchor")

    p = _common(sub.add_parser("audit"))
    p.add_argument("--repo", required=True)
    p.add_argument("--bundle")
    p.add_argument("--patch")
    p.add_argument("--strict-warnings", action="store_true")

    p = _common(sub.add_parser("ledger"))
    p.add_argument("--repo", required=True)
    p.add_argument("--attempt")
    p.add_argument("--state-dir")

    p = _common(sub.add_parser("attempt"))
    p.add_argument("action", choices=["issue"])
    p.add_argument("--repo", required=True)
    p.add_argument("--issue-id", required=True)
    p.add_argument("--attempt-id", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--max-rounds", type=_bounded_int(1, 100, "max-rounds"), default=5)
    p.add_argument("--expires", type=_bounded_int(1, 3650, "expires"), default=7)
    p.add_argument("--approve-new", action="store_true")
    p.add_argument("--state-dir")

    p = _common(sub.add_parser("selftest"))
    p.add_argument("--case")
    p.add_argument("--list", action="store_true")
    p.add_argument("--keep", action="store_true")

    p = _common(sub.add_parser("version"))
    return parser


def _emit(result, options, text_lines):
    target = options.get("json")
    if target:
        payload = json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2)
        if target == "-":
            sys.stdout.write(payload + "\n")
        else:
            canon.atomic_write_bytes(target, (payload + "\n").encode("utf-8"))
        return
    if options.get("quiet"):
        return
    for line in text_lines:
        sys.stdout.write(line + "\n")


def _print_error(exc, options, command):
    payload = {"command": command, "verdict": "ERROR", "code": exc.code,
               "exit_code": exc.exit_code, "error": exc.message,
               "details": exc.details}
    if options.get("json"):
        _emit(payload, options, [])
    else:
        sys.stderr.write("%s: %s\n" % (exc.code, exc.message))
    return exc.exit_code


def main(argv=None):
    # Windows 기본 파이프 인코딩(cp1252 등)에서 한글 리포트가 죽지 않게 한다.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    options = {"json": getattr(args, "json", None), "quiet": args.quiet,
               "verbose": args.verbose}
    if args.version or args.command == "version":
        result = {"command": "version", "name": TOOL_NAME,
                  "version": TOOL_VERSION, "exit_code": 0}
        _emit(result, options, ["%s %s" % (TOOL_NAME, TOOL_VERSION)])
        return 0
    if not args.command:
        parser.print_help()
        return exit_code_for("E_USAGE")
    try:
        if args.command == "qualify":
            result = qualify_mod.run(args.repo, args.bundle, base=args.base,
                                     repeat=args.repeat, plan_only=args.plan_only,
                                     state_dir=args.state_dir,
                                     sandbox_root=args.sandbox_root, keep=args.keep)
            _emit(result, options, report.qualify_lines(result))
            return int(result.get("exit_code") or 0)
        if args.command == "freeze":
            result = freeze_mod.freeze(args.repo, args.bundle, args.attempt, args.token,
                                       state_dir=args.state_dir, no_run=args.no_run,
                                       qualification_path=args.qualification,
                                       max_rounds=args.max_rounds,
                                       sandbox_root=args.sandbox_root, keep=args.keep)
            _emit(result, options, [
                "%s  FROZEN  %s  frozen %d  closure %d" % (
                    TOOL_NAME, result.get("bundle_sha256", "")[:20],
                    result.get("frozen", 0), result.get("closure", 0))])
            return 0
        if args.command == "verify":
            result = verify_mod.verify(args.repo, args.attempt, bundle_path=args.bundle,
                                       state_dir=args.state_dir, patch=args.patch,
                                       timeout_s=args.timeout, anchor=args.anchor,
                                       anchor_outside=args.anchor_outside,
                                       allow_no_anchor=args.allow_no_anchor,
                                       max_rounds=args.max_rounds,
                                       sandbox_root=args.sandbox_root, keep=args.keep)
            _emit(result, options, report.verify_lines(result))
            return int(result.get("exit_code") or 0)
        if args.command == "status":
            result = audit_mod.status(args.repo, args.attempt, state_dir=args.state_dir)
            _emit(result, options, [
                "%s  attempt %s  rounds %s/%s  integrity %s  last %s" % (
                    TOOL_NAME, result.get("attempt_id"), result.get("rounds"),
                    result.get("max_rounds"), result.get("integrity"),
                    (result.get("last") or {}).get("outcome"))])
            return int(result.get("exit_code") or 0)
        if args.command == "audit":
            result = audit_mod.audit(args.repo, args.bundle, args.patch,
                                     args.strict_warnings)
            _emit(result, options, [
                "%s  %s  %s" % (TOOL_NAME, result.get("verdict"),
                                result.get("code") or "")])
            return int(result.get("exit_code") or 0)
        if args.command == "ledger":
            state_dir = args.state_dir or ledger.default_state_dir(args.repo)
            book = ledger.Ledger(state_dir)
            entries = book.entries()
            if args.attempt:
                entries = [entry for entry in entries if entry.get("attempt_id") == args.attempt]
            result = {"command": "ledger", "state_dir": state_dir,
                      "entries": entries, "exit_code": 0}
            _emit(result, options, [
                "%s  %s  seq %s  %s  %s" % (entry.get("kind"), entry.get("attempt_id"),
                                            entry.get("seq"), entry.get("outcome"),
                                            entry.get("code")) for entry in entries])
            return 0
        if args.command == "attempt":
            state_dir = args.state_dir or ledger.default_state_dir(args.repo)
            book = ledger.Ledger(state_dir)
            token = book.issue_token(args.issue_id, args.attempt_id,
                                     max_rounds=args.max_rounds,
                                     expires_days=args.expires,
                                     approve_new=args.approve_new)
            canon.atomic_write_json(args.out, token)
            result = {"command": "attempt", "action": "issue",
                      "attempt_id": args.attempt_id, "out": args.out,
                      "expires_in_days": args.expires, "exit_code": 0}
            _emit(result, options, ["issued %s -> %s" % (args.attempt_id, args.out)])
            return 0
        if args.command == "selftest":
            result = selftest_mod.run(case_name=args.case, list_only=args.list,
                                      keep=args.keep)
            if args.list:
                _emit(result, options, [result_line for result_line in result["cases"]])
                return 0
            lines = report.selftest_lines(result)
            _emit(result, options, lines)
            return 1 if (result["false_accept"] or result["false_pass"]
                         or result.get("failed")) else 0
    except ECError as exc:
        return _print_error(exc, options, args.command)
    except OSError as exc:
        # File-system trouble is a usage/IO failure (2), not "gate failed" (1)
        # and not an uncaught traceback (audit EC-02).
        return _print_error(ECError("E_IO", "%s: %s" % (type(exc).__name__, exc)),
                            options, args.command)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return _print_error(ECError("E_INTERNAL", "%s: %s" % (type(exc).__name__, exc)),
                            options, args.command)
    except Exception as exc:  # noqa: BLE001 - last resort, never a traceback
        if options.get("verbose"):
            import traceback
            traceback.print_exc()
        return _print_error(ECError("E_INTERNAL", "%s: %s" % (type(exc).__name__, exc)),
                            options, args.command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
