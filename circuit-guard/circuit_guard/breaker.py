"""서킷 브레이커 — 판정·전이(§7). 모든 판정은 짧은 `BEGIN IMMEDIATE` 하나 안에서."""

from __future__ import annotations

import random
import sqlite3
import threading
from dataclasses import replace
from typing import Any, Callable

from .clock import Clock, Session
from .errors import StoreBusy
from .store.base import BreakerRow, Decision, Event, Permit, Sample, Store, Transition
from .window import SampleRetention, WindowSnapshot, open_reason, should_open

SAMPLE_OUTCOMES = {"success", "failure", "timeout"}
ALL_STATES = ("closed", "open", "half_open", "forced_open", "disabled", "metrics_only")


class Breaker:
    def __init__(self, store: Store, clock: Clock, policy_for: Callable[[str], Any],
                 session: Session, *, rng: random.Random | None = None,
                 on_transition: Callable[[Transition], None] | None = None,
                 busy_timeout_ms: int = 5000) -> None:
        self.store = store
        self.clock = clock
        self.policy_for = policy_for
        self.session = session
        self.rng = rng or random.Random(7)
        self.on_transition = on_transition
        self.busy_timeout_ms = busy_timeout_ms
        self._snapshots: dict[str, WindowSnapshot] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- helpers
    def _event(self, name: str | None, kind: str, *, code: str | None = None,
               detail: str | None = None, from_state: str | None = None,
               to_state: str | None = None, ts: float | None = None) -> None:
        self.store.append_event(Event(ts=self.clock.wall() if ts is None else ts, kind=kind,
                                      name=name, from_state=from_state, to_state=to_state,
                                      detail=detail, code=code))

    def _notify(self, transition: Transition) -> None:
        if self.on_transition is None:
            return
        try:
            self.on_transition(transition)
        except Exception as exc:   # 콜백 예외가 상태를 바꾸지 않는다(J-07)
            try:
                self.store.append_event(Event(ts=self.clock.wall(), kind="callback", name=transition.name,
                                              detail=repr(exc), code="CG-W016"))
            except Exception:
                pass

    def _ensure(self, name: str, now: float) -> BreakerRow:
        row = self.store.read_breaker(name)
        if row is None:
            row = self.store.insert_breaker(name, now)
        return row

    def _clock_jump(self, row: BreakerRow, now: float, policy: Any) -> BreakerRow:
        """벽시계 점프 보정(§14.3, MN-12)."""
        last = row.last_wall or now
        drift = now - last
        if drift < -policy.clock_drift_tolerance:
            epoch = self.store.meta_get("clock_epoch") or "0"
            try:
                epoch_value = int(epoch) + 1
            except ValueError:
                epoch_value = 1
            self.store.meta_set("clock_epoch", str(epoch_value))
            sets: dict[str, Any] = {"last_wall": now}
            if row.state == "open" and row.open_until is not None:
                sets["open_until"] = now + max(policy.open_duration, row.open_until - last)
            if row.probe_expires_at is not None:
                sets["probe_expires_at"] = now + max(policy.resolved_probe_ttl,
                                                     row.probe_expires_at - last)
            self.store.apply(row.name, sets)
            self._event(row.name, "clock", code="CG-W001", detail=f"backward {drift:.3f}", ts=now)
            row = replace(row, **sets)
        elif drift > policy.clock_drift_large:
            sets = {"last_wall": now}
            if row.state == "open" and row.open_until is not None and row.opened_at is not None:
                sets["open_until"] = min(row.open_until, row.opened_at + policy.open_duration_max)
            if row.probe_owner is not None and row.probe_expires_at is not None:
                # R-2: 앞 점프로 만료가 지나치면 살아 있는 프로브를 죽었다고 계상하게 된다.
                sets["probe_expires_at"] = now + policy.resolved_probe_ttl
            self.store.apply(row.name, sets)
            self.store.meta_set("clock_skip_sweep_at", repr(now))
            self._event(row.name, "clock", code="CG-W001", detail="forward", ts=now)
            row = replace(row, **sets)
        return row

    def _sweep_allowed(self, now: float) -> bool:
        marker = self.store.meta_get("clock_skip_sweep_at")
        if marker is None:
            return True
        try:
            skip_at = float(marker)
        except ValueError:
            return True
        return now - skip_at > 1.0

    # ------------------------------------------------------------------ permit
    def permit(self, name: str, deadline: Any = None) -> Decision:
        now = self.clock.wall()
        busy = deadline.busy_timeout_ms(self.busy_timeout_ms) if deadline is not None else None
        policy = self.policy_for(name)
        try:
            with self.store.transaction(busy, deadline=deadline):
                row = self._ensure(name, now)
                row = self._clock_jump(row, now, policy)
                state = row.state
                owner = self.session.boot_id
                if state == "disabled":
                    return Decision(True, "disabled",
                                    Permit(name, row.generation, owner, "normal", state, now),
                                    None, state)
                if state == "metrics_only":
                    return Decision(True, "metrics_only",
                                    Permit(name, row.generation, owner, "normal", state, now),
                                    None, state)
                if state == "forced_open":
                    self._reject(row, now, "forced_open")
                    return Decision(False, "forced_open", None, None, state)
                if state == "closed":
                    return Decision(True, "closed",
                                    Permit(name, row.generation, owner, "normal", state, now),
                                    None, state)
                if state == "open":
                    if row.open_until is not None and now < row.open_until:
                        self._reject(row, now, "open")
                        return Decision(False, "open", None, max(0.0, row.open_until - now), state)
                    expires = now + policy.resolved_probe_ttl
                    if self.store.claim_probe(name, owner, expires, now):
                        self._event(name, "probe", detail=owner, from_state="open",
                                    to_state="half_open", ts=now)
                        return Decision(True, "half_open_probe",
                                        Permit(name, row.generation + 1, owner, "probe",
                                               "half_open", now), None, "half_open")
                    fresh = self.store.read_breaker(name) or row
                    retry_after = max(0.0, (fresh.open_until or now) - now)
                    reason = "open" if retry_after > 0 else "probe_in_flight"
                    self._reject(fresh, now, reason)
                    return Decision(False, reason, None, retry_after or None, fresh.state)
                # half_open
                if row.probe_expires_at is not None and row.probe_expires_at <= now \
                        and self._sweep_allowed(now):
                    backoff = policy.backoff(row.trip_count + 1, self.rng)
                    if self.store.sweep_probe(name, now, backoff):
                        expired_duration = max(0.0, now - (row.probe_expires_at - policy.resolved_probe_ttl))
                        self.store.append_sample(
                            name,
                            Sample(ts=now, duration=expired_duration, outcome="timeout",
                                   slow=True, attempt=1),
                            SampleRetention.for_spec(policy.window), now)
                        self.store.apply(name, {"last_wall": now, "updated_at": now},
                                         {"total_calls": 1, "total_failures": 1,
                                          "total_timeouts": 1, "total_slow": 1})
                        self._event(name, "abandon", code="CG-W002", detail="probe lease expired",
                                    from_state="half_open", to_state="open", ts=now)
                        self._notify(Transition(name, "half_open", "open", "probe_abandoned",
                                                now, self.store.read_breaker(name)))
                        self._reject(row, now, "probe_abandoned")
                        return Decision(False, "probe_abandoned", None, backoff, "open")
                if row.probe_owner is None:
                    expires = now + policy.resolved_probe_ttl
                    if self.store.claim_probe_half_open(name, owner, expires, now):
                        return Decision(True, "half_open_probe",
                                        Permit(name, row.generation + 1, owner, "probe",
                                               "half_open", now), None, "half_open")
                self._reject(row, now, "probe_in_flight")
                return Decision(False, "probe_in_flight", None, None, "half_open")
        except StoreBusy:
            return Decision(False, "storage_busy", None, None, "unknown", unknown=True)

    def _reject(self, row: BreakerRow, now: float, reason: str) -> None:
        self.store.apply(row.name, {"updated_at": now, "last_wall": now},
                         {"total_rejected": 1})
        self._event(row.name, "reject", detail=reason, from_state=row.state,
                    to_state=row.state, ts=now)

    # ------------------------------------------------------------------ record
    def record(self, name: str, permit: Permit, sample: Sample,
               deadline: Any = None) -> BreakerRow:
        now = self.clock.wall()
        policy = self.policy_for(name)
        retention = SampleRetention.for_spec(policy.window)
        transition: tuple[str, str, str] | None = None
        try:
            with self.store.transaction(deadline=deadline):
                row = self._ensure(name, now)
                row = self._clock_jump(row, now, policy)
                sets: dict[str, Any] = {"last_outcome": sample.outcome,
                                        "last_duration": sample.duration,
                                        "last_wall": now, "updated_at": now}
                incs: dict[str, Any] = {}
                append = False
                if row.state == "half_open":
                    if (permit.is_probe and permit.generation == row.generation
                            and row.probe_owner in (None, permit.owner)):
                        if sample.outcome == "ignored":
                            # 4xx 응답은 다운스트림이 살아 있다는 뜻 — 프로브 성공으로 본다
                            sample = Sample(ts=sample.ts, duration=sample.duration,
                                            outcome="success", slow=False,
                                            attempt=sample.attempt)
                        append = sample.outcome in SAMPLE_OUTCOMES
                        success = sample.outcome == "success" and not sample.slow
                        if success:
                            new_success = row.half_open_success + 1
                            if new_success >= policy.half_open_successes:
                                sets.update(state="closed", closed_at=now, half_open_success=0,
                                            probe_owner=None, probe_expires_at=None,
                                            reason="probe_success")
                                transition = ("half_open", "closed", "probe_success")
                            else:
                                sets.update(half_open_success=new_success,
                                            probe_owner=None, probe_expires_at=None,
                                            reason="probe_success")
                        else:
                            backoff = policy.backoff(row.trip_count + 1, self.rng)
                            sets.update(state="open", trip_count=row.trip_count + 1,
                                        opened_at=now, open_until=now + backoff,
                                        closed_at=None, probe_owner=None,
                                        probe_expires_at=None, reason="probe_failed")
                            transition = ("half_open", "open", "probe_failed")
                    else:
                        self._event(name, "late", code="CG-W003",
                                    detail=f"{permit.generation}!={row.generation}", ts=now)
                elif row.state in ("closed", "metrics_only"):
                    append = sample.outcome in SAMPLE_OUTCOMES
                elif row.state == "open" and permit.is_probe:
                    # 회수된 프로브의 늦은 결과 — 상태·카운터·표본에 영향 없음(S14/H3)
                    self._event(name, "late", code="CG-W003",
                                detail=f"probe {permit.generation} reclaimed", ts=now)
                # open / forced_open / disabled: 표본 없음(S21)

                if append:
                    truncated = self.store.append_sample(name, sample, retention, now)
                    incs["total_calls"] = 1
                    if sample.slow:
                        incs["total_slow"] = 1
                    if sample.outcome in ("failure", "timeout"):
                        incs["total_failures"] = 1
                    if sample.outcome == "timeout":
                        incs["total_timeouts"] = 1
                    if truncated:
                        self._event(name, "window", code="CG-W011", detail="retention reached", ts=now)
                elif sample.outcome == "ignored" and row.state in ("closed", "metrics_only"):
                    incs["total_ignored"] = 1

                self.store.apply(name, sets, incs)
                row = self.store.read_breaker(name) or row

                if transition is not None and transition[1] == "closed":
                    self.store.clear_window(name)

                snapshot = self.store.window(name, policy.window, now)
                with self._lock:
                    self._snapshots[name] = snapshot

                if row.state == "closed" and append and transition is None:
                    if should_open(snapshot, policy):
                        backoff = policy.backoff(1, self.rng)
                        reason = open_reason(snapshot, policy)
                        self.store.apply(name, {"state": "open", "trip_count": 1,
                                                "opened_at": now, "open_until": now + backoff,
                                                "closed_at": None, "reason": reason,
                                                "probe_owner": None, "probe_expires_at": None,
                                                "updated_at": now})
                        transition = ("closed", "open", reason)
                    elif row.trip_count > 0 and row.closed_at is not None \
                            and now - row.closed_at >= policy.reset_after:
                        self.store.apply(name, {"trip_count": 0, "updated_at": now})
                        transition = ("closed", "closed", "decay")

                if transition is not None:
                    self._event(name, "transition", detail=transition[2],
                                from_state=transition[0], to_state=transition[1], ts=now)
                row = self.store.read_breaker(name) or row
        except (StoreBusy, sqlite3.OperationalError) as exc:
            # 오류 경로 자체가 잠겨 있을 수 있다 — 원 예외를 밖으로 던지지 않는다(M-3).
            # 진단 이벤트는 **기다리지 않는다**(busy_timeout=0): 기록 실패가 호출 데드라인을 넘기지 않게.
            try:
                with self.store.transaction(busy_timeout_ms=0):
                    self.store.append_event(Event(ts=now, kind="store_error", name=name,
                                                  detail="record transaction busy", code="CG-W018"))
            except Exception:
                pass
            if isinstance(exc, StoreBusy):
                raise
            raise StoreBusy(str(exc)) from exc
        if transition is not None:
            self._notify(Transition(name, transition[0], transition[1], transition[2], now, None))
        return row

    def snapshot(self, name: str) -> WindowSnapshot | None:
        with self._lock:
            return self._snapshots.get(name)

    def window_now(self, name: str) -> WindowSnapshot:
        policy = self.policy_for(name)
        now = self.clock.wall()
        try:
            with self.store.transaction():
                return self.store.window(name, policy.window, now)
        except StoreBusy:
            return WindowSnapshot()

    # ----------------------------------------------------------------- abandon
    def abandon(self, name: str, permit: Permit, reason: str = "") -> None:
        """프로브를 **의도적으로** 반납한다(S15). 실패 계상 없음, `open_until=now`."""
        now = self.clock.wall()
        try:
            with self.store.transaction():
                row = self.store.read_breaker(name)
                if row is None:
                    return
                if (row.state == "half_open" and permit.generation == row.generation
                        and row.probe_owner in (None, permit.owner)):
                    self.store.apply(name, {"state": "open", "open_until": now,
                                            "probe_owner": None, "probe_expires_at": None,
                                            "reason": "probe_returned",
                                            "last_wall": now, "updated_at": now})
                    self._event(name, "abandon", code="CG-W020", detail=reason or "probe_returned",
                                from_state="half_open", to_state="open", ts=now)
        except StoreBusy:
            pass

    # ------------------------------------------------------- 운영자 명령(S16~)
    def trip(self, name: str, until: float | None, *, force: bool = False,
             reason: str = "") -> BreakerRow:
        now = self.clock.wall()
        with self.store.transaction():
            row = self._ensure(name, now)
            if force:
                self.store.apply(name, {"state": "forced_open", "open_until": None,
                                        "probe_owner": None, "probe_expires_at": None,
                                        "reason": reason or "manual", "opened_at": now,
                                        "last_wall": now, "updated_at": now})
                new_state = "forced_open"
            else:
                target = until if until is not None else now + self.policy_for(name).open_duration
                self.store.apply(name, {"state": "open", "opened_at": now, "open_until": target,
                                        "probe_owner": None, "probe_expires_at": None,
                                        "reason": reason or "manual", "closed_at": None,
                                        "last_wall": now, "updated_at": now})
                new_state = "open"
            self._event(name, "manual", detail=reason or "trip", from_state=row.state,
                        to_state=new_state, ts=now)
            updated = self.store.read_breaker(name)
        if updated is None:
            raise StoreBusy("trip failed")
        self._notify(Transition(name, row.state, new_state, reason or "manual", now, updated))
        return updated

    def reset(self, name: str, *, keep_window: bool = False) -> BreakerRow:
        now = self.clock.wall()
        with self.store.transaction():
            row = self._ensure(name, now)
            self.store.apply(name, {"state": "closed", "trip_count": 0, "opened_at": None,
                                    "open_until": None, "probe_owner": None,
                                    "probe_expires_at": None, "half_open_success": 0,
                                    "closed_at": now, "reason": None,
                                    "last_wall": now, "updated_at": now})
            if not keep_window:
                self.store.clear_window(name)
            self._event(name, "manual", detail="reset", from_state=row.state, to_state="closed",
                        ts=now)
            updated = self.store.read_breaker(name)
        if updated is None:
            raise StoreBusy("reset failed")
        return updated

    def set_state(self, name: str, state: str, reason: str = "") -> BreakerRow:
        if state not in ALL_STATES:
            raise ValueError(f"unknown state {state}")
        now = self.clock.wall()
        with self.store.transaction():
            row = self._ensure(name, now)
            sets: dict[str, Any] = {"state": state, "reason": reason or None,
                                    "last_wall": now, "updated_at": now,
                                    "probe_owner": None, "probe_expires_at": None}
            if state == "closed":
                sets.update(trip_count=0, closed_at=now, opened_at=None, open_until=None)
            if state == "forced_open":
                sets.update(open_until=None, opened_at=now)
            self.store.apply(name, sets)
            self._event(name, "manual", detail=f"set_state {state}", from_state=row.state,
                        to_state=state, ts=now)
            updated = self.store.read_breaker(name)
        if updated is None:
            raise StoreBusy("set_state failed")
        return updated

    # ------------------------------------------------------------------ 조회
    def status(self, name: str | None = None) -> list[dict[str, Any]]:
        now = self.clock.wall()
        result: list[dict[str, Any]] = []
        with self.store.transaction():
            rows = [self.store.read_breaker(name)] if name else self.store.list_breakers()
            for row in rows:
                if row is None:
                    continue
                policy = self.policy_for(row.name)
                snapshot = self.store.window(row.name, policy.window, now)
                remaining = None
                if row.state == "open" and row.open_until is not None:
                    remaining = max(0.0, row.open_until - now)
                result.append({"row": row, "window": snapshot, "open_remaining": remaining})
        return result
