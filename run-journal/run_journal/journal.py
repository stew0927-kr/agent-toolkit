"""The public API: ``Journal``.  Every state change is one IMMEDIATE transaction."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from typing import Any, Mapping, Sequence

from .canonical import (MAX_META_BYTES, MAX_PLAN_STEPS, canonical_json, digest_of,
                        normalize_result, read_json_arg, size_guard)
from .clock import Clock, RealClock
from .errors import (AlreadyDone, DigestMismatch, DuplicateDecision, Fenced,
                     InternalError, KeyMismatch, NeedsResolution, NotFound,
                     NotApproved, RunJournalError, StoreError, UsageError,
                     WaitingApproval, fail)
from .models import (TERMINAL_RUN_STATES, TERMINAL_STEP_STATES, ApprovalInfo, Action,
                     Decision, InitInfo, Intent, Lease, LeaseState, Run, RunSummary,
                     RunView, StartInfo, Step, StepOutcome, SweepReport,
                     derive_effect)
from .store import SCHEMA_VERSION, Store, default_db_path

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
# Upper bound on any single lease (step TTL, heartbeat --extend). A lease must
# never outlive this from "now", so a buggy worker cannot park a step beyond
# the watchdog's reach (audit R-1).
MAX_LEASE_SECONDS = 86400.0


class Pending:
    """An exception to raise *after* the transaction commits.

    Some rejections must leave an audit event (``late_approval_rejected``,
    ``digest_mismatch``, ``late_result_rejected``, ``heartbeat_rejected``).
    Raising inside the transaction would roll the event back, so the body
    returns this wrapper and ``_tx`` raises once the commit is durable.
    """

    __slots__ = ("exc",)

    def __init__(self, exc: "RunJournalError") -> None:
        self.exc = exc


def _now_iso(ts: float) -> str:
    from datetime import datetime, timezone
    return (datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"))


class Journal:
    def __init__(self, db_path: str | Path | None = None, *, clock: Clock | None = None,
                 busy_timeout_ms: int = 5000, synchronous: str = "FULL",
                 anchor_path: str | Path | None = None, anchor_enabled: bool = True,
                 anchor_every_write: bool = False) -> None:
        self.clock = clock or RealClock()
        self.path = Path(db_path) if db_path is not None else default_db_path()
        self.store = Store(self.path, busy_timeout_ms=busy_timeout_ms,
                           synchronous=synchronous, clock=self.clock,
                           anchor_path=anchor_path, anchor_enabled=anchor_enabled,
                           anchor_every_write=anchor_every_write)
        self._warnings: list[str] = []

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def close(self) -> None:
        self.store.close_all()

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _reset(self) -> None:
        self._warnings = []

    def _note(self, code: str) -> None:
        if code not in self._warnings:
            self._warnings.append(code)

    @property
    def warnings(self) -> list[str]:
        return list(self._warnings)

    def _tx(self, fn, *, anchor: bool = True, heartbeat: bool = False):
        box: dict[str, Any] = {}

        def body(conn):
            result = fn(conn)
            box["chain"] = self.store.chain_head(conn)
            return result

        outcome = self.store.run_tx(body)
        if anchor and self.store.anchor_update_applies(heartbeat=heartbeat):
            head, length = box.get("chain", ("0" * 64, 0))
            self.store.update_anchor(length, head)
        for code in self.store.anchor_errors:
            self._note(code)
        if isinstance(outcome, Pending):
            raise outcome.exc
        return outcome

    def _now(self) -> float:
        return self.clock.wall()

    # -- validation -----------------------------------------------------
    def _check_id(self, value: str, what: str) -> str:
        if not isinstance(value, str) or not RUN_ID_RE.match(value):
            raise UsageError(f"{what} 형식이 올바르지 않다: {value!r}", code="RJ-E102")
        return value

    def _check_key(self, key: str | None) -> str:
        if not key:
            raise UsageError("멱등 키가 필요하다(--key/--key-input)", code="RJ-E103")
        text = str(key)
        if len(text) > 128 or any(ord(ch) < 32 for ch in text):
            raise UsageError("멱등 키는 128자 이하, 제어문자 금지", code="RJ-E103")
        return text

    def _check_token(self, token: str | None) -> str:
        if not token:
            raise UsageError("--token 이 필요하다(step이 출력한 리스 토큰)", code="RJ-E110")
        return str(token)

    def _check_ttl(self, ttl: float, low: float = 5.0, high: float = 86400.0,
                   name: str = "TTL") -> float:
        try:
            value = float(ttl)
        except (TypeError, ValueError):
            raise UsageError(f"{name}은 숫자여야 한다", code="RJ-E106") from None
        if value != value or value < low or value > high:
            raise UsageError(f"{name} 범위 위반: {value} ({low}~{high})", code="RJ-E106")
        return value

    def _step_from(self, conn, row) -> Step | None:
        if row is None:
            return None
        intent = self.store.get_intent(conn, row["idempotency_key"])
        return Step.from_row(row, intent)

    def _intent(self, conn, key: str):
        return self.store.get_intent(conn, key)

    # ------------------------------------------------------------------
    # init
    # ------------------------------------------------------------------
    def init(self) -> InitInfo:
        self._reset()
        created, version, chain_len = self.store.init_schema()
        return InitInfo(db=str(self.path),
                        anchor=str(self.store.anchor.path) if self.store.anchor else None,
                        created=created, schema_version=version, chain_len=chain_len)

    # ------------------------------------------------------------------
    # start
    # ------------------------------------------------------------------
    def start_run(self, run_id: str, *, title: str | None = None,
                  planned_steps: Sequence[str] = (),
                  meta: Mapping[str, Any] | None = None,
                  actor: str | None = None) -> StartInfo:
        self._reset()
        self._check_id(run_id, "run_id")
        planned = list(planned_steps)
        if len(planned) > MAX_PLAN_STEPS:
            raise UsageError(f"계획 단계는 {MAX_PLAN_STEPS}개 이하", code="RJ-E102")
        if len(set(planned)) != len(planned):
            raise UsageError("계획에 중복된 step_id", code="RJ-E102")
        for step_id in planned:
            self._check_id(step_id, "step_id")
        meta_json = None
        if meta is not None:
            meta_json = size_guard(canonical_json(dict(meta)), MAX_META_BYTES)
        now = self._now()

        def body(conn):
            for code in self.store.touch_clock(conn, now):
                self._note(code)
            row = self.store.get_run(conn, run_id)
            if row is None:
                conn.execute(
                    "INSERT INTO runs(run_id, title, state, plan_steps, meta_json,"
                    " created_by, created_at, updated_at, closed_at)"
                    " VALUES(?,?, 'ACTIVE', ?,?,?,?,?,NULL)",
                    (run_id, title, canonical_json(planned) if planned else None,
                     meta_json, actor, now, now))
                self.store.append_event(conn, ts=now, run_id=run_id, kind="run_created",
                                        to_state="ACTIVE", actor=actor,
                                        detail={"plan_steps": planned, "title": title})
                return StartInfo(run_id=run_id, state="ACTIVE", resumed=False,
                                 created=True, plan_steps=planned)
            state = row["state"]
            existing = json.loads(row["plan_steps"]) if row["plan_steps"] else []
            if state in TERMINAL_RUN_STATES:
                live = [s for s in self.store.current_steps(conn, run_id)
                        if s["state"] not in TERMINAL_STEP_STATES]
                plan_now = json.loads(row["plan_steps"]) if row["plan_steps"] else []
                present = {s["step_id"] for s in self.store.current_steps(conn, run_id)}
                missing = [p for p in plan_now if p not in present]
                if not live and not missing:
                    raise AlreadyDone(
                        f"run '{run_id}' 은 이미 종료됐다({state}) — 새 작업은 새 run_id로 start",
                        details=["run_finished"])
                self._reopen_run(conn, row, now, actor, "start_on_reopened_run")
                state = "ACTIVE"
            warnings: list[str] = []
            plan_out = list(planned)
            if planned and existing and planned != existing:
                warnings.append("W004")
                self._note("W004")
                self.store.append_event(conn, ts=now, run_id=run_id, kind="note",
                                        actor=actor,
                                        detail={"warning": "W004", "requested": planned,
                                                "kept": existing})
            elif planned and not existing:
                conn.execute("UPDATE runs SET plan_steps=?, updated_at=? WHERE run_id=?",
                             (canonical_json(planned), now, run_id))
                existing = planned
            if not planned and existing:
                plan_out = existing
            return StartInfo(run_id=run_id, state=state, resumed=True, created=False,
                             plan_steps=plan_out, warnings=warnings)

        return self._tx(body)

    # ------------------------------------------------------------------
    # claim (the gate)
    # ------------------------------------------------------------------
    def claim_step(self, run_id: str, step_id: str, *, key: str,
                   owner: str | None = None, ttl_s: float = 120.0,
                   pure: bool = False, no_intent: bool = False,
                   max_attempts: int = 2, max_step_s: float | None = None,
                   unattended: bool = False, approval_ttl_s: float = 900.0,
                   approval_reason: str | None = None,
                   reset_approval: bool = False) -> StepOutcome:
        self._reset()
        self._check_id(run_id, "run_id")
        self._check_id(step_id, "step_id")
        key = self._check_key(key)
        ttl_s = self._check_ttl(ttl_s)
        if max_attempts < 1 or max_attempts > 20:
            raise UsageError("max_attempts 는 1~20", code="RJ-E107")
        if max_step_s is not None:
            max_step_s = self._check_ttl(max_step_s, 0.1, 86400.0, name="max-step")
        approval_ttl_s = self._check_ttl(approval_ttl_s, 1.0, 604800.0)
        if pure and no_intent:
            # not a conflict: --pure already means "no side effect"
            pass
        token_owner = owner or "journal"
        now = self._now()

        def body(conn):
            for code in self.store.touch_clock(conn, now):
                self._note(code)
            run = self.store.get_run(conn, run_id)
            if run is None:
                raise NotFound(f"run '{run_id}' 이 없다", details=["run_not_found"])
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                if run["state"] in TERMINAL_RUN_STATES:
                    plan = json.loads(run["plan_steps"]) if run["plan_steps"] else []
                    if step_id in plan:
                        # a planned step that never started is still owed (M-5)
                        self._reopen_run(conn, run, now, token_owner,
                                         "planned_step_resume")
                        run = self.store.get_run(conn, run_id)
                    else:
                        raise AlreadyDone(
                            f"run '{run_id}' 은 종료됐다({run['state']}) — 새 단계를 붙이지 않는다",
                            details=["run_finished"])
                planned = 0
                plan = json.loads(run["plan_steps"]) if run["plan_steps"] else []
                if plan and step_id in plan:
                    planned = 1
                elif plan:
                    self._note("W003")
                conn.execute(
                    "INSERT INTO steps(run_id, step_id, generation, state, idempotency_key,"
                    " attempt, max_attempts, pure, intent_free, planned, created_at, updated_at)"
                    " VALUES(?,?,1,'PENDING',?,1,?,?,?,?,?,?)",
                    (run_id, step_id, key, int(max_attempts), 1 if pure else 0,
                     1 if no_intent else 0, planned, now, now))
                self.store.append_event(conn, ts=now, run_id=run_id, step_id=step_id,
                                        generation=1, kind="step_created",
                                        to_state="PENDING", actor=token_owner,
                                        detail={"key": key, "pure": bool(pure),
                                                "intent_free": bool(no_intent),
                                                "planned": bool(planned)})
                if plan and not planned:
                    self.store.append_event(conn, ts=now, run_id=run_id, step_id=step_id,
                                            generation=1, kind="note", actor=token_owner,
                                            detail={"warning": "W003", "step_id": step_id})
                row = self.store.current_step(conn, run_id, step_id)

            for _ in range(4):
                row = self.store.current_step(conn, run_id, step_id)
                if row is None:  # pragma: no cover - defensive
                    raise InternalError("단계 행이 사라졌다")
                if run["state"] in TERMINAL_RUN_STATES and row["state"] not in TERMINAL_STEP_STATES:
                    # M-5: the run is not really closed
                    self._reopen_run(conn, run, now, token_owner, "live_generation")
                    run = self.store.get_run(conn, run_id)
                state = row["state"]
                intent = self._intent(conn, row["idempotency_key"])
                intent_state = intent["state"] if intent else None

                if state == "PENDING":
                    if key != row["idempotency_key"]:
                        self.store.append_event(
                            conn, ts=now, run_id=run_id, step_id=step_id,
                            generation=int(row["generation"]), kind="key_mismatch",
                            from_state=state, to_state=state, actor=token_owner,
                            detail={"key": key, "expected": row["idempotency_key"]})
                        return Pending(KeyMismatch(
                            "같은 step에 다른 멱등 키 — 입력이 바뀌면 새 step_id를 쓴다"))
                    if intent_state == "CONFIRMED":
                        return self._dead_letter_pending(conn, row, now, token_owner)
                    if intent_state == "INTENT":
                        return StepOutcome(
                            outcome="needs_resolution", exit_code=14,
                            step=self._step_from(conn, row),
                            reason="intent reserved, outcome unknown "
                                   "(recover --effect none|applied)")
                    if int(row["attempt"]) > int(row["max_attempts"]):
                        self.store.cas_step(
                            conn, run_id=run_id, step_id=step_id,
                            generation=int(row["generation"]), expect_state="PENDING",
                            sets={"state": "DEAD_LETTER",
                                  "error_code": "retry_exhausted",
                                  "error_kind": "retry_exhausted",
                                  "finished_at": now, "updated_at": now})
                        self.store.append_event(
                            conn, ts=now, run_id=run_id, step_id=step_id,
                            generation=int(row["generation"]), kind="step_failed",
                            from_state="PENDING", to_state="DEAD_LETTER",
                            actor=token_owner, detail={"reason": "retry_exhausted"})
                        return StepOutcome(
                            outcome="failed", exit_code=14,
                            step=self._step_from(
                                conn, self.store.current_step(conn, run_id, step_id)),
                            reason="retry_exhausted")
                    if (unattended and not int(row["pure"])
                            and row["approval_state"] != "APPROVED"):
                        return self._route_unattended(conn, row, now, token_owner,
                                                      approval_ttl_s, approval_reason)
                    token = secrets.token_hex(16)
                    lease_expires = now + ttl_s
                    hard = None if max_step_s is None else now + max_step_s
                    rc = self.store.cas_step(
                        conn, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), expect_state="PENDING",
                        forbid_intent_states=("INTENT", "CONFIRMED"),
                        now=now,
                        sets={"state": "RUNNING", "owner": token_owner,
                              "lease_token": token, "lease_ttl": ttl_s,
                              "lease_expires_at": lease_expires,
                              "hard_deadline": hard, "last_heartbeat_at": now,
                              "heartbeat_count": 0, "may_have_run": 0,
                              "started_at": row["started_at"] or now,
                              "updated_at": now})
                    if not rc:
                        continue
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="step_claimed",
                        from_state="PENDING", to_state="RUNNING", actor=token_owner,
                        detail={"owner": token_owner, "ttl": ttl_s})
                    fresh = self.store.current_step(conn, run_id, step_id)
                    step = self._step_from(conn, fresh)
                    return StepOutcome(
                        outcome="claimed", exit_code=0, step=step,
                        lease=Lease(run_id=run_id, step_id=step_id,
                                    generation=step.generation, token=token,
                                    state="RUNNING", attempt=step.attempt,
                                    max_attempts=step.max_attempts, owner=token_owner,
                                    lease_expires_at=lease_expires, pure=step.pure,
                                    effect=step.effect(now)))

                elif state == "RUNNING":
                    if row["lease_expires_at"] and float(row["lease_expires_at"]) > now:
                        return StepOutcome(outcome="fenced", exit_code=13,
                                           step=self._step_from(conn, row),
                                           reason="lease held")
                    self._expire_lease(conn, row, now, token_owner, "claim")
                    continue

                elif state == "WAITING_APPROVAL":
                    deadline = row["approval_deadline"]
                    if deadline is not None and float(deadline) > now:
                        return StepOutcome(outcome="waiting", exit_code=11,
                                           step=self._step_from(conn, row),
                                           reason="approval pending")
                    self._expire_approval(conn, row, now, token_owner, late=False)
                    continue

                elif state == "COMPLETED":
                    if key == row["idempotency_key"]:
                        return StepOutcome(outcome="skip", exit_code=10,
                                           step=self._step_from(conn, row),
                                           reason="already COMPLETED (key matched)")
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="key_mismatch",
                        from_state=state, to_state=state, actor=token_owner,
                        detail={"key": key, "expected": row["idempotency_key"]})
                    return Pending(KeyMismatch(
                        "완료된 단계에 다른 입력 키 — 새 step_id를 쓴다"))

                else:  # FAILED / TIMED_OUT / CANCELED / DEAD_LETTER
                    step = self._step_from(conn, row)
                    if state == "DEAD_LETTER":
                        return StepOutcome(outcome="needs_resolution", exit_code=14,
                                           step=step, reason="dead letter — see inspect")
                    if state == "CANCELED":
                        return StepOutcome(outcome="not_approved", exit_code=12,
                                           step=step, reason="canceled/denied")
                    effect = step.effect(now) if step else derive_effect(
                        state=state, pure=False, intent_free=False, may_have_run=False,
                        intent_state=intent_state, lease_valid=False)
                    if effect == "UNCERTAIN":
                        return StepOutcome(outcome="needs_resolution", exit_code=14,
                                           step=step,
                                           reason="outcome unknown (intent not confirmed)")
                    if effect == "APPLIED":
                        return StepOutcome(outcome="needs_resolution", exit_code=14,
                                           step=step,
                                           reason="effect applied but step not completed "
                                                  "(recover --effect applied)")
                    if state == "FAILED":
                        if key != row["idempotency_key"] and effect == "NONE":
                            if not self.store.insert_generation(
                                    conn, prev=row, key=key, now=now,
                                    reset_approval=reset_approval,
                                    max_attempts=max(int(row["max_attempts"]),
                                                     int(row["attempt"]) + 1)):
                                return StepOutcome(outcome="fenced", exit_code=13,
                                                   step=step)
                            self.store.append_event(
                                conn, ts=now, run_id=run_id, step_id=step_id,
                                generation=int(row["generation"]) + 1,
                                kind="step_requeued", to_state="PENDING",
                                actor=token_owner,
                                detail={"reason": "key_changed", "key": key,
                                        "key_changed_at": now})
                            self.store.append_event(
                                conn, ts=now, run_id=run_id, step_id=step_id,
                                generation=int(row["generation"]), kind="key_mismatch",
                                from_state=state, to_state=state, actor=token_owner,
                                detail={"key": key, "expected": row["idempotency_key"]})
                            continue
                        return StepOutcome(outcome="failed", exit_code=2, step=step,
                                           reason="step FAILED")
                    if state == "TIMED_OUT":
                        if effect == "NONE" and key != row["idempotency_key"]:
                            # PLAN §6.3: a changed input key on TIMED_OUT makes a
                            # new generation *with the new key* (key_changed_at +
                            # key_mismatch), not a stray generation under the old key.
                            if not self.store.insert_generation(
                                    conn, prev=row, key=key, now=now,
                                    reset_approval=reset_approval,
                                    max_attempts=max(int(row["max_attempts"]),
                                                     int(row["attempt"]) + 1)):
                                return StepOutcome(outcome="fenced", exit_code=13,
                                                   step=step)
                            self.store.append_event(
                                conn, ts=now, run_id=run_id, step_id=step_id,
                                generation=int(row["generation"]) + 1,
                                kind="step_requeued", to_state="PENDING",
                                actor=token_owner,
                                detail={"reason": "key_changed", "key": key,
                                        "key_changed_at": now})
                            self.store.append_event(
                                conn, ts=now, run_id=run_id, step_id=step_id,
                                generation=int(row["generation"]), kind="key_mismatch",
                                from_state=state, to_state=state, actor=token_owner,
                                detail={"key": key, "expected": row["idempotency_key"]})
                            continue
                        if (effect == "NONE"
                                and int(row["attempt"]) < int(row["max_attempts"])):
                            if not self.store.insert_generation(
                                    conn, prev=row, now=now,
                                    reset_approval=reset_approval):
                                return StepOutcome(outcome="fenced", exit_code=13,
                                                   step=step)
                            self.store.append_event(
                                conn, ts=now, run_id=run_id, step_id=step_id,
                                generation=int(row["generation"]) + 1,
                                kind="step_requeued", to_state="PENDING",
                                actor=token_owner,
                                detail={"reason": "safe_retry",
                                        "attempt": int(row["attempt"]) + 1})
                            continue
                        if effect == "NONE":
                            if self.store.insert_generation(
                                    conn, prev=row, state="DEAD_LETTER", now=now,
                                    reset_approval=reset_approval,
                                    error_code="retry_exhausted",
                                    error_kind="retry_exhausted"):
                                self.store.append_event(
                                    conn, ts=now, run_id=run_id, step_id=step_id,
                                    generation=int(row["generation"]) + 1,
                                    kind="step_failed", to_state="DEAD_LETTER",
                                    actor=token_owner,
                                    detail={"reason": "retry_exhausted"})
                                return StepOutcome(
                                    outcome="failed", exit_code=14,
                                    step=self._step_from(
                                        conn,
                                        self.store.current_step(conn, run_id, step_id)),
                                    reason="attempts exhausted")
                        return StepOutcome(outcome="failed", exit_code=14, step=step,
                                           reason="attempts exhausted")
            raise InternalError("step 판정이 수렴하지 않았다")

        return self._tx(body)

    def _dead_letter_pending(self, conn, row, now: float, actor: str) -> StepOutcome:
        """S5b / M-2: PENDING with a CONFIRMED intent must never be claimed."""
        self.store.cas_step(conn, run_id=row["run_id"], step_id=row["step_id"],
                            generation=int(row["generation"]), expect_state="PENDING",
                            sets={"state": "DEAD_LETTER",
                                  "error_code": "effect_applied_unrecorded",
                                  "error_kind": "policy",
                                  "may_have_run": 1,
                                  "finished_at": now, "updated_at": now})
        self.store.append_event(
            conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), kind="step_failed", from_state="PENDING",
            to_state="DEAD_LETTER", actor=actor,
            detail={"reason": "effect_applied_unrecorded"})
        step = self._step_from(
            conn, self.store.current_step(conn, row["run_id"], row["step_id"]))
        return StepOutcome(outcome="needs_resolution", exit_code=14, step=step,
                           reason="effect already applied — "
                                  "recover --effect applied --ref ...")

    def _route_unattended(self, conn, row, now: float, actor: str,
                          ttl_s: float, reason: str | None) -> StepOutcome:
        digest = digest_of({"step_id": row["step_id"],
                            "key": row["idempotency_key"]})
        rc = self.store.cas_step(
            conn, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), expect_state="PENDING",
            sets={"state": "WAITING_APPROVAL", "approval_state": "PENDING",
                  "approval_reason": reason or "unattended: effectful step requires approval",
                  "approval_digest": digest, "approval_requested_at": now,
                  "approval_deadline": now + ttl_s, "approval_on_expire": "escalate",
                  "updated_at": now})
        if not rc:
            return StepOutcome(outcome="fenced", exit_code=13)
        self.store.append_event(
            conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), kind="approval_requested",
            from_state="PENDING", to_state="WAITING_APPROVAL", actor=actor,
            detail={"reason": reason or "unattended", "digest": digest, "ttl": ttl_s})
        self._recompute_run(conn, row["run_id"], now, actor, "approval_requested")
        return StepOutcome(outcome="waiting", exit_code=11,
                           step=self._step_from(
                               conn, self.store.current_step(conn, row["run_id"],
                                                             row["step_id"])))

    def _expire_lease(self, conn, row, now: float, actor: str, source: str) -> bool:
        intent = self._intent(conn, row["idempotency_key"])
        intent_state = intent["state"] if intent else None
        may = 0
        if intent_state in ("INTENT", "CONFIRMED"):
            may = 1
        elif not int(row["pure"]) and not int(row["intent_free"]):
            may = 1      # M-1: a pure=0 generation with no reservation is UNKNOWN
        rc = self.store.cas_step(
            conn, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), expect_state="RUNNING",
            require_lease_expired=True, now=now,
            sets={"state": "TIMED_OUT", "owner": None, "lease_token": None,
                  "lease_expires_at": None, "finished_at": now,
                  "error_code": "lease_expired", "error_kind": "timeout",
                  "may_have_run": may, "updated_at": now})
        if rc:
            self.store.append_event(
                conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                generation=int(row["generation"]), kind="step_timed_out",
                from_state="RUNNING", to_state="TIMED_OUT", actor=actor,
                detail={"source": source, "may_have_run": bool(may),
                        "intent_state": intent_state})
        return bool(rc)

    def _force_timeout(self, conn, row, now: float, actor: str) -> bool:
        """``recover --force-expire-running``: ignore a live lease (UNSAFE)."""
        intent = self._intent(conn, row["idempotency_key"])
        intent_state = intent["state"] if intent else None
        may = 1 if (intent_state in ("INTENT", "CONFIRMED")
                    or (not int(row["pure"]) and not int(row["intent_free"]))) else 0
        rc = self.store.cas_step(
            conn, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), expect_state="RUNNING", now=now,
            sets={"state": "TIMED_OUT", "owner": None, "lease_token": None,
                  "lease_expires_at": None, "finished_at": now,
                  "error_code": "force_expired", "error_kind": "timeout",
                  "may_have_run": may, "updated_at": now})
        if rc:
            self.store.append_event(
                conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                generation=int(row["generation"]), kind="recover_force_expire",
                from_state="RUNNING", to_state="TIMED_OUT", actor=actor,
                detail={"warning": "UNSAFE", "may_have_run": bool(may)})
            self.store.append_event(
                conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                generation=int(row["generation"]), kind="step_timed_out",
                from_state="RUNNING", to_state="TIMED_OUT", actor=actor,
                detail={"source": "force_expire", "may_have_run": bool(may)})
        return bool(rc)

    def _expire_approval(self, conn, row, now: float, actor: str, *, late: bool) -> None:
        target = "CANCELED" if row["approval_on_expire"] == "deny" else "DEAD_LETTER"
        rc = self.store.cas_step(
            conn, run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), expect_state="WAITING_APPROVAL",
            require_deadline_before=now, now=now,
            sets={"state": target, "approval_state": "EXPIRED",
                  "error_code": "approval_expired", "error_kind": "approval",
                  "finished_at": now, "updated_at": now})
        if rc:
            self.store.append_event(
                conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                generation=int(row["generation"]), kind="approval_expired",
                from_state="WAITING_APPROVAL", to_state=target, actor=actor,
                detail={"on_expire": row["approval_on_expire"]})
            if late:
                self.store.append_event(
                    conn, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                    generation=int(row["generation"]), kind="late_approval_rejected",
                    from_state="WAITING_APPROVAL", to_state=target, actor=actor,
                    detail={"decision": "late", "deadline": row["approval_deadline"]})
            # F4: an expired approval closes the generation, so the run may be closed too.
            self._recompute_run(conn, row["run_id"], now, actor, "approval_expired")
        return bool(rc)

    # ------------------------------------------------------------------
    # intent
    # ------------------------------------------------------------------
    def reserve_intent(self, run_id: str, step_id: str, *, token: str,
                       external_key: str | None = None,
                       payload_digest: str | None = None) -> Intent:
        self._reset()
        token = self._check_token(token)
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] != "RUNNING" or row["lease_token"] != token:
                raise Fenced("이 세대를 실행 중인 워커가 아니다(토큰·상태 불일치)")
            if int(row["pure"]):
                raise UsageError("pure 단계는 부작용 예약이 필요 없다", code="RJ-E311")
            key = row["idempotency_key"]
            ek = external_key or key
            intent = self._intent(conn, key)
            if intent is None:
                conn.execute(
                    "INSERT INTO intents(idempotency_key, run_id, step_id, generation,"
                    " external_key, payload_digest, state, revision, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?, 'INTENT', 1, ?,?)",
                    (key, run_id, step_id, int(row["generation"]), ek, payload_digest,
                     now, now))
                self.store.append_event(
                    conn, ts=now, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]), kind="intent_reserved",
                    from_state=row["state"], to_state=row["state"], actor=row["owner"],
                    detail={"key": key, "external_key": ek, "revision": 1})
                intent = self._intent(conn, key)
                return Intent(idempotency_key=key, run_id=run_id, step_id=step_id,
                              generation=int(row["generation"]), external_key=ek,
                              state="INTENT", payload_digest=payload_digest, revision=1)
            if intent["run_id"] != run_id or intent["step_id"] != step_id:
                raise UsageError(
                    f"멱등 키 '{key}' 는 다른 단계"
                    f"({intent['run_id']}/{intent['step_id']})가 쓰고 있다",
                    code="RJ-E313")
            if intent["state"] == "INTENT":
                if (int(intent["generation"]) == int(row["generation"])
                        and intent["external_key"] == ek):
                    return Intent(idempotency_key=key, run_id=run_id, step_id=step_id,
                                  generation=int(row["generation"]), external_key=ek,
                                  state="INTENT", payload_digest=intent["payload_digest"],
                                  revision=int(intent["revision"]))
                raise NeedsResolution("이 키로 이미 예약된 세대가 있다 — 결과를 먼저 확정해야 한다")
            if intent["state"] == "CONFIRMED":
                raise NeedsResolution("이 키의 효과는 이미 적용됐다 — recover --effect applied")
            conn.execute(
                "UPDATE intents SET state='INTENT', revision=revision+1, generation=?,"
                " external_key=?, payload_digest=?, updated_at=?, confirmed_at=NULL,"
                " result_ref=NULL, resolved_at=NULL, resolved_by=NULL, note=NULL"
                " WHERE idempotency_key=?", 
                (int(row["generation"]), ek, payload_digest, now, key))
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), kind="intent_reserved",
                from_state=row["state"], to_state=row["state"], actor=row["owner"],
                detail={"key": key, "external_key": ek,
                        "revision": int(intent["revision"]) + 1})
            fresh = self._intent(conn, key)
            return Intent(idempotency_key=key, run_id=run_id, step_id=step_id,
                          generation=int(row["generation"]), external_key=ek,
                          state="INTENT", payload_digest=payload_digest,
                          revision=int(fresh["revision"]))

        return self._tx(body)

    # ------------------------------------------------------------------
    # heartbeat
    # ------------------------------------------------------------------
    def heartbeat(self, run_id: str, step_id: str, *, token: str,
                  extend_s: float | None = None) -> LeaseState:
        self._reset()
        token = self._check_token(token)
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            extend = float(extend_s) if extend_s is not None else float(row["lease_ttl"] or 120.0)
            # A heartbeat could ask for 1e9 seconds and lock the step for 31
            # years, out of every sweep's reach (audit R-1). The lease can never
            # reach further than MAX_LEASE_SECONDS from now.
            extend = self._check_ttl(extend, 1.0, MAX_LEASE_SECONDS, name="--extend")
            rc = self.store.cas_step(
                conn, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), expect_state="RUNNING",
                expect_token=token, require_lease_alive=True, now=now,
                sets={"lease_expires_at": _min_lease(now, extend, row["hard_deadline"]),
                      "last_heartbeat_at": now,
                      "heartbeat_count": int(row["heartbeat_count"]) + 1,
                      "updated_at": now})
            if not rc:
                try:
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="heartbeat_rejected",
                        from_state=row["state"], to_state=row["state"],
                        actor=row["owner"], detail={"token_match": row["lease_token"] == token,
                                                    "reason": "expired_or_fenced"})
                except RunJournalError:  # pragma: no cover
                    pass
                return Pending(Fenced("하트비트 거부 — 만료·펜싱·상태 불일치"))
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), kind="heartbeat",
                from_state="RUNNING", to_state="RUNNING", actor=row["owner"],
                detail={"extend": extend, "count": int(row["heartbeat_count"]) + 1})
            fresh = self.store.current_step(conn, run_id, step_id)
            expires = float(fresh["lease_expires_at"]) if fresh["lease_expires_at"] else None
            remaining = max(0.0, (expires - now)) if expires is not None else 0.0
            return LeaseState(run_id=run_id, step_id=step_id,
                              generation=int(fresh["generation"]),
                              lease_expires_at=expires, remaining_s=remaining,
                              heartbeat_count=int(fresh["heartbeat_count"]),
                              hard_deadline=fresh["hard_deadline"])

        return self._tx(body, anchor=True, heartbeat=True)

    # ------------------------------------------------------------------
    # approvals
    # ------------------------------------------------------------------
    def request_approval(self, run_id: str, step_id: str, *, token: str,
                         reason: str, ttl_s: float = 900.0, request: Any = None,
                         on_expire: str = "escalate",
                         actor: str | None = None) -> ApprovalInfo:
        self._reset()
        token = self._check_token(token)
        if not reason:
            raise UsageError("--reason 이 필요하다", code="RJ-E110")
        if on_expire not in ("escalate", "deny"):
            raise UsageError("--on-expire 는 escalate|deny", code="RJ-E106")
        ttl_s = self._check_ttl(ttl_s, 1.0, 604800.0)
        digest = digest_of(request) if request is not None else None
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] == "WAITING_APPROVAL":
                if digest is not None and row["approval_digest"] == digest:
                    return ApprovalInfo(run_id, step_id, int(row["generation"]),
                                        row["approval_state"],
                                        float(row["approval_deadline"]),
                                        row["approval_digest"], row["approval_reason"],
                                        row["approval_on_expire"])
                raise Fenced("이미 다른 내용으로 승인 대기 중이다")
            if row["state"] != "RUNNING" or row["lease_token"] != token:
                if row["state"] == "RUNNING" and row["approval_state"] == "APPROVED":
                    return ApprovalInfo(run_id, step_id, int(row["generation"]),
                                        "APPROVED", 0.0, row["approval_digest"],
                                        row["approval_reason"], row["approval_on_expire"],
                                        already_approved=True)
                raise Fenced("이 세대를 실행 중인 워커가 아니다(토큰·상태 불일치)")
            if row["approval_state"] == "APPROVED":
                return ApprovalInfo(run_id, step_id, int(row["generation"]), "APPROVED",
                                    0.0, row["approval_digest"], row["approval_reason"],
                                    row["approval_on_expire"], already_approved=True)
            deadline = now + ttl_s
            rc = self.store.cas_step(
                conn, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), expect_state="RUNNING",
                expect_token=token, now=now,
                sets={"state": "WAITING_APPROVAL", "approval_state": "PENDING",
                      "approval_reason": reason, "approval_digest": digest,
                      "approval_requested_at": now, "approval_deadline": deadline,
                      "approval_on_expire": on_expire, "approval_decided_at": None,
                      "approval_actor": None, "approval_note": None,
                      "owner": None, "lease_token": None, "lease_expires_at": None,
                      "updated_at": now})
            if not rc:
                raise Fenced("승인 요청 실패(펜싱)")
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), kind="approval_requested",
                from_state="RUNNING", to_state="WAITING_APPROVAL", actor=actor,
                detail={"reason": reason, "digest": digest, "ttl": ttl_s,
                        "on_expire": on_expire})
            self._recompute_run(conn, run_id, now, actor, "approval_requested")
            return ApprovalInfo(run_id, step_id, int(row["generation"]), "PENDING",
                                deadline, digest, reason, on_expire)

        return self._tx(body)

    def approve(self, run_id: str, step_id: str, *, actor: str,
                digest: str | None = None, note: str | None = None) -> Decision:
        self._reset()
        if not actor:
            raise UsageError("--by 가 필요하다", code="RJ-E110")
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] == "WAITING_APPROVAL":
                if row["approval_digest"] is not None and digest is None:
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="digest_mismatch",
                        from_state=row["state"], to_state=row["state"], actor=actor,
                        detail={"reason": "digest_required",
                                "approval_digest": row["approval_digest"]})
                    return Pending(DigestMismatch(
                        "요청 본문이 있는 승인은 --digest 가 필수다(승인자는 본문에 결속된다)"))
                rc = self.store.cas_step(
                    conn, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]), expect_state="WAITING_APPROVAL",
                    require_deadline_after=now, require_digest=digest, now=now,
                    sets={"state": "PENDING", "approval_state": "APPROVED",
                          "approval_decided_at": now, "approval_actor": actor,
                          "approval_note": note, "updated_at": now})
                if rc:
                    if digest is None:
                        self._note("W005")
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="approval_granted",
                        from_state="WAITING_APPROVAL", to_state="PENDING", actor=actor,
                        detail={"digest": digest, "digest_checked": digest is not None,
                                "note": note})
                    self._recompute_run(conn, run_id, now, actor, "approval_granted")
                    return Decision(run_id, step_id, int(row["generation"]), "PENDING",
                                    "APPROVED", actor, digest, row["approval_deadline"])
                # expired?
                if self._expire_approval(conn, row, now, actor, late=True):
                    return Pending(NotApproved("승인 만료 — 늦은 승인은 기록만 하고 거절한다",
                                               details=["late_approval_rejected"]))
                fresh = self.store.current_step(conn, run_id, step_id)
                if fresh is not None and fresh["state"] == "WAITING_APPROVAL":
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(fresh["generation"]), kind="digest_mismatch",
                        from_state=fresh["state"], to_state=fresh["state"], actor=actor,
                        detail={"digest": digest,
                                "approval_digest": fresh["approval_digest"]})
                    return Pending(DigestMismatch(
                        "승인 digest 불일치 — 요청 내용을 다시 확인한다"))
                if fresh is not None and fresh["approval_state"] == "APPROVED":
                    raise DuplicateDecision("이미 승인됐다")
                raise Fenced("승인할 수 없는 상태다")
            if row["approval_state"] == "APPROVED":
                raise DuplicateDecision("이미 승인됐다")
            if row["state"] in ("DEAD_LETTER", "CANCELED") and row["approval_state"] == "EXPIRED":
                self.store.append_event(
                    conn, ts=now, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]), kind="late_approval_rejected",
                    from_state=row["state"], to_state=row["state"], actor=actor,
                    detail={"decision": "late", "state": row["state"]})
                return Pending(NotApproved("승인 만료 — 늦은 승인은 거절한다",
                                           details=["late_approval_rejected"]))
            raise Fenced("승인 대기 상태가 아니다")

        return self._tx(body)

    def deny(self, run_id: str, step_id: str, *, actor: str, reason: str) -> Decision:
        self._reset()
        if not actor:
            raise UsageError("--by 가 필요하다", code="RJ-E110")
        if not reason:
            raise UsageError("--reason 이 필요하다", code="RJ-E110")
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] == "WAITING_APPROVAL":
                rc = self.store.cas_step(
                    conn, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]), expect_state="WAITING_APPROVAL",
                    require_deadline_after=now, now=now,
                    sets={"state": "CANCELED", "approval_state": "DENIED",
                          "approval_decided_at": now, "approval_actor": actor,
                          "approval_note": reason, "error_code": "approval_denied",
                          "error_kind": "approval", "finished_at": now, "updated_at": now})
                if rc:
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="approval_denied",
                        from_state="WAITING_APPROVAL", to_state="CANCELED", actor=actor,
                        detail={"reason": reason})
                    self._recompute_run(conn, run_id, now, actor, "approval_denied")
                    return Decision(run_id, step_id, int(row["generation"]), "CANCELED",
                                    "DENIED", actor, None, row["approval_deadline"])
                if self._expire_approval(conn, row, now, actor, late=True):
                    return Pending(NotApproved("승인 만료 — 거절 기록만 남긴다",
                                               details=["late_approval_rejected"]))
                fresh = self.store.current_step(conn, run_id, step_id)
                if fresh is not None and fresh["approval_state"] in rest_decided:
                    raise DuplicateDecision("이미 결정됐다")
                raise Fenced("거절할 수 없는 상태다")
            if row["approval_state"] in rest_decided:
                raise DuplicateDecision("이미 결정됐다")
            raise Fenced("승인 대기 상태가 아니다")

        return self._tx(body)

    # ------------------------------------------------------------------
    # complete / fail
    # ------------------------------------------------------------------
    def complete(self, run_id: str, step_id: str, *, token: str,
                 result: Any = None, effect: str | None = None,
                 ref: str | None = None, no_intent: bool = False) -> Step:
        self._reset()
        token = self._check_token(token)
        result_json, result_hash = normalize_result(result)
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] == "COMPLETED":
                raise AlreadyDone("이미 완료된 세대다", details=["already_completed"])
            if row["state"] != "RUNNING" or row["lease_token"] != token:
                try:
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="late_result_rejected",
                        from_state=row["state"], to_state=row["state"], actor=row["owner"],
                        detail={"reason": "fenced", "token_match": row["lease_token"] == token})
                except RunJournalError:  # pragma: no cover
                    pass
                return Pending(Fenced("완료 거부 — 워치독이 먼저 전이했거나 토큰이 다르다"))
            pure = bool(int(row["pure"]))
            eff = (effect or ("none" if pure else "applied")).lower()
            if eff not in ("none", "applied"):
                raise UsageError("--effect 는 none|applied", code="RJ-E106")
            if eff == "applied" and pure:
                self._note("W013")
                eff = "none"
            key = row["idempotency_key"]
            intent = self._intent(conn, key)
            intent_state = intent["state"] if intent else None
            extra: dict[str, Any] = {}
            if eff == "applied":
                if intent is None:
                    if no_intent:
                        # "applied" and "no side effect was reserved" cannot both
                        # be true: intent_free is declared at `step --no-intent`
                        # before the run, not at completion (audit RJ-02).
                        raise UsageError(
                            "--effect applied 와 --no-intent 는 함께 쓸 수 없다 — "
                            "의도 없이 부작용을 확정하려면 step --no-intent 로 미리 선언하라",
                            code="RJ-E311")
                    if int(row["intent_free"]):
                        self._note("W017")
                    else:
                        raise UsageError(
                            "부작용 단계는 intent 예약 없이 --effect applied 로 확정할 수 없다"
                            "(또는 step --no-intent 로 미리 선언한다)", code="RJ-E311")
                elif intent_state == "INTENT":
                    conn.execute(
                        "UPDATE intents SET state='CONFIRMED', confirmed_at=?, result_ref=?,"
                        " updated_at=?, resolved_by=NULL WHERE idempotency_key=?",
                        (now, ref, now, key))
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="intent_confirmed",
                        from_state=row["state"], to_state=row["state"], actor=row["owner"],
                        detail={"key": key, "result_ref": ref})
                elif intent_state == "CONFIRMED":
                    self._note("W019")
                else:  # VOID
                    raise NeedsResolution(
                        "이 키의 예약은 무효화됐다 — 재실행은 recover --effect none 후 새 세대에서")
                if not pure and not ref:
                    self._note("W021")
            else:
                if intent is None and not pure:
                    extra["intent_free"] = 1
                if intent_state == "INTENT":
                    self._note("W018")
                    conn.execute(
                        "UPDATE intents SET state='VOID', resolved_at=?, resolved_by=?,"
                        " note=?, updated_at=? WHERE idempotency_key=?",
                        (now, row["owner"], "complete --effect none", now, key))
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="intent_voided",
                        from_state=row["state"], to_state=row["state"], actor=row["owner"],
                        detail={"key": key, "reason": "complete --effect none"})
            sets = {"state": "COMPLETED", "result_json": result_json,
                    "result_hash": result_hash, "result_ref": ref,
                    "finished_at": now, "owner": None, "lease_token": None,
                    "lease_expires_at": None, "updated_at": now}
            if extra.get("intent_free"):
                sets["intent_free"] = 1
            rc = self.store.cas_step(
                conn, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), expect_state="RUNNING",
                expect_token=token, now=now, sets=sets)
            if not rc:
                raise Fenced("완료 거부 — 상태가 바뀌었다")
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), kind="step_completed",
                from_state="RUNNING", to_state="COMPLETED", actor=row["owner"],
                detail={"effect": eff, "result_hash": result_hash, "ref": ref,
                        "intent_state": intent_state})
            self._recompute_run(conn, run_id, now, row["owner"], "step_completed")
            return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

        return self._tx(body)

    def fail(self, run_id: str, step_id: str, *, token: str, error: str = "",
             error_code: str | None = None, retryable: bool = False,
             effect: str | None = None, ref: str | None = None) -> Step:
        self._reset()
        token = self._check_token(token)
        if retryable and effect == "applied":
            raise UsageError(
                "--retryable 과 --effect applied 는 함께 쓸 수 없다"
                "(재시도 세대가 다시 발신한다)", code="RJ-E109")
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] in ("FAILED", "DEAD_LETTER"):
                self._note("W022")
                return self._step_from(conn, row)
            if row["state"] == "COMPLETED":
                raise Fenced("완료된 단계는 실패로 바꿀 수 없다")
            if row["state"] != "RUNNING" or row["lease_token"] != token:
                raise Fenced("실패 보고 거부 — 상태·토큰 불일치")
            pure = bool(int(row["pure"]))
            eff = (effect or ("none" if pure else "unknown")).lower()
            if eff not in ("none", "unknown", "applied"):
                raise UsageError("--effect 는 none|unknown|applied", code="RJ-E106")
            if retryable and eff == "applied":
                raise UsageError(
                    "--retryable 과 --effect applied 는 함께 쓸 수 없다(재시도 세대가 다시 발신한다)",
                    code="RJ-E109")
            key = row["idempotency_key"]
            intent = self._intent(conn, key)
            intent_state = intent["state"] if intent else None
            may = 0
            declared_none = 0
            if eff == "applied":
                if intent is None:
                    if not (int(row["intent_free"])):
                        raise UsageError(
                            "부작용 단계는 intent 예약 없이 --effect applied 로 실패를 확정할 수 없다",
                            code="RJ-E311")
                elif intent_state == "INTENT":
                    conn.execute(
                        "UPDATE intents SET state='CONFIRMED', confirmed_at=?, result_ref=?,"
                        " updated_at=? WHERE idempotency_key=?", (now, ref, now, key))
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="intent_confirmed",
                        from_state=row["state"], to_state=row["state"], actor=row["owner"],
                        detail={"key": key, "result_ref": ref, "via": "fail"})
                may = 1
            elif eff == "none":
                if intent is None and not pure:
                    declared_none = 1
                if intent_state == "INTENT":
                    conn.execute(
                        "UPDATE intents SET state='VOID', resolved_at=?, resolved_by=?,"
                        " note=?, updated_at=? WHERE idempotency_key=?",
                        (now, row["owner"], "fail --effect none", now, key))
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="intent_voided",
                        from_state=row["state"], to_state=row["state"], actor=row["owner"],
                        detail={"key": key, "reason": "fail --effect none"})
            else:  # unknown
                may = 1
            target = "FAILED"
            code_value = error_code or ("work" if eff == "none" else "unknown_effect")
            kind = "work"
            create_retry = False
            if retryable:
                if int(row["attempt"]) < int(row["max_attempts"]):
                    create_retry = True
                else:
                    target = "DEAD_LETTER"
                    kind = "retry_exhausted"
                    code_value = "retries_exhausted"
            if create_retry and intent_state in ("INTENT", "CONFIRMED"):
                # R-1: a reservation that is still open must not get a fresh
                # generation — that generation would send the effect again.
                create_retry = False
            rc = self.store.cas_step(
                conn, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), expect_state="RUNNING",
                expect_token=token, now=now,
                sets={"state": target, "error_code": code_value, "error_kind": kind,
                      "error_text": error or None, "may_have_run": may,
                      "finished_at": now, "owner": None, "lease_token": None,
                      "lease_expires_at": None, "updated_at": now,
                      "intent_free": declared_none or int(row["intent_free"])})
            if not rc:
                raise Fenced("실패 보고 거부 — 상태가 바뀌었다")
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]), kind="step_failed",
                from_state="RUNNING", to_state=target, actor=row["owner"],
                detail={"error_code": code_value, "effect": eff,
                        "may_have_run": bool(may), "error": error})
            if create_retry:
                if self.store.insert_generation(conn, prev=self._row_after(conn, row),
                                                now=now):
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]) + 1, kind="retry_scheduled",
                        to_state="PENDING", actor=row["owner"],
                        detail={"attempt": int(row["attempt"]) + 1})
                    self._reopen_run_if_closed(conn, run_id, now, row["owner"],
                                               "retry_scheduled")
            self._recompute_run(conn, run_id, now, row["owner"], "step_failed")
            return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

        return self._tx(body)

    def _row_after(self, conn, row):
        return self.store.get_generation(conn, row["run_id"], row["step_id"],
                                         int(row["generation"]))

    # ------------------------------------------------------------------
    # recover / sweeps
    # ------------------------------------------------------------------
    def resolve_effect(self, run_id: str, step_id: str, *, actor: str,
                       effect: str, ref: str | None = None, result: Any = None,
                       reason: str | None = None) -> Step:
        self._reset()
        if effect not in ("none", "applied"):
            raise UsageError("--effect 는 none|applied", code="RJ-E106")
        if not reason:
            raise UsageError("--reason 이 필요하다(사람 판정의 근거)", code="RJ-E110")
        if effect == "applied" and not ref:
            raise UsageError("--effect applied 에는 --ref 가 필요하다(적용 증거)",
                             code="RJ-E110")
        result_json, result_hash = normalize_result(result)
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            key = row["idempotency_key"]
            intent = self._intent(conn, key)
            intent_state = intent["state"] if intent else None
            if effect == "applied":
                if row["state"] == "COMPLETED" and intent_state == "CONFIRMED":
                    raise AlreadyDone("이미 적용으로 확정됐다")
                if row["state"] not in TERMINAL_STEP_STATES:
                    raise Fenced("단말 세대만 효과를 판정할 수 있다")
                if intent is not None and intent_state == "CONFIRMED":
                    pass
                elif intent is not None and intent_state == "INTENT":
                    conn.execute(
                        "UPDATE intents SET state='CONFIRMED', confirmed_at=?, result_ref=?,"
                        " updated_at=?, resolved_by=?, note=? WHERE idempotency_key=?",
                        (now, ref, now, actor, reason, key))
                    self.store.append_event(
                        conn, ts=now, run_id=run_id, step_id=step_id,
                        generation=int(row["generation"]), kind="intent_confirmed",
                        from_state=row["state"], to_state=row["state"], actor=actor,
                        detail={"key": key, "result_ref": ref, "reason": reason})
                else:
                    self._note("W019")
                    conn.execute(
                        "INSERT OR IGNORE INTO intents(idempotency_key, run_id, step_id,"
                        " generation, external_key, state, revision, created_at, updated_at,"
                        " confirmed_at, result_ref, resolved_at, resolved_by, note)"
                        " VALUES(?,?,?,?,?, 'CONFIRMED', 1, ?,?,?,?,?,?,?)",
                        (key, run_id, step_id, int(row["generation"]), key, now, now,
                         now, ref, now, actor, reason))
                ok = self.store.insert_generation(
                    conn, prev=row, state="COMPLETED", attempt_delta=0, now=now,
                    result_ref=ref, result_json=result_json, result_hash=result_hash)
                if not ok:
                    raise Fenced("새 세대를 만들지 못했다(동시 재개)")
                self.store.append_event(
                    conn, ts=now, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]) + 1, kind="effect_resolved",
                    from_state=row["state"], to_state="COMPLETED", actor=actor,
                    detail={"effect": "applied", "ref": ref, "reason": reason})
                self._recompute_run(conn, run_id, now, actor, "effect_resolved")
                return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

            # effect == none
            if intent_state == "CONFIRMED":
                raise NeedsResolution(
                    "이미 적용으로 확정된 효과는 무효화할 수 없다(외부에서 먼저 확인한다)")
            if intent_state == "INTENT":
                conn.execute(
                    "UPDATE intents SET state='VOID', revision=revision+1, resolved_at=?,"
                    " resolved_by=?, note=?, updated_at=? WHERE idempotency_key=?",
                    (now, actor, reason, now, key))
                self.store.append_event(
                    conn, ts=now, run_id=run_id, step_id=step_id,
                    generation=int(row["generation"]), kind="intent_voided",
                    from_state=row["state"], to_state=row["state"], actor=actor,
                    detail={"key": key, "reason": reason, "human_void": True})
            if row["state"] not in TERMINAL_STEP_STATES:
                # F2 (I3): only a terminal generation may be resolved; the
                # PENDING exception let a second live generation exist.
                raise Fenced("단말 세대만 효과를 판정할 수 있다")
            bumped = max(int(row["max_attempts"]), int(row["attempt"]) + 1)
            ok = self.store.insert_generation(conn, prev=row, now=now,
                                              max_attempts=bumped)
            if not ok:
                raise Fenced("새 세대를 만들지 못했다(동시 재개)")
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]) + 1, kind="step_requeued",
                to_state="PENDING", actor=actor,
                detail={"reason": reason, "effect": "none",
                        "max_attempts": bumped})
            self._reopen_run_if_closed(conn, run_id, now, actor, "effect_none")
            self._recompute_run(conn, run_id, now, actor, "effect_none")
            return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

        return self._tx(body)

    def requeue(self, run_id: str, step_id: str, *, actor: str, reason: str,
                max_attempts: int | None = None, reset_approval: bool = False) -> Step:
        self._reset()
        if not reason:
            raise UsageError("--reason 이 필요하다", code="RJ-E110")
        now = self._now()

        def body(conn):
            self.store.touch_clock(conn, now)
            row = self.store.current_step(conn, run_id, step_id)
            if row is None:
                raise NotFound(f"step '{step_id}' 이 없다", details=["step_not_found"])
            if row["state"] not in TERMINAL_STEP_STATES:
                raise Fenced("단말 세대만 재큐할 수 있다")
            intent = self._intent(conn, row["idempotency_key"])
            if intent is not None and intent["state"] == "INTENT":
                raise Fenced("의도가 남아 있다 — 먼저 recover --effect none|applied 로 판정한다")
            bumped = None
            if max_attempts is not None:
                if max_attempts < 1 or max_attempts > 20:
                    raise UsageError("max_attempts 는 1~20", code="RJ-E107")
                bumped = max(int(max_attempts), int(row["max_attempts"]))
            else:
                bumped = max(int(row["max_attempts"]), int(row["attempt"]) + 1)
            ok = self.store.insert_generation(
                conn, prev=row, now=now, max_attempts=bumped,
                reset_approval=reset_approval)
            if not ok:
                raise Fenced("새 세대를 만들지 못했다(동시 재개)")
            self.store.append_event(
                conn, ts=now, run_id=run_id, step_id=step_id,
                generation=int(row["generation"]) + 1, kind="step_requeued",
                to_state="PENDING", actor=actor,
                detail={"reason": reason, "max_attempts": bumped,
                        "reset_approval": bool(reset_approval)})
            self._reopen_run_if_closed(conn, run_id, now, actor, "requeue")
            self._recompute_run(conn, run_id, now, actor, "requeue")
            return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

        return self._tx(body)

    def force_expire_running(self, *, actor: str, reason: str,
                             scope: tuple[str, str] | None = None,
                             policy: str = "timeout") -> SweepReport:
        if not reason:
            raise UsageError("--force-expire-running 은 --reason 이 필요하다(위험한 조작)",
                             code="RJ-E110")
        report = self.sweep(policy=policy, scope=scope, actor=actor,
                            force=True, skip_on_clock_jump=False)
        return report

    def sweep(self, *, policy: str = "timeout", scope: tuple[str, str] | None = None,
              now: float | None = None, stuck_after_s: float | None = 300.0,
              enforce_stuck: bool = False, limit: int = 1000,
              actor: str | None = None, force: bool = False,
              skip_on_clock_jump: bool = True) -> SweepReport:
        self._reset()
        if policy not in ("timeout", "quarantine", "resume"):
            raise UsageError("--policy 는 timeout|quarantine|resume", code="RJ-E106")
        now = self._now() if now is None else float(now)
        report = SweepReport()
        conn = self.store.connect()

        sql = ("SELECT * FROM v_current_steps WHERE state='RUNNING'"
               " AND (lease_expires_at IS NULL OR lease_expires_at <= ?)")
        params: list[Any] = [now]
        if scope is not None:
            sql += " AND run_id=? AND step_id=?"
            params.extend(scope)
        if force:
            sql = ("SELECT * FROM v_current_steps WHERE state='RUNNING'")
            params = []
            if scope is not None:
                sql += " AND run_id=? AND step_id=?"
                params.extend(scope)
        total_sql = sql
        total_params = list(params)
        sql += " ORDER BY lease_expires_at LIMIT ?"
        params.append(int(limit))
        candidates = conn.execute(sql, params).fetchall()
        total_candidates = len(conn.execute(total_sql, total_params).fetchall())

        # clock jump: give a live worker one sweep before we expire it (G-05)
        if skip_on_clock_jump and candidates:
            meta = self.store.meta(conn)
            try:
                last = float(meta.get("clock_last_wall", now))
            except ValueError:
                last = now
            ttl_max = max([float(c["lease_ttl"] or 0) for c in candidates] + [0.0])
            if now - last > max(ttl_max, 300.0):
                def touch(c):
                    self.store.touch_clock(c, now)
                    return None
                self._tx(touch)
                report.skipped = True
                report.warnings.append("W001")
                self._note("W001")
                report.remaining = total_candidates
                return report

        report.remaining = max(0, total_candidates - min(len(candidates), limit))
        for row in candidates:
            report.scanned += 1
            gen = int(row["generation"])
            try:
                def act(c, row=row, gen=gen):
                    if policy == "quarantine":
                        intent = self._intent(c, row["idempotency_key"])
                        intent_state = intent["state"] if intent else None
                        may = 1 if (intent_state in ("INTENT", "CONFIRMED")
                                    or (not int(row["pure"]) and not int(row["intent_free"]))
                                    ) else 0
                        rc = self.store.cas_step(
                            c, run_id=row["run_id"], step_id=row["step_id"],
                            generation=gen, expect_state="RUNNING",
                            require_lease_expired=not force, now=now,
                            sets={"state": "DEAD_LETTER", "may_have_run": may,
                                  "error_code": "orphaned", "error_kind": "orphan",
                                  "owner": None, "lease_token": None,
                                  "lease_expires_at": None, "finished_at": now,
                                  "updated_at": now})
                        if rc:
                            self.store.append_event(
                                c, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                                generation=gen, kind="step_timed_out",
                                from_state="RUNNING", to_state="DEAD_LETTER",
                                actor=actor, detail={"policy": "quarantine",
                                                     "may_have_run": bool(may)})
                            return "timed_out"
                        return None
                    if force:
                        moved = self._force_timeout(c, row, now, actor or "recover")
                    else:
                        moved = self._expire_lease(c, row, now, actor or "watchdog",
                                                   "watchdog")
                    if not moved:
                        return None
                    fresh = self.store.get_generation(c, row["run_id"], row["step_id"], gen)
                    if fresh is None or fresh["state"] != "TIMED_OUT":
                        return None
                    if policy == "resume":
                        intent = self._intent(c, fresh["idempotency_key"])
                        step = Step.from_row(fresh, intent)
                        if step is not None and step.effect(now) == "NONE" \
                                and int(fresh["attempt"]) < int(fresh["max_attempts"]):
                            if self.store.insert_generation(c, prev=fresh, now=now):
                                self.store.append_event(
                                    c, ts=now, run_id=row["run_id"],
                                    step_id=row["step_id"], generation=gen + 1,
                                    kind="step_requeued", to_state="PENDING",
                                    actor=actor or "watchdog",
                                    detail={"reason": "resume"})
                    return "timed_out"

                outcome = self._tx(act, anchor=True)
                if outcome == "timed_out":
                    report.timed_out += 1
                    report.actions.append(Action("timed_out", row["run_id"],
                                                 row["step_id"], gen, policy))
            except RunJournalError as exc:
                report.unknown += 1
                self._note("W020")
                report.warnings.append("W020")
                report.actions.append(Action("unknown", row["run_id"], row["step_id"],
                                             gen, exc.code))

        # ---- expired approvals ----
        asql = ("SELECT * FROM v_current_steps WHERE state='WAITING_APPROVAL'"
                " AND approval_deadline <= ?")
        aparams: list[Any] = [now]
        if scope is not None:
            asql += " AND run_id=? AND step_id=?"
            aparams.extend(scope)
        asql += " LIMIT ?"
        aparams.append(int(limit))
        for row in conn.execute(asql, aparams).fetchall():
            def act2(c, row=row):
                return self._expire_approval(c, row, now, actor or "watchdog", late=False)
            try:
                # F5: count and report only the transition that actually happened
                # (a second sweep that read the same candidate must not double-count).
                if self._tx(act2):
                    report.approvals_expired += 1
                    report.actions.append(Action("approval_expired", row["run_id"],
                                                 row["step_id"], int(row["generation"]),
                                                 row["approval_on_expire"]))
            except RunJournalError:
                report.unknown += 1

        # ---- stuck (warn once per generation) ----
        if stuck_after_s is not None:
            cutoff = now - float(stuck_after_s)
            ssql = ("SELECT * FROM v_current_steps WHERE state='RUNNING'"
                    " AND lease_expires_at > ? AND COALESCE(last_heartbeat_at, started_at) <= ?")
            sparams: list[Any] = [now, cutoff]
            if scope is not None:
                ssql += " AND run_id=? AND step_id=?"
                sparams.extend(scope)
            for row in conn.execute(ssql, sparams).fetchall():
                gen = int(row["generation"])
                seen = conn.execute(
                    "SELECT 1 FROM events WHERE run_id=? AND step_id=? AND generation=?"
                    " AND kind='step_stuck_warned' LIMIT 1",
                    (row["run_id"], row["step_id"], gen)).fetchone()
                if seen and not enforce_stuck:
                    continue
                def act3(c, row=row, gen=gen):
                    if not seen:
                        self.store.append_event(
                            c, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                            generation=gen, kind="step_stuck_warned",
                            from_state="RUNNING", to_state="RUNNING", actor=actor,
                            detail={"stuck_after": stuck_after_s,
                                    "last_heartbeat_at": row["last_heartbeat_at"]})
                    if enforce_stuck:
                        rc = self.store.cas_step(
                            c, run_id=row["run_id"], step_id=row["step_id"],
                            generation=gen, expect_state="RUNNING",
                            require_lease_alive=True, now=now,
                            sets={"state": "TIMED_OUT", "owner": None,
                                  "lease_token": None, "lease_expires_at": None,
                                  "finished_at": now, "error_code": "stuck",
                                  "error_kind": "timeout",
                                  "may_have_run": 1 if not int(row["pure"]) else 0,
                                  "updated_at": now})
                        if rc:
                            self.store.append_event(
                                c, ts=now, run_id=row["run_id"], step_id=row["step_id"],
                                generation=gen, kind="step_timed_out",
                                from_state="RUNNING", to_state="TIMED_OUT",
                                actor=actor, detail={"reason": "enforce_stuck"})
                            return True
                    return False
                try:
                    forced = self._tx(act3)
                    if forced:
                        report.timed_out += 1
                    else:
                        report.stuck += 1
                except RunJournalError:
                    report.unknown += 1

        # ---- run recomputation ----
        rsql = ("SELECT DISTINCT r.run_id FROM runs r JOIN steps s ON s.run_id=r.run_id"
                " WHERE r.state IN ('ACTIVE','PAUSED_FOR_APPROVAL')")
        rparams: list[Any] = []
        if scope is not None:
            rsql += " AND r.run_id=?"
            rparams.append(scope[0])
        for row in conn.execute(rsql, rparams).fetchall():
            def act4(c, run_id=row["run_id"]):
                return self._recompute_run(c, run_id, now, actor or "watchdog", "sweep")
            try:
                changed = self._tx(act4)
                if changed:
                    report.runs_repaired += 1
            except RunJournalError:
                report.unknown += 1

        return report

    # ------------------------------------------------------------------
    # run state
    # ------------------------------------------------------------------
    def _recompute_run(self, conn, run_id: str, now: float, actor: str | None,
                       reason: str) -> bool:
        run = self.store.get_run(conn, run_id)
        if run is None:
            return False
        steps = self.store.current_steps(conn, run_id)
        if not steps:
            return False
        states = [s["state"] for s in steps]
        plan = json.loads(run["plan_steps"]) if run["plan_steps"] else []
        present = {s["step_id"] for s in steps}
        missing = [p for p in plan if p not in present]
        if any(s in ("PENDING", "RUNNING") for s in states):
            new = "ACTIVE"
        elif any(s == "WAITING_APPROVAL" for s in states):
            new = "PAUSED_FOR_APPROVAL"
        elif missing:
            new = "INCOMPLETE"
        elif all(s == "COMPLETED" for s in states):
            new = "COMPLETED"
        elif all(s == "CANCELED" for s in states):
            new = "CANCELED"
        elif "COMPLETED" not in states:
            new = "FAILED"
        else:
            new = "PARTIAL"
        old = run["state"]
        if new == old:
            return False
        terminal = new in TERMINAL_RUN_STATES
        closed_at = now if terminal else None
        conn.execute("UPDATE runs SET state=?, closed_at=?, updated_at=? WHERE run_id=? AND state=?",
                     (new, closed_at, now, run_id, old))
        kind = "run_closed" if terminal else (
            "run_state_repaired" if old in TERMINAL_RUN_STATES else "note")
        self.store.append_event(conn, ts=now, run_id=run_id, kind=kind,
                                from_state=old, to_state=new, actor=actor,
                                detail={"reason": reason, "missing_plan_steps": missing})
        return True

    def _reopen_run_if_closed(self, conn, run_id: str, now: float, actor: str | None,
                              reason: str) -> bool:
        run = self.store.get_run(conn, run_id)
        if run is None or run["state"] not in TERMINAL_RUN_STATES:
            return False
        self._reopen_run(conn, run, now, actor, reason)
        return True

    def _reopen_run(self, conn, run, now: float, actor: str | None, reason: str) -> None:
        old = run["state"]
        conn.execute("UPDATE runs SET state='ACTIVE', closed_at=NULL, updated_at=?"
                     " WHERE run_id=? AND state=?", (now, run["run_id"], old))
        self.store.append_event(conn, ts=now, run_id=run["run_id"],
                                kind="run_state_repaired", from_state=old,
                                to_state="ACTIVE", actor=actor,
                                detail={"previous_state": old, "reason": reason})

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def current_step(self, run_id: str, step_id: str) -> Step | None:
        conn = self.store.connect()
        return self._step_from(conn, self.store.current_step(conn, run_id, step_id))

    def get_run(self, run_id: str, *, include_generations: bool = False) -> RunView:
        conn = self.store.connect()
        row = self.store.get_run(conn, run_id)
        if row is None:
            raise NotFound(f"run '{run_id}' 이 없다", details=["run_not_found"])
        now = self._now()
        steps = [self._step_from(conn, r) for r in self.store.current_steps(conn, run_id)]
        steps = [s for s in steps if s is not None]
        warnings: list[str] = []
        held = 0
        plan = json.loads(row["plan_steps"]) if row["plan_steps"] else []
        present = {s.step_id for s in steps}
        for s in steps:
            eff = s.effect(now)
            if (s.state in ("WAITING_APPROVAL", "DEAD_LETTER")
                    or eff == "UNCERTAIN"):
                held += 1
            if s.state == "WAITING_APPROVAL":
                if s.approval_deadline is not None and float(s.approval_deadline) <= now:
                    warnings.append("W009")
            if s.state == "RUNNING" and not s.lease_valid(now):
                warnings.append("W007")
        missing = [p for p in plan if p not in present]
        if missing and row["state"] in ("INCOMPLETE", "COMPLETED"):
            warnings.append("W006")
        gens = None
        if include_generations:
            gens = []
            for r in self.store.all_generations_for_run(conn, run_id):
                gens.append(self._step_from(conn, r))
            gens = [g for g in gens if g is not None]
        run = Run(run_id=row["run_id"], state=row["state"], title=row["title"],
                  plan_steps=plan, created_by=row["created_by"],
                  created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
                  closed_at=row["closed_at"])
        return RunView(run=run, steps=steps, held=held, warnings=warnings,
                       generations=gens)

    def list_runs(self, limit: int = 20) -> list[RunSummary]:
        conn = self.store.connect()
        rows = conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT ?",
                            (int(limit),)).fetchall()
        out: list[RunSummary] = []
        for row in rows:
            steps = self.store.current_steps(conn, row["run_id"])
            plan = json.loads(row["plan_steps"]) if row["plan_steps"] else []
            done = sum(1 for s in steps if s["state"] == "COMPLETED")
            held = 0
            for s in steps:
                intent = self.store.get_intent(conn, s["idempotency_key"])
                step = Step.from_row(s, intent)
                if (s["state"] in ("WAITING_APPROVAL", "DEAD_LETTER")
                        or (step is not None
                            and step.effect(self._now()) == "UNCERTAIN")):
                    held += 1
            out.append(RunSummary(run_id=row["run_id"], state=row["state"],
                                  planned=len(plan), done=done, held=held,
                                  updated_at=float(row["updated_at"]),
                                  title=row["title"]))
        return out

    def inspect_chain(self) -> dict:
        conn = self.store.connect()
        report = self.store.verify_chain(conn)
        mismatches = self.store.step_chain_mismatch(conn)
        if mismatches:
            report.ok = False
            report.problems.extend([f"step_mismatch {m[0]}: {m[1]}" for m in mismatches])
            if report.code is None:
                report.code = "RJ-E404"
        return report.to_dict()

    def event_list(self, run_id: str | None = None, step_id: str | None = None,
                   limit: int = 20) -> list[dict]:
        conn = self.store.connect()
        rows = self.store.event_rows(conn, run_id=run_id, step_id=step_id, limit=limit)
        return [dict(r) for r in rows]

    def head(self) -> dict:
        conn = self.store.connect()
        head, length = self.store.chain_head(conn)
        return {"seq": length, "hash": head}


# ``deny`` uses this in a conditional; kept as a module constant so it cannot drift.
rest_decided = ("APPROVED", "DENIED", "EXPIRED")


def _min_lease(now: float, extend: float, hard_deadline: float | None) -> float:
    candidate = now + max(0.0, float(extend))
    candidate = min(candidate, now + MAX_LEASE_SECONDS)
    if hard_deadline is not None:
        return min(candidate, float(hard_deadline))
    return candidate
