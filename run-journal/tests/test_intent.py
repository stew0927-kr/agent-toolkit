"""T49~T60 — intents and the derived effect (M-1)."""

from __future__ import annotations

import unittest

from run_journal.models import Step, derive_effect
from support import Base


class IntentTests(Base):
    def test_t49_reserve_intent(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        intent = self.j.reserve_intent("r", "a", token=token, external_key="msg-1",
                                       payload_digest="sha256:abc")
        self.assertEqual(intent.state, "INTENT")
        self.assertEqual(intent.revision, 1)
        self.assertIn("intent_reserved", self.kinds("r"))

    def test_t50_same_generation_same_external_key_is_reused(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        before = self.count("SELECT COUNT(*) FROM events")
        again = self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        self.assertEqual(again.state, "INTENT")
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), before)

    def test_t51_intent_from_another_generation_is_uncertain(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)

    def test_t52_confirmed_key_cannot_be_reserved_again(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        self.j.complete("r", "a", token=token, effect="applied", ref="m:1")
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a", pure=True)), 10)

    def test_t53_complete_applied_confirms_intent(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        step = self.j.complete("r", "a", token=token, effect="applied", ref="m:1")
        self.assertEqual(step.intent_state, "CONFIRMED")
        row = self.intent_row()
        self.assertEqual(row["state"], "CONFIRMED")
        self.assertEqual(row["result_ref"], "m:1")
        self.assertIn("intent_confirmed", self.kinds("r"))

    def test_t54_applied_without_intent_is_rejected(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.assertEqual(self.error_of(lambda: self.j.complete(
            "r", "a", token=token, effect="applied")), "RJ-E311")
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t55_no_intent_at_completion_is_rejected(self) -> None:
        """RJ-02: `--effect applied --no-intent` cannot be declared afterwards."""
        self.start("r", ["a"])
        step = self.claim("a")
        token = step.lease.token
        self.assertEqual(self.error_of(lambda: self.j.complete(
            "r", "a", token=token, effect="applied", no_intent=True)), "RJ-E311")
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")
        self.assertEqual(0, self.count("SELECT COUNT(*) FROM steps WHERE state='COMPLETED'"))

    def test_t55b_step_declared_no_intent_completes_with_warning(self) -> None:
        """`step --no-intent` (declared before the run) is the way to say it."""
        self.start("r", ["a"])
        step = self.claim("a", no_intent=True)
        token = step.lease.token
        self.j.complete("r", "a", token=token, effect="applied")
        self.assertIn("W017", self.j.warnings)
        self.assertIn("W021", self.j.warnings)      # no --ref (N-6)
        self.assertEqual(int(self.step_row("a")["intent_free"]), 1)
        self.assertEqual("NONE", self.j.current_step("r", "a").effect(self.clock.wall()))

    def test_t56_fail_none_voids_the_intent(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="msg-1")
        self.j.fail("r", "a", token=token, error="nope", effect="none")
        self.assertEqual(self.intent_row()["state"], "VOID")

    def test_t57_fail_unknown_and_applied(self) -> None:
        self.start("r", ["a", "b"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        step = self.j.fail("r", "a", token=token, error="boom", effect="unknown")
        self.assertEqual(step.intent_state, "INTENT")
        self.assertTrue(step.may_have_run)
        token = self.token("b")
        self.j.reserve_intent("r", "b", token=token, external_key="e2")
        step = self.j.fail("r", "b", token=token, error="boom", effect="applied",
                           ref="e:2")
        self.assertEqual(step.intent_state, "CONFIRMED")
        self.assertTrue(step.may_have_run)

    def test_t58_void_can_be_reserved_again(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.j.fail("r", "a", token=token, error="x", effect="none")
        self.j.resolve_effect("r", "a", actor="me", effect="none", reason="nothing left")
        token = self.token("a")
        intent = self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.assertEqual(intent.state, "INTENT")
        self.assertGreaterEqual(intent.revision, 2)

    def test_t59_complete_none_voids_intent_with_warning(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.j.complete("r", "a", token=token, effect="none")
        self.assertIn("W018", self.j.warnings)
        self.assertEqual(self.intent_row()["state"], "VOID")

    def test_t60_effect_derivation_table(self) -> None:
        self.assertEqual(derive_effect(state="RUNNING", pure=False, intent_free=False,
                                       may_have_run=False, intent_state="INTENT",
                                       lease_valid=True), "IN_FLIGHT")
        self.assertEqual(derive_effect(state="TIMED_OUT", pure=False, intent_free=False,
                                       may_have_run=True, intent_state="INTENT",
                                       lease_valid=False), "UNCERTAIN")
        self.assertEqual(derive_effect(state="COMPLETED", pure=False, intent_free=False,
                                       may_have_run=True, intent_state="CONFIRMED",
                                       lease_valid=False), "APPLIED")
        self.assertEqual(derive_effect(state="FAILED", pure=False, intent_free=False,
                                       may_have_run=False, intent_state="VOID",
                                       lease_valid=False), "NONE")
        self.assertEqual(derive_effect(state="TIMED_OUT", pure=False, intent_free=False,
                                       may_have_run=True, intent_state=None,
                                       lease_valid=False), "UNCERTAIN")
        self.assertEqual(derive_effect(state="TIMED_OUT", pure=True, intent_free=False,
                                       may_have_run=False, intent_state=None,
                                       lease_valid=False), "NONE")
        self.assertEqual(derive_effect(state="PENDING", pure=False, intent_free=False,
                                       may_have_run=False, intent_state=None,
                                       lease_valid=False), "NONE")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
