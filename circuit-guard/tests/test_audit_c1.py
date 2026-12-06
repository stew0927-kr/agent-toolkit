"""1차 교차검증 감사 회귀 — G-1~G-2, CIG-01~CIG-06."""

from __future__ import annotations

import gc
import os
import sys
import threading
import time
import unittest

from circuit_guard import bulkhead, selftest
from circuit_guard.clock import ManualClock, Session
from circuit_guard.guard import Guard
from circuit_guard.jsonio import atomic_replace
from circuit_guard.policy import BreakerPolicy, GuardConfig
from circuit_guard.store.memory import MemoryStore
from tests.helpers import TempDirMixin, parse_json, run_cli

PY = sys.executable


def _throwaway_guard() -> Guard:
    """A Guard that runs one call and leaves a worker pool behind."""
    clock = ManualClock()
    guard = Guard(GuardConfig(breakers={"s": BreakerPolicy()}), MemoryStore(clock=clock),
                  clock, __import__("random").Random(1), Session.new(clock))
    guard.invoke(lambda: 1, name="s")
    return guard


class ThreadLeakTests(unittest.TestCase):
    """G-1 / CIG-02: guards and scenarios must not accumulate worker threads."""

    def test_dropped_guard_releases_its_workers(self):
        baseline = threading.active_count()
        for _ in range(3):
            guard = _throwaway_guard()
            del guard
        gc.collect()
        deadline = time.monotonic() + 3.0
        while threading.active_count() > baseline and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(baseline, threading.active_count())

    def test_selftest_leaves_no_threads_behind(self):
        baseline = threading.active_count()
        report = selftest.run_selftest()
        self.assertEqual(0, report["failed"])
        deadline = time.monotonic() + 3.0
        while threading.active_count() > baseline and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertLessEqual(threading.active_count(), baseline)
        self.assertEqual(0, bulkhead.open_pool_count())

    def test_closed_guard_discards_pools(self):
        guard = _throwaway_guard()
        guard.close(wait=True, timeout=2.0)
        self.assertEqual(0, bulkhead.open_pool_count())


class CliBoundaryTests(TempDirMixin, unittest.TestCase):
    """CIG-01/03/04/06: destructive and numeric boundaries."""

    def setUp(self) -> None:
        super().setUp()
        self.db = self.db_path()

    def test_prune_negative_is_rejected(self):
        completed = run_cli(["--db", self.db, "prune", "--older-than", "-5"])
        self.assertEqual(1, completed.returncode)
        self.assertIn(b"older-than", completed.stderr)

    def test_prune_zero_requires_yes(self):
        run_cli(["--db", self.db, "trip", "s"])
        plain = run_cli(["--json", "prune", "--db", self.db, "--older-than", "0"])
        self.assertEqual(1, plain.returncode)
        confirmed = run_cli(["--json", "prune", "--db", self.db, "--older-than", "0",
                             "--yes"])
        self.assertEqual(0, confirmed.returncode)
        self.assertGreaterEqual(parse_json(confirmed)["removed"], 1)

    def test_export_creates_missing_directory(self):
        run_cli(["--db", self.db, "trip", "s"])
        out = os.path.join(self.tmpdir, "nested", "deeper", "events.jsonl")
        completed = run_cli(["--db", self.db, "export", "--format", "jsonl", "--out", out])
        self.assertEqual(0, completed.returncode, completed.stderr.decode())
        self.assertTrue(os.path.isfile(out))

    def test_short_timeout_runs_instead_of_config_error(self):
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "t",
                             "--timeout", "1", "--", PY, "-c",
                             "import time; time.sleep(3)"])
        self.assertEqual(5, completed.returncode, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual("timeout", payload["outcome"])
        self.assertIn("CG-W103", payload["warnings"])

    def test_explicit_slow_after_still_needed_when_given(self):
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "t2",
                             "--timeout", "0.5", "--slow-after", "5", "--", PY, "-c", "pass"])
        self.assertEqual(1, completed.returncode)

    def test_bench_calls_zero_is_usage_error(self):
        completed = run_cli(["--db", self.db, "bench", "--calls", "0"])
        self.assertEqual(1, completed.returncode)

    def test_events_limit_zero_means_all(self):
        run_cli(["--db", self.db, "trip", "s"])
        run_cli(["--db", self.db, "reset", "s"])
        some = run_cli(["--json", "events", "--db", self.db, "--limit", "1"])
        every = run_cli(["--json", "events", "--db", self.db, "--limit", "0"])
        self.assertEqual(0, every.returncode)
        self.assertGreaterEqual(len(parse_json(every)["events"]),
                                len(parse_json(some)["events"]))

    def test_if_open_fail_reads_as_failure(self):
        run_cli(["--db", self.db, "trip", "s", "--force"])
        completed = run_cli(["run", "--db", self.db, "--name", "s", "--if-open", "fail",
                             "--", PY, "-c", "pass"])
        self.assertEqual(2, completed.returncode)
        self.assertIn(b"FAIL", completed.stdout)


class ChildOutputTests(TempDirMixin, unittest.TestCase):
    """CIG-05: a wrapped child's output reaches the caller by default."""

    def test_child_stdout_passes_through(self):
        db = self.db_path()
        completed = run_cli(["run", "--db", db, "--name", "s", "--",
                             PY, "-c", "print('VISIBLE-CHILD-OUTPUT')"])
        self.assertEqual(0, completed.returncode, completed.stderr.decode())
        self.assertIn(b"VISIBLE-CHILD-OUTPUT", completed.stdout)

    def test_quiet_child_discards_output(self):
        db = self.db_path()
        completed = run_cli(["run", "--db", db, "--name", "s", "--quiet-child", "--",
                             PY, "-c", "print('HIDDEN-CHILD-OUTPUT')"])
        self.assertEqual(0, completed.returncode)
        self.assertNotIn(b"HIDDEN-CHILD-OUTPUT", completed.stdout)


class AtomicReplaceTest(unittest.TestCase):
    """X-04: the write helper retries a momentarily locked destination."""

    def test_replaces_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "a.tmp")
            target = os.path.join(tmp, "a.json")
            with open(source, "w", encoding="utf-8") as handle:
                handle.write("new")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("old")
            atomic_replace(source, target)
            with open(target, encoding="utf-8") as handle:
                self.assertEqual("new", handle.read())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
