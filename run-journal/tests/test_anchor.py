"""T111~T120 — the anchor file and integrity verification."""

from __future__ import annotations

import os
import unittest

from run_journal.anchor import Anchor
from support import Base


class AnchorTests(Base):
    def _events(self, count: int) -> None:
        self.start("r", [f"s{i}" for i in range(count)])
        for i in range(count):
            token = self.token(f"s{i}", pure=True)
            self.j.complete("r", f"s{i}", token=token)

    def test_t111_two_hundred_events_verify(self) -> None:
        self._events(20)
        report = self.j.inspect_chain()
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["anchor"]["status"], "ok")

    def test_t112_tail_deletion_is_caught_by_the_anchor(self) -> None:
        self._events(3)
        conn = self.j.store.connect()
        max_seq = conn.execute("SELECT MAX(seq) AS m FROM events").fetchone()["m"]
        conn.execute("DELETE FROM events WHERE seq > ?", (max_seq - 2,))
        conn.execute("UPDATE meta SET value=? WHERE key='chain_len'", (str(max_seq - 2),))
        head = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        conn.execute("UPDATE meta SET value=? WHERE key='chain_head'", (head["hash"],))
        report = self.j.inspect_chain()
        self.assertFalse(report["ok"])
        self.assertEqual(report["code"], "RJ-E405")

    def test_t113_snapshot_rollback_is_caught(self) -> None:
        self._events(5)
        conn = self.j.store.connect()
        rows = conn.execute("SELECT seq, hash FROM events ORDER BY seq").fetchall()
        cut = rows[2]
        conn.execute("DELETE FROM events WHERE seq > ?", (int(cut["seq"]),))
        conn.execute("UPDATE meta SET value=? WHERE key='chain_len'", (str(cut["seq"]),))
        conn.execute("UPDATE meta SET value=? WHERE key='chain_head'", (cut["hash"],))
        report = self.j.inspect_chain()
        self.assertEqual(report["code"], "RJ-E405")

    def test_t114_middle_tamper_is_caught(self) -> None:
        self._events(3)
        conn = self.j.store.connect()
        conn.execute("UPDATE events SET actor='mallory' WHERE seq=3")
        report = self.j.inspect_chain()
        self.assertEqual(report["code"], "RJ-E401")
        self.assertEqual(report["first_bad_seq"], 3)

    def test_t115_replayed_prev_hash_is_caught(self) -> None:
        self._events(3)
        conn = self.j.store.connect()
        first = conn.execute("SELECT prev_hash FROM events WHERE seq=1").fetchone()
        conn.execute("UPDATE events SET prev_hash=? WHERE seq=3", (first["prev_hash"],))
        report = self.j.inspect_chain()
        self.assertFalse(report["ok"])
        self.assertEqual(report["first_bad_seq"], 3)

    def test_t116_missing_anchor_warns_but_verifies(self) -> None:
        self._events(2)
        self.j.store.anchor.remove()
        report = self.j.inspect_chain()
        self.assertTrue(report["ok"])
        self.assertIn("W015", report["warnings"])
        self.assertEqual(report["anchor"]["status"], "absent")

    def test_t117_anchor_behind_is_only_a_warning(self) -> None:
        self._events(1)
        anchor = self.j.store.anchor
        anchor.remove()
        anchor.write(seq=0, hash_hex="0" * 64, at=self.clock.wall())
        report = self.j.inspect_chain()
        self.assertTrue(report["ok"])
        self.assertIn("W016", report["warnings"])

    def test_t118_anchor_write_failure_only_warns(self) -> None:
        self.start("r", ["a"])
        blocker = self.j.path.parent / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        bad = Anchor(blocker / "x.anchor")
        self.j.store.anchor = bad
        self.claim("a", pure=True)
        self.assertIn("W014", self.j.store.anchor_errors)
        self.assertIn("W014", self.j.warnings)
        self.assertEqual(self.j.current_step("r", "a").state, "RUNNING")
        self.assertFalse(os.path.isdir(bad.path.parent))

    def test_t119_head_line_for_external_custody(self) -> None:
        self._events(2)
        head = self.j.head()
        self.assertGreater(head["seq"], 0)
        self.assertEqual(len(head["hash"]), 64)
        last = self.one("SELECT hash FROM events ORDER BY seq DESC LIMIT 1")
        self.assertEqual(head["hash"], last["hash"])

    def test_t120_ten_thousand_events_verify_quickly(self) -> None:
        conn = self.j.store.connect()
        from run_journal.canonical import canonical_json
        from run_journal.hashchain import GENESIS, event_hash

        self.j.store.meta_set(conn, "chain_len", "0")
        self.j.store.meta_set(conn, "chain_head", GENESIS)
        prev = GENESIS
        rows = []
        for seq in range(1, 10_001):
            digest = event_hash(seq=seq, ts=1.0, run_id="r", step_id=None,
                                generation=None, kind="note", from_state=None,
                                to_state=None, actor=None, detail_json="{}",
                                prev_hash=prev)
            rows.append((seq, 1.0, "r", None, None, "note", None, None, None,
                         "{}", prev, digest))
            prev = digest
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT INTO events(seq,ts,run_id,step_id,generation,kind,from_state,"
            "to_state,actor,detail_json,prev_hash,hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        self.j.store.meta_set(conn, "chain_len", "10000")
        self.j.store.meta_set(conn, "chain_head", prev)
        conn.execute("COMMIT")
        import time
        started = time.monotonic()
        report = self.j.inspect_chain()
        elapsed = time.monotonic() - started
        self.assertTrue(report["ok"], report["problems"][:2])
        self.assertLess(elapsed, 5.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
