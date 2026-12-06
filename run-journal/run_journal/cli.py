"""argparse front end: 15 commands, one exit code table (PLAN §14)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .canonical import read_json_arg
from .doctor import run_doctor
from .errors import (EXIT_INTERNAL, EXIT_OK, EXIT_USAGE, RunJournalError,
                     UsageError, error_code_of, exit_code_of)
from .journal import Journal
from .render import clock_text, dump, iso, local, render_inspect, short_hash, table
from .selftest import run_selftest


class Parser(argparse.ArgumentParser):
    def error(self, message: str):  # noqa: D401 - argparse contract
        raise UsageError(message, code="RJ-E101")


def _nonneg_int(text: str) -> int:
    """int >= 0 (audit RJ-04: `--limit -5` became SQL LIMIT -1 = unlimited)."""
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"정수가 아니다: {text}")
    if value < 0:
        raise argparse.ArgumentTypeError(f"0 이상이어야 한다: {value}")
    return value


def _nonneg_float(text: str) -> float:
    """float >= 0 (audit RJ-04: `--wait -1` was silently treated as 0)."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"숫자가 아니다: {text}")
    if value != value or value < 0:
        raise argparse.ArgumentTypeError(f"0 이상이어야 한다: {value}")
    return value


def _common(parser: argparse.ArgumentParser, *, sub: bool = False) -> None:
    def opt(*flags, **kwargs):
        if sub:
            kwargs["default"] = argparse.SUPPRESS
        parser.add_argument(*flags, **kwargs)

    opt("--db", default=None, help="journal DB path")
    opt("--anchor", default=None, help="anchor file path")
    opt("--no-anchor", dest="no_anchor", action="store_true",
        help="do not write an anchor")
    opt("--json", action="store_true", help="machine readable output")
    opt("--quiet", action="store_true")
    opt("--no-color", dest="no_color", action="store_true")
    opt("--synchronous", choices=["full", "normal"], default="full")
    opt("--busy-ms", dest="busy_ms", type=_nonneg_int, default=5000)
    opt("--timeout", type=_nonneg_float, default=30.0)
    opt("--unattended", action="store_true")


def build_parser() -> Parser:
    parser = Parser(prog="run-journal",
                    description="durable run journal: where a job got to, "
                                "and what it must not do twice")
    parser.add_argument("--version", action="version",
                        version=f"run-journal {__version__}")
    _common(parser)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("init")
    _common(p, sub=True)

    p = sub.add_parser("start")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--title")
    p.add_argument("--steps", default="")
    p.add_argument("--meta")
    p.add_argument("--by")

    p = sub.add_parser("step")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--key")
    p.add_argument("--key-input")
    p.add_argument("--owner")
    p.add_argument("--ttl", type=float, default=120.0)
    p.add_argument("--pure", action="store_true")
    p.add_argument("--no-intent", dest="no_intent", action="store_true")
    p.add_argument("--max-attempts", type=int, default=2)
    p.add_argument("--max-step", type=float, default=None)
    p.add_argument("--token-out")
    p.add_argument("--approval-ttl", type=float, default=900.0)
    p.add_argument("--reason")
    p.add_argument("--reset-approval", action="store_true")
    p.add_argument("--wait", type=_nonneg_float, default=0.0)
    p.add_argument("--poll", type=_nonneg_float, default=5.0)

    p = sub.add_parser("intent")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--external-key")
    p.add_argument("--payload-digest")
    p.add_argument("--payload")

    p = sub.add_parser("heartbeat")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--extend", type=float, default=None)

    p = sub.add_parser("await-approval")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--ttl", type=float, default=900.0)
    p.add_argument("--request")
    p.add_argument("--on-expire", choices=["escalate", "deny"], default="escalate")
    p.add_argument("--by")

    p = sub.add_parser("approve")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--digest")
    p.add_argument("--note")

    p = sub.add_parser("deny")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)

    p = sub.add_parser("complete")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--result")
    p.add_argument("--ref")
    p.add_argument("--effect", choices=["none", "applied"])
    p.add_argument("--no-intent", dest="no_intent", action="store_true")

    p = sub.add_parser("fail")
    _common(p, sub=True)
    p.add_argument("--run", required=True)
    p.add_argument("--step", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--error", default="")
    p.add_argument("--code")
    p.add_argument("--retryable", action="store_true")
    p.add_argument("--effect", choices=["none", "unknown", "applied"])
    p.add_argument("--ref")

    p = sub.add_parser("watchdog")
    _common(p, sub=True)
    p.add_argument("--once", action="store_true")
    p.add_argument("--loop", action="store_true")
    p.add_argument("--loops", type=int, default=0)
    p.add_argument("--interval", type=float, default=30.0)
    p.add_argument("--stuck-after", type=float, default=300.0)
    p.add_argument("--enforce-stuck", action="store_true")
    p.add_argument("--limit", type=_nonneg_int, default=1000)
    p.add_argument("--no-skip-on-clock-jump", dest="skip_clock", action="store_false")
    p.add_argument("--by")

    p = sub.add_parser("recover")
    _common(p, sub=True)
    p.add_argument("--run")
    p.add_argument("--step")
    p.add_argument("--policy", choices=["quarantine", "resume", "timeout"])
    p.add_argument("--effect", choices=["none", "applied"])
    p.add_argument("--ref")
    p.add_argument("--reason")
    p.add_argument("--check", nargs=argparse.REMAINDER)
    p.add_argument("--requeue", action="store_true")
    p.add_argument("--max-attempts", type=int)
    p.add_argument("--reset-approval", action="store_true")
    p.add_argument("--force-expire-running", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--by")

    p = sub.add_parser("inspect")
    _common(p, sub=True)
    p.add_argument("run", nargs="?")
    p.add_argument("--step")
    p.add_argument("--events", type=int, default=0)
    p.add_argument("--generations", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--head", action="store_true")
    p.add_argument("--uncertain", action="store_true")
    p.add_argument("--held", action="store_true")
    p.add_argument("--limit", type=_nonneg_int, default=20)

    p = sub.add_parser("doctor")
    _common(p, sub=True)
    p.add_argument("--fix", action="store_true")

    p = sub.add_parser("selftest")
    _common(p, sub=True)
    p.add_argument("--scenario")
    p.add_argument("--list", action="store_true")
    return parser


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _journal(args) -> Journal:
    return Journal(args.db, busy_timeout_ms=args.busy_ms,
                   synchronous=args.synchronous.upper(),
                   anchor_path=args.anchor,
                   anchor_enabled=not args.no_anchor)


def _key_from(args) -> str | None:
    if args.key and args.key_input:
        raise UsageError("--key 와 --key-input 은 배타", code="RJ-E109")
    if args.key_input:
        if args.key_input == "-":
            data = sys.stdin.buffer.read()
        else:
            try:
                data = Path(args.key_input).read_bytes()
            except OSError as exc:
                raise UsageError(f"키 입력을 읽을 수 없다: {exc}", code="RJ-E105") from None
        return "sha256:" + hashlib.sha256(data).hexdigest()
    return args.key


def _write_token(path: str, token: str) -> None:
    directory = Path(path).parent if Path(path).parent else Path(".")
    fd, tmp = tempfile.mkstemp(prefix=".rj-token-", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _emit(args, payload: dict, human: str | None = None) -> None:
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    elif human and not args.quiet:
        sys.stdout.write(human + "\n")


def _step_text(outcome, now: float, args) -> str:
    step = outcome.step
    if step is None:
        return outcome.reason or outcome.outcome
    head = f"{outcome.outcome.upper():<8}{step.run_id}/{step.step_id}"
    if outcome.outcome == "claimed" and outcome.lease is not None:
        return (f"NEW   {step.run_id}/{step.step_id}  attempt {step.attempt}/"
                f"{step.max_attempts}  gen {step.generation}  "
                f"lease {int(step.lease_ttl or 0)}s\n"
                f"token {outcome.lease.token}")
    if outcome.outcome == "waiting":
        return (f"WAIT  {step.run_id}/{step.step_id}  approval until "
                f"{clock_text(step.approval_deadline)}")
    if outcome.outcome == "needs_resolution":
        return (f"HOLD  {step.run_id}/{step.step_id}  UNCERTAIN: {outcome.reason}")
    if outcome.outcome == "fenced":
        return (f"BUSY  {step.run_id}/{step.step_id}  "
                f"lease held {clock_text(step.lease_expires_at)}")
    return f"{head}  {outcome.reason or ''}".rstrip()


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_init(args, journal: Journal) -> int:
    info = journal.init()
    payload = {"schema": "run-journal.init/1", "db": info.db, "anchor": info.anchor,
               "created": info.created, "schema_version": info.schema_version,
               "chain_len": info.chain_len}
    human = (f"{'created' if info.created else 'exists'}  {info.db}\n"
             f"anchor {info.anchor or '(disabled)'}  schema v{info.schema_version}")
    _emit(args, payload, human)
    return EXIT_OK


def cmd_start(args, journal: Journal) -> int:
    steps = [s for s in (args.steps or "").split(",") if s]
    info = journal.start_run(args.run, title=args.title, planned_steps=steps,
                             meta=read_json_arg(args.meta, "meta"), actor=args.by)
    view = journal.get_run(info.run_id)
    payload = {"schema": "run-journal.start/1", "run_id": info.run_id,
               "state": info.state, "resumed": info.resumed,
               "plan_steps": list(info.plan_steps),
               "steps": [{"step_id": s.step_id, "generation": s.generation,
                          "state": s.state, "attempt": s.attempt}
                         for s in view.steps],
               "created": info.created, "warnings": journal.warnings}
    human = (f"{'RESUME' if info.resumed else 'START '}  {info.run_id}  {info.state}"
             f"  planned {len(info.plan_steps)}")
    _emit(args, payload, human)
    return EXIT_OK


def cmd_step(args, journal: Journal) -> int:
    key = _key_from(args)

    def claim():
        return journal.claim_step(
            args.run, args.step, key=key or "", owner=args.owner or _default_owner(),
            ttl_s=args.ttl, pure=args.pure, no_intent=args.no_intent,
            max_attempts=args.max_attempts, max_step_s=args.max_step,
            unattended=args.unattended or os.environ.get("RUN_JOURNAL_UNATTENDED") == "1",
            approval_ttl_s=args.approval_ttl, approval_reason=args.reason,
            reset_approval=args.reset_approval)

    outcome = claim()
    wait_info = None
    if outcome.outcome == "waiting" and float(getattr(args, "wait", 0.0) or 0.0) > 0:
        # `--wait`/`--poll` used to be parsed and ignored: the CLI returned 11
        # immediately even though PLAN §14.5 promises to wait for the approval
        # (audit RJ-01). Poll the step state until decided or the budget ends.
        code, wait_info = _wait_for_approval(journal, args, outcome)
        outcome.exit_code = code
        if wait_info["approval_state"] == "APPROVED":
            # Exit 0 means "claimed, run it": after the approval the step must be
            # claimed again so the caller gets a lease token (the approval only
            # releases the gate; it does not hand out a lease).
            outcome = claim()
            outcome.reason = "approval granted while waiting"
        elif wait_info["approval_state"] == "DENIED":
            outcome.outcome = "denied"
            outcome.reason = "approval denied while waiting"
    step = outcome.step
    now = journal.clock.wall()
    payload: dict[str, Any] = {
        "schema": "run-journal.step/1", "ok": outcome.exit_code in (0, 10),
        "outcome": outcome.outcome, "reason": outcome.reason,
        "run_id": args.run, "step_id": args.step,
        "generation": step.generation if step else None,
        "state": step.state if step else None,
        "attempt": step.attempt if step else None,
        "max_attempts": step.max_attempts if step else None,
        "effect": step.effect(now) if step else None,
        "intent_state": step.intent_state if step else None,
        "may_have_run": step.may_have_run if step else None,
        "approval_state": step.approval_state if step else None,
        "approval_digest": step.approval_digest if step else None,
        "approval_deadline": iso(step.approval_deadline) if step else None,
        "warnings": journal.warnings,
    }
    if outcome.lease is not None:
        payload.update({"owner": outcome.lease.owner,
                        "lease_token": outcome.lease.token,
                        "lease_expires_at": iso(outcome.lease.lease_expires_at),
                        "pure": outcome.lease.pure})
    if wait_info is not None:
        payload["waited_s"] = wait_info["waited_s"]
        payload["approval_state"] = wait_info["approval_state"]
    if args.token_out and outcome.lease is not None:
        _write_token(args.token_out, outcome.lease.token)
        payload["token_out"] = args.token_out
    _emit(args, payload, _step_text(outcome, now, args))
    return outcome.exit_code


def _wait_for_approval(journal: Journal, args, outcome) -> tuple[int, dict[str, Any]]:
    """Poll the step while an approval is pending (`step --wait`).

    Returns (exit_code, info). 0 = approved, 12 = denied, 11 = still pending
    after the wait budget (PLAN §14.5).
    """
    started = journal.clock.monotonic()
    budget = max(0.0, float(args.wait))
    poll = max(0.01, float(getattr(args, "poll", 5.0) or 5.0))
    state = (outcome.step.approval_state if outcome.step else None) or "PENDING"
    while True:
        if state == "APPROVED":
            return 0, {"approval_state": state,
                       "waited_s": round(journal.clock.monotonic() - started, 3)}
        if state == "DENIED":
            return 12, {"approval_state": state,
                        "waited_s": round(journal.clock.monotonic() - started, 3)}
        elapsed = journal.clock.monotonic() - started
        if elapsed >= budget:
            return 11, {"approval_state": state, "waited_s": round(elapsed, 3)}
        journal.clock.sleep(min(poll, max(0.01, budget - elapsed)))
        step = journal.current_step(args.run, args.step)
        if step is None:
            return 11, {"approval_state": None,
                        "waited_s": round(journal.clock.monotonic() - started, 3)}
        state = step.approval_state or "PENDING"


def cmd_intent(args, journal: Journal) -> int:
    digest = args.payload_digest
    if args.payload:
        payload_obj = read_json_arg(args.payload, "payload")
        from .canonical import digest_of
        digest = digest_of(payload_obj)
    intent = journal.reserve_intent(args.run, args.step, token=args.token,
                                    external_key=args.external_key,
                                    payload_digest=digest)
    payload = {"schema": "run-journal.intent/1", **intent.to_dict(),
               "warnings": journal.warnings}
    human = (f"INTENT  {args.run}/{args.step}  key {intent.idempotency_key}"
             f"  external {intent.external_key}  rev {intent.revision}")
    _emit(args, payload, human)
    return EXIT_OK


def cmd_heartbeat(args, journal: Journal) -> int:
    state = journal.heartbeat(args.run, args.step, token=args.token,
                              extend_s=args.extend)
    payload = {"schema": "run-journal.heartbeat/1",
               "lease_expires_at": iso(state.lease_expires_at),
               "remaining_s": state.remaining_s,
               "heartbeat_count": state.heartbeat_count,
               "hard_deadline": iso(state.hard_deadline),
               "warnings": journal.warnings}
    human = (f"BEAT  {args.run}/{args.step}  remaining {state.remaining_s:.0f}s"
             f"  count {state.heartbeat_count}")
    _emit(args, payload, human)
    return EXIT_OK


def cmd_await(args, journal: Journal) -> int:
    info = journal.request_approval(
        args.run, args.step, token=args.token, reason=args.reason, ttl_s=args.ttl,
        request=read_json_arg(args.request, "request"), on_expire=args.on_expire,
        actor=args.by)
    payload = {"schema": "run-journal.approval/1", "approval_state": info.approval_state,
               "deadline": iso(info.deadline), "digest": info.digest,
               "reason": info.reason, "on_expire": info.on_expire,
               "already_approved": info.already_approved,
               "warnings": journal.warnings}
    if info.already_approved:
        _emit(args, payload,
              f"OK    {args.run}/{args.step}  already approved")
        return EXIT_OK
    human = (f"WAIT  {args.run}/{args.step}  approval requested  ttl {int(args.ttl)}s"
             f"  deadline {clock_text(info.deadline)}\n"
             f"      reason {info.reason}      digest {short_hash(info.digest)}")
    _emit(args, payload, human)
    return 11


def cmd_approve(args, journal: Journal) -> int:
    decision = journal.approve(args.run, args.step, actor=args.by,
                               digest=args.digest, note=args.note)
    payload = {"schema": "run-journal.approval/1", **decision.__dict__,
               "warnings": journal.warnings}
    _emit(args, payload,
          f"OK    {args.run}/{args.step}  approved by {args.by}  -> {decision.state}")
    return EXIT_OK


def cmd_deny(args, journal: Journal) -> int:
    decision = journal.deny(args.run, args.step, actor=args.by, reason=args.reason)
    payload = {"schema": "run-journal.approval/1", **decision.__dict__,
               "warnings": journal.warnings}
    _emit(args, payload,
          f"DENY  {args.run}/{args.step}  by {args.by}  -> {decision.state}")
    return EXIT_OK


def cmd_complete(args, journal: Journal) -> int:
    step = journal.complete(args.run, args.step, token=args.token,
                            result=read_json_arg(args.result, "result"),
                            effect=args.effect, ref=args.ref,
                            no_intent=args.no_intent)
    now = journal.clock.wall()
    payload = {"schema": "run-journal.complete/1", "state": step.state,
               "effect": step.effect(now), "generation": step.generation,
               "result_hash": step.result_hash, "result_ref": step.result_ref,
               "finished_at": iso(step.finished_at), "warnings": journal.warnings}
    _emit(args, payload, f"OK    {args.run}/{args.step}  COMPLETED  "
                         f"{step.effect(now)}")
    return EXIT_OK


def cmd_fail(args, journal: Journal) -> int:
    step = journal.fail(args.run, args.step, token=args.token, error=args.error,
                        error_code=args.code, retryable=args.retryable,
                        effect=args.effect, ref=args.ref)
    now = journal.clock.wall()
    payload = {"schema": "run-journal.fail/1", "state": step.state,
               "error_code": step.error_code, "retryable": args.retryable,
               "duplicate": "W022" in journal.warnings,
               "effect": step.effect(now), "may_have_run": step.may_have_run,
               "generation": step.generation, "warnings": journal.warnings}
    _emit(args, payload, f"FAIL  {args.run}/{args.step}  {step.state}  "
                         f"{step.error_code or ''}".rstrip())
    return EXIT_OK


def cmd_watchdog(args, journal: Journal) -> int:
    loops = 0
    while True:
        report = journal.sweep(policy="timeout", stuck_after_s=args.stuck_after,
                               enforce_stuck=args.enforce_stuck, limit=args.limit,
                               actor=args.by, skip_on_clock_jump=args.skip_clock)
        payload = {"schema": "run-journal.watchdog/1", **report.to_dict()}
        human = (f"sweep  scanned {report.scanned}  timed_out {report.timed_out}  "
                 f"approvals_expired {report.approvals_expired}  stuck {report.stuck}  "
                 f"runs_repaired {report.runs_repaired}  unknown {report.unknown}  "
                 f"remaining {report.remaining}"
                 + ("  (clock jump: skipped once)" if report.skipped else ""))
        if args.loop and args.json:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        else:
            _emit(args, payload, human)
        loops += 1
        if not args.loop:
            break
        if args.loops and loops >= args.loops:
            break
        journal.clock.sleep(args.interval)
    return EXIT_OK


def cmd_recover(args, journal: Journal) -> int:
    single = bool(args.effect or args.requeue or args.force_expire_running)
    if single and not (args.run and args.step) and not args.force_expire_running:
        raise UsageError("--effect/--requeue 는 --run 과 --step 이 필요하다",
                         code="RJ-E110")
    if args.effect and args.requeue:
        raise UsageError("--effect 와 --requeue 는 배타", code="RJ-E109")
    if args.verify:
        chain = journal.inspect_chain()
        if not chain["ok"]:
            raise RunJournalError(f"체인 검증 실패: {chain.get('problems')}",
                                  code=chain.get("code") or "RJ-E401")
    if args.dry_run:
        if single:
            step = journal.current_step(args.run, args.step)
            if step is None:
                raise RunJournalError("step 이 없다", code="RJ-E309")
            payload = {"schema": "run-journal.recover/1", "dry_run": True,
                       "actions": [{"kind": "would_resolve" if args.effect else
                                    "would_requeue", "run_id": args.run,
                                    "step_id": args.step,
                                    "generation": step.generation}]}
            _emit(args, payload, f"DRY-RUN  {args.run}/{args.step}  "
                                 f"{step.state}  gen {step.generation}")
            return EXIT_OK
        report = journal.sweep(policy="timeout", limit=10 ** 6, actor=args.by)
        payload = {"schema": "run-journal.recover/1", "dry_run": True,
                   "actions": [a.to_dict() for a in report.actions]}
        _emit(args, payload, f"DRY-RUN  would act on {len(report.actions)} items")
        return EXIT_OK
    if args.force_expire_running:
        report = journal.force_expire_running(actor=args.by or "recover",
                                              reason=args.reason or "force",
                                              scope=(args.run, args.step)
                                              if args.run and args.step else None)
        _emit(args, {"schema": "run-journal.recover/1", **report.to_dict()},
              f"FORCE  {report.timed_out} expired (UNSAFE)")
        return EXIT_OK
    if args.requeue:
        step = journal.requeue(args.run, args.step, actor=args.by or "recover",
                               reason=args.reason or "requeue",
                               max_attempts=args.max_attempts,
                               reset_approval=args.reset_approval)
        _emit(args, {"schema": "run-journal.recover/1",
                     "actions": [{"kind": "requeued", "run_id": args.run,
                                  "step_id": args.step,
                                  "generation": step.generation}],
                     "warnings": journal.warnings},
              f"REQUEUE  {args.run}/{args.step}  gen {step.generation} PENDING")
        return EXIT_OK
    if args.check:
        effect, ref = _run_check(args)
        if effect is None:
            _emit(args, {"schema": "run-journal.recover/1", "effect": "unknown"},
                  f"UNKNOWN  {args.run}/{args.step}  external check inconclusive")
            return 14
        step = journal.resolve_effect(args.run, args.step, actor=args.by or "recover",
                                      effect=effect, ref=ref or args.ref,
                                      reason=args.reason or "recover --check")
        _emit(args, {"schema": "run-journal.recover/1", "effect": effect,
                     "generation": step.generation, "state": step.state},
              f"RESOLVED  {args.run}/{args.step}  {effect}  -> {step.state}")
        return EXIT_OK
    if args.effect:
        step = journal.resolve_effect(args.run, args.step, actor=args.by or "recover",
                                      effect=args.effect, ref=args.ref,
                                      reason=args.reason)
        _emit(args, {"schema": "run-journal.recover/1", "effect": args.effect,
                     "generation": step.generation, "state": step.state,
                     "warnings": journal.warnings},
              f"RESOLVED  {args.run}/{args.step}  {args.effect}  -> {step.state}")
        return EXIT_OK
    policy = args.policy or "quarantine"
    report = journal.sweep(policy=policy, stuck_after_s=None, actor=args.by)
    _emit(args, {"schema": "run-journal.recover/1", **report.to_dict()},
          f"recover  policy {policy}  timed_out {report.timed_out}  "
          f"approvals_expired {report.approvals_expired}  "
          f"runs_repaired {report.runs_repaired}")
    return EXIT_OK


def _run_check(args) -> tuple[str | None, str | None]:
    env = dict(os.environ)
    env.update({"RJ_RUN_ID": args.run or "", "RJ_STEP_ID": args.step or ""})
    try:
        completed = subprocess.run(list(args.check), shell=False, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace",
                                   timeout=args.timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RunJournalError(f"--check 실행 실패: {exc}", code="RJ-E601") from None
    first_line = (completed.stdout or "").strip().splitlines()
    ref = first_line[0] if first_line else None
    if completed.returncode == 0:
        return "applied", ref
    if completed.returncode == 10:
        return "none", ref
    return None, None


def cmd_inspect(args, journal: Journal) -> int:
    now = journal.clock.wall()
    if args.verify and not args.run:
        chain = journal.inspect_chain()
        if args.json:
            sys.stdout.write(json.dumps({"schema": "run-journal.inspect/1",
                                         "chain": chain}, ensure_ascii=False,
                                        sort_keys=True) + "\n")
        else:
            state = "ok" if chain.get("ok") else f"FAILED({chain.get('code')})"
            sys.stdout.write(f"chain {state}  events {chain.get('events')}  "
                             f"anchor {chain.get('anchor', {}).get('status')}\n")
            for problem in chain.get("problems", []):
                sys.stdout.write(f"  {problem}\n")
        return EXIT_OK if chain.get("ok") else 4
    if args.head:
        info = journal.head()
        _emit(args, {"schema": "run-journal.inspect/1", "head": info},
              f"seq {info['seq']}  hash {info['hash']}")
        return EXIT_OK
    if not args.run:
        runs = journal.list_runs(limit=args.limit)
        rows = [[r.run_id, r.state, r.planned, r.done, r.held, local(r.updated_at)]
                for r in runs]
        payload = {"schema": "run-journal.inspect/1",
                   "runs": [r.__dict__ for r in runs]}
        _emit(args, payload, table(["RUN", "STATE", "PLANNED", "DONE", "HELD", "UPDATED"],
                                   rows) or "no runs")
        return EXIT_OK
    view = journal.get_run(args.run, include_generations=args.generations)
    steps = view.steps
    if args.uncertain:
        steps = [s for s in steps if s.effect(now) == "UNCERTAIN"]
    if args.held:
        steps = [s for s in steps
                 if s.state in ("WAITING_APPROVAL", "DEAD_LETTER")
                 or s.effect(now) == "UNCERTAIN"]
    view.steps = steps
    events = journal.event_list(args.run, args.step, args.events) if args.events else []
    chain = journal.inspect_chain() if args.verify else None
    if args.json:
        payload = {"schema": "run-journal.inspect/1",
                   "run": {"run_id": view.run.run_id, "state": view.run.state,
                           "planned": view.run.plan_steps, "held": view.held,
                           "created_at": iso(view.run.created_at),
                           "updated_at": iso(view.run.updated_at),
                           "title": view.run.title},
                   "steps": [s.to_dict(now) for s in view.steps],
                   "warnings": view.warnings, "chain": chain,
                   "events": events}
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render_inspect(view, chain=chain, events=events, now=now,
                                        generations=args.generations) + "\n")
    if chain is not None and not chain.get("ok"):
        return 4
    return EXIT_OK


def cmd_doctor(args, journal: Journal) -> int:
    report = run_doctor(journal, fix=args.fix)
    payload = {"schema": "run-journal.doctor/1", **report.to_dict()}
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        rows = [[c.id, "ok" if c.ok else "FAIL", c.name,
                 (c.code or c.detail or "")] for c in report.checks]
        sys.stdout.write(table(["ID", "RESULT", "CHECK", "DETAIL"], rows) + "\n")
        if report.warnings:
            sys.stdout.write("warnings: " + ", ".join(sorted(set(report.warnings))) + "\n")
        if report.fixed:
            sys.stdout.write("fixed: " + ", ".join(report.fixed) + "\n")
        sys.stdout.write("doctor " + ("ok" if report.ok else "FAILED") + "\n")
    return EXIT_OK if report.ok else 4


def cmd_selftest(args, journal: Journal) -> int:
    if args.list:
        from .selftest import SCENARIOS
        for sid, (name, _) in sorted(SCENARIOS.items()):
            sys.stdout.write(f"{sid}  {name}\n")
        return EXIT_OK
    report = run_selftest(args.scenario)
    if args.scenario and report["total"] == 0:
        raise UsageError(f"모르는 시나리오: {args.scenario}", code="RJ-E101")
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")
    else:
        for item in report["scenarios"]:
            mark = "ok  " if item["ok"] else "FAIL"
            sys.stdout.write(f"{mark} {item['id']}  {item['name']}"
                             + ("" if item["ok"] else f"  — {item['detail']}") + "\n")
        sys.stdout.write(f"selftest {report['passed']}/{report['total']} passed\n")
    return EXIT_OK if report["failed"] == 0 else 8


COMMANDS = {
    "init": cmd_init, "start": cmd_start, "step": cmd_step, "intent": cmd_intent,
    "heartbeat": cmd_heartbeat, "await-approval": cmd_await, "approve": cmd_approve,
    "deny": cmd_deny, "complete": cmd_complete, "fail": cmd_fail,
    "watchdog": cmd_watchdog, "recover": cmd_recover, "inspect": cmd_inspect,
    "doctor": cmd_doctor, "selftest": cmd_selftest,
}


def _default_owner() -> str:
    import socket
    return f"{socket.gethostname()}:{os.getpid()}"


def _error_out(args, exc: RunJournalError) -> int:
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(exc.to_dict(), ensure_ascii=False,
                                    sort_keys=True) + "\n")
        sys.stderr.write(f"{exc.code}: {exc.message}\n")
    else:
        sys.stderr.write(f"error {exc.code} [{exc.exit_code}]: {exc.message}\n")
        for detail in exc.details:
            sys.stderr.write(f"  - {detail}\n")
    return exc.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    # Windows 기본 파이프 인코딩(cp1252 등)에서 한글 출력이 죽지 않게 한다.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        sys.stderr.write(f"error {exc.code} [1]: {exc.message}\n")
        return EXIT_USAGE
    except SystemExit as exc:  # --help / --version
        return int(exc.code or 0)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE
    journal = None
    try:
        journal = _journal(args)
        if args.command != "selftest":
            journal.store.init_schema()
        handler = COMMANDS[args.command]
        return handler(args, journal)
    except RunJournalError as exc:
        return _error_out(args, exc)
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    except Exception as exc:  # noqa: BLE001 - never leak a traceback as success
        if getattr(args, "json", False):
            payload = {"schema": "run-journal.error/1", "code": "RJ-E601",
                       "message": f"{type(exc).__name__}: {exc}",
                       "exit_code": EXIT_INTERNAL, "details": []}
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.write(f"internal error: {type(exc).__name__}: {exc}\n")
        return EXIT_INTERNAL
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
