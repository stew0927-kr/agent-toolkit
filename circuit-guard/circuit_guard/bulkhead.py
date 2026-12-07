"""벌크헤드 — 상한 있는 admission + 데몬 워커 + 프로세스 간 SQLite lease.

슬롯은 **작업이 실제로 끝날 때** 반납한다(실측 BH-01: 타임아웃 반납 → 상한 2에서 동시 6건).
"""

from __future__ import annotations

import atexit
import queue
import threading
import weakref
from typing import Any, Callable

from .clock import Clock

# 프로세스에 살아 있는 풀. Guard를 닫지 않고 버려도(요청마다 Guard를 만드는
# 패턴) 워커 스레드가 프로세스 수명 내내 남지 않도록 atexit에서 정리한다
# (감사 G-1).
#
# RLock인 이유: `_OPEN_POOLS.add(pool)`은 그 순간 마지막 참조가 끊긴 Guard의
# `weakref.finalize`를 **같은 스레드에서 즉시** 실행할 수 있고, 그 finalizer가
# `_safe_close_pool` → `pool.close()`로 이 락을 다시 잡는다. 일반 Lock이면
# 재진입에서 영원히 막힌다 — windows-latest에서 circuit-guard selftest S13이
# 이 자리에서 걸려 30분 워크플로 타임아웃으로 끝났다(faulthandler 스택:
# _weakrefset.add → weakref.__call__ → _safe_close_pool → close → 락 대기).
_OPEN_POOLS: "weakref.WeakSet[Any]" = weakref.WeakSet()
_OPEN_POOLS_LOCK = threading.RLock()


def _close_all_pools() -> None:
    """Give every live pool its sentinel so no worker outlives the process."""
    with _OPEN_POOLS_LOCK:
        pools = list(_OPEN_POOLS)
    for pool in pools:
        try:
            pool.close(wait=True, timeout=0.5)
        except Exception:  # noqa: BLE001 - atexit must never raise
            pass


atexit.register(_close_all_pools)


def open_pool_count() -> int:
    """Number of pools that have not been closed (tests and doctor)."""
    with _OPEN_POOLS_LOCK:
        return len(_OPEN_POOLS)


class Task:
    """soft 타임아웃용 상태 CAS. 기록은 정확히 1회."""

    __slots__ = ("_event", "_lock", "_state", "value", "error", "duration", "started_wall",
                 "finished_wall", "attempt_timeout", "late")

    def __init__(self, attempt_timeout: float = 0.0) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._state = "pending"
        self.value: Any = None
        self.error: BaseException | None = None
        self.duration = 0.0
        self.started_wall: float | None = None
        self.finished_wall: float | None = None
        self.attempt_timeout = attempt_timeout
        self.late = False

    @property
    def state(self) -> str:
        return self._state

    @property
    def done(self) -> bool:
        return self._state in ("done", "timed_out", "cancelled")

    def wait(self, timeout: float) -> bool:
        self._event.wait(max(0.0, float(timeout)))
        return self._state == "done"

    def complete(self, value: Any, error: BaseException | None, duration: float,
                 now: float | None = None) -> bool:
        with self._lock:
            if self._state != "pending":
                self.late = self._state == "timed_out"
                return False
            self.value = value
            self.error = error
            self.duration = duration
            self.finished_wall = now
            self._state = "done"
        self._event.set()
        return True

    def claim_timeout(self) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "timed_out"
        return True

    def cancel(self) -> bool:
        with self._lock:
            if self._state != "pending":
                return False
            self._state = "cancelled"
        self._event.set()
        return True


class ThreadBudget:
    """프로세스 전체 스레드 상한(E-06, MN-6)."""

    def __init__(self, limit: int | None) -> None:
        self.limit = limit
        self._count = 0
        self._lock = threading.Lock()
        self.denied = False

    def try_acquire(self) -> bool:
        with self._lock:
            if self.limit is not None and self._count >= self.limit:
                self.denied = True
                return False
            self._count += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._count > 0:
                self._count -= 1

    @property
    def count(self) -> int:
        with self._lock:
            return self._count


class Admission:
    """제출 허가. `release()`는 멱등이며 워커의 `finally`에서만 불린다."""

    __slots__ = ("pool", "cancelled", "_released", "slot", "_lock", "extra_release")

    def __init__(self, pool: "BoundedWorkerPool", slot: int | None = None,
                 extra_release: Callable[[], None] | None = None) -> None:
        self.pool = pool
        self.cancelled = False
        self._released = False
        self._lock = threading.Lock()
        self.slot = slot
        self.extra_release = extra_release

    def submit(self, fn: Callable[..., Any], *args: Any, deadline: Any = None,
               attempt_timeout: float = 0.0, **kwargs: Any) -> Task:
        task = Task(attempt_timeout)
        self.pool._enqueue(self, task, fn, args, kwargs)
        return task

    def cancel(self) -> None:
        self.cancelled = True

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        if self.extra_release is not None:
            try:
                self.extra_release()
            except Exception:
                pass
        self.pool._release_slot()


class BoundedWorkerPool:
    """admission 상한(limit+queue) + 데몬 워커. `ThreadPoolExecutor`를 쓰지 않는다."""

    def __init__(self, name: str, limit: int, queue_size: int, clock: Clock,
                 *, max_total_threads: int | None = None,
                 budget: ThreadBudget | None = None,
                 on_late: Callable[[str], None] | None = None,
                 grace: float = 2.0) -> None:
        self.name = name
        self.limit = max(0, int(limit))
        self.queue_size = max(0, int(queue_size))
        self.clock = clock
        self.budget = budget if budget is not None else ThreadBudget(max_total_threads)
        self.on_late = on_late
        self.grace = grace
        self._cond = threading.Condition()
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._in_use = 0
        self._running = 0
        self._queued = 0
        self._closed = False
        self._starts: dict[int, float] = {}
        self.last_reject_warning: str | None = None
        with _OPEN_POOLS_LOCK:
            _OPEN_POOLS.add(self)

    # ------------------------------------------------------------- admission
    def admit(self, wait: float | None) -> Admission | None:
        with self._cond:
            if self._closed:
                return None
            capacity = self.limit + self.queue_size
            budget = None if wait is None else max(0.0, float(wait))
            step = 0.05
            spins = 0 if budget is None else max(0, int(round(budget / step)))
            while self._in_use >= capacity:
                if budget is None or spins <= 0:
                    return None
                spins -= 1
                self._cond.wait(step)
                if self._closed:
                    return None
            self.last_reject_warning = None
            self._ensure_workers()
            if not self._workers:
                self.last_reject_warning = "CG-W006"
                return None
            self._in_use += 1
            self._queued += 1
            return Admission(self)

    def _ensure_workers(self) -> None:
        if self.limit <= 0:
            return
        if len(self._workers) >= self.limit:
            return
        while len(self._workers) < self.limit:
            if not self.budget.try_acquire():
                if not self._workers:
                    self.last_reject_warning = "CG-W006"
                break
            thread = threading.Thread(target=self._worker, name=f"cg-{self.name}-{len(self._workers)}",
                                      daemon=True)
            self._workers.append(thread)
            thread.start()

    def _enqueue(self, admission: Admission, task: Task, fn: Callable[..., Any],
                 args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self._queue.put((admission, task, fn, args, kwargs))

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self.budget.release()
                return
            admission, task, fn, args, kwargs = item
            with self._cond:
                self._queued = max(0, self._queued - 1)
            if admission.cancelled or task.state == "cancelled":
                task.cancel()
                admission.release()
                continue
            started = self.clock.monotonic()
            with self._cond:
                self._running += 1
                self._starts[id(task)] = (started, task.attempt_timeout)
            value: Any = None
            error: BaseException | None = None
            try:
                value = fn(*args, **kwargs)
            except BaseException as exc:   # noqa: BLE001 - 원 예외 보존
                error = exc
            duration = self.clock.monotonic() - started
            finished = task.complete(value, error, duration, now=self.clock.wall())
            if not finished and task.late and self.on_late is not None:
                try:
                    self.on_late(self.name)
                except Exception:
                    pass
            with self._cond:
                self._running = max(0, self._running - 1)
                self._starts.pop(id(task), None)
            admission.release()

    def _release_slot(self) -> None:
        with self._cond:
            self._in_use = max(0, self._in_use - 1)
            self._cond.notify_all()

    # ------------------------------------------------------------- 관측·종료
    def in_use(self) -> int:
        with self._cond:
            return self._in_use

    def running(self) -> int:
        with self._cond:
            return self._running

    def queued(self) -> int:
        with self._cond:
            return max(0, self._queued)

    def stuck(self) -> int:
        now = self.clock.monotonic()
        with self._cond:
            return sum(1 for started, attempt in self._starts.values()
                       if now - started > float(attempt) + float(self.grace))

    def close(self, wait: bool = False, timeout: float | None = None) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        with _OPEN_POOLS_LOCK:
            _OPEN_POOLS.discard(self)
        for _ in self._workers:
            self._queue.put(None)
        if wait:
            deadline = None if timeout is None else self.clock.monotonic() + max(0.0, float(timeout))
            for thread in list(self._workers):
                remaining = None if deadline is None else max(0.0, deadline - self.clock.monotonic())
                thread.join(timeout=remaining)
        self._workers = [thread for thread in self._workers if thread.is_alive()]


class LeaseBulkhead:
    """프로세스 간 벌크헤드 — SQLite lease 슬롯(§12.3)."""

    def __init__(self, store: Any, name: str, limit: int, ttl: float, clock: Clock, *,
                 heartbeat: bool = True, budget: ThreadBudget | None = None,
                 on_warning: Callable[[str], None] | None = None) -> None:
        self.store = store
        self.name = name
        self.limit = max(0, int(limit))
        self.ttl = float(ttl)
        self.clock = clock
        self.heartbeat_enabled = heartbeat
        self.budget = budget or ThreadBudget(None)
        self.on_warning = on_warning
        self._leases: dict[int, tuple[threading.Thread | None, Callable[[], None]]] = {}
        self._leases_lock = threading.Lock()
        self._inner = BoundedWorkerPool(f"{name}#lease", max(1, self.limit), 0, clock,
                                        budget=self.budget)

    def admit(self, wait: float | None) -> Admission | None:
        now = self.clock.wall()
        slot = None
        try:
            with self.store.transaction():
                slot = self.store.lease_acquire(self.name, self.limit, _owner_id(), self.ttl, now)
        except Exception:
            slot = None
        if slot is None:
            return None
        inner = self._inner.admit(0.0)
        if inner is None:
            try:
                with self.store.transaction():
                    self.store.lease_release(self.name, slot)
            finally:
                pass
            return None
        owner = _owner_id()
        lease_box = {"slot": slot, "owner": owner, "alive": True, "released": False,
                     "lock": threading.Lock()}
        stop = threading.Event()
        key = id(lease_box)
        thread: threading.Thread | None = None
        if self.heartbeat_enabled:
            thread = threading.Thread(target=self._heartbeat_loop, args=(lease_box, stop, slot, owner),
                                      name=f"cg-hb-{self.name}", daemon=True)
            thread.start()

        def _release() -> None:
            # 멱등: 작업 완료(finally)와 close/예외 경로가 겹쳐도 한 번만 반납한다.
            with lease_box["lock"]:
                if lease_box["released"]:
                    return
                lease_box["released"] = True
            stop.set()
            try:
                with self.store.transaction():
                    self.store.lease_release(self.name, slot, owner)
            except Exception:
                pass
            if thread is not None and thread is not threading.current_thread() and thread.is_alive():
                thread.join(timeout=1.0)
            with self._leases_lock:
                if thread is None or not thread.is_alive():
                    self._leases.pop(key, None)

        with self._leases_lock:
            self._leases[key] = (thread, _release)
        outer = Admission(self._inner, slot=slot, extra_release=_release)
        return _LeaseAdmission(outer, inner, lease_box)

    def _heartbeat_loop(self, box: dict[str, Any], stop: threading.Event, slot: int,
                        owner: str) -> None:
        interval = max(0.01, self.ttl / 3.0)
        while not stop.wait(interval):
            try:
                with self.store.transaction():
                    ok = self.store.lease_heartbeat(self.name, slot, owner, self.ttl,
                                                    self.clock.wall())
            except Exception:
                ok = False
            if not ok:
                box["alive"] = False
                if self.on_warning is not None:
                    try:
                        self.on_warning("CG-W015")
                    except Exception:
                        pass
                return

    def close(self, wait: bool = False, timeout: float | None = None) -> None:
        # 남아 있는 lease/heartbeat를 먼저 정리한다(슬롯 누수·close 후 갱신 차단).
        with self._leases_lock:
            live = list(self._leases.values())
        for _thread, release in live:
            try:
                release()
            except Exception:
                pass
        budget = timeout if timeout is not None else (2.0 if wait else 0.5)
        deadline = self.clock.monotonic() + max(0.0, float(budget))
        for thread, _release in live:
            if thread is None or not thread.is_alive():
                continue
            thread.join(timeout=max(0.0, deadline - self.clock.monotonic()))
        self._inner.close(wait=wait, timeout=max(0.0, deadline - self.clock.monotonic()))

    def running(self) -> int:
        return self._inner.running()

    def queued(self) -> int:
        return self._inner.queued()

    def stuck(self) -> int:
        return self._inner.stuck()

    def in_use(self) -> int:
        return self._inner.in_use()


class _LeaseAdmission(Admission):
    """lease 슬롯을 쥔 admission — 제출은 내부 풀로 넘긴다."""

    __slots__ = ("inner", "box")

    def __init__(self, outer: Admission, inner: Admission, box: dict[str, Any] | None = None) -> None:
        super().__init__(outer.pool, slot=outer.slot, extra_release=outer.extra_release)
        self.inner = inner
        self.box = box or {"alive": True}

    @property
    def lease_lost(self) -> bool:
        return not bool(self.box.get("alive", True))

    def submit(self, fn: Callable[..., Any], *args: Any, deadline: Any = None,
               attempt_timeout: float = 0.0, **kwargs: Any) -> Task:
        # lease 반납은 **작업 완료 신호(task.complete) 앞**이어야 한다 — 완료 직후의
        # 다음 호출이 아직 남은 슬롯을 보고 `bulkhead_full`로 새지 않게(F-1).
        release = self.extra_release
        if release is None:
            return self.inner.submit(fn, *args, deadline=deadline,
                                     attempt_timeout=attempt_timeout, **kwargs)

        def _release_then_return(*call_args: Any, **call_kwargs: Any) -> Any:
            try:
                return fn(*call_args, **call_kwargs)
            finally:
                release()

        return self.inner.submit(_release_then_return, *args, deadline=deadline,
                                 attempt_timeout=attempt_timeout, **kwargs)

    def cancel(self) -> None:
        self.cancelled = True
        self.inner.cancel()


_OWNER_LOCK = threading.Lock()
_OWNERS: list[str] = []


def _owner_id() -> str:
    import uuid
    with _OWNER_LOCK:
        if not _OWNERS:
            _OWNERS.append(uuid.uuid4().hex)
        return _OWNERS[0]
