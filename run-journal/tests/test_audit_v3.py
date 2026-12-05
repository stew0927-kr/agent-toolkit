"""T159~T168 — the v3 audit findings (M-1~M-5, N-1, N-2, N-4, N-5)."""

from __future__ import annotations

import os
import unittest

from run_journal.doctor import run_doctor
from run_journal.errors import exit_for
from support import Base


class AuditV3Tests(Base):
    def test_t159_pure_zero_without_intent_is_uncertain(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)          # pure=0, no --no-intent
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)
        row = self.step_row("a")
        self.assertEqual(row["state"], "TIMED_OUT")
        self.assertEqual(int(row["may_have_run"]), 1)
        step = self.j.current_step("r", "a")
        self.assertEqual(step.effect(self.clock.wall()), "UNCERTAIN")
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps WHERE run_id='r'"), 1)
        self.assertNotEqual(token, "")

    def test_t160_declared_no_intent_is_safely_requeued(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10, no_intent=True)
        self.clock.advance(11)
        outcome = self.claim("a", no_intent=True)
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.step.generation, 2)
        self.assertEqual(self.step_row("a", 1)["state"], "TIMED_OUT")
        self.assertEqual(int(self.step_row("a", 1)["may_have_run"]), 0)
        self.assertNotEqual(token, "")

    def test_t161_retryable_applied_and_pending_guards(self) -> None:
        self.start("r", ["a", "b"])
        token = self.token("a")
        self.assertEqual(self.error_of(lambda: self.j.fail(
            "r", "a", token=token, error="x", retryable=True,
            effect="applied")), "RJ-E109")
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")
        # PENDING + CONFIRMED -> DEAD_LETTER + 14
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.j.complete("r", "a", token=token, effect="applied", ref="e:1")
        conn = self.j.store.connect()
        conn.execute("INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,"
                     "attempt,created_at,updated_at)"
                     " VALUES('r','b',1,'PENDING','k-a',1,0,0)")
        self.assertEqual(self.exit_of(lambda: self.claim("b", key="k-a")), 14)
        self.assertEqual(self.step_row("b")["state"], "DEAD_LETTER")
        self.assertEqual(self.step_row("b")["error_code"], "effect_applied_unrecorded")

    def test_t161b_pending_with_open_intent_is_left_alone(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.j.fail("r", "a", token=token, error="x", retryable=True)
        conn = self.j.store.connect()
        conn.execute("INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,"
                     "attempt,created_at,updated_at)"
                     " VALUES('r','a',2,'PENDING','k-a',2,0,0)")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 14)
        self.assertEqual(self.step_row("a", 2)["state"], "PENDING")

    def test_t162_digest_is_mandatory_when_a_body_exists(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send",
                                       request={"amount": 100})
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun")), 17)
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun", digest="sha256:old")), 17)
        self.assertEqual(self.j.current_step("r", "a").state, "WAITING_APPROVAL")
        self.j.approve("r", "a", actor="jun", digest=info.digest)
        self.assertEqual(self.j.current_step("r", "a").state, "PENDING")

    def test_t163_integrity_codes_exit_four(self) -> None:
        self.assertEqual(exit_for("RJ-E410"), 4)
        self.assertEqual(exit_for("RJ-E411"), 4)
        self.assertEqual(exit_for("RJ-E204"), 4)
        self.assertNotEqual(exit_for("RJ-E410"), 3)
        report = run_doctor(self.j)
        codes = {check.id: check for check in report.checks}
        self.assertEqual(codes["D02"].ok, True)
        self.assertEqual(codes["D03"].ok, True)

    def test_t164_requeue_reopens_a_closed_run(self) -> None:
        self.start("r", ["a", "b"])
        token = self.token("a", pure=True)
        self.j.complete("r", "a", token=token)
        token = self.token("b", pure=True)
        self.j.fail("r", "b", token=token, error="boom")
        self.assertEqual(self.j.get_run("r").run.state, "PARTIAL")
        self.j.requeue("r", "b", actor="me", reason="fixed")
        self.assertEqual(self.j.get_run("r").run.state, "ACTIVE")
        self.assertIn("run_state_repaired", self.kinds("r"))
        info = self.j.start_run("r", planned_steps=["a", "b"])
        self.assertEqual((info.resumed, info.state), (True, "ACTIVE"))
        self.assertEqual(self.claim("b", pure=True).exit_code, 0)

    def test_t165_effect_none_raises_max_attempts(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10, max_attempts=1)
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.clock.advance(11)
        self.claim("a")
        self.j.resolve_effect("r", "a", actor="me", effect="none", reason="not sent")
        row = self.step_row("a", 2)
        self.assertGreaterEqual(int(row["max_attempts"]), 2)
        self.assertEqual(self.claim("a", max_attempts=1).exit_code, 0)

    def test_t166_anchor_is_monotonic_and_skips_heartbeats(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=100)
        anchor_path = self.j.store.anchor.path
        with open(anchor_path, encoding="utf-8") as handle:
            before = handle.read()
        self.clock.advance(1)
        self.j.heartbeat("r", "a", token=token, extend_s=100)
        with open(anchor_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)     # N-2: no fsync on heartbeat
        written = self.j.store.anchor.write(seq=0, hash_hex="0" * 64,
                                            at=self.clock.wall())
        self.assertFalse(written)                        # never moves backwards
        self.assertIn("heartbeat", self.kinds("r"))

    def test_t167_approval_does_not_block_the_next_step(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        self.j.approve("r", "a", actor="jun", digest=info.digest)
        outcome = self.claim("a")
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.step.state, "RUNNING")

    def test_t168_key_used_by_another_step(self) -> None:
        self.start("r", ["a", "b"])
        token = self.token("a")
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.j.start_run("r2", planned_steps=["x"])
        conn = self.j.store.connect()
        token_x = "t" + "0" * 31
        conn.execute(
            "INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,attempt,"
            "owner,lease_token,lease_expires_at,created_at,updated_at)"
            " VALUES('r2','x',1,'RUNNING','k-a',1,'tester',?,?,?,?)",
            (token_x, self.clock.wall() + 600, self.clock.wall(), self.clock.wall()))
        self.assertEqual(self.error_of(lambda: self.j.reserve_intent(
            "r2", "x", token=token_x, external_key="e1")), "RJ-E313")
        self.assertEqual(self.count("SELECT COUNT(*) FROM intents"), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
