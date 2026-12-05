"""T27~T34 — runs: start, resume, plan handling."""

from __future__ import annotations

import unittest

from run_journal.errors import UsageError
from support import Base


class RunTests(Base):
    def test_t27_start_creates_active_run_with_plan(self) -> None:
        info = self.start("daily", ["fetch", "send"])
        self.assertTrue(info.created)
        self.assertEqual(info.state, "ACTIVE")
        self.assertEqual(list(info.plan_steps), ["fetch", "send"])
        self.assertIn("run_created", self.kinds("daily"))
        row = self.one("SELECT * FROM runs WHERE run_id='daily'")
        self.assertEqual(row["state"], "ACTIVE")

    def test_t28_start_existing_run_resumes_without_events(self) -> None:
        self.start("daily", ["fetch"])
        before = self.count("SELECT COUNT(*) FROM events")
        info = self.start("daily", ["fetch"])
        self.assertTrue(info.resumed)
        self.assertFalse(info.created)
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), before)

    def test_t29_start_finished_run_is_already_done(self) -> None:
        self.start("daily", ["a"])
        token = self.token("a", pure=True)
        self.j.complete("daily", "a", token=token)
        self.assertEqual(self.exit_of(lambda: self.start("daily", ["a"])), 10)

    def test_t30_run_id_format(self) -> None:
        for bad in ("", " has space", "-leading", "x" * 200, "한글"):
            with self.assertRaises(UsageError) as ctx:
                self.start(bad)
            self.assertEqual(ctx.exception.code, "RJ-E102")

    def test_t31_plan_duplicates_and_too_many(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            self.start("r", ["a", "a"])
        self.assertEqual(ctx.exception.code, "RJ-E102")
        with self.assertRaises(UsageError) as ctx:
            self.start("r2", [f"s{i}" for i in range(201)])
        self.assertEqual(ctx.exception.code, "RJ-E102")

    def test_t32_meta_size_limit(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            self.start("r", [], meta={"blob": "x" * 9000})
        self.assertEqual(ctx.exception.code, "RJ-E108")

    def test_t33_different_steps_keeps_the_stored_plan(self) -> None:
        self.start("r", ["a", "b"])
        info = self.start("r", ["a", "c"])
        self.assertIn("W004", info.warnings)
        row = self.one("SELECT plan_steps FROM runs WHERE run_id='r'")
        self.assertEqual(row["plan_steps"], '["a","b"]')

    def test_t34_step_outside_plan_is_unplanned_and_warns(self) -> None:
        self.start("r", ["a"])
        self.claim("z", pure=True)
        row = self.step_row("z")
        self.assertEqual(int(row["planned"]), 0)
        self.assertIn("W003", self.j.warnings)
        self.assertIn("note", self.kinds("r"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
