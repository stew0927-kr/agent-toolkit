"""T71~T86 — approval TTL, digest binding and the late-decision rules."""

from __future__ import annotations

import threading
import unittest

from run_journal.journal import Journal
from support import Base


class ApprovalTests(Base):
    def test_t71_request_approval_drops_the_lease(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send 12",
                                       request={"count": 12})
        row = self.step_row("a")
        self.assertEqual(row["state"], "WAITING_APPROVAL")
        self.assertIsNone(row["lease_token"])
        self.assertIsNone(row["owner"])
        self.assertIsNotNone(row["approval_deadline"])
        self.assertIsNotNone(row["approval_digest"])
        self.assertEqual(info.approval_state, "PENDING")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 11)

    def test_t72_same_request_is_idempotent(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send",
                                request={"count": 12})
        before = self.count("SELECT COUNT(*) FROM events")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 11)
        self.assertEqual(self.count("SELECT COUNT(*) FROM events"), before)

    def test_t73_await_approval_after_approval_is_zero(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        self.j.approve("r", "a", actor="jun", digest=info.digest)
        token2 = self.token("a")
        again = self.j.request_approval("r", "a", token=token2, reason="send")
        self.assertTrue(again.already_approved)

    def test_t74_approve_moves_to_pending(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        decision = self.j.approve("r", "a", actor="jun", digest=info.digest,
                                  note="ok")
        self.assertEqual(decision.state, "PENDING")
        self.assertEqual(decision.approval_state, "APPROVED")
        row = self.step_row("a")
        self.assertEqual(row["approval_actor"], "jun")
        self.assertIsNotNone(row["approval_decided_at"])

    def test_t75_second_approval_is_duplicate(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        self.j.approve("r", "a", actor="jun", digest=info.digest)
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun", digest=info.digest)), 15)

    def test_t76_approval_after_deadline_is_rejected_by_sql(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send",
                                       ttl_s=10)
        self.clock.advance(10.008)
        for _ in range(20):
            self.assertEqual(self.exit_of(lambda: self.j.approve(
                "r", "a", actor="jun", digest=info.digest)), 12)
        self.assertEqual(self.j.current_step("r", "a").state, "DEAD_LETTER")

    def test_t77_old_generation_is_not_approved(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send",
                                       ttl_s=10, request={"v": 1})
        self.clock.advance(11)
        self.j.sweep(policy="timeout", stuck_after_s=None)
        self.j.requeue("r", "a", actor="me", reason="new body")
        token = self.token("a")
        info2 = self.j.request_approval("r", "a", token=token, reason="send",
                                        request={"v": 2})
        self.j.approve("r", "a", actor="jun", digest=info2.digest)
        self.assertEqual(self.step_row("a", 1)["state"], "DEAD_LETTER")
        self.assertEqual(self.step_row("a", 2)["state"], "PENDING")
        self.assertNotEqual(info.digest, info2.digest)

    def test_t78_digest_mismatch_changes_nothing(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send",
                                request={"v": 1})
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun", digest="sha256:00")), 17)
        self.assertEqual(self.j.current_step("r", "a").state, "WAITING_APPROVAL")
        self.assertIn("digest_mismatch", self.kinds("r"))

    def test_t79_digest_without_body_warns(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send")
        self.j.approve("r", "a", actor="jun")
        self.assertIn("W005", self.j.warnings)

    def test_t80_deny_cancels(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send")
        decision = self.j.deny("r", "a", actor="jun", reason="no")
        self.assertEqual(decision.state, "CANCELED")
        self.assertEqual(self.step_row("a")["approval_state"], "DENIED")
        self.assertIn("approval_denied", self.kinds("r"))

    def test_t81_step_after_deny_is_not_approved(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send")
        self.j.deny("r", "a", actor="jun", reason="no")
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 12)

    def test_t82_on_expire_deny_cancels(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send", ttl_s=10,
                                on_expire="deny")
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a")), 12)
        self.assertEqual(self.j.current_step("r", "a").state, "CANCELED")

    def test_t83_expired_approval_records_the_late_decision(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send",
                                       ttl_s=10, request={"v": 1})
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun", digest=info.digest)), 12)
        self.assertIn("late_approval_rejected", self.kinds("r"))
        self.assertEqual(self.j.current_step("r", "a").state, "DEAD_LETTER")

    def test_t84_approve_versus_watchdog(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send",
                                       ttl_s=10, request={"v": 1})
        self.clock.advance(10.5)
        results: list[int] = []

        def do_approve() -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                results.append(self.exit_of(lambda: journal.approve(
                    "r", "a", actor="jun", digest=info.digest)))
            finally:
                journal.close()

        def do_sweep() -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                journal.sweep(policy="timeout", stuck_after_s=None)
                results.append(0)
            finally:
                journal.close()

        threads = [threading.Thread(target=do_approve), threading.Thread(target=do_sweep)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 2)
        self.assertEqual(self.j.current_step("r", "a").state, "DEAD_LETTER")

    def test_t85_approve_versus_deny(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send")
        outcomes: list[int] = []

        def run(kind: str) -> None:
            journal = Journal(self.path, clock=self.clock, anchor_enabled=False)
            try:
                if kind == "approve":
                    outcomes.append(self.exit_of(lambda: journal.approve(
                        "r", "a", actor="jun", digest=info.digest)))
                else:
                    outcomes.append(self.exit_of(lambda: journal.deny(
                        "r", "a", actor="jun", reason="no")))
            finally:
                journal.close()

        threads = [threading.Thread(target=run, args=("approve",)),
                   threading.Thread(target=run, args=("deny",))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(outcomes), 2)
        decided = self.count(
            "SELECT COUNT(*) FROM events WHERE kind IN"
            " ('approval_granted','approval_denied')")
        self.assertEqual(decided, 1)
        self.assertIn(self.j.current_step("r", "a").state, ("PENDING", "CANCELED"))

    def test_t86_waiting_approval_is_not_an_orphan(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.j.request_approval("r", "a", token=token, reason="send", ttl_s=1000)
        self.clock.advance(500)
        report = self.j.sweep(policy="quarantine", stuck_after_s=None)
        self.assertEqual(report.timed_out, 0)
        self.assertEqual(self.j.current_step("r", "a").state, "WAITING_APPROVAL")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
