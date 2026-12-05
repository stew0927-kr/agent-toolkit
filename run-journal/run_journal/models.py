"""Dataclasses for the public API and the derived ``effect`` rule (M-1)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

EFFECT_NONE = "NONE"
EFFECT_IN_FLIGHT = "IN_FLIGHT"
EFFECT_UNCERTAIN = "UNCERTAIN"
EFFECT_APPLIED = "APPLIED"

TERMINAL_STEP_STATES = ("COMPLETED", "FAILED", "TIMED_OUT", "CANCELED", "DEAD_LETTER")
TERMINAL_RUN_STATES = ("COMPLETED", "PARTIAL", "FAILED", "CANCELED", "INCOMPLETE")
OPEN_RUN_STATES = ("ACTIVE", "PAUSED_FOR_APPROVAL")


def derive_effect(*, state: str, pure: bool, intent_free: bool, may_have_run: bool,
                  intent_state: str | None, lease_valid: bool) -> str:
    """Derived effect, never stored.

    The rule that matters (M-1): for ``pure=0`` a *missing* intent row means
    "we do not know", not "nothing happened".  Only an explicit declaration
    (``pure=1`` or ``intent_free=1``) or a ``VOID`` intent makes ``NONE``.
    """
    if intent_state == "CONFIRMED":
        return EFFECT_APPLIED
    if intent_state == "VOID":
        return EFFECT_NONE
    if intent_state == "INTENT":
        if state == "RUNNING" and lease_valid:
            return EFFECT_IN_FLIGHT
        return EFFECT_UNCERTAIN
    # no intent row at all
    if pure or intent_free:
        return EFFECT_NONE
    if state == "PENDING":
        return EFFECT_NONE
    if state == "RUNNING" and lease_valid:
        return EFFECT_IN_FLIGHT
    if may_have_run:
        return EFFECT_UNCERTAIN
    return EFFECT_UNCERTAIN


def _as_bool(value: Any) -> bool:
    return bool(int(value)) if isinstance(value, (int, float)) else bool(value)


@dataclass
class Step:
    run_id: str
    step_id: str
    generation: int
    state: str
    idempotency_key: str
    attempt: int = 1
    max_attempts: int = 2
    pure: bool = False
    intent_free: bool = False
    owner: str | None = None
    lease_token: str | None = None
    lease_ttl: float | None = None
    lease_expires_at: float | None = None
    hard_deadline: float | None = None
    last_heartbeat_at: float | None = None
    heartbeat_count: int = 0
    may_have_run: bool = False
    approval_state: str = "NONE"
    approval_on_expire: str = "escalate"
    approval_reason: str | None = None
    approval_digest: str | None = None
    approval_requested_at: float | None = None
    approval_deadline: float | None = None
    approval_decided_at: float | None = None
    approval_actor: str | None = None
    approval_note: str | None = None
    planned: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    result_json: str | None = None
    result_hash: str | None = None
    result_ref: str | None = None
    error_code: str | None = None
    error_kind: str | None = None
    error_text: str | None = None
    last_event_seq: int | None = None
    last_event_hash: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    intent_state: str | None = None
    intent_revision: int | None = None
    intent_external_key: str | None = None
    intent_note: str | None = None
    intent_resolved_by: str | None = None

    # -- derived -----------------------------------------------------------
    def lease_valid(self, now: float) -> bool:
        return (self.state == "RUNNING" and self.lease_expires_at is not None
                and float(self.lease_expires_at) > float(now))

    def effect(self, now: float) -> str:
        # An approval gate that never opened cannot have emitted anything:
        # the step was parked before the effect (D9).
        if (self.approval_requested_at is not None and self.intent_state is None
                and self.state in ("PENDING", "WAITING_APPROVAL", "DEAD_LETTER",
                                   "CANCELED")):
            return EFFECT_NONE
        return derive_effect(state=self.state, pure=self.pure,
                             intent_free=self.intent_free,
                             may_have_run=self.may_have_run,
                             intent_state=self.intent_state,
                             lease_valid=self.lease_valid(now))

    @property
    def result(self) -> Any:
        if not self.result_json:
            return None
        try:
            return json.loads(self.result_json)
        except ValueError:
            return None

    def to_dict(self, now: float) -> dict:
        return {
            "run_id": self.run_id,
            "step_id": self.step_id,
            "generation": self.generation,
            "state": self.state,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "idempotency_key": self.idempotency_key,
            "pure": self.pure,
            "intent_free": self.intent_free,
            "effect": self.effect(now),
            "intent_state": self.intent_state,
            "may_have_run": self.may_have_run,
            "owner": self.owner,
            "lease_token": self.lease_token,
            "lease_expires_at": self.lease_expires_at,
            "hard_deadline": self.hard_deadline,
            "approval_state": self.approval_state,
            "approval_deadline": self.approval_deadline,
            "approval_digest": self.approval_digest,
            "approval_actor": self.approval_actor,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result_hash": self.result_hash,
            "result_ref": self.result_ref,
            "error_code": self.error_code,
            "error_kind": self.error_kind,
            "error_text": self.error_text,
            "planned": self.planned,
            "last_event_seq": self.last_event_seq,
            "last_event_hash": self.last_event_hash,
        }

    @classmethod
    def from_row(cls, row: Mapping[str, Any] | sqlite3.Row | None,
                 intent: Mapping[str, Any] | sqlite3.Row | None = None) -> "Step | None":
        if row is None:
            return None
        keys = row.keys() if hasattr(row, "keys") else ()

        def get(name: str, default: Any = None) -> Any:
            if name in keys:
                value = row[name]
                return default if value is None else value
            return default

        step = cls(
            run_id=row["run_id"], step_id=row["step_id"],
            generation=int(row["generation"]), state=row["state"],
            idempotency_key=row["idempotency_key"],
            attempt=int(get("attempt", 1)), max_attempts=int(get("max_attempts", 2)),
            pure=_as_bool(get("pure", 0)), intent_free=_as_bool(get("intent_free", 0)),
            owner=get("owner"), lease_token=get("lease_token"),
            lease_ttl=get("lease_ttl"), lease_expires_at=get("lease_expires_at"),
            hard_deadline=get("hard_deadline"),
            last_heartbeat_at=get("last_heartbeat_at"),
            heartbeat_count=int(get("heartbeat_count", 0)),
            may_have_run=_as_bool(get("may_have_run", 0)),
            approval_state=get("approval_state", "NONE"),
            approval_on_expire=get("approval_on_expire", "escalate"),
            approval_reason=get("approval_reason"),
            approval_digest=get("approval_digest"),
            approval_requested_at=get("approval_requested_at"),
            approval_deadline=get("approval_deadline"),
            approval_decided_at=get("approval_decided_at"),
            approval_actor=get("approval_actor"),
            approval_note=get("approval_note"),
            planned=_as_bool(get("planned", 0)),
            started_at=get("started_at"), finished_at=get("finished_at"),
            result_json=get("result_json"), result_hash=get("result_hash"),
            result_ref=get("result_ref"),
            error_code=get("error_code"), error_kind=get("error_kind"),
            error_text=get("error_text"),
            last_event_seq=get("last_event_seq"), last_event_hash=get("last_event_hash"),
            created_at=float(get("created_at", 0.0)), updated_at=float(get("updated_at", 0.0)),
        )
        if intent is not None:
            step.intent_state = intent["state"]
            step.intent_revision = int(intent["revision"])
            step.intent_external_key = intent["external_key"]
            step.intent_note = intent["note"] if "note" in intent.keys() else None
            step.intent_resolved_by = (intent["resolved_by"]
                                       if "resolved_by" in intent.keys() else None)
        return step


@dataclass
class Run:
    run_id: str
    state: str
    title: str | None = None
    plan_steps: list[str] = field(default_factory=list)
    created_by: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    closed_at: float | None = None


@dataclass
class Intent:
    idempotency_key: str
    run_id: str
    step_id: str
    generation: int
    external_key: str
    state: str
    payload_digest: str | None = None
    revision: int = 1
    result_ref: str | None = None
    note: str | None = None

    def to_dict(self) -> dict:
        return {
            "idempotency_key": self.idempotency_key,
            "external_key": self.external_key,
            "intent_state": self.state,
            "revision": self.revision,
            "generation": self.generation,
            "payload_digest": self.payload_digest,
            "result_ref": self.result_ref,
            "note": self.note,
        }


@dataclass
class Lease:
    run_id: str
    step_id: str
    generation: int
    token: str
    state: str
    attempt: int
    max_attempts: int
    owner: str | None
    lease_expires_at: float | None
    pure: bool
    effect: str

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id, "step_id": self.step_id,
            "generation": self.generation, "lease_token": self.token,
            "state": self.state, "attempt": self.attempt,
            "max_attempts": self.max_attempts, "owner": self.owner,
            "lease_expires_at": self.lease_expires_at, "pure": self.pure,
            "effect": self.effect,
        }


@dataclass
class LeaseState:
    run_id: str
    step_id: str
    generation: int
    lease_expires_at: float | None
    remaining_s: float
    heartbeat_count: int
    hard_deadline: float | None


@dataclass
class Decision:
    run_id: str
    step_id: str
    generation: int
    state: str
    approval_state: str
    actor: str | None = None
    digest: str | None = None
    deadline: float | None = None
    duplicate: bool = False
    late: bool = False


@dataclass
class ApprovalInfo:
    run_id: str
    step_id: str
    generation: int
    approval_state: str
    deadline: float
    digest: str | None
    reason: str | None
    on_expire: str
    already_approved: bool = False


@dataclass
class StartInfo:
    run_id: str
    state: str
    resumed: bool
    created: bool
    plan_steps: Sequence[str] = ()
    warnings: list[str] = field(default_factory=list)


@dataclass
class InitInfo:
    db: str
    anchor: str | None
    created: bool
    schema_version: int
    chain_len: int


@dataclass
class StepOutcome:
    """Result of ``step``: an outcome name, an exit code and an optional lease."""

    outcome: str
    exit_code: int
    lease: Lease | None = None
    step: Step | None = None
    reason: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class Action:
    kind: str
    run_id: str | None = None
    step_id: str | None = None
    generation: int | None = None
    detail: str | None = None

    def to_dict(self) -> dict:
        return {"kind": self.kind, "run_id": self.run_id, "step_id": self.step_id,
                "generation": self.generation, "detail": self.detail}


@dataclass
class SweepReport:
    scanned: int = 0
    timed_out: int = 0
    approvals_expired: int = 0
    stuck: int = 0
    runs_repaired: int = 0
    unknown: int = 0
    remaining: int = 0
    skipped: bool = False
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "scanned": self.scanned, "timed_out": self.timed_out,
            "approvals_expired": self.approvals_expired, "stuck": self.stuck,
            "runs_repaired": self.runs_repaired, "unknown": self.unknown,
            "remaining": self.remaining, "skipped": self.skipped,
            "actions": [a.to_dict() for a in self.actions],
            "warnings": list(self.warnings),
        }


@dataclass
class DoctorCheck:
    id: str
    name: str
    ok: bool
    detail: str = ""
    code: str | None = None

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "ok": self.ok,
                "detail": self.detail, "code": self.code}


@dataclass
class DoctorReport:
    ok: bool
    checks: list[DoctorCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    chain: dict | None = None

    def to_dict(self) -> dict:
        return {"ok": self.ok, "checks": [c.to_dict() for c in self.checks],
                "warnings": list(self.warnings), "fixed": list(self.fixed),
                "chain": self.chain}


@dataclass
class RunSummary:
    run_id: str
    state: str
    planned: int
    done: int
    held: int
    updated_at: float
    title: str | None = None


@dataclass
class RunView:
    run: Run
    steps: list[Step]
    held: int
    warnings: list[str]
    generations: list[Step] | None = None
