"""T35~T48 — generations, claims and the fencing rules."""

from __future__ import annotations

import os
import re
import sqlite3
import unittest

from run_journal.doctor import run_doctor
from support import Base


class GenerationTests(Base):
    def test_t35_first_claim_creates_generation_one(self) -> None:
        self.start("r", ["a"])
        outcome = self.claim("a")
        lease = outcome.lease
        self.assertEqual(lease.generation, 1)
        self.assertEqual(lease.attempt, 1)
        self.assertEqual(len(lease.token), 32)
        self.assertEqual(outcome.step.state, "RUNNING")
        int(lease.token, 16)  # hex

    def test_t36_second_claim_while_lease_is_alive_is_fenced(self) -> None:
        self.start("r", ["a"])
        self.claim("a")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 13)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")

    def test_t37_pending_claim_uses_the_same_generation(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        self.j.approve("r", "a", actor="jun", digest=info.digest)
        outcome = self.claim("a")
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.step.generation, 1)

    def test_t38_retry_generation_and_key_change(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        self.assertEqual(self.j.current_step("r", "a").generation, 2)
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", effect="none")
        self.assertEqual(self.j.current_step("r", "a").state, "FAILED")
        outcome = self.claim("a", "brand-new-key", pure=True)
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.step.generation, 3)
        self.assertIn("key_mismatch", self.kinds("r"))

    def test_t39_generation_two_claim_keeps_generation_one_failed(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        self.claim("a", pure=True)
        self.assertEqual(self.j.current_step("r", "a").generation, 2)
        self.assertEqual(self.step_row("a", 1)["state"], "FAILED")

    def test_t40_old_worker_cannot_complete_the_new_generation(self) -> None:
        self.start("r", ["a"])
        old = self.token("a", pure=True)
        self.j.fail("r", "a", token=old, error="boom", retryable=True)
        self.claim("a", pure=True)
        self.assertEqual(self.exit_of(lambda: self.j.complete(
            "r", "a", token=old, effect="none")), 13)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")
        self.assertEqual(self.step_row("a", 1)["state"], "FAILED")

    def test_t41_old_worker_heartbeat_is_rejected(self) -> None:
        self.start("r", ["a"])
        old = self.token("a", pure=True)
        self.j.fail("r", "a", token=old, error="boom", retryable=True)
        self.claim("a", pure=True)
        self.assertEqual(self.exit_of(lambda: self.j.heartbeat("r", "a", token=old)), 13)

    def test_t42_only_the_store_reads_steps_directly(self) -> None:
        package = os.path.join(os.path.dirname(os.path.dirname(__file__)), "run_journal")
        offenders = []
        for name in sorted(os.listdir(package)):
            if not name.endswith(".py") or name == "store.py":
                continue
            with open(os.path.join(package, name), encoding="utf-8") as handle:
                text = handle.read()
            if re.search(r"FROM\s+steps", text):
                offenders.append(name)
        self.assertEqual(offenders, [])

    def test_t43_inspect_generations_lists_every_row(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        view = self.j.get_run("r", include_generations=True)
        self.assertEqual([g.generation for g in view.generations], [1, 2])
        self.assertEqual([g.state for g in view.generations], ["FAILED", "PENDING"])

    def test_t44_run_judgement_uses_current_generation_only(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        token = self.token("a", pure=True)
        self.j.complete("r", "a", token=token)
        self.assertEqual(self.j.get_run("r").run.state, "COMPLETED")
        self.assertEqual(self.exit_of(lambda: self.claim("a", pure=True)), 10)
        with self.assertRaises(sqlite3.IntegrityError):
            conn = self.j.store.connect()
            conn.execute(
                "INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,"
                "attempt,created_at,updated_at) VALUES('r','a',3,'COMPLETED','k-a',1,0,0)")

    def test_t45_two_live_generations_break_the_invariant(self) -> None:
        self.start("r", ["a"])
        self.claim("a")
        conn = self.j.store.connect()
        conn.execute(
            "INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,attempt,"
            "created_at,updated_at) VALUES('r','a',2,'PENDING','k-a',2,0,0)")
        report = run_doctor(self.j)
        failed = [c for c in report.checks if not c.ok]
        self.assertTrue(any(c.id == "D08" for c in failed))

    def test_t46_generation_numbers_are_contiguous(self) -> None:
        self.start("r", ["a"])
        for _ in range(3):
            token = self.token("a", pure=True, max_attempts=10)
            self.j.fail("r", "a", token=token, error="boom", retryable=True)
        rows = self.sql("SELECT generation FROM steps WHERE run_id='r' ORDER BY generation")
        self.assertEqual([int(r["generation"]) for r in rows], [1, 2, 3, 4])

    def test_t47_new_generation_is_initialised(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.reserve_intent("r", "a", token=token, external_key="e1")
        self.clock.advance(11)
        self.claim("a")
        self.j.resolve_effect("r", "a", actor="me", effect="none", reason="not sent")
        row = self.step_row("a", 2)
        self.assertIsNone(row["owner"])
        self.assertIsNone(row["lease_token"])
        self.assertIsNone(row["result_json"])
        self.assertIsNone(row["error_code"])
        self.assertEqual(int(row["may_have_run"]), 0)

    def test_t48_terminal_rows_never_change(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.complete("r", "a", token=token)
        conn = self.j.store.connect()
        cursor = conn.execute("UPDATE steps SET state='TIMED_OUT' WHERE run_id='r'"
                              " AND step_id='a' AND state='PENDING'")
        self.assertEqual(cursor.rowcount, 0)
        self.assertEqual(self.j.current_step("r", "a").state, "COMPLETED")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
