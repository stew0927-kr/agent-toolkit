"""T65~T70 — failure reporting and retry generations."""

from __future__ import annotations

import unittest

from run_journal.errors import UsageError
from support import Base


class FailTests(Base):
    def test_t65_default_fail_is_unknown_effect(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        step = self.j.fail("r", "a", token=token, error="boom")
        self.assertEqual(step.state, "FAILED")
        self.assertEqual(step.effect(self.clock.wall()), "UNCERTAIN")
        self.assertTrue(step.may_have_run)

    def test_t66_fail_none_allows_retry(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        step = self.j.fail("r", "a", token=token, error="boom", effect="none")
        self.assertEqual(step.effect(self.clock.wall()), "NONE")
        self.assertFalse(step.may_have_run)

    def test_t67_retries_exhausted_becomes_dead_letter(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True, max_attempts=1)
        step = self.j.fail("r", "a", token=token, error="boom", retryable=True)
        self.assertEqual(step.state, "DEAD_LETTER")
        self.assertEqual(step.error_code, "retries_exhausted")

    def test_t68_duplicate_fail_is_ignored(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom")
        before = self.count("SELECT COUNT(*) FROM events")
        step = self.j.fail("r", "a", token=token, error="boom")
        self.assertEqual(step.state, "FAILED")
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), before)
        self.assertIn("W022", self.j.warnings)

    def test_t69_fail_after_complete_is_fenced(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.complete("r", "a", token=token)
        self.assertEqual(self.exit_of(lambda: self.j.fail(
            "r", "a", token=token, error="late")), 13)

    def test_t70_retry_with_open_intent_never_gets_a_new_generation(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        step = self.j.fail("r", "a", token=token, error="boom", retryable=True)
        self.assertEqual(step.state, "FAILED")
        self.assertEqual(step.generation, 1)
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps WHERE run_id='r'"), 1)
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)
        with self.assertRaises(UsageError) as ctx:
            self.j.fail("r", "a", token=token, error="x", retryable=True,
                        effect="applied")
        self.assertEqual(ctx.exception.code, "RJ-E109")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
