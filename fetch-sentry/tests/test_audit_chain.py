"""재계산·변조·꼬리 삭제·expect-head·replay (T-CHN-01..14)."""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
from contextlib import closing

import support
from fetch_sentry import ledger as L
from fetch_sentry.models import GENESIS_HASH, canonical_json, sha256_hex


def make_chain(tmp, count: int = 3):
    db = support.init_ledger(tmp)
    with closing(L.connect(db)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for index in range(count):
            L.append_audit(conn, at=support.NOW, kind="check", run_id=None,
                           subject=f"e{index}", detail={"i": index},
                           now_id=support.NOW)
        conn.execute("COMMIT")
    return db


def tamper(db, sql, params=()):
    with closing(L.connect(db)) as conn:
        conn.execute("DROP TRIGGER IF EXISTS trg_audit_no_update")
        conn.execute("DROP TRIGGER IF EXISTS trg_audit_no_delete")
        conn.execute(sql, params)


class AuditChainTests(unittest.TestCase):
    def test_chn01_three_events(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 3)
            result = L.verify_chain(db)
            self.assertTrue(result.ok)
            self.assertEqual(result.checked, 4)      # init + 3
            self.assertEqual(len(result.head), 64)

    def test_chn02_entry_hash_tampered(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            tamper(db, "UPDATE audit_events SET entry_hash=? WHERE seq=2", ("a" * 64,))
            result = L.verify_chain(db)
            self.assertFalse(result.ok)
            self.assertEqual(result.broken_at, 2)

    def test_chn03_prev_hash_tampered(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            tamper(db, "UPDATE audit_events SET prev_hash=? WHERE seq=3", ("b" * 64,))
            result = L.verify_chain(db)
            self.assertFalse(result.ok)

    def test_chn04_tail_deleted(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 3)
            tamper(db, "DELETE FROM audit_events WHERE seq=4")
            result = L.verify_chain(db)
            self.assertFalse(result.ok)
            self.assertIn(result.reason, ("chain_len", "head_mismatch"))

    def test_chn05_middle_deleted(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 3)
            tamper(db, "DELETE FROM audit_events WHERE seq=2")
            result = L.verify_chain(db)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "seq_gap")

    def test_chn06_expect_head_matches(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            head = L.verify_chain(db).head
            self.assertTrue(L.verify_chain(db, expect_head=head).ok)

    def test_chn07_expect_head_mismatch(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            result = L.verify_chain(db, expect_head="0" * 64)
            self.assertFalse(result.ok)
            self.assertEqual(result.reason, "head_mismatch")

    def test_chn08_empty_chain(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                conn.execute("DROP TRIGGER IF EXISTS trg_audit_no_delete")
                conn.execute("DELETE FROM audit_events")
                conn.execute("UPDATE meta SET value='0' WHERE key='chain_len'")
            result = L.verify_chain(db)
            self.assertTrue(result.ok)
            self.assertEqual(result.head, GENESIS_HASH)

    def test_chn09_detail_key_order(self):
        first = {"a": 1, "b": 2}
        second = {"b": 2, "a": 1}
        self.assertEqual(canonical_json(first), canonical_json(second))
        self.assertEqual(sha256_hex(canonical_json(first)),
                         sha256_hex(canonical_json(second)))

    def test_chn10_duplicate_event_id(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 1)
            with closing(L.connect(db)) as conn:
                row = conn.execute("SELECT * FROM audit_events WHERE seq=1").fetchone()
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO audit_events(seq, event_id, at, kind, run_id,"
                        " subject, detail_json, chain_version, prev_hash, entry_hash)"
                        " VALUES (99,?,'2026-12-11T05:12:00Z','check',NULL,'x','{}',"
                        "'fs-chain/1',?,?)",
                        (row["event_id"], "0" * 64, "0" * 64))

    def test_chn11_tail_only(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 100)
            result = L.verify_chain(db, tail=5)
            self.assertTrue(result.ok)
            self.assertEqual(result.checked, 5)

    @unittest.skipIf(os.name == "nt", "POSIX permission test")
    def test_chn12_readonly_ledger(self):
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            os.chmod(db, 0o444)
            try:
                code, out, _err = support.run_cli(
                    ["verify-chain", "--db", str(db), "--root", str(tmp)])
                self.assertEqual(code, 0)
                self.assertIn("OK", out)
            finally:
                os.chmod(db, 0o644)

    def test_chn13_check_expect_head(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html", support.list_html(3))
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["verify-chain", "--db", str(tmp / "l.db"), "--root", str(tmp), "--json"])
            self.assertEqual(code, 0)
            head = json.loads(out)["data"]["head"]
            code_ok, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--expect-head", head], cwd=tmp)
            self.assertEqual(code_ok, 0)
            code_bad, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--expect-head", "f" * 64], cwd=tmp)
            self.assertEqual(code_bad, 20)

    def test_chn14_replay_audit(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "p.html", support.list_html(3))
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--record-once"], cwd=tmp)
            self.assertEqual(code, 0, out)
            with closing(L.connect(tmp / "l.db", readonly=True)) as conn:
                runs = conn.execute("SELECT COUNT(*) FROM fetch_runs").fetchone()[0]
                replays = conn.execute(
                    "SELECT COUNT(*) FROM audit_events WHERE kind='replay'"
                ).fetchone()[0]
            self.assertEqual(runs, 1)
            self.assertEqual(replays, 1)

    def test_chn15_emptied_table_is_detected_by_tail_check(self):
        """audit_events가 비었는데 `meta.chain_len`이 >0이면 꼬리 삭제다(§4.5).

        예전 `verify_tail`은 행이 없으면 즉시 OK를 돌려주어, 테이블을 비우고
        체인을 다시 시작하는 우회를 통과시켰다.
        """
        with support.temp_dir() as tmp:
            db = make_chain(tmp, 2)
            tamper(db, "DELETE FROM audit_events")
            with closing(L.connect(db, readonly=True)) as conn:
                ok, _head, reason = L.verify_tail(conn, 50)
            self.assertFalse(ok)
            self.assertEqual(reason, "chain_len")
            self.assertFalse(L.verify_chain(db).ok)


if __name__ == "__main__":
    unittest.main()
