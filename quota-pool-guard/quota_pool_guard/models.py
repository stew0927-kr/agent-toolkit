"""Enum·dataclass 전부 (`docs/PLAN.md` §4.2·§4.3) — DB도 정책도 모른다."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import UsageError
from .jsonio import dumps, sha256_hex
from .timeutil import iso_z
from .units import PPM_FULL, format_pct, remaining_ppm

POLICY_VERSION = "qpg-policy/1"
CLI_SCHEMA = "qpg-cli/1"
CHAIN_SCHEMA = "qpg-chain/1"
STATUS_SCHEMA = "qpg-status/1"


class Pool(str, enum.Enum):
    CC_INTERACTIVE = "cc-interactive"
    CC_HEADLESS = "cc-headless"
    DUET_BRIEF = "duet-brief"
    DUET_ROUTINE = "duet-routine"

    @classmethod
    def parse(cls, value: Any) -> "Pool":
        if isinstance(value, Pool):
            return value
        for pool in cls:
            if pool.value == value:
                return pool
        raise UsageError(code="QPG-E111", detail=str(value))

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return tuple(pool.value for pool in cls)


class Ladder(str, enum.Enum):
    NORMAL = "normal"
    GUARDED = "guarded"
    TIGHT = "tight"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class Verdict(str, enum.Enum):
    ALLOW = "allow"
    HOLD = "hold"
    FAIL_CLOSED = "fail_closed"


class SessionLevel(str, enum.Enum):
    OK = "ok"
    HIGH = "high"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class HoldKind(str, enum.Enum):
    WEEKLY_LOW = "weekly_low"
    SESSION_HIGH = "session_high"
    ANOMALY = "anomaly"
    MANUAL = "manual"


class AnomalyCause(str, enum.Enum):
    BRIEF_CHECKIN = "brief_checkin"
    WATCH_AUDIT = "watch_audit"
    MODEL_EFFORT = "model_effort"
    LONG_CONTEXT = "long_context"
    RETRY_STORM = "retry_storm"
    UNKNOWN = "unknown"


class Severity(str, enum.Enum):
    NOTICE = "notice"
    WARNING = "warning"
    CRITICAL = "critical"


class Confidence(str, enum.Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Source(str, enum.Enum):
    MANUAL = "manual"
    BUDGETCTL = "budgetctl"
    HEADLESS = "headless"
    PREFIX_GUARD = "prefix_guard"
    CRON_GUARD = "cron_guard"
    CIRCUIT_GUARD = "circuit_guard"


POOLS: tuple[Pool, ...] = (
    Pool.CC_INTERACTIVE,
    Pool.CC_HEADLESS,
    Pool.DUET_BRIEF,
    Pool.DUET_ROUTINE,
)
RULES: tuple[str, ...] = tuple(f"QPG-R{i:02d}" for i in range(1, 11))
FAIL_CLOSED_RULES: tuple[str, ...] = (
    "fail_closed_no_snapshot",
    "fail_closed_stale_weekly",
    "fail_closed_stale_session",
    "fail_closed_no_plan",
)
ALLOW_RULES: tuple[str, ...] = ("allow_ok", "QPG-R10")
SNAPSHOT_SOURCES: tuple[str, ...] = ("manual", "budgetctl", "headless", "prefix_guard", "import")
EVENT_SOURCES: tuple[str, ...] = (
    "budgetctl",
    "headless",
    "prefix_guard",
    "cron_guard",
    "circuit_guard",
    "manual",
)
WINDOW_KINDS: tuple[str, ...] = ("session5h", "weekly", "unknown")


def _opt_pct(ppm: int | None) -> str | None:
    return None if ppm is None else format_pct(ppm)


@dataclass(frozen=True, slots=True)
class Snapshot:
    snapshot_id: str
    captured_at: int
    weekly_used_ppm: int | None
    session_used_ppm: int | None
    weekly_reset_at: int | None
    session_reset_at: int | None
    promo_credit_micro: int | None
    plan_limit_micro: int | None
    paid_credit_micro: int | None
    source: str
    source_ref: str | None
    note: str | None
    origin_sha256: str
    created_ms: int

    def weekly_remaining_ppm(self) -> int | None:
        if self.weekly_used_ppm is None:
            return None
        return remaining_ppm(self.weekly_used_ppm)

    def session_remaining_ppm(self) -> int | None:
        if self.session_used_ppm is None:
            return None
        return remaining_ppm(self.session_used_ppm)

    def to_dict(self) -> dict[str, Any]:
        weekly: dict[str, Any] | None = None
        if self.weekly_used_ppm is not None:
            weekly = {
                "used_ppm": self.weekly_used_ppm,
                "remaining_ppm": self.weekly_remaining_ppm(),
                "pct": format_pct(self.weekly_used_ppm),
            }
        session: dict[str, Any] | None = None
        if self.session_used_ppm is not None:
            session = {
                "used_ppm": self.session_used_ppm,
                "remaining_ppm": self.session_remaining_ppm(),
                "pct": format_pct(self.session_used_ppm),
            }
        credits: dict[str, Any] | None = None
        if (
            self.promo_credit_micro is not None
            or self.plan_limit_micro is not None
            or self.paid_credit_micro is not None
        ):
            credits = {
                "promo_micro": self.promo_credit_micro,
                "plan_limit_micro": self.plan_limit_micro,
                "paid_micro": self.paid_credit_micro,
            }
        return {
            "snapshot_id": self.snapshot_id,
            "captured_at": self.captured_at,
            "captured_at_iso": iso_z(self.captured_at),
            "weekly": weekly,
            "session": session,
            "credits": credits,
            "source": self.source,
            "source_ref": self.source_ref,
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class SnapshotInput:
    captured_at: int
    weekly_used_ppm: int | None = None
    session_used_ppm: int | None = None
    weekly_reset_at: int | None = None
    session_reset_at: int | None = None
    promo_credit_micro: int | None = None
    plan_limit_micro: int | None = None
    paid_credit_micro: int | None = None
    source: str = "manual"
    source_ref: str | None = None
    note: str | None = None

    def origin_payload(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at,
            "weekly_used_ppm": self.weekly_used_ppm,
            "session_used_ppm": self.session_used_ppm,
            "weekly_reset_at": self.weekly_reset_at,
            "session_reset_at": self.session_reset_at,
            "promo_credit_micro": self.promo_credit_micro,
            "plan_limit_micro": self.plan_limit_micro,
            "paid_credit_micro": self.paid_credit_micro,
            "source": self.source,
        }

    def origin_sha256(self) -> str:
        return sha256_hex(dumps(self.origin_payload()))


@dataclass(frozen=True, slots=True)
class WindowReading:
    window: str
    used_ppm: int
    captured_at: int
    reset_at: int | None
    snapshot_id: str
    source: str

    def age_sec(self, now: int) -> int:
        return int(now) - int(self.captured_at)

    def remaining_ppm(self) -> int:
        return remaining_ppm(self.used_ppm)

    def to_dict(self, now: int | None = None) -> dict[str, Any]:
        return {
            "window": self.window,
            "used_ppm": self.used_ppm,
            "remaining_ppm": self.remaining_ppm(),
            "used_pct": format_pct(self.used_ppm),
            "captured_at": self.captured_at,
            "age_sec": None if now is None else self.age_sec(now),
            "reset_at": self.reset_at,
        }


@dataclass(frozen=True, slots=True)
class BurnPoint:
    day_start: int
    day: str
    delta_ppm: int
    samples: int
    span_sec: int
    resets: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "day_start": self.day_start,
            "delta_ppm": self.delta_ppm,
            "delta_pct": format_pct(self.delta_ppm),
            "samples": self.samples,
            "span_sec": self.span_sec,
            "resets": self.resets,
        }


@dataclass(frozen=True, slots=True)
class BurnSummary:
    window: str
    days: int
    points: tuple[BurnPoint, ...]
    last24h_ppm: int
    baseline_ppm: int | None
    baseline_days: int
    last_day_ppm: int
    projection_exhaustion_at: int | None
    projection_days_x1000: int | None
    remaining_ppm: int
    resets: int
    insufficient: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        baseline: dict[str, Any] | None = None
        if self.baseline_ppm is not None:
            baseline = {
                "ppm": self.baseline_ppm,
                "pct": format_pct(self.baseline_ppm),
                "days": self.baseline_days,
            }
        projection: dict[str, Any] | None = None
        if self.projection_exhaustion_at is not None:
            projection = {
                "exhaustion_at": self.projection_exhaustion_at,
                "exhaustion_at_iso": iso_z(self.projection_exhaustion_at),
                "days_left_x1000": self.projection_days_x1000,
            }
        return {
            "window": self.window,
            "days": self.days,
            "points": [point.to_dict() for point in self.points],
            "last24h": {"ppm": self.last24h_ppm, "pct": format_pct(self.last24h_ppm)},
            "baseline": baseline,
            "projection": projection,
            "remaining": {"ppm": self.remaining_ppm, "pct": format_pct(self.remaining_ppm)},
            "resets": self.resets,
            "insufficient": self.insufficient,
        }


@dataclass(frozen=True, slots=True)
class Allocation:
    pool: str
    budget_ppm: int
    floor_ppm: int
    cap_ppm: int
    priority: int
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "pool": self.pool,
            "budget_ppm": self.budget_ppm,
            "budget_pct": format_pct(self.budget_ppm),
            "floor_ppm": self.floor_ppm,
            "cap_ppm": self.cap_ppm,
            "priority": self.priority,
            "rationale": self.rationale,
        }


@dataclass(frozen=True, slots=True)
class Plan:
    plan_id: str
    created_at: int
    snapshot_id: str | None
    policy_version: str
    ladder: str
    weekly_used_ppm: int | None
    weekly_remaining_ppm: int | None
    session_used_ppm: int | None
    burn_day_ppm: int
    horizon_days: int
    distributable_ppm: int
    allocations: tuple[Allocation, ...]
    created_by: str

    def allocation(self, pool: Pool | str) -> Allocation | None:
        wanted = pool.value if isinstance(pool, Pool) else str(pool)
        for allocation in self.allocations:
            if allocation.pool == wanted:
                return allocation
        return None

    def to_dict(self) -> dict[str, Any]:
        weekly = None
        if self.weekly_used_ppm is not None or self.weekly_remaining_ppm is not None:
            weekly = {
                "used_ppm": self.weekly_used_ppm,
                "remaining_ppm": self.weekly_remaining_ppm,
                "remaining_pct": _opt_pct(self.weekly_remaining_ppm),
            }
        session = None
        if self.session_used_ppm is not None:
            session = {"used_ppm": self.session_used_ppm, "used_pct": format_pct(self.session_used_ppm)}
        return {
            "plan_id": self.plan_id,
            "created_at": self.created_at,
            "created_at_iso": iso_z(self.created_at),
            "snapshot_id": self.snapshot_id,
            "policy_version": self.policy_version,
            "ladder": self.ladder,
            "weekly": weekly,
            "session": session,
            "burn_day_ppm": self.burn_day_ppm,
            "horizon_days": self.horizon_days,
            "distributable_ppm": self.distributable_ppm,
            "allocations": [allocation.to_dict() for allocation in self.allocations],
            "created_by": self.created_by,
        }


@dataclass(frozen=True, slots=True)
class CauseScore:
    cause: str
    score: int
    confidence: str
    evidence: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cause": self.cause,
            "score": self.score,
            "confidence": self.confidence,
            "evidence": sanitize_evidence(self.evidence),
        }


def sanitize_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """근거 dict는 JSON 직렬화 가능한 원시값만 갖는다."""
    out: dict[str, Any] = {}
    for key, value in evidence.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        elif isinstance(value, (list, tuple)):
            out[str(key)] = [str(item) if not isinstance(item, (int, float, bool)) else item for item in value]
        elif isinstance(value, Mapping):
            out[str(key)] = dict(value)
        else:
            out[str(key)] = str(value)
    return out


@dataclass(frozen=True, slots=True)
class Anomaly:
    anomaly_id: str
    detected_at: int
    window_kind: str
    day_start: int
    day_ppm: int
    baseline_ppm: int
    ratio_ppm: int
    severity: str
    causes: tuple[CauseScore, ...]
    top_cause: str
    confidence: str
    snapshot_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "anomaly_id": self.anomaly_id,
            "detected_at": self.detected_at,
            "detected_at_iso": iso_z(self.detected_at),
            "window_kind": self.window_kind,
            "day_start": self.day_start,
            "day_ppm": self.day_ppm,
            "day_pct": format_pct(self.day_ppm),
            "baseline_ppm": self.baseline_ppm,
            "baseline_pct": format_pct(self.baseline_ppm),
            "ratio_ppm": self.ratio_ppm,
            "ratio_x1000": (self.ratio_ppm * 1000 + PPM_FULL // 2) // PPM_FULL,
            "severity": self.severity,
            "causes": [cause.to_dict() for cause in self.causes],
            "top_cause": self.top_cause,
            "confidence": self.confidence,
            "snapshot_id": self.snapshot_id,
        }


@dataclass(frozen=True, slots=True)
class Hold:
    hold_id: str
    pool: str
    kind: str
    created_at: int
    expires_at: int
    reason: str
    actor: str
    decision_id: str | None
    scope: dict[str, Any]

    def is_active(self, now: int) -> bool:
        return int(self.expires_at) > int(now)

    def seconds_left(self, now: int) -> int:
        return int(self.expires_at) - int(now)

    def to_dict(self, now: int | None = None) -> dict[str, Any]:
        return {
            "hold_id": self.hold_id,
            "pool": self.pool,
            "kind": self.kind,
            "created_at": self.created_at,
            "created_at_iso": iso_z(self.created_at),
            "expires_at": self.expires_at,
            "expires_iso": iso_z(self.expires_at),
            "seconds_left": None if now is None else self.seconds_left(now),
            "reason": self.reason,
            "actor": self.actor,
            "decision_id": self.decision_id,
            "scope": dict(self.scope),
        }


@dataclass(frozen=True, slots=True)
class Reason:
    code: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "detail": self.detail,
            "evidence": sanitize_evidence(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class DecisionCore:
    verdict: str
    rule: str
    reasons: tuple[Reason, ...]
    expires_at: int | None
    warnings: tuple[str, ...] = ()
    budget_ppm: int | None = None
    headroom_ppm: int | None = None
    factor_ppm: int | None = None
    ladder: str | None = None
    session_level: str | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    decision_id: str
    at: int
    pool: str
    verdict: str
    rule: str
    reasons: tuple[Reason, ...]
    snapshot_id: str | None
    plan_id: str | None
    weekly_remaining_ppm: int | None
    session_used_ppm: int | None
    pool_budget_ppm: int | None
    pool_used_ppm: int | None
    headroom_ppm: int | None
    est_ppm: int | None
    hold_id: str | None
    expires_at: int | None
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        weekly = None
        if self.weekly_remaining_ppm is not None:
            weekly = {
                "remaining_ppm": self.weekly_remaining_ppm,
                "remaining_pct": format_pct(self.weekly_remaining_ppm),
            }
        session = None
        if self.session_used_ppm is not None:
            session = {
                "used_ppm": self.session_used_ppm,
                "used_pct": format_pct(self.session_used_ppm),
            }
        pool = None
        if self.pool_budget_ppm is not None or self.pool_used_ppm is not None:
            pool = {
                "budget_ppm": self.pool_budget_ppm,
                "used_ppm": self.pool_used_ppm,
                "headroom_ppm": self.headroom_ppm,
            }
        return {
            "decision_id": self.decision_id,
            "at": self.at,
            "at_iso": iso_z(self.at),
            "pool": self.pool,
            "verdict": self.verdict,
            "rule": self.rule,
            "reasons": [reason.to_dict() for reason in self.reasons],
            "snapshot_id": self.snapshot_id,
            "plan_id": self.plan_id,
            "weekly": weekly,
            "session": session,
            "pool": pool,
            "est_ppm": self.est_ppm,
            "hold_id": self.hold_id,
            "expires_at": self.expires_at,
            "warnings": sorted(set(self.warnings)),
        }

    def exit_code(self) -> int:
        return {"allow": 0, "hold": 3, "fail_closed": 4}.get(self.verdict, 4)


@dataclass(frozen=True, slots=True)
class PoolStatus:
    pool: str
    weight_ppm: int
    budget_ppm: int
    used_ppm: int | None
    headroom_ppm: int | None
    holds: int
    last_verdict: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pool": self.pool,
            "weight_ppm": self.weight_ppm,
            "budget_ppm": self.budget_ppm,
            "used_ppm": self.used_ppm,
            "headroom_ppm": self.headroom_ppm,
            "holds": self.holds,
            "last_verdict": self.last_verdict,
        }


@dataclass(frozen=True, slots=True)
class IngestCounts:
    source: str
    path: str
    lines_seen: int
    accepted: int
    skipped: int
    failed: int
    by_pool: dict[str, int]
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "path": self.path,
            "lines_seen": self.lines_seen,
            "accepted": self.accepted,
            "skipped": self.skipped,
            "failed": self.failed,
            "by_pool": dict(self.by_pool),
            "error_code": self.error_code,
        }


@dataclass(frozen=True, slots=True)
class Report:
    generated_at: int
    since: int
    weekly: WindowReading | None
    session: WindowReading | None
    burn: BurnSummary
    ladder: str
    pools: tuple[PoolStatus, ...]
    holds: tuple[Hold, ...]
    anomalies: tuple[Anomaly, ...]
    ingestion: tuple[IngestCounts, ...]
    chain_seq: int
    chain_verified: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "generated_at_iso": iso_z(self.generated_at),
            "since": self.since,
            "weekly": None if self.weekly is None else self.weekly.to_dict(self.generated_at),
            "session": None if self.session is None else self.session.to_dict(self.generated_at),
            "burn": self.burn.to_dict(),
            "ladder": self.ladder,
            "pools": [status.to_dict() for status in self.pools],
            "holds": [hold.to_dict(self.generated_at) for hold in self.holds],
            "anomalies": [anomaly.to_dict() for anomaly in self.anomalies],
            "ingestion": [counts.to_dict() for counts in self.ingestion],
            "chain": {"seq": self.chain_seq, "verified": self.chain_verified},
            "warnings": sorted(set(self.warnings)),
        }


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    check_id: str
    name: str
    status: str
    detail: str
    fix_hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "fix_hint": self.fix_hint,
        }


@dataclass(frozen=True, slots=True)
class DoctorReport:
    checks: tuple[DoctorCheck, ...]
    ok: int
    warn: int
    fail: int
    skip: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": [check.to_dict() for check in self.checks],
            "ok": self.ok,
            "warn": self.warn,
            "fail": self.fail,
            "skip": self.skip,
        }

    def exit_code(self) -> int:
        if self.fail:
            return 6
        if self.warn:
            return 1
        return 0

    def first_fail_code(self) -> str | None:
        mapping = {
            "D04": "QPG-E503",
            "D09": "QPG-E603",
            "D11": "QPG-E604",
            "D13": "QPG-E605",
            "D14": "QPG-E606",
            "D07": "QPG-E607",
            "D15": "QPG-E608",
        }
        for check in self.checks:
            if check.status == "fail":
                return mapping.get(check.check_id, "QPG-E609")
        return None


@dataclass(frozen=True, slots=True)
class SelftestCase:
    case_id: str
    name: str
    status: str
    ms: int
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "name": self.name,
            "status": self.status,
            "ms": self.ms,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class SelftestReport:
    cases: tuple[SelftestCase, ...]
    passed: int
    failed: int
    skipped: int
    root: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "cases": [case.to_dict() for case in self.cases],
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "root": self.root,
        }


@dataclass(frozen=True, slots=True)
class ChainRow:
    seq: int
    at: int
    kind: str
    entity_id: str
    payload_sha256: str
    prev_hash: str
    hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "at": self.at,
            "kind": self.kind,
            "entity_id": self.entity_id,
            "payload_sha256": self.payload_sha256,
            "prev_hash": self.prev_hash,
            "hash": self.hash,
        }


# --- 반환 타입 ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InitResult:
    created: bool
    db: str
    schema_version: int
    tables: int
    views: int
    triggers: int
    pools: int
    chain_seq: int
    chain_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "created": self.created,
            "db": self.db,
            "application_id": "0x%08X" % 0x51504731,
            "schema_version": self.schema_version,
            "tables": self.tables,
            "views": self.views,
            "triggers": self.triggers,
            "pools": self.pools,
            "chain": {"seq": self.chain_seq, "hash": self.chain_hash},
        }


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    snapshot: Snapshot
    deduplicated: bool
    previous: Snapshot | None
    warnings: tuple[str, ...] = ()
    chain_seq: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot.to_dict(),
            "deduplicated": self.deduplicated,
            "previous_snapshot_id": None if self.previous is None else self.previous.snapshot_id,
            "chain_seq": self.chain_seq,
            "warnings": sorted(set(self.warnings)),
        }


@dataclass(frozen=True, slots=True)
class IngestResult:
    counts: IngestCounts
    events_added: int
    events_skipped_duplicate: int
    warnings: tuple[str, ...] = ()
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ingest": self.counts.to_dict(),
            "events_added": self.events_added,
            "events_skipped_duplicate": self.events_skipped_duplicate,
            "dry_run": self.dry_run,
            "warnings": sorted(set(self.warnings)),
        }


@dataclass(frozen=True, slots=True)
class FreezeEffect:
    target_tool: str
    target_id: str
    action: str
    command: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_tool": self.target_tool,
            "target_id": self.target_id,
            "action": self.action,
            "command": self.command,
        }


@dataclass(frozen=True, slots=True)
class FreezeResult:
    hold: Hold
    effects: tuple[FreezeEffect, ...]
    journal: tuple[str, str, str]
    dry_run: bool
    warnings: tuple[str, ...] = ()
    created: bool = True

    def to_dict(self) -> dict[str, Any]:
        now = self.hold.created_at
        return {
            "hold": self.hold.to_dict(now),
            "effects": [effect.to_dict() for effect in self.effects],
            "journal": list(self.journal),
            "dry_run": self.dry_run,
            "created": self.created,
            "warnings": sorted(set(self.warnings)),
        }


@dataclass(frozen=True, slots=True)
class UnfreezeResult:
    released: tuple[tuple[str, int], ...]
    effects: tuple[FreezeEffect, ...]
    dry_run: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "released": [{"hold_id": hold_id, "released_at": at} for hold_id, at in self.released],
            "effects": [effect.to_dict() for effect in self.effects],
            "dry_run": self.dry_run,
            "warnings": sorted(set(self.warnings)),
        }


@dataclass(frozen=True, slots=True)
class JobRow:
    job_id: str
    name: str | None
    enabled: bool
    expected_interval_sec: int | None
    last_success_at: str | None
    disabled_reason: str | None


@dataclass(frozen=True, slots=True)
class EventInput:
    at: int
    source: str
    source_key: str
    pool: str | None
    cost_nano: int | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    lost_tokens: int | None
    model: str | None
    job: str | None
    window_kind: str
    raw_ref: str | None

    def origin_sha256(self) -> str:
        return sha256_hex(
            dumps(
                {
                    "at": self.at,
                    "source": self.source,
                    "source_key": self.source_key,
                    "pool": self.pool,
                    "cost_nano": self.cost_nano,
                    "window_kind": self.window_kind,
                }
            )
        )
