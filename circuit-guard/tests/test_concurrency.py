"""T48~T54, T122, T125 — 동시성·프로브 경쟁·다중 프로세스."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import unittest

from tests.helpers import ROOT, TempDirMixin, make_guard

from circuit_guard.clock import ManualClock, Session
from circuit_guard.errors import StoreBusy
from circuit_guard.guard import Guard
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy, GuardConfig
from circuit_guard.store.memory import MemoryStore
from circuit_guard.store.sqlite import SqliteStore

WORKER_PREAMBLE = f"""
import json, sys
sys.path.insert(0, {ROOT!r})
from circuit_guard import Guard, GuardConfig, BreakerPolicy
from circuit_guard.store.sqlite import SqliteStore
"""


def spawn(code: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, text=True)


def collect(procs: list[subprocess.Popen]) -> list[dict]:
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        if proc.returncode != 0:
            raise AssertionError(f"worker failed: {err}")
        results.append(json.loads(out.strip().splitlines()[-1]))
    return results


class InProcessConcurrencyTests(TempDirMixin, unittest.TestCase):
    def test_t48_eight_threads_one_probe(self) -> None:
        clock = ManualClock()
        store = MemoryStore(clock=clock)
        guard = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5,
                                                               open_duration=1.0)}),
                      store, clock, __import__("random").Random(7), Session.new(clock))
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        clock.advance(2)
        allowed: list[bool] = []
        lock = threading.Lock()

        def worker() -> None:
            decision = guard.before_call("s")
            with lock:
                allowed.append(decision.allowed)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(1 for a in allowed if a), 1)
        guard.close(wait=False)

    def test_t49_eight_threads_record_400(self) -> None:
        clock = ManualClock()
        store = MemoryStore(clock=clock)
        guard = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=10 ** 9)}), store,
                      clock, __import__("random").Random(7), Session.new(clock))

        def worker() -> None:
            for _ in range(50):
                decision = guard.before_call("s")
                guard.record("s", decision.permit, Outcome.SUCCESS, 0.001)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        status = guard.status("s")[0]
        self.assertEqual(status.row.total_calls, 400)
        self.assertEqual(status.row.total_failures, 0)
        guard.close(wait=False)

    def test_t50_two_connections_no_lost_update(self) -> None:
        path = self.db_path("two.db")
        clock = ManualClock()
        first = SqliteStore(path, clock=clock)
        second = SqliteStore(path, clock=clock)
        errors: list[BaseException] = []

        def worker(store: SqliteStore) -> None:
            try:
                for _ in range(150):
                    with store.transaction():
                        row = store.read_breaker("s") or store.insert_breaker("s", clock.wall())
                        store.apply("s", {"updated_at": clock.wall()}, {"total_calls": 1})
            except BaseException as exc:   # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(first,)),
                   threading.Thread(target=worker, args=(second,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(first.read_breaker("s").total_calls, 300)
        first.close()
        second.close()

    def test_t51_busy_timeout_short_contention(self) -> None:
        path = self.db_path("busy.db")
        clock = ManualClock()
        store = SqliteStore(path, clock=clock, busy_timeout_ms=50)
        with store.transaction():
            store.insert_breaker("s", clock.wall())
        results: list[str] = []

        def worker() -> None:
            try:
                for _ in range(30):
                    with store.transaction(busy_timeout_ms=1):
                        store.apply("s", {"updated_at": clock.wall()}, {"total_calls": 1})
                results.append("ok")
            except StoreBusy:
                results.append("busy")

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(set(results) <= {"ok", "busy"})
        row = store.read_breaker("s")
        self.assertIsNotNone(row)
        self.assertGreaterEqual(row.total_calls, 1)
        self.assertLessEqual(row.total_calls, 120)
        self.assertEqual(store.integrity_check(), "ok")
        store.close()


class MultiProcessTests(TempDirMixin, unittest.TestCase):
    def test_t52_four_processes_one_probe(self) -> None:
        path = self.db_path("probe.db")
        code = WORKER_PREAMBLE + f"""
cfg = GuardConfig(breakers={{"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5,
                                                open_duration=1.0)}})
g = Guard.open(cfg, db={path!r})
import json as _json
results = []
for _ in range(20):
    d = g.before_call("s")
    results.append({{"allowed": d.allowed, "reason": d.reason}})
g.close(wait=False)
print(_json.dumps({{"results": results}}))
"""
        # 먼저 서킷을 열어 둔다(실제 시계 — 서브프로세스도 실제 시계를 쓴다)
        guard = Guard.open(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2,
                                                                    failure_rate=0.5,
                                                                    open_duration=30.0)}),
                           db=path)

        def boom() -> None:
            raise RuntimeError("x")

        for _ in range(2):
            guard.invoke(boom, name="s")
        guard.close(wait=False)
        # open_until을 과거로 밀어 만료시킨다(실제 프로세스는 실제 시계 사용)
        real_store = SqliteStore(path)
        with real_store.transaction():
            real_store.apply("s", {"open_until": time.time() - 1.0})
        real_store.close()
        procs = [spawn(code) for _ in range(4)]
        results = collect(procs)
        allowed = sum(1 for item in results for r in item["results"] if r["allowed"])
        self.assertEqual(allowed, 1)

    def test_t53_dead_probe_recovered(self) -> None:
        path = self.db_path("dead.db")
        policy = {"minimum_calls": 2, "failure_rate": 0.5, "open_duration": 0.2,
                  "max_elapsed": 0.2, "timeout": 0.1, "slow_after": 0.05, "probe_ttl": 0.5,
                  "open_jitter": 0.0}
        setup = WORKER_PREAMBLE + f"""
cfg = GuardConfig(breakers={{"s": BreakerPolicy(**{policy!r})}})
g = Guard.open(cfg, db={path!r})
def boom(): raise RuntimeError("x")
g.invoke(boom, name="s"); g.invoke(boom, name="s")
import time
with g.store.transaction():
    g.store.apply("s", {{"open_until": time.time() - 1.0}})
d = g.before_call("s")
print(json.dumps({{"allowed": d.allowed}}))
g.close(wait=False)
"""
        code = WORKER_PREAMBLE + f"""
import time
cfg = GuardConfig(breakers={{"s": BreakerPolicy(**{policy!r})}})
g = Guard.open(cfg, db={path!r})
d = g.before_call("s")
events = [e.code for e in g.events("s", 20)]
print(json.dumps({{"allowed": d.allowed, "reason": d.reason, "events": events}}))
g.close(wait=False)
"""
        first = spawn(setup)
        first.communicate(timeout=60)
        time.sleep(0.7)   # probe_ttl 경과
        second = spawn(code)
        out, err = second.communicate(timeout=60)
        self.assertEqual(second.returncode, 0, err)
        payload = json.loads(out.strip().splitlines()[-1])
        self.assertFalse(payload["allowed"])
        self.assertEqual(payload["reason"], "probe_abandoned")
        self.assertIn("CG-W002", payload["events"])

    def test_t122_five_processes_300_writes(self) -> None:
        path = self.db_path("writes.db")
        code = f"""
import json, sys
sys.path.insert(0, {ROOT!r})
from circuit_guard.store.sqlite import SqliteStore
store = SqliteStore({path!r})
for _ in range(60):
    with store.transaction():
        store.apply("s", {{}}, {{"total_calls": 1}})
store.close()
print(json.dumps({{"ok": True}}))
"""
        store = SqliteStore(path)
        with store.transaction():
            store.insert_breaker("s", 1.0)
        store.close()
        procs = [spawn(code) for _ in range(5)]
        collect(procs)
        check = SqliteStore(path)
        self.assertEqual(check.read_breaker("s").total_calls, 300)
        check.close()

    def test_t125_eight_processes_first_open(self) -> None:
        path = self.db_path("fresh.db")
        code = f"""
import json, sys
sys.path.insert(0, {ROOT!r})
from circuit_guard.store.sqlite import SqliteStore
store = SqliteStore({path!r})
store.read_breaker("s")
store.close()
print(json.dumps({{"ok": True, "version": store.user_version()}}))
"""
        procs = [spawn(code) for _ in range(8)]
        results = collect(procs)
        self.assertEqual(len(results), 8)
        check = SqliteStore(path)
        self.assertEqual(check.user_version(), 1)
        self.assertEqual(check.integrity_check(), "ok")
        check.close()


class LateProbeTests(unittest.TestCase):
    def test_t54_late_probe_result_ignored(self) -> None:
        clock = ManualClock()
        store = MemoryStore(clock=clock)
        guard = Guard(GuardConfig(breakers={"s": BreakerPolicy(minimum_calls=2, failure_rate=0.5,
                                                               open_duration=1.0,
                                                               probe_ttl=40.0)}),
                      store, clock, __import__("random").Random(7), Session.new(clock))
        for _ in range(2):
            guard.invoke(lambda: (_ for _ in ()).throw(RuntimeError("x")), name="s")
        clock.advance(2)
        decision = guard.before_call("s")
        self.assertTrue(decision.allowed)
        clock.advance(41)
        guard.before_call("s")   # sweep으로 회수(세대 증가)
        guard.record("s", decision.permit, Outcome.SUCCESS, 0.1)
        status = guard.status("s")[0]
        self.assertEqual(status.state, "open")
        self.assertIn("CG-W003", {e.code for e in guard.events("s", 20)})
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
