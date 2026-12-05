"""Shared fixtures for the run-journal test-suite.

Every test gets its own file DB (never ``:memory:``, which silently ignores WAL)
and a ``ManualClock``, so nothing sleeps and nothing depends on the wall clock.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from run_journal.clock import ManualClock
from run_journal.errors import RunJournalError
from run_journal.journal import Journal


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="rj-test-")
        self.path = os.path.join(self.dir, "journal.db")
        self.clock = ManualClock()
        self.j = Journal(self.path, clock=self.clock)
        self.j.init()
        self.run_id = "r"

    def tearDown(self) -> None:
        try:
            self.j.close()
        except Exception:  # noqa: BLE001 - teardown must not mask a failure
            pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- helpers -------------------------------------------------------
    def start(self, run: str = "r", steps=(), **kwargs):
        self.run_id = run
        return self.j.start_run(run, planned_steps=list(steps), **kwargs)

    def claim(self, step: str = "a", key: str | None = None, run: str | None = None,
              **kwargs):
        return self.j.claim_step(run or self.run_id, step, key=key or f"k-{step}",
                                 **kwargs)

    def token(self, step: str = "a", key: str | None = None, run: str | None = None,
              **kwargs):
        outcome = self.claim(step, key, run, **kwargs)
        if outcome.lease is None:  # pragma: no cover - test bug
            raise AssertionError(f"no lease: {outcome.outcome}")
        return outcome.lease.token

    def exit_of(self, fn) -> int:
        try:
            result = fn()
        except RunJournalError as exc:
            return exc.exit_code
        return int(getattr(result, "exit_code", 0))

    def error_of(self, fn) -> str:
        try:
            fn()
        except RunJournalError as exc:
            return exc.code
        raise AssertionError("no error raised")

    def sql(self, query: str, params=()):
        return self.j.store.connect().execute(query, params).fetchall()

    def one(self, query: str, params=()):
        rows = self.sql(query, params)
        return rows[0] if rows else None

    def count(self, query: str, params=()) -> int:
        row = self.one(query, params)
        return int(row[0]) if row else 0

    def kinds(self, run: str | None = None) -> list[str]:
        if run is None:
            return [r["kind"] for r in self.sql("SELECT kind FROM events ORDER BY seq")]
        return [r["kind"] for r in self.sql(
            "SELECT kind FROM events WHERE run_id=? ORDER BY seq", (run,))]

    def step_row(self, step: str = "a", generation: int = 1, run: str = "r"):
        return self.one("SELECT * FROM steps WHERE run_id=? AND step_id=? AND generation=?",
                        (run, step, generation))

    def intent_row(self, key: str | None = None):
        return self.one("SELECT * FROM intents WHERE idempotency_key=?",
                        (key or "k-a",))
