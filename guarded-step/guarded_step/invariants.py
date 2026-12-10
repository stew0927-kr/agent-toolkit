"""The six invariants every run must satisfy (PLAN §9.1, I1..I6).

Shared by the exhaustive matrix, the scenario tests and the integration tests,
so a regression is reported the same way everywhere.
"""

from __future__ import annotations


def _journal(calls):
    return [c for c in calls if c.get("tool") == "run-journal"]


def check_invariants(exit_code, calls, *, started=False, markers_before=0,
                     markers_after=0, got_reservation=False, lease_unknown=False,
                     child_ran=None):
    """Return a list of human-readable invariant violations (empty = ok)."""
    errors = []
    journal = _journal(calls)
    step_calls = [c for c in journal if c.get("sub") == "step"]
    complete = [c for c in journal if c.get("sub") == "complete"]
    fail = [c for c in journal if c.get("sub") == "fail"]
    voids = [c for c in calls if c.get("tool") == "budgetctl" and c.get("sub") == "void"]
    leased = any(c.get("exit") == 0 and "--token-out" in c.get("argv", [])
                 for c in step_calls)

    # I1: HELD means the child never ran
    if exit_code == 20 and (started or markers_after > markers_before):
        errors.append("I1: block 20 but the shim/child started")
    # I2: block 40 never uses --retryable
    if exit_code == 40:
        for call in journal:
            if "--retryable" in call.get("argv", []):
                errors.append(f"I2: block 40 with --retryable ({call.get('sub')})")
    # I4: block 0 called complete exactly once and it answered 0
    if exit_code == 0:
        ok_complete = [c for c in complete if c.get("exit") == 0]
        if len(ok_complete) != 1:
            errors.append(f"I4: block 0 with {len(ok_complete)} successful complete calls")
    # I5: a claimed lease is closed exactly once
    if leased and not lease_unknown:
        closes = len(complete) + len(fail)
        if closes != 1:
            errors.append(f"I5: lease closed {closes} times (complete={len(complete)}, fail={len(fail)})")
    # I6: never void a reservation after the *child* may have run (an intent
    # failure happens before the child, so voiding there is correct)
    ran = started if child_ran is None else child_ran
    if got_reservation and ran and voids:
        errors.append("I6: void called after the shim started")
    return errors
