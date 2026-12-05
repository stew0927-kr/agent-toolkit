"""저장소 계약 — 행·표본·이벤트·결정 데이터클래스와 Store 프로토콜."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any, Iterator

from ..outcome import Outcome


@dataclass(frozen=True)
class BreakerRow:
    name: str
    state: str = "closed"
    generation: int = 0
    trip_count: int = 0
    opened_at: float | None = None
    open_until: float | None = None
    probe_owner: str | None = None
    probe_expires_at: float | None = None
    half_open_success: int = 0
    closed_at: float | None = None
    reason: str | None = None
    last_outcome: str | None = None
    last_duration: float | None = None
    last_wall: float = 0.0
    created_at: float = 0.0
    updated_at: float = 0.0
    total_calls: int = 0
    total_failures: int = 0
    total_slow: int = 0
    total_timeouts: int = 0
    total_rejected: int = 0
    total_ignored: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Sample:
    ts: float
    duration: float
    outcome: str           # success | failure | timeout
    slow: bool = False
    attempt: int = 1

    @classmethod
    def make(cls, ts: float, duration: float, outcome: Outcome, slow: bool,
             attempt: int = 1) -> "Sample":
        return cls(ts=ts, duration=duration, outcome=str(outcome), slow=bool(slow), attempt=attempt)

    def as_dict(self) -> dict[str, Any]:
        return {"ts": self.ts, "duration": self.duration, "outcome": self.outcome,
                "slow": 1 if self.slow else 0, "attempt": self.attempt}


@dataclass(frozen=True)
class Event:
    ts: float
    kind: str
    name: str | None = None
    from_state: str | None = None
    to_state: str | None = None
    detail: str | None = None
    code: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Permit:
    """`permit()`이 돌려준 호출 허가증. 결과 기록은 이 값으로 펜싱된다."""

    name: str
    generation: int
    owner: str
    kind: str            # normal | probe
    state: str
    issued_wall: float

    @property
    def is_probe(self) -> bool:
        return self.kind == "probe"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    permit: Permit | None = None
    retry_after: float | None = None
    state: str = "closed"
    unknown: bool = False


@dataclass(frozen=True)
class Transition:
    name: str
    from_state: str
    to_state: str
    reason: str
    at: float
    row: BreakerRow | None = None


@dataclass(frozen=True)
class BreakerStatus:
    """`status` 한 행 — 상태·윈도·누적·벌크헤드·마지막 결과."""

    row: BreakerRow
    window: Any = None
    open_remaining: float | None = None
    running: int = 0
    queued: int = 0
    stuck: int = 0

    @property
    def name(self) -> str:
        return self.row.name

    @property
    def state(self) -> str:
        return self.row.state

    def as_dict(self) -> dict[str, Any]:
        row = self.row
        window = self.window
        return {
            "name": row.name,
            "state": row.state,
            "generation": row.generation,
            "trip_count": row.trip_count,
            "opened_at": row.opened_at,
            "open_until": row.open_until,
            "open_remaining_s": None if self.open_remaining is None else round(self.open_remaining, 6),
            "probe_owner": row.probe_owner,
            "probe_expires_at": row.probe_expires_at,
            "window": None if window is None else {
                "calls": window.calls, "failures": window.failures, "slows": window.slows,
                "fail_rate": round(window.fail_rate, 6), "slow_rate": round(window.slow_rate, 6)},
            "totals": {"calls": row.total_calls, "failures": row.total_failures,
                       "slows": row.total_slow, "timeouts": row.total_timeouts,
                       "rejected": row.total_rejected, "ignored": row.total_ignored},
            "last": {"outcome": row.last_outcome, "duration_s": row.last_duration,
                     "at": row.last_wall},
            "reason": row.reason,
            "bulkhead": {"running": self.running, "queued": self.queued, "stuck": self.stuck},
        }


class Store:
    """저장소 프로토콜. 판정은 모르고 트랜잭션·원자 claim·집계만 제공한다."""

    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @contextmanager
    def transaction(self, busy_timeout_ms: int | None = None) -> Iterator[None]:
        raise NotImplementedError
        yield

    def read_breaker(self, name: str) -> BreakerRow | None:
        raise NotImplementedError

    def insert_breaker(self, name: str, now: float) -> BreakerRow:
        raise NotImplementedError

    def apply(self, name: str, sets: dict[str, Any], incs: dict[str, Any] | None = None) -> int:
        raise NotImplementedError

    def update_breaker(self, name: str, expect_state: str, expect_generation: int,
                       sets: dict[str, Any], incs: dict[str, Any] | None = None) -> bool:
        raise NotImplementedError

    def claim_probe(self, name: str, owner: str, expires: float, now: float) -> bool:
        raise NotImplementedError

    def claim_probe_half_open(self, name: str, owner: str, expires: float, now: float) -> bool:
        raise NotImplementedError

    def sweep_probe(self, name: str, now: float, backoff: float) -> bool:
        raise NotImplementedError

    def list_breakers(self) -> list[BreakerRow]:
        raise NotImplementedError

    def append_sample(self, name: str, sample: Sample, retention: Any, now: float) -> int:
        raise NotImplementedError

    def window(self, name: str, spec: Any, now: float) -> Any:
        raise NotImplementedError

    def clear_window(self, name: str) -> None:
        raise NotImplementedError

    def append_event(self, event: Event) -> None:
        raise NotImplementedError

    def events(self, name: str | None = None, limit: int = 50, kind: str | None = None) -> list[Event]:
        raise NotImplementedError

    def lease_acquire(self, name: str, limit: int, owner: str, ttl: float, now: float) -> int | None:
        raise NotImplementedError

    def lease_heartbeat(self, name: str, slot: int, owner: str, ttl: float, now: float) -> bool:
        raise NotImplementedError

    def lease_release(self, name: str, slot: int, owner: str | None = None) -> None:
        raise NotImplementedError

    def lease_count(self, name: str, now: float) -> int:
        raise NotImplementedError

    def budget_take(self, name: str, ratio: float, burst: int, now: float) -> bool:
        raise NotImplementedError

    def prune(self, older_than_days: float, now: float) -> int:
        raise NotImplementedError
