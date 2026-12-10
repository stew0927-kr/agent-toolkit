"""Exit-code translation as a data table (PLAN §5.3).

A table, not an if-chain: every row of the documented matrix is one entry here,
so the document and the code can be compared mechanically and an unexpected
(call, code) pair can never fall through to OK/SKIPPED/HELD by accident.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .config import StepCfg

NEXT = -1
EFFECT = "__effect__"

# stream-guard exit codes that are worth another generation (PLAN §5.3 (e))
SSE_RETRYABLE = {2: True, 3: True, 4: True, 5: True, 6: False, 7: False,
                 1: False, 9: False, 10: False, 130: True}


@dataclass(frozen=True)
class Rule:
    block: int
    journal: str | None = None      # None | fail_none_retry | fail_none | fail_unknown
    budget: str | None = None       # None | void | fail | fail_settle
    reason: str = ""

    @property
    def terminal(self) -> bool:
        return self.block != NEXT


def R(block, journal=None, budget=None, reason="") -> Rule:
    return Rule(block=block, journal=journal, budget=budget, reason=reason)


TABLE: dict[tuple, Rule] = {
    # --- (a) run-journal step (P2 claim) ---------------------------------
    ("rj_step", 0): R(NEXT, reason="claimed"),
    ("rj_step", 1): R(1, reason="journal usage error"),
    ("rj_step", 2): R(30, reason="step FAILED (same key, no retry generation)"),
    ("rj_step", 3): R(2, reason="journal store unknown"),
    ("rj_step", 4): R(2, reason="journal integrity error"),
    ("rj_step", 5): R(NEXT, journal="start_retry", reason="run not found"),
    ("rj_step", 6): R(2, reason="journal internal error"),
    ("rj_step", 10): R(10, reason="already completed"),
    ("rj_step", 11): R(40, reason="waiting for approval"),
    ("rj_step", 12): R(40, reason="not approved"),
    ("rj_step", 13): R(20, reason="fenced: lease held by another worker"),
    ("rj_step", 14): R(40, reason="needs resolution"),
    ("rj_step", 15): R(2, reason="duplicate decision (unexpected here)"),
    ("rj_step", 16): R(40, reason="input key mismatch"),
    ("rj_step", 17): R(2, reason="digest mismatch (unexpected here)"),

    # --- run-journal start (P2 retry after exit 5) -----------------------
    ("rj_start", 0): R(NEXT, reason="run started"),
    ("rj_start", 1): R(1, reason="journal usage error on start"),

    # --- (c) budgetctl status (P1) --------------------------------------
    ("bc_status", 0): R(NEXT, reason="budget readable"),
    ("bc_status", 5): R(20, reason="budget ledger busy"),
    ("bc_status", 6): R(2, reason="budget ledger identity/permission"),
    ("bc_status", 1): R(2, reason="budget status usage error"),
    ("bc_status", 2): R(2, reason="budget status unavailable"),

    # --- (c) budgetctl gate (P3) ----------------------------------------
    ("bc_gate", 0): R(NEXT, reason="reserved"),
    ("bc_gate", (0, "idempotent_hit")): R(
        40, journal="fail_unknown",
        reason="idempotent hit: this generation may already have run"),
    ("bc_gate", (0, "no_reservation")): R(
        2, journal="fail_none_retry", reason="gate ok without reservation_id"),
    ("bc_gate", (3, "BC-D001")): R(20, journal="fail_none_retry",
                                   reason="budget kill switch"),
    ("bc_gate", (3, "BC-D002")): R(20, journal="fail_none_retry",
                                   reason="budget cooldown"),
    ("bc_gate", (3, "BC-D003")): R(20, journal="fail_none_retry",
                                   reason="budget amount limit"),
    ("bc_gate", (3, "BC-D004")): R(20, journal="fail_none_retry",
                                   reason="budget call limit"),
    ("bc_gate", (3, "BC-D005")): R(
        40, journal="fail_unknown",
        reason="reservation already settled: this generation may already have run"),
    ("bc_gate", 3): R(2, journal="fail_none_retry", reason="budget denied (unknown code)"),
    ("bc_gate", 1): R(1, journal="fail_none_retry", reason="budget config error"),
    ("bc_gate", 2): R(2, journal="fail_none_retry", reason="budget request invalid"),
    ("bc_gate", 4): R(2, journal="fail_none_retry", reason="budget reservation error"),
    ("bc_gate", 5): R(20, journal="fail_none_retry", reason="budget ledger busy"),
    ("bc_gate", 6): R(2, journal="fail_none_retry", reason="budget ledger identity"),

    # --- (d) circuit-guard dry run (P1) ---------------------------------
    ("cg_dry", 0): R(NEXT, reason="circuit closed"),
    ("cg_dry", 1): R(1, reason="circuit config/name error"),
    ("cg_dry", 3): R(20, reason="circuit open"),
    ("cg_dry", 4): R(20, reason="bulkhead full"),

    # --- (d) circuit-guard run (P4) -------------------------------------
    ("cg_run", 0): R(0, reason="ok"),
    ("cg_run", 2): R(30, journal=EFFECT, budget="fail_settle",
                    reason="call failed"),
    ("cg_run", 5): R(30, journal=EFFECT, budget="fail_settle",
                    reason="call timed out / budget exhausted"),
    ("cg_run", 3): R(20, journal="fail_none_retry", budget="void",
                    reason="circuit opened before spawn"),
    ("cg_run", 4): R(20, journal="fail_none_retry", budget="void",
                    reason="bulkhead full before spawn"),
    ("cg_run", 1): R(2, journal="fail_none_retry", budget="void",
                    reason="circuit usage/config error before spawn"),
}

# calls the property test sweeps
CALLS = ("rj_step", "rj_start", "bc_status", "bc_gate", "cg_dry", "cg_run")


def _lookup(key):
    if key in TABLE:
        return TABLE[key]
    return None


def translate(call: str, code: int, *, detail=None,
              child_may_have_started: bool = False) -> Rule:
    """Translate a sub-tool exit code into a block verdict.

    Anything not in the table falls back to 2 (child certainly not started) or
    40 (it may have started) — never to 0, 10 or 20 (PLAN §5.3 guarantee).
    """
    if detail is not None:
        rule = _lookup((call, (code, detail)))
        if rule is not None:
            return rule
    rule = _lookup((call, code))
    if rule is not None:
        return rule
    if child_may_have_started:
        return R(40, journal="fail_unknown",
                 reason=f"unexpected {call} exit {code}")
    return R(2, journal="fail_none_retry", budget="void",
             reason=f"unexpected {call} exit {code}")


def effect_for_failure(step: StepCfg, child=None) -> str:
    """Resolve the ``__effect__`` placeholder of a failed call.

    A pure step never had an effect. A child that truthfully declared
    ``effect: none`` did not either. Everything else is ``unknown`` — never
    guessed as ``none`` (PLAN §4.6).
    """
    if step.pure:
        return "none"
    result = getattr(child, "result", None) if child is not None else None
    if isinstance(result, dict):
        effect = result.get("effect")
        if effect == "none":
            return "none"
        if effect == "applied":
            return "applied"
    return "unknown"


def resolve_effect_rule(rule: Rule, step: StepCfg, child) -> Rule:
    if rule.journal != EFFECT:
        return rule
    effect = effect_for_failure(step, child)
    journal = "fail_none_retry" if effect == "none" else "fail_unknown"
    if effect == "applied":
        journal = "fail_unknown"
    rule = replace(rule, journal=journal)
    if step.kind == "sse" and child is not None:
        child_exit = getattr(child, "child_exit", None)
        if child_exit is not None and not SSE_RETRYABLE.get(int(child_exit), False):
            rule = replace(rule, journal="fail_none")
    return rule
