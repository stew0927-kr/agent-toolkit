"""T121~T128 — real processes, one database: the CAS must pick one winner."""

from __future__ import annotations

import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time
import unittest

from run_journal.clock import ManualClock
from run_journal.journal import Journal
from support import Base

BASE_WALL = 1_760_000_000.0


def _open(path: str, wall: float | None = None) -> Journal:
    clock = ManualClock(wall0=BASE_WALL if wall is None else wall)
    journal = Journal(path, clock=clock, anchor_enabled=False)
    return journal


def take_over(path: str, queue) -> None:
    journal = _open(path, BASE_WALL + 10)
    try:
        outcome = journal.claim_step("r", "a", key="k-a", pure=True)
        queue.put(outcome.exit_code)
    except Exception as exc:  # noqa: BLE001
        queue.put(getattr(exc, "exit_code", -1))
    finally:
        journal.close()


def two_runs_worker(path: str, run_id: str, queue) -> None:
    """자식 프로세스 하나가 런 하나를 끝까지 진행한다(T126).

    Windows는 spawn으로 띄우므로 타깃이 pickle 가능한 모듈 수준이어야 한다.
    """
    journal = _open(path)
    try:
        journal.start_run(run_id, planned_steps=["a", "b"])
        for step in ("a", "b"):
            token = journal.claim_step(run_id, step, key=f"k-{step}",
                                       pure=True).lease.token
            journal.complete(run_id, step, token=token)
        queue.put(journal.get_run(run_id).run.state)
    finally:
        journal.close()


def sweep_worker(path: str, queue) -> None:
    """자식 프로세스 하나가 타임아웃 스윕을 실행한다(T127)."""
    journal = _open(path, BASE_WALL + 20)
    try:
        queue.put(journal.sweep(policy="timeout", stuck_after_s=None).timed_out)
    finally:
        journal.close()


def beat(path: str, token: str, count: int, queue) -> None:
    journal = _open(path)
    ok = 0
    try:
        for _ in range(count):
            try:
                journal.heartbeat("r", "a", token=token, extend_s=1000)
                ok += 1
            except Exception:  # noqa: BLE001
                pass
    finally:
        journal.close()
    queue.put(ok)


def make_runs(path: str, count: int, prefix: str, queue) -> None:
    journal = _open(path, BASE_WALL + 100 + int(prefix[-1]))
    ok = 0
    try:
        for i in range(count):
            try:
                journal.start_run(f"{prefix}-{i}")
                ok += 1
            except Exception:  # noqa: BLE001
                pass
    finally:
        journal.close()
    queue.put(ok)


class MultiProcessTests(Base):
    def test_t121_eight_processes_only_one_takes_over(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=5, pure=True)
        queue = mp.Queue()
        procs = [mp.Process(target=take_over, args=(self.path, queue)) for _ in range(8)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(60)
        codes = [queue.get() for _ in procs]
        self.assertEqual(codes.count(0), 1, codes)

    def test_t122_heartbeat_counter_loses_nothing(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=1000)
        queue = mp.Queue()
        procs = [mp.Process(target=beat, args=(self.path, token, 25, queue))
                 for _ in range(4)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(60)
        total = sum(queue.get() for _ in procs)
        self.assertEqual(total, 100)
        row = self.step_row("a")
        self.assertEqual(int(row["heartbeat_count"]), 100)

    def test_t123_four_processes_share_one_chain(self) -> None:
        queue = mp.Queue()
        procs = [mp.Process(target=make_runs, args=(self.path, 50, f"p{i}", queue))
                 for i in range(4)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(120)
        total = sum(queue.get() for _ in procs)
        self.assertEqual(total, 200)
        report = self.j.inspect_chain()
        self.assertTrue(report["ok"], report["problems"][:3])
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs"), 200)
        seqs = [int(r["seq"]) for r in self.sql("SELECT seq FROM events ORDER BY seq")]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))

    def test_t124_busy_contention_never_corrupts(self) -> None:
        queue = mp.Queue()
        procs = [mp.Process(target=make_runs, args=(self.path, 25, f"b{i}", queue))
                 for i in range(4)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(120)
        total = sum(queue.get() for _ in procs)
        self.assertGreater(total, 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs"), total)
        runs_created = self.count(
            "SELECT COUNT(*) FROM events WHERE kind='run_created'")
        self.assertEqual(runs_created, total)

    @unittest.skipIf(os.name != "posix", "kill -9 / SIGKILL is POSIX only")
    def test_t125_killed_worker_is_recovered_by_the_lease(self) -> None:
        self.start("r", ["a"])
        script = (
            "import sys; sys.path.insert(0, %r)\n"
            "from run_journal.clock import ManualClock\n"
            "from run_journal.journal import Journal\n"
            "j = Journal(%r, clock=ManualClock(wall0=%f), anchor_enabled=False)\n"
            "j.claim_step('r','a',key='k-a',pure=True,ttl_s=5)\n"
            "print('claimed', flush=True)\n"
            "import time; time.sleep(60)\n"
        ) % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), self.path,
             BASE_WALL)
        proc = subprocess.Popen([sys.executable, "-c", script],
                                stdout=subprocess.PIPE, text=True)
        try:
            line = proc.stdout.readline()
            self.assertIn("claimed", line)
            os.kill(proc.pid, signal.SIGKILL)
        finally:
            proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()
        self.j = Journal(self.path, clock=ManualClock(wall0=BASE_WALL + 10))
        report = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(report.timed_out, 1)
        self.assertEqual(self.j.current_step("r", "a").state, "TIMED_OUT")

    def test_t126_two_runs_in_two_processes(self) -> None:
        queue = mp.Queue()
        procs = [mp.Process(target=two_runs_worker, args=(self.path, f"run{i}", queue))
                 for i in range(2)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(60)
        states = sorted(queue.get() for _ in procs)
        self.assertEqual(states, ["COMPLETED", "COMPLETED"])
        self.assertTrue(self.j.inspect_chain()["ok"])

    def test_t127_two_watchdogs_and_a_worker(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=10)
        self.clock.advance(11)

        queue = mp.Queue()
        procs = [mp.Process(target=sweep_worker, args=(self.path, queue)) for _ in range(2)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(60)
        total = sum(queue.get() for _ in procs)
        self.assertEqual(total, 1)

    def test_t128_two_hundred_events_verify_under_a_second(self) -> None:
        self.start("r", [f"s{i}" for i in range(20)])
        for i in range(20):
            token = self.token(f"s{i}", pure=True)
            self.j.complete("r", f"s{i}", token=token)
        started = time.monotonic()
        report = self.j.inspect_chain()
        elapsed = time.monotonic() - started
        self.assertTrue(report["ok"])
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
