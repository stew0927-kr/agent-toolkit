"""T169~T177 — regressions for FINAL-AUDIT F1~F8 of the P5 build.

Each test names the finding it closes; the audit's own CLI repro
(`handoffs/.../fixtures/repro-findings.sh`) and E-probes must agree.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest

from run_journal import cli
from run_journal.doctor import run_doctor
from support import Base

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FinalAuditTests(Base):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, *argv])
        return code, out.getvalue(), err.getvalue()

    def fail_after_approval(self, step: str = "a", key: str = "k1") -> str:
        """Claim unattended, approve, claim, fail --effect none: approval=APPROVED."""
        waiting = self.claim(step, key=key, unattended=True)
        self.assertEqual((waiting.outcome, waiting.exit_code), ("waiting", 11))
        digest = self.j.current_step(self.run_id, step).approval_digest
        self.assertIsNotNone(digest)
        self.j.approve(self.run_id, step, actor="jun", digest=digest)
        token = self.claim(step, key=key, unattended=True).lease.token
        self.j.fail(self.run_id, step, token=token, error="network", effect="none")
        return digest or ""

    def approved_running(self, step: str = "a", key: str = "k1") -> None:
        """An approved, intent_free generation left RUNNING (safe when it expires)."""
        self.claim(step, key=key, unattended=True, no_intent=True, ttl_s=10)
        digest = self.j.current_step(self.run_id, step).approval_digest
        self.j.approve(self.run_id, step, actor="jun", digest=digest)
        running = self.claim(step, key=key, unattended=True, no_intent=True, ttl_s=10)
        self.assertEqual(running.exit_code, 0)
        self.assertEqual(running.step.approval_state, "APPROVED")

    # -- F1: an approval must not survive a changed body --------------------
    def test_t169_key_change_resets_the_approval(self) -> None:
        self.start("r", ["a"])
        old_digest = self.fail_after_approval()
        self.assertEqual(self.j.current_step("r", "a").approval_state, "APPROVED")

        changed = self.claim("a", key="k2-CHANGED-BODY", unattended=True)
        self.assertEqual((changed.outcome, changed.exit_code), ("waiting", 11))
        current = self.j.current_step("r", "a")
        self.assertEqual((current.generation, current.state), (2, "WAITING_APPROVAL"))
        self.assertEqual(current.approval_state, "PENDING")
        self.assertNotEqual(current.approval_digest, old_digest)
        self.assertIn("key_mismatch", self.kinds("r"))
        row = self.step_row("a", 2)
        self.assertIsNotNone(row["key_changed_at"])
        self.assertEqual(row["idempotency_key"], "k2-CHANGED-BODY")

    def test_t169b_same_key_generation_keeps_the_approval(self) -> None:
        self.start("r", ["a"])
        self.approved_running()
        self.clock.advance(11)
        again = self.claim("a", key="k1", unattended=True, no_intent=True, ttl_s=10)
        self.assertEqual((again.outcome, again.exit_code), ("claimed", 0))
        self.assertEqual(again.step.generation, 2)
        self.assertEqual(again.step.approval_state, "APPROVED")
        self.assertIsNone(self.step_row("a", 2)["key_changed_at"])

    def test_t170_step_reset_approval_clears_it_explicitly(self) -> None:
        self.start("r", ["a"])
        self.approved_running()
        self.clock.advance(11)
        again = self.claim("a", key="k1", unattended=True, no_intent=True, ttl_s=10,
                           reset_approval=True)
        self.assertEqual((again.outcome, again.exit_code), ("waiting", 11))
        current = self.j.current_step("r", "a")
        self.assertEqual((current.generation, current.state), (2, "WAITING_APPROVAL"))
        self.assertEqual(current.approval_state, "PENDING")
        self.assertIsNone(self.step_row("a", 2)["key_changed_at"])

    # -- F2: `recover --effect none` only resolves a terminal generation ----
    def test_t171_effect_none_requires_a_terminal_generation(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", max_attempts=3)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        code = self.exit_of(lambda: self.j.resolve_effect(
            "r", "a", actor="me", effect="none", reason="the retry is wrong"))
        self.assertEqual(code, 13)
        rows = self.sql("SELECT generation, state FROM steps ORDER BY generation")
        self.assertEqual([(int(r["generation"]), r["state"]) for r in rows],
                         [(1, "FAILED"), (2, "PENDING")])
        checks = {c.id: c for c in run_doctor(self.j).checks}
        self.assertTrue(checks["D08"].ok)

    def test_t171b_check_path_is_refused_too(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", max_attempts=3)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        code, _, err = self.run_cli("recover", "--run", "r", "--step", "a",
                                    "--check", sys.executable, "-c", "raise SystemExit(10)",
                                    "--reason", "script says not sent")
        self.assertEqual(code, 13)
        self.assertIn("단말 세대만", err)
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps"), 2)

    # -- F3: TIMED_OUT + changed key -> new generation, new key, exit 0 -----
    def test_t172_timed_out_key_change_uses_the_new_key(self) -> None:
        self.start("r", ["a"])
        self.claim("a", key="k1", pure=True, ttl_s=10)
        self.clock.advance(11)
        outcome = self.claim("a", key="k2", pure=True, ttl_s=5)
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.step.idempotency_key, "k2")
        self.assertEqual((outcome.step.generation, outcome.step.state), (2, "RUNNING"))
        rows = self.sql("SELECT generation, state, idempotency_key, key_changed_at"
                        " FROM steps ORDER BY generation")
        self.assertEqual([(int(r["generation"]), r["state"], r["idempotency_key"])
                          for r in rows], [(1, "TIMED_OUT", "k1"), (2, "RUNNING", "k2")])
        self.assertIsNone(rows[0]["key_changed_at"])
        self.assertIsNotNone(rows[1]["key_changed_at"])
        self.assertIn("key_mismatch", self.kinds("r"))

    def test_t172b_timed_out_uncertain_key_change_is_refused(self) -> None:
        self.start("r", ["a"])
        self.token("a", ttl_s=10)                     # pure=0, no reservation
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.claim("a", key="k2")), 14)
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps"), 1)

    # -- F4: approvals recompute the run -----------------------------------
    def test_t173_request_deny_recomputes_the_run(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send")
        self.assertEqual(self.j.get_run("r").run.state, "PAUSED_FOR_APPROVAL")
        self.j.deny("r", "a", actor="jun", reason="no")
        self.assertEqual(self.j.get_run("r").run.state, "CANCELED")
        checks = {c.id: c for c in run_doctor(self.j).checks}
        self.assertTrue(checks["D14"].ok)

    def test_t173b_late_approval_after_expiry_recomputes_the_run(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        info = self.j.request_approval("r", "a", token=token, reason="send", ttl_s=10,
                                       request={"v": 1})
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.j.approve(
            "r", "a", actor="jun", digest=info.digest)), 12)
        self.assertEqual(self.j.get_run("r").run.state, "FAILED")
        checks = {c.id: c for c in run_doctor(self.j).checks}
        self.assertTrue(checks["D14"].ok)

    # -- F5: approvals_expired counts the transition, not the candidate ----
    def test_t174_approval_expiry_is_counted_once(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.j.request_approval("r", "a", token=token, reason="send", ttl_s=10)
        stale = self.step_row("a")               # what a concurrent sweep read
        self.clock.advance(11)
        self.assertEqual(self.j.sweep(stuck_after_s=None).approvals_expired, 1)

        def act(conn):
            return self.j._expire_approval(conn, stale, self.j.clock.wall(), "wd2",
                                           late=False)
        self.assertFalse(self.j._tx(act))        # the second sweep loses the CAS
        self.assertEqual(self.j.sweep(stuck_after_s=None).approvals_expired, 0)
        self.assertEqual(self.count(
            "SELECT COUNT(*) FROM events WHERE kind='approval_expired'"), 1)

    # -- F6: JSON schemas --------------------------------------------------
    def test_t175_json_schemas(self) -> None:
        code, out, _ = self.run_cli("--json", "start", "--run", "r", "--steps", "a,b")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["schema"], "run-journal.start/1")
        self.assertEqual(payload["steps"], [])

        code, out, _ = self.run_cli("--json", "step", "--run", "r", "--step", "a",
                                    "--key", "ka", "--unattended")
        self.assertEqual(code, 11)
        payload = json.loads(out)
        self.assertTrue(payload["approval_digest"])
        self.assertTrue(payload["approval_deadline"])
        self.assertEqual(payload["approval_digest"],
                         self.j.current_step("r", "a").approval_digest)
        # the digest `step` publishes is the one `approve` wants (no inspect detour)
        code, _, _ = self.run_cli("approve", "--run", "r", "--step", "a", "--by", "jun",
                                  "--digest", payload["approval_digest"])
        self.assertEqual(code, 0)
        token = json.loads(self.run_cli(
            "--json", "step", "--run", "r", "--step", "a", "--key", "ka")[1])["lease_token"]

        code, out, _ = self.run_cli("--json", "fail", "--run", "r", "--step", "a",
                                    "--token", token, "--error", "boom",
                                    "--effect", "none")
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["duplicate"])
        code, out, _ = self.run_cli("--json", "fail", "--run", "r", "--step", "a",
                                    "--token", token, "--error", "boom",
                                    "--effect", "none")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["duplicate"])

        code, out, _ = self.run_cli("--json", "start", "--run", "r", "--steps", "a,b")
        payload = json.loads(out)
        self.assertEqual([s["step_id"] for s in payload["steps"]], ["a"])
        self.assertEqual(payload["steps"][0]["state"], "FAILED")
        self.assertEqual(payload["steps"][0]["generation"], 1)

    # -- F7: attempts exhausted reports the generation that exists now -----
    def test_t176_timed_out_attempts_exhausted_reports_the_current_generation(self) -> None:
        self.start("r", ["a"])
        self.claim("a", key="k1", pure=True, ttl_s=10, max_attempts=1)
        self.clock.advance(11)
        outcome = self.claim("a", key="k1", pure=True, ttl_s=5, max_attempts=1)
        self.assertEqual(outcome.exit_code, 14)
        self.assertEqual((outcome.step.generation, outcome.step.state),
                         (2, "DEAD_LETTER"))
        self.assertEqual(self.j.current_step("r", "a").generation, 2)

    # -- F8: the documented reproduce command runs as written --------------
    def test_t177_bench_runs_without_pythonpath(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        proc = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "bench.py"),
                               "--steps", "3"],
                              cwd=REPO, env=env, capture_output=True, text=True,
                              timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("claim+complete", proc.stdout)
        with open(os.path.join(REPO, "reports", "self-check.md"), encoding="utf-8") as handle:
            self.assertIn("python scripts/bench.py --steps 100", handle.read())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
