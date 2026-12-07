"""Guard — 공개 진입점. 판정→벌크헤드→실행→기록→재시도(§4.3)."""

from __future__ import annotations

import hashlib
import os
import random
import re
import threading
import weakref
from dataclasses import dataclass, replace
from typing import Any, Callable, Generic, Sequence, TypeVar

from .breaker import Breaker
from .bulkhead import BoundedWorkerPool, LeaseBulkhead, ThreadBudget
from .clock import Clock, RealClock, Session
from .deadline import HARD_GRACE, Deadline
from .errors import (BulkheadFullError, CallFailedError, CallTimeoutError, CircuitOpenError,
                     ConfigError, StoreBusy, StoreError, UnknownStateError)
from .outcome import Classification, Outcome, classify_exception, classify_value, is_slow
from .policy import (BreakerPolicy, BulkheadPolicy, GuardConfig, RetryPolicy,
                     load as load_config, validate_bulkhead, validate_policy, validate_retry)
from .retry import RetryBudget, backoff_delay, sleep_interruptible
from .runner import ProcessResult, ProcessRunner
from .store.base import BreakerRow, BreakerStatus, Event, Permit, Sample, Store, Transition
from .store.sqlite import SqliteStore
from .window import WindowSnapshot

T = TypeVar("T")

NAME_ALLOWED = re.compile(r"[^a-z0-9_.:-]")


def _safe_close_pool(pool: Any) -> None:
    """Close one pool from a finalizer/atexit path (never raises)."""
    try:
        pool.close(wait=False)
    except Exception:  # noqa: BLE001
        pass


def _weak_notifier(method: Callable[..., Any]) -> Callable[..., None]:
    """Wrap a bound method so the object it belongs to can be collected.

    Worker threads root their pool, and a pool callback that captured the Guard
    strongly would root the Guard too — the Guard then never dies and its
    finalizer never closes the threads (audit G-1).
    """
    ref = weakref.WeakMethod(method)

    def notify(*args: Any) -> None:
        target = ref()
        if target is not None:
            target(*args)
    return notify


@dataclass(frozen=True)
class CallResult(Generic[T]):
    name: str
    outcome: Outcome
    value: T | None = None
    error: BaseException | None = None
    attempts: int = 1
    duration: float = 0.0
    slow: bool = False
    state: str = "closed"
    retry_after: float | None = None
    exit_code: int = 0
    child: ProcessResult | None = None
    window: WindowSnapshot | None = None
    warnings: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def called(self) -> bool:
        """한 번이라도 실행했는가 — `UNKNOWN`이 '부르지 않음'인지 '결과 미확정'인지(NR-1)."""
        return self.attempts >= 1

    @property
    def ok(self) -> bool:
        return self.outcome in (Outcome.SUCCESS, Outcome.IGNORED)

    @property
    def held(self) -> bool:
        """불리지 않았거나 판정 불가 — cron은 '보류'로 센다."""
        return self.outcome in (Outcome.REJECTED_OPEN, Outcome.REJECTED_BULKHEAD, Outcome.UNKNOWN)

    def add_warning(self, code: str) -> "CallResult[T]":
        if code in self.warnings:
            return self
        return replace(self, warnings=self.warnings + (code,))

    def mark(self, *, reason: str, warn: str | None = None,
             retry_after: float | None = None) -> "CallResult[T]":
        result = replace(self, reason=reason,
                         retry_after=retry_after if retry_after is not None else self.retry_after)
        if warn:
            result = result.add_warning(warn)
        return result

    def as_budget_exhausted(self) -> "CallResult[T]":
        return replace(self, outcome=Outcome.TIMEOUT, reason="budget_exhausted",
                       slow=True, exit_code=5)

    def raise_for_status(self) -> T:
        if self.outcome == Outcome.SUCCESS:
            return self.value  # type: ignore[return-value]
        if self.outcome == Outcome.IGNORED:
            return self.value  # type: ignore[return-value]
        message = f"{self.name}: {self.outcome}"
        if self.reason:
            message = f"{message} ({self.reason})"
        if self.outcome == Outcome.REJECTED_OPEN:
            raise CircuitOpenError(message, retry_after=self.retry_after, state=self.state)
        if self.outcome == Outcome.REJECTED_BULKHEAD:
            raise BulkheadFullError(message, name=self.name)
        if self.outcome == Outcome.TIMEOUT:
            raise CallTimeoutError(message, duration=self.duration, reason=self.reason)
        if self.outcome == Outcome.UNKNOWN:
            raise UnknownStateError(message, cause=self.reason or "")
        raise CallFailedError(message, cause=self.error, exit_code=self.exit_code)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "circuit-guard.run/1",
            "name": self.name,
            "outcome": self.outcome.value,
            "ok": self.ok,
            "called": self.called,
            "attempts": self.attempts,
            "duration_s": round(self.duration, 6),
            "slow": self.slow,
            "reason": self.reason,
            "state": self.state,
            "retry_after_s": None if self.retry_after is None else round(self.retry_after, 6),
            "exit_code": self.exit_code,
            "window": None if self.window is None else {
                k: (round(v, 6) if isinstance(v, float) else v)
                for k, v in self.window.as_dict().items()},
            "child": None if self.child is None else self.child.as_dict(),
            "warnings": list(self.warnings),
        }


def _bind_keyword(fn: Callable[..., Any], keyword: str, value: Any) -> Callable[..., Any]:
    """`invoke(fn, deadline=…)` 같은 이름 충돌을 피해 값을 fn 인자로 고정한다(N-3)."""
    def bound(*args: Any, **kwargs: Any) -> Any:
        kwargs[keyword] = value
        return fn(*args, **kwargs)
    return bound


def derive_name(fn: Any) -> str:
    """`name` 생략 시 유도 이름(MJ-7). `CG-E111`은 CLI 인자에만 적용된다."""
    module = getattr(fn, "__module__", None)
    qualname = getattr(fn, "__qualname__", None)
    if not module or not qualname:
        return "default"
    raw = f"{module}.{qualname}"
    slug = NAME_ALLOWED.sub("_", raw.lower()).strip("_")
    if not slug:
        slug = "default"
    if len(slug) > 64:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        slug = f"{slug[:55]}_{digest}"
    return slug


class Guard:
    def __init__(self, config: GuardConfig, store: Store, clock: Clock,
                 rng: random.Random, session: Session, *,
                 stop_event: threading.Event | None = None,
                 on_transition: Callable[[Transition], None] | None = None,
                 max_total_threads: int | None = None,
                 store_busy_timeout_ms: int = 5000) -> None:
        self.config = config
        self.store = store
        self.clock = clock
        self.rng = rng
        self.session = session
        self.stop_event = stop_event or threading.Event()
        self.on_transition = on_transition
        self.busy_timeout_ms = store_busy_timeout_ms
        limit = max_total_threads if max_total_threads is not None else config.runtime.max_total_threads
        self.thread_budget = ThreadBudget(limit)
        self.breaker = Breaker(store, clock, self.config.policy_for, session, rng=rng,
                               on_transition=self._transition, busy_timeout_ms=store_busy_timeout_ms)
        self._pools: dict[str, Any] = {}
        self._pools_lock = threading.Lock()
        self._pool_finalizers: list[Any] = []
        self._runner = ProcessRunner(clock)
        self._closed = False
        self._last_deadline: Deadline | None = None
        self._last_bulkhead: Any = None

    # ------------------------------------------------------------------- open
    @classmethod
    def open(cls, config: str | os.PathLike[str] | GuardConfig | None = None, *,
             db: str | os.PathLike[str] | None = None,
             clock: Clock | None = None,
             rng: random.Random | None = None,
             store: Store | None = None,
             stop_event: threading.Event | None = None,
             on_transition: Callable[[Transition], None] | None = None,
             max_total_threads: int | None = None) -> "Guard":
        issues = []
        if config is None:
            guard_config = GuardConfig()
        elif isinstance(config, GuardConfig):
            guard_config = config
        else:
            guard_config, issues = load_config(config)
        if issues:
            raise ConfigError(issues)
        clock = clock or RealClock()
        rng = rng or random.Random(20261205)
        if store is None:
            path = cls.resolve_db_path(db, guard_config)
            store = SqliteStore(path, busy_timeout_ms=guard_config.storage.busy_timeout_ms,
                                clock=clock)
        session = Session.new(clock)
        return cls(guard_config, store, clock, rng, session, stop_event=stop_event,
                   on_transition=on_transition, max_total_threads=max_total_threads,
                   store_busy_timeout_ms=guard_config.storage.busy_timeout_ms)

    @staticmethod
    def resolve_db_path(db: str | os.PathLike[str] | None, config: GuardConfig) -> str:
        if db is not None:
            return str(db)
        env = os.environ.get("CIRCUIT_GUARD_DB")
        if env:
            return env
        if config.storage.path:
            return str(config.storage.path)
        return default_db_path()

    def _transition(self, transition: Transition) -> None:
        if self.on_transition is not None:
            self.on_transition(transition)

    # ------------------------------------------------------------------ lifecycle
    def close(self, wait: bool = False, timeout: float | None = None) -> None:
        """워커·heartbeat를 먼저 멈추고(대기) DB를 닫는다(F-1) — SIGSEGV·슬롯 누수 차단."""
        with self._pools_lock:
            pools = list(self._pools.values())
            self._pools.clear()
        # `wait=False`는 짧게만 기다린다(T111: close는 빠르다). 살아 있는 스레드의
        # 연결은 SqliteStore.close가 건드리지 않으므로 크래시하지 않는다.
        join_timeout = timeout if timeout is not None else (5.0 if wait else 0.2)
        for pool in pools:
            try:
                closer = getattr(pool, "close", None)
                if closer is not None:
                    closer(wait=True, timeout=join_timeout)
            except Exception:
                pass
        try:
            self.store.close()
        except Exception:
            pass
        self._closed = True

    def stop(self) -> None:
        self.stop_event.set()

    def __enter__(self) -> "Guard":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close(wait=False)

    # ------------------------------------------------------------------- pools
    def _pool(self, name: str, policy: BulkheadPolicy, max_elapsed: float) -> Any:
        with self._pools_lock:
            existing = self._pools.get(name)
            if existing is not None:
                return existing
            notify = _weak_notifier(self._warn_event)
            if policy.mode == "lease":
                pool: Any = LeaseBulkhead(self.store, name, policy.limit,
                                          policy.resolved_lease_ttl(max_elapsed), self.clock,
                                          heartbeat=self.config.runtime.heartbeat,
                                          budget=self.thread_budget,
                                          on_warning=lambda code, n=name: notify(n, code))
            else:
                pool = BoundedWorkerPool(name, policy.limit, policy.queue, self.clock,
                                         budget=self.thread_budget,
                                         on_late=lambda n=name: notify(n, "CG-W004"))
            self._pools[name] = pool
            # A Guard dropped without close() must not leave its workers behind:
            # the finalizer closes the pool when the Guard is collected (audit
            # G-1). The pool itself is kept alive by its own threads until then.
            self._pool_finalizers.append(weakref.finalize(self, _safe_close_pool, pool))
            return pool

    def _warn_event(self, name: str, code: str) -> None:
        try:
            with self.store.transaction():
                self.store.append_event(Event(ts=self.clock.wall(), kind="warning",
                                              name=name, code=code))
        except Exception:
            pass

    # ------------------------------------------------------------------ invoke
    def invoke(self, fn: Callable[..., T], /, *args: Any,
               name: str | None = None,
               timeout: float | None = None,
               slow_after: float | None = None,
               max_elapsed: float | None = None,
               retry: RetryPolicy | None = None,
               bulkhead: BulkheadPolicy | None = None,
               should_abort: Callable[[], bool] | None = None,
               unknown: str | None = None,
               **kwargs: Any) -> CallResult[T]:
        resolved = name if name is not None else derive_name(fn)
        warnings: list[str] = []
        if name is None and resolved == "default":
            warnings.append("CG-W021")
        policy = self.config.policy_for(resolved).with_overrides(
            timeout=timeout, slow_after=slow_after, max_elapsed=max_elapsed)
        issues = validate_policy(policy, f"breakers.{resolved}")
        if issues:
            raise ConfigError(issues)
        retry_policy = retry if retry is not None else self.config.retry_for(resolved)
        retry_issues = validate_retry(retry_policy, f"retry.{resolved}")
        if retry_issues:
            raise ConfigError(retry_issues)
        if retry_policy.max_attempts > 1 and not retry_policy.idempotent \
                and retry_policy.allow_unsafe_retry:
            warnings.append("CG-W012")
        bulkhead_policy = bulkhead if bulkhead is not None else self.config.bulkhead_for(resolved)
        unknown_mode = unknown or self.config.runtime.unknown
        deadline = Deadline(policy.max_elapsed, self.clock)
        # N-3: 사용자가 `deadline=`/`attempt_timeout=`을 함수 인자로 넘길 수 있게 비킨다.
        for reserved in ("deadline", "attempt_timeout"):
            if reserved in kwargs:
                fn = _bind_keyword(fn, reserved, kwargs.pop(reserved))
        budget = RetryBudget(self.store, resolved, retry_policy, self.clock,
                             enabled=retry_policy.budget_enabled)
        last: CallResult[T] | None = None
        attempt = 0
        previous_delay: float | None = None
        max_attempts = max(1, int(retry_policy.max_attempts))
        while True:
            attempt += 1
            decision = self.breaker.permit(resolved, deadline=deadline)
            permit = decision.permit
            if decision.unknown:
                if unknown_mode == "allow":
                    warnings.append("CG-W017")
                    permit = Permit(resolved, 0, self.session.boot_id, "normal", "unknown",
                                    self.clock.wall())
                elif attempt == 1:
                    return CallResult(resolved, Outcome.UNKNOWN, attempts=0,
                                      state="unknown", reason="storage_busy", exit_code=6,
                                      warnings=tuple(warnings + ["CG-W018"]))
                else:
                    return last.mark(reason="stopped_by_unknown", warn="CG-W019")  # type: ignore[union-attr]
            if not decision.allowed:
                if attempt == 1:
                    return CallResult(resolved, Outcome.REJECTED_OPEN, attempts=0,
                                      state=decision.state, reason=decision.reason,
                                      retry_after=decision.retry_after,
                                      warnings=tuple(warnings))
                return last.mark(reason="stopped_by_open", warn="CG-W019",
                                 retry_after=decision.retry_after)  # type: ignore[union-attr]
            timeout_value = deadline.attempt_timeout(policy.timeout)
            if timeout_value is None:
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "budget_exhausted")
                if attempt == 1:
                    return CallResult(resolved, Outcome.TIMEOUT, attempts=0, duration=0.0,
                                      slow=True, state=decision.state,
                                      reason="budget_exhausted", exit_code=5,
                                      warnings=tuple(warnings))
                return last.as_budget_exhausted()  # type: ignore[union-attr]
            pool = self._pool(resolved, bulkhead_policy, policy.max_elapsed)
            wait = bulkhead_policy.queue_wait
            admission = pool.admit(wait=min(wait, deadline.remaining()))
            if admission is None:
                extra = []
                if getattr(pool, "last_reject_warning", None) == "CG-W006":
                    extra.append("CG-W006")
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "bulkhead_full")
                if attempt == 1:
                    return CallResult(resolved, Outcome.REJECTED_BULKHEAD, attempts=0,
                                      state=decision.state, reason="bulkhead_full",
                                      warnings=tuple(warnings + extra))
                return last.mark(reason="stopped_by_bulkhead", warn="CG-W019")  # type: ignore[union-attr]
            try:
                task = admission.submit(fn, *args, deadline=deadline,
                                        attempt_timeout=timeout_value, **kwargs)
            except BaseException:
                admission.release()
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "submit_failed")
                raise
            completed = task.wait(timeout_value)
            if not completed and getattr(admission, "lease_lost", False) and task.claim_timeout():
                # NR-1: heartbeat 실패로 결과를 모른다 — 불렀을 수 있음을 숨기지 않는다
                return CallResult(resolved, Outcome.UNKNOWN, attempts=attempt, duration=timeout_value,
                                  state="unknown", reason="lease_lost", exit_code=6,
                                  warnings=tuple(warnings + ["CG-W015"]))
            if not completed and task.claim_timeout():
                classification = Classification(Outcome.TIMEOUT, True, detail="soft timeout")
                duration = timeout_value
                sample = Sample(ts=self.clock.wall(), duration=duration, outcome="timeout",
                                slow=True, attempt=attempt)
                warning = None
            else:
                classification, duration, sample, warning = self._classify(task, policy, attempt)
            if warning is not None and warning not in warnings:
                warnings.append(warning)
            slow = sample.slow
            if getattr(admission, "lease_lost", False) and "CG-W015" not in warnings:
                warnings.append("CG-W015")   # 결과는 보존하고 경고만 붙인다(NR-1)
            if permit is not None:
                try:
                    row = self.breaker.record(resolved, permit, sample, deadline=deadline)
                    state = row.state
                except StoreError:
                    warnings.append("CG-W018")
                    state = decision.state
            else:
                state = decision.state
            snapshot = self.breaker.snapshot(resolved)
            last = CallResult(
                name=resolved, outcome=classification.outcome,
                value=task.value if classification.outcome in (Outcome.SUCCESS, Outcome.IGNORED) else None,
                error=task.error, attempts=attempt, duration=duration, slow=slow,
                state=state, exit_code=self._exit_code(classification.outcome),
                window=snapshot, warnings=tuple(warnings), reason=classification.detail or None,
                retry_after=classification.retry_after,
            )
            retryable = classification.retryable and classification.outcome in retry_policy.retry_on
            if not retryable or attempt >= max_attempts:
                return last
            if not budget.take():
                return last.add_warning("CG-W005")
            retry_after = classification.retry_after if retry_policy.respect_retry_after else None
            delay = backoff_delay(retry_policy, attempt, self.rng, prev=previous_delay,
                                  retry_after=retry_after)
            previous_delay = delay
            if retry_after is not None and retry_after > deadline.remaining():
                # Retry-After가 남은 예산보다 크면 재시도하지 않는다(§11.4)
                return last.as_budget_exhausted()
            sleep_for = deadline.can_sleep(delay)
            if sleep_for is None:
                return last.as_budget_exhausted()
            if not sleep_interruptible(self.clock, sleep_for, self.stop_event, should_abort):
                if last is None:
                    return CallResult(resolved, Outcome.UNKNOWN, attempts=0,
                                      reason="stopped", exit_code=6,
                                      warnings=tuple(warnings))
                return last.mark(reason="stopped", warn="CG-W019")   # NR-1

    # --------------------------------------------------------------- helpers
    def _classify(self, task: Any, policy: BreakerPolicy, attempt: int
                  ) -> tuple[Classification, float, Sample, str | None]:
        duration = task.duration
        if task.error is not None:
            if isinstance(task.error, (KeyboardInterrupt, SystemExit)):
                raise task.error
            classification = classify_exception(task.error, policy, now_wall=self.clock.wall())
        else:
            classification = classify_value(task.value, policy)
        warning = "CG-W010" if classification.detail == "retry_after_parse" else None
        slow = is_slow(duration, policy)
        # ignored는 표본에 넣지 않는다 — outcome을 그대로 두고 record가 무시한다(N-5).
        sample = Sample(ts=self.clock.wall(), duration=duration,
                        outcome="ignored" if classification.outcome == Outcome.IGNORED
                        else str(classification.outcome),
                        slow=False if classification.outcome == Outcome.IGNORED else slow,
                        attempt=attempt)
        return classification, duration, sample, warning

    @staticmethod
    def _exit_code(outcome: Outcome) -> int:
        if outcome in (Outcome.SUCCESS, Outcome.IGNORED):
            return 0
        if outcome == Outcome.TIMEOUT:
            return 5
        if outcome == Outcome.REJECTED_OPEN:
            return 3
        if outcome == Outcome.REJECTED_BULKHEAD:
            return 4
        if outcome == Outcome.UNKNOWN:
            return 6
        return 2

    def call(self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        result = self.invoke(fn, *args, **kwargs)
        return result.raise_for_status()

    # ------------------------------------------------------------- 저수준 API
    def before_call(self, name: str) -> Any:
        return self.breaker.permit(name)

    def record(self, name: str, permit: Permit, outcome: Outcome,
               duration: float, *, slow: bool | None = None,
               attempt: int = 1) -> BreakerRow:
        if slow is None:
            slow = duration > self.config.policy_for(name).slow_after
        sample = Sample(ts=self.clock.wall(), duration=duration, outcome=str(outcome),
                        slow=bool(slow), attempt=attempt)
        return self.breaker.record(name, permit, sample)

    def abandon(self, name: str, permit: Permit, reason: str = "") -> None:
        self.breaker.abandon(name, permit, reason)

    def status(self, name: str | None = None) -> list[BreakerStatus]:
        result = []
        for entry in self.breaker.status(name):
            row: BreakerRow = entry["row"]
            pool = self._pools.get(row.name)
            result.append(BreakerStatus(
                row=row, window=entry["window"], open_remaining=entry["open_remaining"],
                running=getattr(pool, "running", lambda: 0)() if pool else 0,
                queued=getattr(pool, "queued", lambda: 0)() if pool else 0,
                stuck=getattr(pool, "stuck", lambda: 0)() if pool else 0,
            ))
        return result

    def trip(self, name: str, *, duration: float | None = None, force: bool = False,
             reason: str = "") -> BreakerRow:
        until = None if duration is None else self.clock.wall() + duration
        return self.breaker.trip(name, until, force=force, reason=reason)

    def reset(self, name: str, *, keep_window: bool = False) -> BreakerRow:
        return self.breaker.reset(name, keep_window=keep_window)

    def disable(self, name: str) -> BreakerRow:
        return self.breaker.set_state(name, "disabled", "manual")

    def enable(self, name: str) -> BreakerRow:
        return self.breaker.set_state(name, "closed", "manual")

    def events(self, name: str | None = None, limit: int = 50,
               kind: str | None = None) -> list[Event]:
        return self.store.events(name, limit, kind)

    # ------------------------------------------------------- 프로세스 모드(CLI)
    def run_process(self, name: str, argv: Sequence[str], *,
                    timeout: float | None = None,
                    max_elapsed: float | None = None,
                    retry: RetryPolicy | None = None,
                    capture: bool = False,
                    capture_limit: int = 65536,
                    expect_exit: frozenset[int] = frozenset({0}),
                    ignore_exit: frozenset[int] = frozenset(),
                    bulkhead: BulkheadPolicy | None = None,
                    slow_after: float | None = None,
                    unknown: str | None = None,
                    passthrough: bool = True) -> CallResult[Any]:
        resolved = name
        policy = self.config.policy_for(resolved).with_overrides(
            timeout=timeout, max_elapsed=max_elapsed, slow_after=slow_after)
        issues = validate_policy(policy, f"breakers.{resolved}")
        if issues:
            raise ConfigError(issues)
        retry_policy = retry if retry is not None else self.config.retry_for(resolved)
        retry_issues = validate_retry(retry_policy, f"retry.{resolved}")
        if retry_issues:
            raise ConfigError(retry_issues)
        bulkhead_policy = bulkhead if bulkhead is not None else self.config.bulkhead_for(resolved)
        bulkhead_issues = validate_bulkhead(bulkhead_policy, f"bulkheads.{resolved}",
                                            policy.max_elapsed)
        if bulkhead_issues:
            raise ConfigError(bulkhead_issues)
        deadline = Deadline(policy.max_elapsed, self.clock)
        self._last_deadline = deadline
        self._last_bulkhead = None
        budget = RetryBudget(self.store, resolved, retry_policy, self.clock,
                             enabled=retry_policy.budget_enabled)
        warnings: list[str] = []
        if retry_policy.max_attempts > 1 and not retry_policy.idempotent \
                and retry_policy.allow_unsafe_retry:
            warnings.append("CG-W012")
        last: CallResult[Any] | None = None
        previous_delay: float | None = None
        attempt = 0
        max_attempts = max(1, int(retry_policy.max_attempts))
        while True:
            attempt += 1
            decision = self.breaker.permit(resolved, deadline=deadline)
            permit = decision.permit
            if decision.unknown:
                if (unknown or self.config.runtime.unknown) == "allow":
                    warnings.append("CG-W017")
                    permit = Permit(resolved, 0, self.session.boot_id, "normal", "unknown",
                                    self.clock.wall())
                elif attempt == 1:
                    return CallResult(resolved, Outcome.UNKNOWN, attempts=0, state="unknown",
                                      reason="storage_busy", exit_code=6,
                                      warnings=tuple(warnings + ["CG-W018"]))
                return last.mark(reason="stopped_by_unknown", warn="CG-W019")  # type: ignore[union-attr]
            if not decision.allowed:
                if attempt == 1:
                    return CallResult(resolved, Outcome.REJECTED_OPEN, attempts=0,
                                      state=decision.state, reason=decision.reason,
                                      retry_after=decision.retry_after, exit_code=3,
                                      warnings=tuple(warnings))
                return last.mark(reason="stopped_by_open", warn="CG-W019",
                                 retry_after=decision.retry_after)  # type: ignore[union-attr]
            harvest = deadline.harvest(HARD_GRACE)
            grace = max(0.0, harvest - 0.1)
            timeout_value = deadline.attempt_timeout(policy.timeout, harvest=harvest)
            if timeout_value is None:
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "budget_exhausted")
                if attempt == 1:
                    return CallResult(resolved, Outcome.TIMEOUT, attempts=0, slow=True,
                                      state=decision.state, reason="budget_exhausted",
                                      exit_code=5, warnings=tuple(warnings))
                return last.as_budget_exhausted()  # type: ignore[union-attr]
            pool = self._pool(resolved, bulkhead_policy, policy.max_elapsed)
            self._last_bulkhead = pool
            admission = pool.admit(wait=min(bulkhead_policy.queue_wait, deadline.remaining()))
            if admission is None:
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "bulkhead_full")
                if attempt == 1:
                    return CallResult(resolved, Outcome.REJECTED_BULKHEAD, attempts=0,
                                      state=decision.state, reason="bulkhead_full", exit_code=4,
                                      warnings=tuple(warnings))
                return last.mark(reason="stopped_by_bulkhead", warn="CG-W019")  # type: ignore[union-attr]
            holder: dict[str, Any] = {}

            def _run_child() -> ProcessResult:
                result = self._runner.run(argv, timeout_value, capture=capture,
                                          capture_limit=capture_limit, grace=grace,
                                          passthrough=passthrough)
                holder["child"] = result
                return result

            try:
                task = admission.submit(_run_child, deadline=deadline,
                                        attempt_timeout=timeout_value + harvest)
            except BaseException:
                admission.release()
                if permit is not None:
                    self.breaker.abandon(resolved, permit, "submit_failed")
                raise
            completed = task.wait(timeout_value + harvest)
            child = holder.get("child")
            if not completed:
                if task.claim_timeout():
                    classification = Classification(Outcome.TIMEOUT, True, detail="attempt timeout")
                    duration = timeout_value + harvest
                    sample = Sample(ts=self.clock.wall(), duration=duration, outcome="timeout",
                                    slow=True, attempt=attempt)
                else:
                    classification, duration, sample = self._classify_process(
                        task, child, policy, expect_exit, ignore_exit, attempt)
            else:
                classification, duration, sample = self._classify_process(
                    task, child, policy, expect_exit, ignore_exit, attempt)
            if permit is not None:
                try:
                    row = self.breaker.record(resolved, permit, sample, deadline=deadline)
                    state = row.state
                except StoreBusy:
                    state = decision.state
                    warnings.append("CG-W018")
            else:
                state = decision.state
            snapshot = self.breaker.snapshot(resolved)
            exit_code = self._process_exit(classification.outcome, child)
            last = CallResult(
                name=resolved, outcome=classification.outcome,
                value=(child.stdout if child is not None else None)
                if classification.outcome in (Outcome.SUCCESS, Outcome.IGNORED) else None,
                error=task.error, attempts=attempt, duration=duration, slow=sample.slow,
                state=state, exit_code=exit_code, child=child, window=snapshot,
                warnings=tuple(warnings), reason=classification.detail or None,
                retry_after=classification.retry_after,
            )
            retryable = classification.retryable and classification.outcome in retry_policy.retry_on
            if not retryable or attempt >= max_attempts:
                return last
            if not budget.take():
                return last.add_warning("CG-W005")
            retry_after = classification.retry_after if retry_policy.respect_retry_after else None
            delay = backoff_delay(retry_policy, attempt, self.rng, prev=previous_delay,
                                  retry_after=retry_after)
            previous_delay = delay
            if retry_after is not None and retry_after > deadline.remaining():
                return last.as_budget_exhausted()
            sleep_for = deadline.can_sleep(delay)
            if sleep_for is None:
                return last.as_budget_exhausted()
            if not sleep_interruptible(self.clock, sleep_for, self.stop_event):
                return replace(last.mark(reason="stopped"), outcome=Outcome.UNKNOWN, exit_code=6)

    def last_run_meta(self) -> dict[str, Any]:
        """마지막 `run_process`의 데드라인·벌크헤드 스냅샷(N-2, run/1 스키마)."""
        deadline = self._last_deadline
        if deadline is None:
            deadline_info = None
        else:
            deadline_info = {"budget_s": round(deadline.budget, 6),
                             "elapsed_s": round(deadline.elapsed(), 6),
                             "remaining_s": round(deadline.remaining(), 6)}
        pool = self._last_bulkhead
        if pool is None:
            bulkhead_info = {"running": 0, "queued": 0, "stuck": 0}
        else:
            bulkhead_info = {
                "running": int(getattr(pool, "running", lambda: 0)()),
                "queued": int(getattr(pool, "queued", lambda: 0)()),
                "stuck": int(getattr(pool, "stuck", lambda: 0)()),
            }
        return {"deadline": deadline_info, "bulkhead": bulkhead_info}

    def _classify_process(self, task: Any, child: ProcessResult | None,
                          policy: BreakerPolicy, expect_exit: frozenset[int],
                          ignore_exit: frozenset[int], attempt: int
                          ) -> tuple[Classification, float, Sample]:
        duration = task.duration
        if task.error is not None:
            if isinstance(task.error, (KeyboardInterrupt, SystemExit)):
                raise task.error
            classification = classify_exception(task.error, policy, now_wall=self.clock.wall())
            if isinstance(task.error, FileNotFoundError):
                classification = Classification(Outcome.FAILURE, False, detail="CG-E307")
        elif child is None or child.spawn_failed:
            classification = Classification(Outcome.FAILURE, False, detail="CG-E307")
        elif child.timed_out:
            classification = Classification(Outcome.TIMEOUT, True, detail="child timed out")
        elif child.exit_code in ignore_exit:
            classification = Classification(Outcome.IGNORED, False, detail=f"exit {child.exit_code} ignored")
        elif child.exit_code in expect_exit:
            classification = Classification(Outcome.SUCCESS, False, detail="")
        elif child.signal is not None or child.exit_code < 0:
            classification = Classification(Outcome.FAILURE, False,
                                            detail=f"CG-E306 signal {child.signal}")
        else:
            classification = Classification(Outcome.FAILURE, True,
                                            detail=f"exit {child.exit_code} (CG-E305)")
        slow = is_slow(duration, policy)
        if classification.outcome == Outcome.IGNORED:
            sample = Sample(ts=self.clock.wall(), duration=duration, outcome="ignored",
                            slow=False, attempt=attempt)
        else:
            sample = Sample(ts=self.clock.wall(), duration=duration,
                            outcome=str(classification.outcome), slow=slow, attempt=attempt)
        return classification, duration, sample

    @staticmethod
    def _process_exit(outcome: Outcome, child: ProcessResult | None) -> int:
        if outcome in (Outcome.SUCCESS, Outcome.IGNORED):
            return 0
        if outcome == Outcome.TIMEOUT:
            return 5
        if outcome == Outcome.REJECTED_OPEN:
            return 3
        if outcome == Outcome.REJECTED_BULKHEAD:
            return 4
        if outcome == Outcome.UNKNOWN:
            return 6
        return 2


def default_db_path() -> str:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData",
                                                              "Local")
        return os.path.join(base, "circuit-guard", "guard.db")
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local",
                                                            "state")
    return os.path.join(base, "circuit-guard", "guard.db")
