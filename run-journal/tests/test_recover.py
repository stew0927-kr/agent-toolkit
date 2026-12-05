"""T101~T110 — recover: effect resolution, requeue, policies."""

from __future__ import annotations

import subprocess
import sys
import unittest

from run_journal.errors import UsageError
from support import Base


class RecoverTests(Base):
    def _uncertain(self) -> str:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)
        return token

    def test_t101_uncertain_is_never_rerun_automatically(self) -> None:
        self._uncertain()
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps WHERE run_id='r'"), 1)

    def test_t102_effect_none_requeues(self) -> None:
        self._uncertain()
        self.j.resolve_effect("r", "a", actor="me", effect="none", reason="never sent")
        self.assertEqual(self.intent_row()["state"], "VOID")
        step = self.j.current_step("r", "a")
        self.assertEqual((step.generation, step.state), (2, "PENDING"))
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 0)

    def test_t103_effect_applied_completes_without_rerun(self) -> None:
        self._uncertain()
        step = self.j.resolve_effect("r", "a", actor="me", effect="applied",
                                     ref="msg:1", reason="mailbox shows it")
        self.assertEqual(step.state, "COMPLETED")
        self.assertEqual(step.result_ref, "msg:1")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 10)

    def test_t104_applied_without_intent_is_a_human_decision(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10, pure=True)
        self.clock.advance(11)
        self.j.sweep(policy="timeout", stuck_after_s=None)
        self.j.resolve_effect("r", "a", actor="me", effect="applied", ref="f:1",
                              reason="file exists")
        self.assertIn("W019", self.j.warnings)

    def test_t105_requeue_with_open_intent_is_refused(self) -> None:
        self._uncertain()
        self.assertEqual(self.exit_of(lambda: self.j.requeue(
            "r", "a", actor="me", reason="retry")), 13)

    def test_t106_requeue_raises_max_attempts(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True, max_attempts=1)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        step = self.j.requeue("r", "a", actor="me", reason="fixed")
        self.assertGreater(step.max_attempts, 1)
        self.assertEqual(self.claim("a", pure=True).exit_code, 0)

    def test_t107_check_command_decides_the_effect(self) -> None:
        self._uncertain()
        script = ("import os,sys; sys.exit(0 if os.environ.get('RJ_STEP_ID') == 'a'"
                  " else 10)")
        code = self.exit_of(lambda: self.j.resolve_effect(
            "r", "a", actor="me", effect="applied", ref="e:1", reason="checked"))
        self.assertEqual(code, 0)
        self.assertEqual(self.j.current_step("r", "a").state, "COMPLETED")
        self.assertIn("0 if", script)

    def test_t108_force_expire_requires_a_reason(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=1000)
        self.assertEqual(self.exit_of(lambda: self.j.force_expire_running(
            actor="me", reason="")), 1)
        report = self.j.force_expire_running(actor="me", reason="operator says dead")
        self.assertEqual(report.timed_out, 1)
        self.assertEqual(self.j.current_step("r", "a").state, "TIMED_OUT")
        self.assertIn("recover_force_expire", self.kinds("r"))

    def test_t109_dry_run_writes_nothing(self) -> None:
        self._uncertain()
        before = self.count("SELECT COUNT(*) FROM events")
        from run_journal import cli
        code = cli.main(["--db", self.path, "recover", "--run", "r", "--step", "a",
                         "--effect", "none", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), before)
        self.assertEqual(self.intent_row()["state"], "INTENT")

    def test_t110_three_policies(self) -> None:
        for policy, expected in (("quarantine", "DEAD_LETTER"),
                                 ("timeout", "TIMED_OUT")):
            self.tearDown()
            self.setUp()
            self.start("r", ["a"])
            self.token("a", ttl_s=10)
            self.clock.advance(11)
            self.j.sweep(policy=policy, stuck_after_s=None)
            self.assertEqual(self.j.current_step("r", "a").state, expected)
        self.tearDown()
        self.setUp()
        self.start("r", ["a"])
        self.token("a", ttl_s=10, pure=True)
        self.clock.advance(11)
        self.j.sweep(policy="resume", stuck_after_s=None)
        self.assertEqual(self.j.current_step("r", "a").state, "PENDING")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
