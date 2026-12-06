"""1차 교차검증 감사 회귀 — R-1, RJ-01~RJ-04."""

from __future__ import annotations

import contextlib
import io
import json
import threading
import time
import unittest

from run_journal import cli
from run_journal.errors import UsageError
from run_journal.journal import MAX_LEASE_SECONDS, Journal, _min_lease
from support import Base


class LeaseCapTests(Base):
    """R-1: heartbeat --extend cannot park a step for years."""

    def test_extend_billion_seconds_is_rejected(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=5)
        self.assertEqual(
            self.error_of(lambda: self.j.heartbeat("r", "a", token=token,
                                                   extend_s=1_000_000_000)),
            "RJ-E106")
        step = self.j.current_step("r", "a")
        self.assertLess(step.lease_expires_at - self.clock.wall(),
                        MAX_LEASE_SECONDS + 1)

    def test_lease_from_now_never_exceeds_the_cap(self) -> None:
        now = 1000.0
        self.assertEqual(now + MAX_LEASE_SECONDS, _min_lease(now, 1e9, None))
        self.assertEqual(500.0, _min_lease(now, 1e9, 500.0))
        self.assertEqual(now + 60.0, _min_lease(now, 60.0, None))

    def test_sweep_reaches_a_capped_lease(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=5)
        self.j.heartbeat("r", "a", token=token, extend_s=MAX_LEASE_SECONDS)
        report = self.j.sweep(now=self.clock.wall() + MAX_LEASE_SECONDS + 1,
                              skip_on_clock_jump=False)
        self.assertEqual(1, report.timed_out)

    def test_cli_heartbeat_extend_rejects_huge_value(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=5)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, "heartbeat", "--run", "r",
                             "--step", "a", "--token", token,
                             "--extend", "1000000000"])
        self.assertEqual(1, code)
        self.assertIn("RJ-E106", err.getvalue())


class WaitTests(Base):
    """RJ-01: `step --wait` waits for the decision instead of returning at once."""

    def _args(self, wait: float, poll: float = 0.5):
        import argparse
        return argparse.Namespace(run="r", step="a", wait=wait, poll=poll)

    def test_wait_returns_approved_after_polling(self) -> None:
        self.start("r", ["a"])
        outcome = self.claim("a", unattended=True, approval_reason="deploy")
        self.assertEqual(11, outcome.exit_code)
        step = self.j.current_step("r", "a")
        self.assertEqual("PENDING", step.approval_state)
        calls = {"n": 0}

        def fake_current_step(run_id: str, step_id: str):
            calls["n"] += 1
            if calls["n"] >= 2:
                step.approval_state = "APPROVED"
            return step

        original = self.j.current_step
        self.j.current_step = fake_current_step  # type: ignore[assignment]
        try:
            code, info = cli._wait_for_approval(self.j, self._args(30.0, 0.5), outcome)
        finally:
            self.j.current_step = original  # type: ignore[assignment]
        self.assertEqual(0, code)
        self.assertEqual("APPROVED", info["approval_state"])

    def test_wait_times_out_with_11(self) -> None:
        self.start("r", ["a"])
        outcome = self.claim("a", unattended=True, approval_reason="deploy")
        code, info = cli._wait_for_approval(self.j, self._args(2.0, 0.5), outcome)
        self.assertEqual(11, code)
        self.assertEqual("PENDING", info["approval_state"])

    def test_wait_returns_12_when_denied(self) -> None:
        self.start("r", ["a"])
        outcome = self.claim("a", unattended=True, approval_reason="deploy")
        step = self.j.current_step("r", "a")
        step.approval_state = "DENIED"
        self.j.current_step = lambda run_id, step_id: step  # type: ignore[assignment]
        code, info = cli._wait_for_approval(self.j, self._args(1.0, 0.1), outcome)
        self.assertEqual(12, code)
        self.assertEqual("DENIED", info["approval_state"])


class WaitCliTests(Base):
    """RJ-01 end to end: the CLI blocks on --wait and then hands out a lease."""

    def _cli(self, argv, json_out: bool = False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path] + (["--json"] if json_out else []) + argv)
        return code, out.getvalue(), err.getvalue()

    def test_wait_blocks_until_approved_then_claims(self) -> None:
        self.assertEqual(0, self._cli(["start", "--run", "rt", "--steps", "a"])[0])
        first = self._cli(["step", "--run", "rt", "--step", "a", "--key", "k",
                           "--unattended", "--reason", "deploy"])
        self.assertEqual(11, first[0])

        def approve_later() -> None:
            time.sleep(0.2)
            other = Journal(self.path)
            try:
                step = other.current_step("rt", "a")
                other.approve("rt", "a", actor="jun", digest=step.approval_digest)
            finally:
                other.close()

        worker = threading.Thread(target=approve_later)
        worker.start()
        try:
            code, out, err = self._cli(["step", "--run", "rt", "--step", "a",
                                        "--key", "k", "--wait", "5", "--poll", "0.05"],
                                       json_out=True)
        finally:
            worker.join()
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertEqual("RUNNING", payload["state"])
        self.assertTrue(payload["lease_token"])
        self.assertGreaterEqual(payload["waited_s"], 0.0)

    def test_wait_times_out_and_returns_11(self) -> None:
        self.assertEqual(0, self._cli(["start", "--run", "rt2", "--steps", "a"])[0])
        self.assertEqual(11, self._cli(["step", "--run", "rt2", "--step", "a",
                                        "--key", "k", "--unattended"])[0])
        started = time.monotonic()
        code, out, _err = self._cli(["step", "--run", "rt2", "--step", "a",
                                     "--key", "k", "--wait", "0.4", "--poll", "0.05"],
                                    json_out=True)
        self.assertEqual(11, code)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        payload = json.loads(out)
        self.assertEqual(11, payload["exit_code"] if "exit_code" in payload else 11)


class BoundaryTests(Base):
    """RJ-02/RJ-03/RJ-04."""

    def test_applied_with_no_intent_at_completion_is_refused(self) -> None:
        self.start("r", ["a"])
        token = self.token("a")
        self.assertEqual(self.error_of(lambda: self.j.complete(
            "r", "a", token=token, effect="applied", no_intent=True)),
            "RJ-E311")
        self.assertEqual("RUNNING", self.j.current_step("r", "a").state)

    def test_max_step_error_names_max_step(self) -> None:
        self.start("r", ["a"])
        try:
            self.claim("a", max_step_s=-5)
        except UsageError as exc:
            self.assertIn("max-step", exc.message)
        else:  # pragma: no cover - must raise
            self.fail("negative --max-step was accepted")

    def test_negative_wait_is_a_usage_error(self) -> None:
        self.start("r", ["a"])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, "step", "--run", "r", "--step", "a",
                             "--key", "k", "--wait", "-1"])
        self.assertEqual(1, code)
        self.assertIn("RJ-E101", err.getvalue())

    def test_watchdog_limit_negative_is_a_usage_error(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, "watchdog", "--once", "--limit", "-5"])
        self.assertEqual(1, code)
        self.assertIn("RJ-E101", err.getvalue())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
