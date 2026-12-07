"""최종 감사(F-1·M-1~M-4·N-1~N-5) 회귀 — 코드가 다시 무너지지 않게 고정한다."""

from __future__ import annotations

import http.server
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests.helpers import ROOT, TempDirMixin, make_guard, parse_json, run_cli

from circuit_guard.breaker import Breaker
from circuit_guard.bulkhead import LeaseBulkhead
from circuit_guard.clock import RealClock, Session
from circuit_guard.deadline import Deadline
from circuit_guard.errors import ConfigError, StoreBusy, StoreError
from circuit_guard.guard import Guard
from circuit_guard.http_adapter import http_get
from circuit_guard.policy import (BreakerPolicy, BulkheadPolicy, GuardConfig, from_dict,
                                  validate_bulkhead)
from circuit_guard.store.base import Permit, Sample
from circuit_guard.store.sqlite import SqliteStore

PY = sys.executable


def lease_config(limit: int = 1, ttl: float = 5.0, *, max_elapsed: float = 5.0) -> GuardConfig:
    return GuardConfig(
        breakers={"s": BreakerPolicy(timeout=2.0, max_elapsed=max_elapsed, slow_after=0.5,
                                     minimum_calls=10 ** 9)},
        bulkheads={"s": BulkheadPolicy(limit=limit, queue=0, queue_wait=0.0, mode="lease",
                                       lease_ttl=ttl)})


def hb_threads() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name.startswith("cg-hb-"))


class LeaseReleaseTests(TempDirMixin, unittest.TestCase):
    """F-1 — 정상 완료 뒤 lease/heartbeat가 남지 않는다."""

    def test_f1_invoke_releases_slot_every_call(self) -> None:
        guard = Guard.open(lease_config(limit=1, ttl=5.0), db=self.db_path("lease.db"))
        outcomes = []
        leases = []
        for index in range(3):
            result = guard.invoke(lambda index=index: index, name="s")
            outcomes.append(str(result.outcome))
            leases.append(guard.store.lease_count("s", guard.clock.wall()))
        self.assertEqual(outcomes, ["success", "success", "success"])
        self.assertEqual(leases, [0, 0, 0])
        guard.close(wait=True, timeout=2.0)
        self.assertEqual(hb_threads(), 0)

    def test_f1_lease_is_released_before_completion_signal(self) -> None:
        guard = Guard.open(lease_config(limit=1, ttl=5.0), db=self.db_path("order.db"))
        try:
            for _ in range(4):
                self.assertEqual(str(guard.invoke(lambda: 1, name="s").outcome), "success")
                self.assertEqual(guard.store.lease_count("s", guard.clock.wall()), 0)
        finally:
            guard.close(wait=True, timeout=2.0)

    def test_f1_cli_three_sequential_runs(self) -> None:
        db = self.db_path("cli.db")
        config = self.db_path("cli.json")
        with open(config, "w", encoding="utf-8") as handle:
            json.dump({"version": 1,
                       "defaults": {"timeout": 3.0, "max_elapsed": 5.0, "slow_after": 1.0},
                       "breakers": {"job": {"timeout": 3.0, "max_elapsed": 5.0,
                                            "slow_after": 1.0}},
                       "bulkheads": {"job": {"limit": 1, "queue": 0, "queue_wait": 0.0,
                                             "mode": "lease", "lease_ttl": 35.0}}}, handle)
        codes = [run_cli(["--db", db, "--config", config, "--json", "run", "--name", "job",
                          "--", PY, "-c", "pass"]).returncode for _ in range(3)]
        self.assertEqual(codes, [0, 0, 0])
        store = SqliteStore(db)
        try:
            self.assertEqual(store.lease_count("job", time.time()), 0)
        finally:
            store.close()

    def test_f1_close_during_in_flight_call_does_not_crash(self) -> None:
        child = r"""
import os, sys, threading, time
sys.path.insert(0, os.environ["CG_REPO"])
from circuit_guard import Guard, GuardConfig, BreakerPolicy, BulkheadPolicy
cfg = GuardConfig(
    breakers={"s": BreakerPolicy(timeout=3.0, max_elapsed=5.0, slow_after=1.0,
                                 minimum_calls=10**9)},
    bulkheads={"s": BulkheadPolicy(limit=1, queue=0, queue_wait=0.0, mode="lease",
                                   lease_ttl=0.5)})
g = Guard.open(cfg, db=os.path.join(os.environ["CG_DIR"], "x.db"))
t = threading.Thread(target=lambda: g.invoke(lambda: time.sleep(0.4), name="s"))
t.start()
time.sleep(0.1)
g.close(wait=False)     # 워커가 아직 SQLite를 쓰는 중
print("closed", flush=True)
os._exit(0)
"""
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        for _ in range(3):
            directory = tempfile.mkdtemp(prefix="cg-close-")
            env["CG_REPO"] = ROOT
            env["CG_DIR"] = directory
            proc = subprocess.run([PY, "-c", child], capture_output=True, text=True,
                                  env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
            self.assertEqual(proc.stdout.strip(), "closed")


class ClassifyRegressionTests(TempDirMixin, unittest.TestCase):
    """M-1 — 429 + 해석 불가 Retry-After가 NameError 없이 CG-W010으로 남는다."""

    def test_m1_garbage_retry_after_is_failure_with_warning(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(429)
                self.send_header("Retry-After", "in a bit")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(b"x")

            def log_message(self, *args) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/"
            guard = Guard.open(GuardConfig(breakers={"c": BreakerPolicy(
                timeout=2.0, max_elapsed=3.0, slow_after=1.0, minimum_calls=1)}),
                db=self.db_path("m1.db"))

            def call() -> object:
                return http_get(url, deadline=Deadline(3.0, RealClock()))

            result = guard.invoke(call, name="c")
            self.assertEqual(str(result.outcome), "failure")
            self.assertIn("CG-W010", result.warnings)
            guard.close(wait=False)
        finally:
            server.shutdown()
            server.server_close()


class StoreBusyTests(TempDirMixin, unittest.TestCase):
    """M-2·M-3 — 잠금 대기가 호출 데드라인을 넘지 않고, 원 예외가 새지 않는다."""

    def test_m2_transaction_wait_is_bounded_by_deadline(self) -> None:
        db = self.db_path("busy.db")
        store = SqliteStore(db)
        holder = sqlite3.connect(db, timeout=0.1, isolation_level=None)
        holder.execute("PRAGMA journal_mode=WAL")
        holder.execute("BEGIN IMMEDIATE")
        try:
            started = time.monotonic()
            with self.assertRaises(StoreBusy):
                with store.transaction(deadline=Deadline(0.3, RealClock())):
                    store.insert_breaker("x", 1.0)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.3 + 0.35)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
            store.close()

    def test_m3_record_turns_operational_error_into_store_busy(self) -> None:
        class LockedStore:
            def transaction(self, *args, **kwargs):
                raise StoreBusy("database is locked")

            def append_event(self, event):
                raise sqlite3.OperationalError("database is locked")

        clock = RealClock()
        breaker = Breaker(LockedStore(), clock, lambda name: BreakerPolicy(), Session.new(clock))
        permit = Permit("s", 0, "owner", "normal", "closed", clock.wall())
        sample = Sample(ts=clock.wall(), duration=0.1, outcome="success", slow=False)
        with self.assertRaises(StoreBusy):
            breaker.record("s", permit, sample)


class ChunkedTests(unittest.TestCase):
    """M-4 — chunked 응답 본문을 프레이밍 없이 돌려준다."""

    def test_m4_chunked_body_decoded(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n")

            def log_message(self, *args) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/"
            result = http_get(url, deadline=Deadline(3.0, RealClock()))
            self.assertEqual(result.status, 200)
            self.assertEqual(result.body, b"hello world")
            self.assertFalse(result.truncated)
        finally:
            server.shutdown()
            server.server_close()


class ContractRegressionTests(TempDirMixin, unittest.TestCase):
    """N-1~N-5."""

    def test_n1_cli_unknown_json_matches_process_exit(self) -> None:
        db = self.db_path("busy-cli.db")
        SqliteStore(db).close()
        holder = sqlite3.connect(db, timeout=0.1, isolation_level=None)
        holder.execute("PRAGMA journal_mode=WAL")
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("UPDATE meta SET value=value WHERE key='created_at'")
        try:
            completed = run_cli(["--db", db, "--json", "run", "--name", "x", "--max-elapsed", "0.8",
                                 "--timeout", "0.8", "--slow-after", "0.3",
                                 "--", PY, "-c", "pass"])
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(completed.returncode, 6, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["outcome"], "unknown")
        self.assertEqual(payload["exit_code"], 6)
        self.assertIn("CG-W018", payload["warnings"])

    def test_n2_run_json_has_deadline_and_bulkhead(self) -> None:
        completed = run_cli(["--json", "run", "--db", self.db_path("n2.db"), "--name", "s",
                             "--", PY, "-c", "pass"])
        payload = parse_json(completed)
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        self.assertEqual(set(payload["deadline"]), {"budget_s", "elapsed_s", "remaining_s"})
        self.assertGreater(payload["deadline"]["budget_s"], 0)
        self.assertEqual(set(payload["bulkhead"]), {"running", "queued", "stuck"})

    def test_n3_invoke_accepts_deadline_keyword_for_callee(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=10 ** 9))
        marker = Deadline(1.0, guard.clock)

        def fetch(url: str, deadline=None) -> object:
            return (url, deadline)

        result = guard.invoke(fetch, "http://x/", name="s", deadline=marker)
        self.assertEqual(str(result.outcome), "success")
        self.assertEqual(result.value, ("http://x/", marker))
        guard.close(wait=False)

    def test_n4_lease_ttl_compared_with_breaker_max_elapsed(self) -> None:
        config, issues = from_dict({
            "version": 1,
            "defaults": {"max_elapsed": 30.0},
            "breakers": {"job": {"max_elapsed": 5.0, "timeout": 2.0, "slow_after": 1.0}},
            "bulkheads": {"job": {"mode": "lease", "lease_ttl": 30.0}},
        })
        self.assertNotIn("CG-E105", [issue.code for issue in issues])
        self.assertEqual(validate_bulkhead(BulkheadPolicy(mode="lease", lease_ttl=10.0),
                                           max_elapsed=30.0)[0].code, "CG-E105")

    def test_n4_run_process_validates_lease_ttl(self) -> None:
        completed = run_cli(["--db", self.db_path("n4.db"), "run", "--name", "s",
                             "--bulkhead-mode", "lease", "--lease-ttl", "1",
                             "--max-elapsed", "5", "--", PY, "-c", "pass"])
        self.assertEqual(completed.returncode, 1, completed.stderr.decode())

    def test_n5_ignored_response_adds_no_sample(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=2, ignore_exceptions=(ValueError,)))
        result = guard.invoke(lambda: (_ for _ in ()).throw(ValueError("4xx")), name="s")
        self.assertEqual(str(result.outcome), "ignored")
        self.assertEqual(guard.store.sample_count("s"), 0)
        guard.close(wait=False)


class Cycle2StoreErrorTests(TempDirMixin, unittest.TestCase):
    """audit G1 — 호출이 끝난 뒤 record가 실패해도 결과를 잃지 않는다."""

    def test_record_store_error_keeps_the_call_result(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=10))
        guard.invoke(lambda: 1, name="s")

        def broken(*_args, **_kwargs):
            raise StoreError("disk image is malformed", sqlite_code="SQLITE_CORRUPT")

        original = guard.breaker.record
        guard.breaker.record = broken   # type: ignore[assignment]
        try:
            result = guard.invoke(lambda: 41, name="s")
        finally:
            guard.breaker.record = original   # type: ignore[assignment]
        self.assertEqual(result.value, 41)
        self.assertEqual(str(result.outcome), "success")
        self.assertIn("CG-W018", result.warnings)
        guard.close(wait=False)

    def test_raw_sqlite_error_is_repackaged_as_store_error(self) -> None:
        store = SqliteStore(self.db_path("corrupt.db"))
        try:
            store.open()
            with self.assertRaises(StoreError) as context:
                with store.transaction():
                    raise sqlite3.DatabaseError("disk image is malformed")
            self.assertNotIsInstance(context.exception, sqlite3.Error)
        finally:
            store.close()

    def test_busy_sqlite_error_is_still_store_busy(self) -> None:
        store = SqliteStore(self.db_path("busy2.db"))
        try:
            store.open()
            with self.assertRaises(StoreBusy):
                with store.transaction():
                    raise sqlite3.OperationalError("database is locked")
        finally:
            store.close()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
