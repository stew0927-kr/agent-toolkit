"""T152~T158 — end to end: crash orderings, restarts and the run-state table."""

from __future__ import annotations

import json
import os
import random
import unittest

from run_journal.journal import Journal
from support import Base


class E2ETests(Base):
    def test_t152_sent_once_then_crash_before_complete(self) -> None:
        sent_file = os.path.join(self.dir, "sent.txt")

        def send() -> None:
            with open(sent_file, "a", encoding="utf-8") as handle:
                handle.write("x")

        self.start("r", ["send"])
        token = self.token("send")
        self.j.reserve_intent("r", "send", token=token, external_key="mail-1")
        send()                                    # the effect leaves
        # ---- process dies here; the next cron run sees an expired lease
        self.clock.advance(600)
        self.assertEqual(self.exit_of(lambda: self.claim("send")), 14)
        self.assertEqual(self.exit_of(lambda: self.claim("send")), 14)
        with open(sent_file, encoding="utf-8") as handle:
            self.assertEqual(len(handle.read()), 1)      # no resend
        self.j.resolve_effect("r", "send", actor="me", effect="applied",
                              ref="msg:1", reason="mailbox shows one message")
        with open(sent_file, encoding="utf-8") as handle:
            self.assertEqual(len(handle.read()), 1)

    def test_t153_completion_before_sending_is_impossible(self) -> None:
        self.start("r", ["send"])
        token = self.token("send")
        self.assertEqual(self.error_of(lambda: self.j.complete(
            "r", "send", token=token, effect="applied", ref="msg:1")), "RJ-E311")
        self.assertEqual(self.j.current_step("r", "send").state, "RUNNING")
        self.assertEqual(self.j.get_run("r").run.state, "ACTIVE")

    def test_t154_intent_then_crash_before_sending(self) -> None:
        self.start("r", ["send"])
        token = self.token("send")
        self.j.reserve_intent("r", "send", token=token, external_key="mail-1")
        self.clock.advance(600)
        self.assertEqual(self.exit_of(lambda: self.claim("send")), 14)
        self.j.resolve_effect("r", "send", actor="me", effect="none",
                              reason="provider shows no message")
        token = self.token("send")
        self.j.reserve_intent("r", "send", token=token, external_key="mail-1")
        self.j.complete("r", "send", token=token, effect="applied", ref="msg:2")
        self.assertEqual(self.j.current_step("r", "send").state, "COMPLETED")

    def test_t155_overnight_approval(self) -> None:
        self.start("r", ["send"])
        token = self.token("send")
        info = self.j.request_approval("r", "send", token=token, reason="12 recipients",
                                       ttl_s=900, request={"n": 12})
        self.clock.advance(3600 * 9)
        report = self.j.sweep(policy="timeout", stuck_after_s=None)
        self.assertEqual(report.approvals_expired, 1)
        self.assertEqual(self.j.current_step("r", "send").state, "DEAD_LETTER")
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "send", actor="jun", digest=info.digest)), 12)
        kinds = self.kinds("r")
        self.assertIn("approval_expired", kinds)
        self.assertIn("late_approval_rejected", kinds)

    def test_t156_restart_recovery_walkthrough(self) -> None:
        self.start("r", ["send"])
        token = self.token("send")
        self.j.reserve_intent("r", "send", token=token, external_key="mail-1")
        self.clock.advance(600)
        # a new process: identical path, new Journal object
        self.j.close()
        self.j = Journal(self.path, clock=self.clock)
        report = self.j.sweep(policy="quarantine", stuck_after_s=None,
                              skip_on_clock_jump=False)
        self.assertGreaterEqual(report.timed_out, 1)
        view = self.j.get_run("r")
        self.assertEqual(view.held, 1)
        self.assertIn("UNCERTAIN", {s.effect(self.clock.wall()) for s in view.steps})
        self.j.resolve_effect("r", "send", actor="me", effect="applied", ref="m:1",
                              reason="checked provider")
        self.assertEqual(self.j.get_run("r").run.state, "COMPLETED")

    def test_t157_run_state_table(self) -> None:
        conn = self.j.store.connect()
        now = self.clock.wall()

        def make(run_id: str, states: list[str], plan: list[str], extra_live: bool = False):
            conn.execute("INSERT INTO runs(run_id,state,plan_steps,created_at,updated_at)"
                         " VALUES(?, 'ACTIVE', ?, ?, ?)",
                         (run_id, json.dumps(plan), now, now))
            for i, state in enumerate(states):
                conn.execute(
                    "INSERT INTO steps(run_id,step_id,generation,state,idempotency_key,"
                    "attempt,created_at,updated_at) VALUES(?,?,1,?,?,1,?,?)",
                    (run_id, f"s{i}", state, f"k-{run_id}-{i}", now, now))
            return run_id

        cases = {
            make("c1", ["COMPLETED", "COMPLETED"], ["s0", "s1"]): "COMPLETED",
            make("c2", ["COMPLETED", "FAILED"], ["s0", "s1"]): "PARTIAL",
            make("c3", ["FAILED", "FAILED"], ["s0", "s1"]): "FAILED",
            make("c4", ["CANCELED", "CANCELED"], ["s0", "s1"]): "CANCELED",
            make("c5", ["COMPLETED", "PENDING"], ["s0", "s1"]): "ACTIVE",
            make("c6", ["COMPLETED", "RUNNING"], ["s0", "s1"]): "ACTIVE",
            make("c7", ["COMPLETED", "WAITING_APPROVAL"], ["s0", "s1"]): "PAUSED_FOR_APPROVAL",
            make("c8", ["COMPLETED"], ["s0", "s1"]): "INCOMPLETE",
            make("c9", ["COMPLETED", "DEAD_LETTER"], ["s0", "s1"]): "PARTIAL",
            make("c10", ["TIMED_OUT", "COMPLETED"], ["s0", "s1"]): "PARTIAL",
            make("c11", ["COMPLETED", "COMPLETED", "FAILED"], ["s0", "s1", "s2"]): "PARTIAL",
            make("c12", ["COMPLETED"], ["s0"]): "COMPLETED",
        }
        for run_id, expected in cases.items():
            self.j._tx(lambda c, run_id=run_id: self.j._recompute_run(
                c, run_id, now, "test", "table"))
            state = self.one("SELECT state FROM runs WHERE run_id=?", (run_id,))["state"]
            self.assertEqual(state, expected, run_id)

    def test_t158_chaos_three_thousand_operations(self) -> None:
        other = Journal(self.path, clock=self.clock, anchor_enabled=False)
        rng = random.Random(20261205)
        journals = [self.j, other]
        self.start("chaos", [f"s{i}" for i in range(8)])
        keys: dict[str, str] = {}
        tokens: dict[str, str] = {}
        try:
            for i in range(3000):
                journal = journals[i % 2]
                step = f"s{rng.randrange(8)}"
                action = rng.choice(["claim", "claim", "complete", "fail", "beat",
                                     "sweep", "requeue"])
                try:
                    if action == "claim":
                        outcome = journal.claim_step("chaos", step,
                                                     key=keys.setdefault(step, f"k-{step}"),
                                                     pure=True, max_attempts=5)
                        if outcome.lease is not None:
                            tokens[step] = outcome.lease.token
                    elif action == "complete" and step in tokens:
                        journal.complete("chaos", step, token=tokens.pop(step),
                                         result={"i": i})
                    elif action == "fail" and step in tokens:
                        journal.fail("chaos", step, token=tokens.pop(step),
                                     error="chaos", retryable=True)
                    elif action == "beat" and step in tokens:
                        journal.heartbeat("chaos", step, token=tokens[step], extend_s=120)
                    elif action == "requeue":
                        journal.requeue("chaos", step, actor="chaos", reason="chaos")
                    elif action == "sweep":
                        journal.sweep(policy="timeout", stuck_after_s=None)
                except Exception:  # noqa: BLE001 - refusals are part of the run
                    continue
        finally:
            other.close()
        report = self.j.inspect_chain()
        self.assertTrue(report["ok"], report["problems"][:3])
        conn = self.j.store.connect()
        for row in conn.execute("SELECT * FROM v_current_steps").fetchall():
            last = conn.execute(
                "SELECT to_state FROM events WHERE run_id=? AND step_id=?"
                " AND generation=? ORDER BY seq DESC LIMIT 1",
                (row["run_id"], row["step_id"], row["generation"])).fetchone()
            self.assertIsNotNone(last)
            self.assertEqual(last["to_state"], row["state"])
        gens = [int(r["generation"]) for r in conn.execute(
            "SELECT generation FROM steps WHERE run_id='chaos' AND step_id='s0'"
            " ORDER BY generation")]
        self.assertEqual(gens, list(range(1, len(gens) + 1)))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
