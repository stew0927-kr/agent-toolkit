"""T61~T64 — heartbeats and lease arithmetic."""

from __future__ import annotations

import unittest

from support import Base


class LeaseTests(Base):
    def test_t61_heartbeat_extends_and_counts(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=100)
        before = self.j.current_step("r", "a").lease_expires_at
        self.clock.advance(10)
        state = self.j.heartbeat("r", "a", token=token, extend_s=100)
        self.assertGreater(state.lease_expires_at, before)
        self.assertEqual(state.heartbeat_count, 1)
        self.assertIn("heartbeat", self.kinds("r"))

    def test_t62_wrong_token_is_fenced(self) -> None:
        self.start("r", ["a"])
        self.token("a")
        self.assertEqual(self.exit_of(lambda: self.j.heartbeat("r", "a", token="0" * 32)), 13)
        self.assertIn("heartbeat_rejected", self.kinds("r"))

    def test_t63_expired_lease_cannot_be_extended(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=10)
        self.clock.advance(11)
        self.assertEqual(self.exit_of(lambda: self.j.heartbeat("r", "a", token=token)), 13)
        self.assertLessEqual(float(self.step_row("a")["lease_expires_at"]), self.clock.wall())

    def test_t64_hard_deadline_caps_the_lease(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", ttl_s=100, max_step_s=50)
        state = self.j.heartbeat("r", "a", token=token, extend_s=1000)
        self.assertAlmostEqual(state.lease_expires_at, state.hard_deadline, places=6)
        self.assertLessEqual(state.lease_expires_at, self.clock.wall() + 50.0001)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
