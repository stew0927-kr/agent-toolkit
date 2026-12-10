"""The block's only state machine: P0..P5 (PLAN §6.3).

P1 precheck leaves no trace in any ledger. P2 claims the step. P3 reserves
budget. P4 runs circuit-guard → shim → child (intent lives in the shim). P5
finishes the journal and the budget ledger. The three guarantees are enforced
here:

1. block 20 (HELD) means the child was never started;
2. block 40 (NEEDS_HUMAN) is never retried automatically — the adapter never
   passes ``--retryable`` on a 40;
3. a surprising sub-tool answer can never become 0/10/20 (``translate``).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import procs
from .config import Config, StepCfg
from .contract import (CtxPaths, Ids, atomic_write_json, child_env, make_ids,
                       write_verdict)
from .errors import (EXIT_ERROR, EXIT_NEEDS_HUMAN, EXIT_OK, GSError, ToolError,
                     UsageError, W_BUDGET_FINISH, W_DECODE, W_JOURNAL_CLEANUP,
                     W_JOURNAL_FINISH, W_NO_RESERVATION, W_RESULT_EFFECT,
                     W_RESULT_FILE, W_RESULT_REF, W_USAGE_LINE, verdict_of)
from .translate import NEXT, Rule, effect_for_failure, resolve_effect_rule, translate

SCHEMA = "guarded-step.run/1"
DECIMAL_RE = None  # set lazily to reuse config's regex without a cycle
RESULT_LIMIT = 64 * 1024


@dataclass
class ChildResult:
    phase: str = "done"
    child_exit: int | None = None
    signal: int | None = None
    result: dict | None = None
    rj_code: int | None = None
    truncated: bool = False


class Result:
    def __init__(self, ids: Ids, cfg: Config, step: StepCfg, paths: CtxPaths) -> None:
        self.ids = ids
        self.cfg = cfg
        self.step = step
        self.paths = paths
        self.payload = {
            "schema": SCHEMA,
            "verdict": None,
            "exit": None,
            "run": ids.run,
            "step": ids.step,
            "generation": None,
            "attempt": None,
            "journal_key": None,
            "external_key": ids.external_key,
            "idem_key": None,
            "reservation_id": None,
            "breaker": step.breaker,
            "effect": None,
            "ref": None,
            "reason": None,
            "sub": {
                "precheck_circuit": None,
                "precheck_budget": None,
                "journal_step": None,
                "budget_gate": None,
                "circuit_run": None,
                "child": None,
                "journal_finish": None,
                "budget_finish": [],
            },
            "tools": {},
            "logs": {},
            "warnings": [],
            "timings_ms": None,
        }
        self.warnings: list = []
        self.timings: dict = {}
        self.generation: int | None = None
        self.token: str | None = None
        self.lease = False

    # -- helpers ---------------------------------------------------------
    def sub(self, key: str, value) -> None:
        self.payload["sub"][key] = value

    def warn(self, code: str) -> None:
        if code not in self.warnings:
            self.warnings.append(code)

    def add_budget_finish(self, value) -> None:
        self.payload["sub"]["budget_finish"].append(value)

    def finish(self, rule: Rule) -> dict:
        self.payload["exit"] = rule.block
        self.payload["verdict"] = verdict_of(rule.block)
        self.payload["reason"] = rule.reason
        self.payload["warnings"] = list(self.warnings)
        if self.timings:
            self.payload["timings_ms"] = dict(self.timings)
        return self.payload


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def _clamp_ttl(value: float) -> int:
    return max(1, min(86400, int(round(value))))


def _sha256_file(path: str) -> str:
    with open(path, "rb") as handle:
        return "sha256:" + hashlib.sha256(handle.read()).hexdigest()


def _normalize_scope(key: str) -> str:
    return str(key).replace("\x1f", ":")


def blocked_by(status: dict | None, budget, run_id: str) -> str | None:
    """Return the scope key that blocks this step, or None."""
    if not isinstance(status, dict):
        return None
    wanted = {"global", f"job:{budget.job}", f"model:{budget.model}",
              f"session:{run_id}"}
    for item in status.get("kill_switches") or []:
        scope = _normalize_scope(item.get("scope_key", "")) if isinstance(item, dict) else ""
        if scope in wanted or scope.split(":")[0] in ("global",):
            return scope
    for item in status.get("active_cooldowns") or []:
        scope = _normalize_scope(item.get("scope_key", "")) if isinstance(item, dict) else ""
        if scope in wanted:
            return scope
    return None


def sum_usage(path: Path, result: Result) -> Decimal | None:
    """Sum GS_USAGE_OUT; invalid lines are warnings, never a verdict change."""
    try:
        if not path.exists():
            return None
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        result.warn(W_USAGE_LINE)
        return None
    total = None
    for line in data.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            result.warn(W_USAGE_LINE)
            continue
        if not isinstance(value, dict):
            result.warn(W_USAGE_LINE)
            continue
        raw = value.get("actual_usd")
        if not isinstance(raw, str) or not re_decimal(raw):
            result.warn(W_USAGE_LINE)
            continue
        try:
            amount = Decimal(raw)
        except InvalidOperation:
            result.warn(W_USAGE_LINE)
            continue
        if amount < 0:
            result.warn(W_USAGE_LINE)
            continue
        total = amount if total is None else total + amount
    return total


def re_decimal(text: str) -> bool:
    import re
    global DECIMAL_RE
    if DECIMAL_RE is None:
        DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")
    return bool(DECIMAL_RE.match(text))


def read_child(ctx_path: Path, child_path: Path) -> ChildResult | None:
    try:
        if not child_path.exists():
            return None
        if child_path.stat().st_size > 1024 * 1024:
            return None
        with open(child_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    phase = data.get("phase") or "done"
    result = data.get("result")
    if not isinstance(result, dict):
        result = None
    return ChildResult(phase=phase, child_exit=data.get("child_exit"),
                       signal=data.get("signal"), result=result,
                       rj_code=data.get("rj_code"),
                       truncated=bool(data.get("truncated")))


def validate_result(result: dict | None, res: Result) -> dict:
    """Apply the strict GS_RESULT_OUT rules (§4.6). Returns {} when unusable."""
    if result is None:
        res.warn(W_RESULT_FILE)
        return {}
    effect = result.get("effect")
    if effect not in ("applied", "none"):
        res.warn(W_RESULT_EFFECT)
    ref = result.get("ref")
    clean = {}
    if effect in ("applied", "none"):
        clean["effect"] = effect
    if isinstance(ref, str) and 1 <= len(ref) <= 200 and not any(
            ord(ch) < 32 for ch in ref):
        clean["ref"] = ref
    elif ref is not None:
        res.warn(W_RESULT_REF)
    extra = sorted(set(result) - {"effect", "ref"})
    if extra:
        clean["extra_keys"] = extra
    return clean


def _tool_info(specs: dict, home: Path) -> dict:
    versions = {}
    try:
        with open(home / "tools.json", "r", encoding="utf-8") as handle:
            cached = json.load(handle)
        versions = cached.get("versions") or {}
    except (OSError, ValueError):
        versions = {}
    payload = {}
    for name, spec in specs.items():
        payload[name] = {"source": spec.source, "version": versions.get(name)}
    return payload


def run_step(cfg: Config, step_id: str, run_id: str, *, key_input: str | None,
             argv: list, tools, timing: bool = False, no_precheck: bool = False) -> dict:
    step = cfg.step(step_id)
    if step.key_input_required and not key_input:
        raise UsageError(
            f"{step_id} 단계는 --key-input 이 필요하다(부작용 단계의 입력 해시)",
            code="GS-U011")
    if step.kind == "sse" and argv:
        raise UsageError(f"{step_id} 는 kind=\"sse\" 라 자식 명령을 받지 않는다",
                         code="GS-U012")
    if step.kind == "cmd" and not argv:
        raise UsageError(f"{step_id} 는 kind=\"cmd\" 라 '-- CMD' 가 필요하다",
                         code="GS-U012")
    ids = make_ids(run_id, step_id, key_input, kind=step.kind)
    home = Path(cfg.home)
    paths = CtxPaths(home=home, run=run_id, step=step_id)
    res = Result(ids, cfg, step, paths)
    res.payload["tools"] = _tool_info(getattr(tools, "specs", {}), home)
    res.payload["journal_key"] = (None if not key_input else None)
    if key_input:
        try:
            res.payload["journal_key"] = _sha256_file(key_input)
        except OSError:
            res.payload["journal_key"] = None
    else:
        res.payload["journal_key"] = ids.journal_key
    res.payload["logs"] = {"stdout": str(paths.log_out(1)), "stderr": str(paths.log_err(1))}
    started_at = time.monotonic()

    def done(rule: Rule) -> dict:
        res.timings["overhead_total"] = int(sum(
            v for k, v in res.timings.items() if k != "child"))
        payload = res.finish(rule)
        try:
            write_verdict(paths, res.generation, payload, _now_stamp(), os.getpid())
        except OSError:
            res.warn("GS-W050")
            payload["warnings"] = list(res.warnings)
        return payload

    # ---- P1 precheck: no ledger trace ----------------------------------
    if step.precheck and not no_precheck:
        t0 = time.monotonic()
        r = tools.circuit(["run", "--name", step.breaker, "--dry-run", "--json",
                           "--", sys.executable, "-c", "pass"])
        res.timings["precheck_circuit"] = int((time.monotonic() - t0) * 1000)
        detail = (r.json or {}).get("outcome") if r.json else None
        res.sub("precheck_circuit", {"exit": r.code,
                                     "state": (r.json or {}).get("state"),
                                     "retry_after_s": (r.json or {}).get("retry_after_s")})
        rule = translate("cg_dry", r.code, child_may_have_started=False)
        if rule.block == NEXT and r.json is None:
            rule = Rule(2, reason="circuit dry-run ok without JSON")
        if rule.block != NEXT:
            retry = (r.json or {}).get("retry_after_s")
            if retry is not None:
                rule = Rule(rule.block, reason=f"circuit {step.breaker} open (retry in {int(float(retry))}s) — 자식 미실행")
            return done(rule)

        if step.budget:
            t0 = time.monotonic()
            r = tools.budget(["--json", "status"])
            res.timings["precheck_budget"] = int((time.monotonic() - t0) * 1000)
            res.sub("precheck_budget", {"exit": r.code,
                                        "kills": len((r.json or {}).get("kill_switches") or []),
                                        "cooldowns": len((r.json or {}).get("active_cooldowns") or [])})
            if r.code != 0:
                return done(translate("bc_status", r.code, child_may_have_started=False))
            if r.json is None:
                return done(Rule(2, reason="budget status ok without JSON"))
            blocked = blocked_by(r.json, step.budget, run_id)
            if blocked:
                return done(Rule(20, reason=f"budget {blocked} kill/cooldown — 자식 미실행"))

    # ---- P2 claim the step ---------------------------------------------
    token_pending = paths.token_pending()
    try:
        token_pending.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    step_args = ["--json", "step", "--run", run_id, "--step", step_id,
                 *ids.journal_key_arg(), "--ttl", str(_clamp_ttl(step.lease_ttl_s)),
                 "--max-attempts", str(step.max_attempts),
                 "--token-out", str(token_pending)]
    if step.pure:
        step_args.append("--pure")

    t0 = time.monotonic()
    r = tools.journal(step_args)
    res.timings["journal_step"] = int((time.monotonic() - t0) * 1000)
    rule = translate("rj_step", r.code, child_may_have_started=False)
    if rule.journal == "start_retry":
        start_args = ["--json", "start", "--run", run_id,
                      "--steps", ",".join(cfg.step_ids)]
        sr = tools.journal(start_args)
        if sr.code != 0:
            res.sub("journal_step", {"exit": sr.code, "outcome": "start_failed"})
            return done(translate("rj_start", sr.code, child_may_have_started=False))
        r = tools.journal(step_args)
        rule = translate("rj_step", r.code, child_may_have_started=False)
        if rule.journal == "start_retry":
            rule = Rule(2, reason="run still not found after start")
    res.sub("journal_step", {"exit": r.code, "outcome": (r.json or {}).get("outcome")})
    if rule.block != NEXT:
        return done(rule)

    data = r.json or {}
    generation = data.get("generation")
    token = data.get("lease_token")
    res.payload["attempt"] = data.get("attempt")
    if generation is None or token is None:
        # E17①: the lease may exist but we cannot clean it up without a token.
        res.generation = generation
        return done(Rule(40, reason="journal step ok without generation/lease_token"))
    res.generation = int(generation)
    res.token = str(token)
    res.lease = True
    res.payload["generation"] = res.generation
    res.payload["logs"] = {"stdout": str(paths.log_out(res.generation)),
                           "stderr": str(paths.log_err(res.generation))}
    try:
        target = paths.token(res.generation)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(token_pending, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except OSError:
        pass

    def journal_fail(mode: str, reason: str, code: str | None = None) -> bool:
        """mode: fail_none_retry | fail_none | fail_unknown. True on success."""
        args = ["--json", "fail", "--run", run_id, "--step", step_id,
                "--token", res.token, "--error", (reason or "failed")[:200]]
        if mode == "fail_none_retry":
            args += ["--effect", "none", "--retryable",
                     "--code", code or "GS-H003"]
        elif mode == "fail_none":
            args += ["--effect", "none", "--code", "GS-F001"]
        else:
            args += ["--effect", "unknown"]
        t = time.monotonic()
        fr = tools.journal(args)
        res.timings["journal_finish"] = int((time.monotonic() - t) * 1000)
        res.sub("journal_finish", {"cmd": "fail", "exit": fr.code, "mode": mode})
        if fr.code != 0:
            res.warn(W_JOURNAL_CLEANUP)
        return fr.code == 0

    # ---- P3 budget gate ------------------------------------------------
    rid = None
    if step.budget:
        t0 = time.monotonic()
        r = tools.budget(["--json", "gate", "--job", step.budget.job,
                          "--model", step.budget.model, "--est-usd", step.budget.est_usd,
                          "--session", run_id, "--idem-key", ids.idem_key(res.generation),
                          "--ttl", str(step.budget_ttl_s)])
        res.timings["budget_gate"] = int((time.monotonic() - t0) * 1000)
        payload = r.json or {}
        detail = payload.get("code") if payload else None
        if r.code == 0 and payload.get("idempotent_hit"):
            detail = "idempotent_hit"
        if r.code == 0 and (not payload or not payload.get("reservation_id")):
            detail = "no_reservation"
        res.sub("budget_gate", {"exit": r.code, "code": payload.get("code"),
                                "idempotent_hit": payload.get("idempotent_hit")})
        rule = translate("bc_gate", r.code, detail=detail, child_may_have_started=False)
        if rule.block == NEXT:
            rid = payload.get("reservation_id")
            if not rid:
                res.warn(W_NO_RESERVATION)
        else:
            res.payload["idem_key"] = ids.idem_key(res.generation)
            if rule.journal:
                ok = journal_fail(rule.journal, rule.reason,
                                  code=detail if detail and str(detail).startswith("BC-") else None)
                if not ok:
                    rule = Rule(40, reason=f"{rule.reason}; journal fail call failed")
            return done(rule)
    if rid:
        res.payload["reservation_id"] = rid
        res.payload["idem_key"] = ids.idem_key(res.generation)

    # ---- P4 execute: circuit-guard → shim → child ----------------------
    usage_path = paths.usage(res.generation)
    result_path = paths.result(res.generation)
    stream_dir = home / "stream" / ids.stream_run_id
    stream_warnings: list = []
    child_env_extra = {}
    if step.kind == "sse":
        exec_argv, stream_warnings = tools.stream_argv(
            step.sse, ids, step, resume=stream_dir.exists(),
            base_dir=Path(cfg.base_dir), state_dir=home / "stream")
        exec_argv = [*tools.stream_prefix(), *exec_argv]
        stream_root = getattr(tools.specs.get("stream-guard"), "root", None)
        if stream_root:
            child_env_extra["PYTHONPATH"] = stream_root
    else:
        exec_argv = list(argv)
    for code in stream_warnings:
        res.warn(code)

    ctx = {
        "schema": "guarded-step.ctx/1",
        "run": run_id,
        "step": step_id,
        "generation": res.generation,
        "token": res.token,
        "external_key": ids.external_key,
        "pure": step.pure,
        "kind": step.kind,
        "argv": exec_argv,
        "journal": {
            "prefix": list(tools.specs["run-journal"].argv_prefix),
            "db": str(tools.journal_db),
            "anchor": str(tools.anchor),
            "pythonpath": tools.specs["run-journal"].root,
            "timeout": step.subprocess_timeout_s,
        },
        "paths": {
            "ctx": str(paths.ctx(res.generation)),
            "child": str(paths.child(res.generation)),
            "started": str(paths.started(res.generation)),
            "usage": str(usage_path),
            "result": str(result_path),
            "log_out": str(paths.log_out(res.generation)),
            "log_err": str(paths.log_err(res.generation)),
        },
        "log_limit_bytes": step.log_limit_bytes,
        "child_env": child_env(ids, res.generation, paths),
        "child_env_extra": child_env_extra,
    }
    try:
        atomic_write_json(paths.ctx(res.generation), ctx)
    except OSError as exc:
        res.warn("GS-W051")
        if rid:
            fr = tools.budget(["void", rid])
            res.add_budget_finish({"cmd": "void", "exit": fr.code})
            res.warn(W_BUDGET_FINISH) if fr.code else None
        ok = journal_fail("fail_none_retry", f"ctx write failed: {exc}")
        rule = Rule(2, reason=f"cannot write ctx: {exc}")
        if not ok:
            rule = Rule(40, reason=f"cannot write ctx; journal fail call failed")
        return done(rule)

    cg = ["run", "--name", step.breaker, "--timeout", str(step.timeout),
          "--max-elapsed", str(step.max_elapsed), "--retry", str(step.retry),
          "--json"]
    if step.idempotent:
        cg.append("--idempotent")
    shim_argv = [sys.executable, "-m", "guarded_step", "_exec",
                 "--ctx", str(paths.ctx(res.generation))]
    package_root = str(Path(__file__).resolve().parents[1])
    t0 = time.monotonic()
    r = tools.circuit([*cg, "--", *shim_argv],
                      timeout=float(step.max_elapsed) + 30.0,
                      pythonpath_extra=package_root)
    res.timings["circuit_run"] = int((time.monotonic() - t0) * 1000)
    child = read_child(paths.ctx(res.generation), paths.child(res.generation))
    started = paths.started(res.generation).exists()
    if child is not None and child.truncated:
        res.warn("GS-W052")
    res.sub("circuit_run", {"exit": r.code, "called": (r.json or {}).get("called"),
                            "attempts": (r.json or {}).get("attempts"),
                            "state": (r.json or {}).get("state")})
    if child is not None:
        res.sub("child", {"exit": child.child_exit, "signal": child.signal,
                          "phase": child.phase,
                          "usage_usd": None})
    else:
        res.sub("child", None)

    if child is not None and child.phase == "intent_failed":
        rule = Rule(40 if child.rj_code == 14 else 2,
                    journal="fail_none", budget="void",
                    reason=f"shim intent failed (run-journal exit {child.rj_code})")
    elif child is not None and child.phase == "exec_not_found":
        rule = Rule(1, journal="fail_none_retry", budget="void",
                    reason=f"child executable not found: {exec_argv[:1]}")
    else:
        rule = translate("cg_run", r.code, child_may_have_started=started)
        if rule.block == EXIT_OK and r.json is None:
            rule = Rule(40 if started else 2,
                        journal="fail_unknown" if started else "fail_none_retry",
                        budget=None if started else "void",
                        reason="circuit run ok without JSON")
        if rule.block == EXIT_OK and child is None:
            rule = Rule(40, journal="fail_unknown",
                        reason="circuit ok but no shim trace")
        elif rule.journal == "__effect__":
            rule = resolve_effect_rule(rule, step, child)
            if (step.kind == "sse" and child is not None and child.child_exit in (1, 7, 9)):
                # stream-guard refused before touching the network (store/usage
                # error): the child certainly did not run — ERROR, no retry.
                rule = Rule(2, journal="fail_none", reason=rule.reason)

    if child is not None and child.result is not None and rule.block != EXIT_OK:
        validate_result(child.result, res)
    usage = sum_usage(usage_path, res)
    if usage is not None:
        res.sub("child", {**(res.payload["sub"]["child"] or {}),
                          "usage_usd": str(usage)})

    # ---- P5 finish -----------------------------------------------------
    if rule.block == EXIT_OK:
        clean = validate_result(child.result if child else None, res)
        effect = clean.get("effect")
        if effect is None:
            effect = "none" if step.pure else "applied"
            res.warn(W_RESULT_EFFECT)
        res.payload["effect"] = effect
        res.payload["ref"] = clean.get("ref")
        if clean.get("extra_keys"):
            res.sub("child", {**(res.payload["sub"]["child"] or {}),
                              "result_extra_keys": clean["extra_keys"]})
        if step.budget:
            if step.cooldown is not None:
                okr = tools.budget(["ok", "--job", step.budget.job])
                res.add_budget_finish({"cmd": "ok", "exit": okr.code})
                if okr.code != 0:
                    res.warn(W_BUDGET_FINISH)
            if usage is not None and rid:
                st = tools.budget(["settle", rid, "--actual-usd", str(usage)])
                res.add_budget_finish({"cmd": "settle", "exit": st.code})
                if st.code != 0:
                    res.warn(W_BUDGET_FINISH)
        args = ["--json", "complete", "--run", run_id, "--step", step_id,
                "--token", res.token]
        if not step.pure:
            args += ["--effect", effect]
        if clean.get("ref"):
            args += ["--ref", clean["ref"]]
        t = time.monotonic()
        cr = tools.journal(args)
        res.timings["journal_finish"] = int((time.monotonic() - t) * 1000)
        res.sub("journal_finish", {"cmd": "complete", "exit": cr.code})
        if cr.code != 0:
            res.warn(W_JOURNAL_FINISH)
            rule = Rule(40, reason="effect done but complete failed")
        elif cr.json is None:
            res.warn(W_JOURNAL_FINISH)
            rule = Rule(40, reason="effect done but complete answer unreadable")
        return done(rule)

    # failure / held path: release the reservation, then the lease
    if step.budget and rid:
        if rule.budget == "void":
            vr = tools.budget(["void", rid])
            res.add_budget_finish({"cmd": "void", "exit": vr.code})
            if vr.code != 0:
                res.warn(W_BUDGET_FINISH)
        if rule.budget in ("fail", "fail_settle") and step.cooldown is not None:
            fr = tools.budget(["fail", "--job", step.budget.job,
                               "--model", step.budget.model,
                               "--threshold", str(step.cooldown.threshold),
                               "--cooldown-sec", str(step.cooldown.cooldown_sec),
                               "--error", (rule.reason or "failed")[:200]])
            res.add_budget_finish({"cmd": "fail", "exit": fr.code})
            if fr.code != 0:
                res.warn(W_BUDGET_FINISH)
        if rule.budget == "fail_settle" and usage is not None:
            st = tools.budget(["settle", rid, "--actual-usd", str(usage)])
            res.add_budget_finish({"cmd": "settle", "exit": st.code})
            if st.code != 0:
                res.warn(W_BUDGET_FINISH)

    if rule.journal:
        ok = journal_fail(rule.journal, rule.reason)
        if not ok:
            rule = Rule(EXIT_NEEDS_HUMAN,
                        reason=f"{rule.reason}; journal fail call failed")
    return done(rule)
