"""test_audit_chain — 재계산·변조·삭제·구멍·expect-head (14)."""
from __future__ import annotations

import sqlite3
import unittest

from tests.support import Env

from mem_intake import ledger

NOW = "2026-12-11T00:00:00Z"


class TestAuditChain(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def _three_rows(self):
        self.env.intake([{"subject": "calendar.today", "claim": "오늘 일정이 세 개다",
                          "kind": "state", "verified_at": NOW,
                          "re_readable": "calendar"}])
        return self.env.count("audit_events")

    def _rw(self, fn):
        with ledger.connect(self.env.db, mode="rw") as con:
            return fn(con)

    def _drop(self, trigger):
        self._rw(lambda con: con.execute(f"DROP TRIGGER {trigger}"))

    def test_T_CHAIN_01_genesis(self):
        prev = self.env.scalar("SELECT prev_hash FROM audit_events WHERE seq=1")
        self.assertEqual(prev, "0" * 64)

    def test_T_CHAIN_02_three_rows_linked(self):
        self.assertEqual(self._three_rows(), 3)
        rows = self.env.with_db(lambda con: con.execute(
            "SELECT seq, prev_hash, entry_hash FROM audit_events ORDER BY seq").fetchall())
        self.assertEqual([r["seq"] for r in rows], [1, 2, 3])
        self.assertEqual(rows[1]["prev_hash"], rows[0]["entry_hash"])
        self.assertEqual(rows[2]["prev_hash"], rows[1]["entry_hash"])

    def test_T_CHAIN_03_verify_ok(self):
        self._three_rows()
        result = ledger.verify_chain(self.env.db)
        self.assertTrue(result.ok)
        head = self.env.scalar(
            "SELECT entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1")
        self.assertEqual(result.head, head)

    def test_T_CHAIN_04_detail_tamper(self):
        self._three_rows()
        self._drop("trg_audit_no_update")
        self._rw(lambda con: con.execute(
            "UPDATE audit_events SET detail_json='{\"x\":1}' WHERE seq=2"))
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "hash_mismatch")
        self.assertEqual(result.first_bad_seq, 2)

    def test_T_CHAIN_05_tail_delete(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._rw(lambda con: con.execute("DELETE FROM audit_events WHERE seq=3"))
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertIn(result.reason, ("chain_len_mismatch", "empty"))

    def test_T_CHAIN_06_middle_gap(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._rw(lambda con: con.execute("DELETE FROM audit_events WHERE seq=2"))
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "gap")
        self.assertEqual(result.first_bad_seq, 2)

    def test_T_CHAIN_07_expect_head_mismatch(self):
        self._three_rows()
        code, _, err = self.env.cli(["verify-chain", "--expect-head", "0" * 64])
        self.assertEqual(code, 21)
        self.assertIn("MI-L011", err)

    def test_T_CHAIN_08_tail_zero_skipped(self):
        self._three_rows()
        result = ledger.verify_tail(self.env.db, n=0)
        self.assertTrue(result.ok)
        self.assertEqual(result.reason, "skipped")

    def test_T_CHAIN_09_tail_normal(self):
        self._three_rows()
        result = ledger.verify_tail(self.env.db, n=2)
        self.assertTrue(result.ok)
        self.assertEqual(result.reason, "ok")

    def test_T_CHAIN_10_limit_partial(self):
        self._three_rows()
        result = ledger.verify_chain(self.env.db, limit=2)
        self.assertTrue(result.ok)
        self.assertTrue(result.partial)
        self.assertEqual(result.checked, 2)

    def test_T_CHAIN_11_full(self):
        self._three_rows()
        result = ledger.verify_chain(self.env.db, full=True, limit=1)
        self.assertFalse(result.partial)
        self.assertEqual(result.checked, result.total)

    def test_T_CHAIN_12_field_move(self):
        self._three_rows()
        rows = self.env.with_db(lambda con: con.execute(
            "SELECT seq, at FROM audit_events ORDER BY seq").fetchall())
        self._drop("trg_audit_no_update")
        self._rw(lambda con: con.execute(
            "UPDATE audit_events SET at=? WHERE seq=2", ("2099-01-01T00:00:00Z",)))
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "hash_mismatch")
        self.assertEqual(result.first_bad_seq, 2)

    def test_T_CHAIN_13_detail_injection(self):
        self._three_rows()
        self._drop("trg_audit_no_update")
        self._rw(lambda con: con.execute(
            "UPDATE audit_events SET detail_json=? WHERE seq=1",
            ('{"injected":"line1\\nline2"}',)))
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "hash_mismatch")

    def test_T_CHAIN_14_replaced_ledger(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._rw(lambda con: con.execute("DELETE FROM audit_events"))
        chain_len = self.env.scalar("SELECT value FROM meta WHERE key='chain_len'")
        result = ledger.verify_chain(self.env.db)
        self.assertFalse(result.ok)
        self.assertIn(result.reason, ("empty", "chain_len_mismatch"))
        self.assertNotEqual(chain_len, "0")

    # ---- V59~ 감독 감사 회귀: 빈 체인 + chain_len=0 우회 ----
    def _wipe_chain_and_reset_len(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._drop("trg_meta_update_guard")
        self._rw(lambda con: con.execute("DELETE FROM audit_events"))
        self._rw(lambda con: con.execute(
            "UPDATE meta SET value='0' WHERE key='chain_len'"))

    def test_T_CHAIN_15_empty_chain_zero_len_is_broken(self):
        self._wipe_chain_and_reset_len()
        chain = ledger.verify_chain(self.env.db)
        self.assertFalse(chain.ok)
        self.assertEqual(chain.reason, "empty")
        self.assertEqual(chain.first_bad_seq, 1)
        tail = ledger.verify_tail(self.env.db, n=128)
        self.assertFalse(tail.ok)
        self.assertEqual(tail.reason, "empty")

    def test_T_CHAIN_16_intake_refuses_wiped_chain(self):
        self._wipe_chain_and_reset_len()
        code, _, err = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state",
                                     "--verified-at", "2026-12-11T00:00:00Z"])
        self.assertEqual(code, 21)
        self.assertIn("MI-I901", err)
        self.assertEqual(self.env.count("audit_events"), 0)

    def test_T_CHAIN_17_intake_refuses_deleted_tail(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._rw(lambda con: con.execute("DELETE FROM audit_events WHERE seq=3"))
        code, _, err = self.env.cli(["intake", "--subject", "deploy.state.y",
                                     "--claim", "배포가 실패했다", "--kind", "state",
                                     "--verified-at", "2026-12-11T00:00:00Z"])
        self.assertEqual(code, 21)
        self.assertIn("MI-I901", err)

    def test_T_CHAIN_18_verify_broken_beats_partial(self):
        self._three_rows()
        self._drop("trg_audit_no_delete")
        self._rw(lambda con: con.execute("DELETE FROM audit_events WHERE seq=2"))
        code, _, err = self.env.cli(["verify-chain", "--expect-head", "0" * 64])
        self.assertEqual(code, 21)
        self.assertIn("MI-I901", err)


if __name__ == "__main__":
    unittest.main()
