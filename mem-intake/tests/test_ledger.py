"""test_ledger — DDL·식별·멱등·append-only·FTS·동시성·불변식 (26)."""
from __future__ import annotations

import json
import sqlite3
import unittest
from unittest import mock

from tests.support import (Env, default_policy, insert_fact, make_root, run_cli,
                           temp_dir, write, write_bytes)

from mem_intake import ledger
from mem_intake.models import IntegrityError_, LedgerError, StoreError

NOW = "2026-12-11T00:00:00Z"
QUOTE = "배포 전에는 반드시 테스트를 실행한다"


def fact(i=0):
    return {"subject": f"deploy.fact.check{i}", "claim": f"배포 전 테스트 규칙 {i}번이다",
            "kind": "fact", "layer": "L1", "verified_at": "2026-12-10T00:00:00Z",
            "ttl_days": 90, "source": {"path": "s.md", "quote": QUOTE}}


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        self.env.source("s.md", QUOTE + "\n")

    def test_T_LED_01_init_objects(self):
        with ledger.connect(self.env.db, mode="ro") as con:
            tables, views, triggers = ledger.object_names(con)
            ver = con.execute("PRAGMA user_version").fetchone()[0]
        self.assertTrue(set(ledger.TABLES) <= tables)
        self.assertTrue(set(ledger.VIEWS) <= views)
        self.assertTrue(set(ledger.TRIGGERS) <= triggers)
        self.assertEqual(ver, 1)
        self.assertEqual(len(ledger.TABLES), 9)
        self.assertEqual(len(ledger.VIEWS), 4)
        self.assertEqual(len(ledger.TRIGGERS), 20)

    def test_T_LED_02_init_idempotent(self):
        result = ledger.initialize(self.env.db, root=self.env.root,
                                   policy=self.env.policy)
        self.assertFalse(result["created"])

    def test_T_LED_03_rowid_exists(self):
        with ledger.connect(self.env.db, mode="ro") as con:
            con.execute("SELECT rowid FROM mem_accepted").fetchall()

    def test_T_LED_04_empty_file(self):
        p = self.env.base / "empty.db"
        p.write_bytes(b"")
        self.assertEqual(ledger.identify(p).kind, "empty")

    def test_T_LED_05_other_application_id(self):
        p = self.env.base / "other.db"
        con = sqlite3.connect(str(p))
        con.execute("PRAGMA application_id = 12345")
        con.execute("CREATE TABLE t(x)")
        con.close()
        self.assertEqual(ledger.identify(p).kind, "not_ours")
        with self.assertRaises(LedgerError) as ctx:
            ledger.initialize(p, root=self.env.root, policy=self.env.policy)
        self.assertEqual(ctx.exception.code, "MI-L003")
        self.assertEqual(ctx.exception.exit_code, 21)

    def test_T_LED_06_future_schema(self):
        p = self.env.base / "future.db"
        con = sqlite3.connect(str(p))
        con.execute(f"PRAGMA application_id = {ledger.APPLICATION_ID}")
        con.execute("PRAGMA user_version = 2")
        con.execute("CREATE TABLE t(x)")
        con.close()
        self.assertEqual(ledger.identify(p).kind, "future")
        with self.assertRaises(LedgerError) as ctx:
            ledger.initialize(p, root=self.env.root, policy=self.env.policy)
        self.assertEqual(ctx.exception.code, "MI-L004")

    def test_T_LED_07_update_accepted_aborts(self):
        self.env.intake([fact()])
        with ledger.connect(self.env.db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE mem_accepted SET claim='x'")

    def test_T_LED_08_delete_supersedes_aborts(self):
        self.env.intake([fact(0)])
        self.env.intake([{**fact(0), "claim": "배포 전 테스트 규칙 영번이다",
                          "verified_at": "2026-12-11T00:00:00Z"}])
        with ledger.connect(self.env.db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM mem_supersedes")

    def test_T_LED_09_same_batch_twice(self):
        write(self.env.root, "a.jsonl", json.dumps(fact()) + "\n")
        env = self.env
        code1, d1, _ = env.cli(["intake", "--from-json", "a.jsonl", "--json"])
        code2, d2, _ = env.cli(["intake", "--from-json", "a.jsonl", "--json"])
        self.assertEqual(env.count("mem_batches"), 1)
        self.assertEqual(env.count("mem_accepted"), 1)
        self.assertTrue(json.loads(d2)["data"]["replayed"])

    def test_T_LED_10_record_rollback(self):
        with mock.patch("mem_intake.ledger.append_audit", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.env.intake([fact()])
        self.assertEqual(self.env.count("mem_batches"), 0)
        self.assertEqual(self.env.count("mem_candidates"), 0)
        self.assertEqual(self.env.count("mem_accepted"), 0)

    def test_T_LED_11_meta_chain_len_update(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                tx.execute("UPDATE meta SET value='1', updated_at=? WHERE key='chain_len'",
                           (NOW,))
        self.assertEqual(self.env.scalar("SELECT value FROM meta WHERE key='chain_len'"), "1")

    def test_T_LED_12_meta_identity_update_aborts(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE meta SET value='x' WHERE key='db_identity'")

    def test_T_LED_13_unknown_meta_insert_aborts(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO meta(key, value, updated_at) VALUES ('x','y',?)",
                            (NOW,))

    def test_T_LED_14_fts_rebuild(self):
        self.env.intake([fact()])
        with ledger.connect(self.env.db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                tx.execute("INSERT INTO mem_fts(mem_fts) VALUES('rebuild')")
            accepted = con.execute("SELECT COUNT(*) FROM mem_accepted").fetchone()[0]
            indexed = con.execute("SELECT COUNT(*) FROM mem_fts").fetchone()[0]
        self.assertEqual(accepted, indexed)

    def test_T_LED_15_neighborhood_slot_latest(self):
        self.env.intake([fact(0)])
        self.env.intake([{**fact(0), "claim": "배포 전 테스트 규칙 영번이다",
                          "verified_at": "2026-12-11T00:00:00Z"}])
        from mem_intake.simhash import make_key
        from tests.support import parse
        c = parse(fact(0), policy=self.env.policy)
        key = make_key(c, self.env.policy)
        with ledger.connect(self.env.db, mode="ro") as con:
            nbh = ledger.neighborhood(con, key, subject=c.subject, kind="fact",
                                      now=NOW, policy=self.env.policy)
        self.assertIsNotNone(nbh.slot)
        self.assertEqual(nbh.slot.claim, "배포 전 테스트 규칙 영번이다")

    def test_T_LED_16_expired_excluded_from_slot(self):
        insert_fact(self.env, id="aaaaaaaaaaaaaaaa", subject="deploy.state.x",
                    claim="배포가 성공했다", kind="state", layer="L0",
                    verified_at="2026-12-01T00:00:00Z", ttl_days=1,
                    expires_at="2026-12-02T00:00:00Z")
        from mem_intake.simhash import make_key
        from tests.support import parse
        c = parse({"subject": "deploy.state.x", "claim": "배포가 실패했다",
                   "kind": "state", "verified_at": NOW}, policy=self.env.policy)
        key = make_key(c, self.env.policy)
        with ledger.connect(self.env.db, mode="ro") as con:
            nbh = ledger.neighborhood(con, key, subject=c.subject, kind="state",
                                      now=NOW, policy=self.env.policy)
        self.assertIsNone(nbh.slot)

    def test_T_LED_17_retired_excluded_from_slot(self):
        insert_fact(self.env, id="bbbbbbbbbbbbbbbb", subject="deploy.state.x",
                    claim="배포가 성공했다", kind="state", layer="L0", retired=True)
        from mem_intake.simhash import make_key
        from tests.support import parse
        c = parse({"subject": "deploy.state.x", "claim": "배포가 실패했다",
                   "kind": "state", "verified_at": NOW}, policy=self.env.policy)
        key = make_key(c, self.env.policy)
        with ledger.connect(self.env.db, mode="ro") as con:
            nbh = ledger.neighborhood(con, key, subject=c.subject, kind="state",
                                      now=NOW, policy=self.env.policy)
        self.assertIsNone(nbh.slot)

    def test_T_LED_18_near_empty(self):
        from mem_intake.simhash import make_key
        from tests.support import parse
        c = parse(fact(0), policy=self.env.policy)
        key = make_key(c, self.env.policy)
        with ledger.connect(self.env.db, mode="ro") as con:
            nbh = ledger.neighborhood(con, key, subject=c.subject, kind="fact",
                                      now=NOW, policy=self.env.policy)
        self.assertEqual(nbh.near, ())

    def test_T_LED_19_slot_invariant_refuses(self):
        insert_fact(self.env, id="cccccccccccccccc", subject="deploy.state.dup",
                    claim="배포가 성공했다", kind="state", layer="L0")
        insert_fact(self.env, id="dddddddddddddddd", subject="deploy.state.dup",
                    claim="배포가 실패했다", kind="state", layer="L0")
        with self.assertRaises(IntegrityError_) as ctx:
            self.env.intake([{"subject": "deploy.state.dup", "claim": "배포가 멈췄다",
                              "kind": "state", "verified_at": NOW}])
        self.assertEqual(ctx.exception.code, "MI-I903")

    def test_T_LED_20_history_live_excludes_expired(self):
        insert_fact(self.env, id="eeeeeeeeeeeeeeee", subject="deploy.state.x",
                    claim="배포가 성공했다", kind="state", layer="L0",
                    verified_at="2026-12-01T00:00:00Z", ttl_days=1,
                    expires_at="2026-12-02T00:00:00Z")
        with ledger.connect(self.env.db, mode="ro") as con:
            result = ledger.history(con, now=NOW)
        self.assertEqual(len(result.rows), 0)

    def test_T_LED_21_history_match(self):
        self.env.intake([{**fact(0), "claim": "pytest 실행은 삼 분 걸린다"}])
        with ledger.connect(self.env.db, mode="ro") as con:
            result = ledger.history(con, now=NOW, match="pytest")
        self.assertEqual(len(result.rows), 1)
        self.assertIn("score", result.rows[0])

    def test_T_LED_22_history_last_zero(self):
        code, _, err = self.env.cli(["history", "--last", "0"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_LED_23_history_last_clamped(self):
        code, data, _ = self.env.json_cli(["history", "--last", "5000"])
        self.assertIn("last_clamped", data["data"]["warnings"])

    def test_T_LED_24_readonly_write_fails(self):
        with ledger.connect(self.env.db, mode="ro") as con:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("INSERT INTO meta(key,value,updated_at) VALUES ('x','y',?)",
                            (NOW,))

    def test_T_LED_25_locked_ledger(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaises((LedgerError, sqlite3.OperationalError)) as ctx:
                    self.env.intake([fact()])
            finally:
                con.execute("ROLLBACK")
        exc = ctx.exception
        if isinstance(exc, LedgerError):
            self.assertIn(exc.code, ("MI-L006",))

    def test_T_LED_26_memory_db_rejected(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--db", ":memory:", "--subject", "a.b",
                                "--claim", "배포는 화요일이다", "--kind", "fact"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S002", err)

    # ---- V59~ 감독 감사 회귀: DDL CHECK 위반이 거부 판정을 21로 바꾸지 않는다 ----
    def test_T_LED_27_out_of_range_ttl_still_recorded(self):
        for ttl in ("-3", "9999"):
            code, data, err = self.env.json_cli([
                "intake", "--subject", f"deploy.fact.ttl{ttl}",
                "--claim", "배포 전 테스트를 돌린다", "--kind", "fact",
                "--verified-at", "2026-12-10T00:00:00Z", "--ttl-days", ttl,
                "--source", "s.md", "--quote", QUOTE])
            self.assertEqual(code, 20, (ttl, err))
            self.assertIn("X405", [f["code"] for f in data["data"]["verdicts"][0]["findings"]])
            row = self.env.with_db(lambda con: con.execute(
                "SELECT ttl_days, raw_json FROM mem_candidates WHERE subject=? "
                "ORDER BY rowid DESC LIMIT 1", (f"deploy.fact.ttl{ttl}",)).fetchone())
            self.assertIsNone(row["ttl_days"])
            self.assertIn(ttl, row["raw_json"])
        self.assertTrue(ledger.verify_chain(self.env.db).ok)

    def test_T_LED_28_tags_json_stays_valid(self):
        policy = default_policy(self.env.root, set_items=("limits.max_tags=40",))
        objs = [{"subject": "deploy.fact.tags", "claim": "배포 전 테스트를 돌린다",
                 "kind": "fact", "layer": "L1",
                 "verified_at": "2026-12-10T00:00:00Z", "ttl_days": 90,
                 "tags": ["t%d" % i + "z" * 28 for i in range(40)],
                 "source": {"path": "s.md", "quote": QUOTE}}]
        self.env.intake(objs, policy=policy)
        text = self.env.scalar("SELECT tags_json FROM mem_candidates LIMIT 1")
        self.assertLessEqual(len(text), 1024)
        self.assertIsInstance(json.loads(text), list)


if __name__ == "__main__":
    unittest.main()
