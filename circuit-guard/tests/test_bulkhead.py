"""T69~T75, T107, T108, T126, T132, T133 — 벌크헤드(로컬·lease)."""

from __future__ import annotations

import threading
import time
import unittest

from tests.helpers import TempDirMixin, make_guard, real_guard

from circuit_guard.bulkhead import BoundedWorkerPool, LeaseBulkhead, ThreadBudget
from circuit_guard.clock import ManualClock, RealClock
from circuit_guard.errors import ConfigError
from circuit_guard.guard import Guard
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, BulkheadPolicy, GuardConfig, validate_bulkhead
from circuit_guard.store.memory import MemoryStore


class LocalBulkheadTests(unittest.TestCase):
    def test_t69_limit2_queue0_third_rejected(self) -> None:
        pool = BoundedWorkerPool("s", 2, 0, ManualClock())
        first = pool.admit(0.0)
        second = pool.admit(0.0)
        started = time.monotonic()
        third = pool.admit(0.05)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNone(third)
        self.assertLess(elapsed, 0.2)
        pool.close()

    def test_t70_queue_waiter_acquires(self) -> None:
        pool = BoundedWorkerPool("s", 2, 2, ManualClock(), grace=10.0)
        admissions = [pool.admit(0.5) for _ in range(4)]
        self.assertEqual(len([a for a in admissions if a]), 4)
        results: list[bool] = []
        holder = {}

        def waiter() -> None:
            got = pool.admit(0.5)
            results.append(got is not None)
            holder["got"] = got

        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.05)
        admissions[0].release()
        thread.join(timeout=2)
        self.assertEqual(results, [True])
        if holder.get("got"):
            holder["got"].release()
        for admission in admissions[1:]:
            admission.release()
        pool.close()

    def test_t71_exception_path_no_leak(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100))
        guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        pool = guard._pools["s"]
        self.assertEqual(pool.in_use(), 0)
        guard.close()

    def test_t72_thousand_mixed_no_leak(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=10 ** 9))
        for index in range(300):
            if index % 3 == 0:
                guard.invoke(lambda: 1, name="s")
            elif index % 3 == 1:
                guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
            else:
                guard.invoke(time.sleep, 0.0, name="s")
        pool = guard._pools["s"]
        self.assertEqual(pool.in_use(), 0)
        self.assertEqual(pool.queued(), 0)
        admission = pool.admit(0.0)
        admission.release()
        admission.release()
        self.assertEqual(pool.in_use(), 0)
        guard.close()


class LeaseBulkheadTests(TempDirMixin, unittest.TestCase):
    def test_t73_two_processes_never_exceed_limit(self) -> None:
        from circuit_guard.store.sqlite import SqliteStore
        path = self.db_path("lease.db")
        clock = RealClock()
        first = SqliteStore(path, clock=clock)
        second = SqliteStore(path, clock=clock)
        one = LeaseBulkhead(first, "s", 2, 30.0, clock, heartbeat=False)
        two = LeaseBulkhead(second, "s", 2, 30.0, clock, heartbeat=False)
        slots = []
        for _ in range(3):
            admission = one.admit(0.0)
            if admission:
                slots.append((one, admission))
        for _ in range(3):
            admission = two.admit(0.0)
            if admission:
                slots.append((two, admission))
        self.assertLessEqual(len(slots), 2)
        self.assertLessEqual(first.lease_count("s", clock.wall()), 2)
        for pool, admission in slots:
            admission.release()
        one.close()
        two.close()
        first.close()
        second.close()

    def test_t74_lease_owner_crash_recovered_by_ttl(self) -> None:
        from circuit_guard.store.sqlite import SqliteStore
        clock = ManualClock()
        store = SqliteStore(self.db_path("crash.db"), clock=clock)
        bulkhead = LeaseBulkhead(store, "s", 1, 5.0, clock, heartbeat=False)
        admission = bulkhead.admit(0.0)
        self.assertIsNotNone(admission)
        # 소유자 사망 흉내: 반납 없이 시계만 진행하고 **새 프로세스**가 들어온다
        clock.advance(6.0)
        other = LeaseBulkhead(store, "s", 1, 5.0, clock, heartbeat=False)
        again = other.admit(0.0)
        self.assertIsNotNone(again)
        again.release()
        other.close()
        bulkhead.close()
        store.close()

    def test_t75_lease_ttl_validation(self) -> None:
        issues = validate_bulkhead(BulkheadPolicy(mode="lease", lease_ttl=10.0), max_elapsed=30.0)
        self.assertIn("CG-E105", [i.code for i in issues])


class AdmissionCapTests(unittest.TestCase):
    def test_t107_peak_in_flight_is_limit(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.05, max_elapsed=1.0,
                                         slow_after=0.02))
        config = GuardConfig(breakers={"s": guard.config.policy_for("s")},
                             bulkheads={"s": BulkheadPolicy(limit=2, queue=2, queue_wait=0.05)})
        guard.config = config
        active = {"now": 0, "peak": 0}
        lock = threading.Lock()

        def work() -> int:
            with lock:
                active["now"] += 1
                active["peak"] = max(active["peak"], active["now"])
            time.sleep(0.12)
            with lock:
                active["now"] -= 1
            return 1

        threads = [threading.Thread(target=lambda: guard.invoke(work, name="s")) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(active["peak"], 2)
        guard.close(wait=False)

    def test_t108_queue_bounded(self) -> None:
        pool = BoundedWorkerPool("s", 2, 2, ManualClock())
        admitted = 0
        for _ in range(10_000):
            if pool.admit(0.0) is not None:
                admitted += 1
        self.assertEqual(admitted, 4)
        self.assertLessEqual(pool.queued(), 4)
        pool.close()

    def test_t126_global_thread_cap(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=10 ** 9), max_total_threads=1)
        guard.invoke(lambda: 1, name="a")
        result = guard.invoke(lambda: 1, name="b")
        self.assertIs(result.outcome, Outcome.REJECTED_BULKHEAD)
        self.assertIn("CG-W006", result.warnings)
        guard.close(wait=False)


class HeartbeatTests(TempDirMixin, unittest.TestCase):
    def test_t132_lease_ttl_above_max_elapsed_with_heartbeat(self) -> None:
        from circuit_guard.store.sqlite import SqliteStore
        clock = RealClock()
        store = SqliteStore(self.db_path("hb.db"), clock=clock)
        bulkhead = LeaseBulkhead(store, "s", 1, 0.4, clock, heartbeat=True)
        admission = bulkhead.admit(0.0)
        self.assertIsNotNone(admission)
        started = store.lease_count("s", clock.wall())
        time.sleep(0.6)   # TTL(0.4)보다 길게 — heartbeat가 없으면 만료됐을 시간
        self.assertEqual(store.lease_count("s", clock.wall()), started)
        admission.release()
        self.assertEqual(store.lease_count("s", clock.wall()), 0)
        bulkhead.close()
        store.close()

    def test_t133_heartbeat_failure_preserves_result(self) -> None:
        from circuit_guard.store.sqlite import SqliteStore
        clock = RealClock()

        class BrokenHeartbeat(SqliteStore):
            def lease_heartbeat(self, *args, **kwargs):  # type: ignore[override]
                return False

        warnings: list[str] = []
        store = BrokenHeartbeat(self.db_path("broken.db"), clock=clock)
        bulkhead = LeaseBulkhead(store, "s", 1, 0.09, clock, heartbeat=True,
                                 on_warning=warnings.append)
        admission = bulkhead.admit(0.0)
        self.assertIsNotNone(admission)
        def slow() -> str:
            time.sleep(0.15)
            return "done"

        task = admission.submit(slow)
        self.assertTrue(task.wait(2.0))
        self.assertEqual(task.value, "done")          # 결과를 버리지 않는다
        self.assertIn("CG-W015", warnings)
        admission.release()
        bulkhead.close()
        store.close()

    def test_t133b_lease_lost_returns_unknown(self) -> None:
        from circuit_guard.store.sqlite import SqliteStore
        clock = RealClock()

        class BrokenHeartbeat(SqliteStore):
            def lease_heartbeat(self, *args, **kwargs):  # type: ignore[override]
                return False

        store = BrokenHeartbeat(self.db_path("lost.db"), clock=clock)
        policy = BreakerPolicy(minimum_calls=10 ** 9, timeout=0.2, max_elapsed=0.3,
                               slow_after=0.1)
        guard = Guard(GuardConfig(breakers={"s": policy},
                                  bulkheads={"s": BulkheadPolicy(limit=1, queue=0, mode="lease",
                                                                 lease_ttl=0.5)}),
                      store, clock, __import__("random").Random(7),
                      __import__("circuit_guard.clock", fromlist=["Session"]).Session.new(clock))
        result = guard.invoke(time.sleep, 0.5, name="s")
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertEqual(result.reason, "lease_lost")
        self.assertGreaterEqual(result.attempts, 1)
        self.assertIn("CG-W015", result.warnings)
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
