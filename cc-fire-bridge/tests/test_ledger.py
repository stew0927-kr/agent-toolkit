import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge import ledger as ledger_mod
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.ledger import Ledger, connect
from cc_fire_bridge.models import Acceptance, CriterionResult
from cc_fire_bridge.paths import resolve_repo
from cc_fire_bridge.task import load_task


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo, self.cfg_path, self.config = support.make_env(self.tmp, "ledger")
        Ledger.init(self.config, actor="tester", now=support.NOW)
        self.db = self.config.ledger_db()
        self.ledger = Ledger.open(self.config)

    def tearDown(self):
        try:
            self.ledger.close()
        except Exception:
            pass
        self._tmp.cleanup()

    # ── helpers ───────────────────────────────────────────────────
    def task(self, name="lt", **overrides):
        return load_task(support.make_task(self.tmp / f"{name}.json", **overrides))

    def raw(self):
        return connect(self.db)

    def planned(self, task, idem=None, mode="local", pre=None):
        attempt_id = self.ledger.new_attempt_id()
        return self.ledger.insert_planned(
            task=task, attempt_id=attempt_id, mode=mode,
            idem_key=idem or ("1" * 64), est_micros=task.max_cost_micros,
            approval=None, pre_hashes=pre or {}, actor="tester",
            now=support.NOW)

    def collected(self, task, idem, mode="local"):
        attempt = self.planned(task, idem=idem, mode=mode)
        self.ledger.transition(attempt.attempt_id, "fired", actor="t", now=support.NOW)
        return self.ledger.transition(attempt.attempt_id, "collected", actor="t",
                                      now=support.NOW, finished_ms=support.NOW,
                                      cost_micros=0, cost_source="none")

    # ── tests ─────────────────────────────────────────────────────
    def test_lg01_init_creates_schema(self):
        self.assertTrue(self.db.exists())
        con = self.raw()
        try:
            triggers = con.execute(
                "select count(*) from sqlite_master where type='trigger'").fetchone()[0]
            tables = con.execute(
                "select count(*) from sqlite_master where type='table'").fetchone()[0]
            views = con.execute(
                "select count(*) from sqlite_master where type='view'").fetchone()[0]
            self.assertEqual(triggers, 22)
            self.assertEqual(tables, 9)
            self.assertEqual(views, 3)
            self.assertEqual(con.execute("pragma application_id").fetchone()[0],
                             0x43464231)
        finally:
            con.close()
        self.assertEqual(self.ledger.meta("schema_version"), "1")

    def test_lg02_reinit_idempotent(self):
        before = self.ledger.stats()["events"]
        self.ledger.close()
        result = Ledger.init(self.config, actor="tester", now=support.NOW)
        self.assertFalse(result["created"])
        self.ledger = Ledger.open(self.config)
        self.assertEqual(self.ledger.stats()["events"], before)

    def test_lg03_foreign_ledger(self):
        self.ledger.close()
        foreign = self.config.ledger_dir() / "foreign.db"
        con = sqlite3.connect(str(foreign))
        con.execute("CREATE TABLE x (a INTEGER)")
        con.execute("PRAGMA application_id = 12345")
        con.commit()
        con.close()
        _repo, cfg, config = support.make_env(
            self.tmp, "ledger-foreign", **{"ledger.db": "foreign.db"})
        config.ledger_dir().mkdir(parents=True, exist_ok=True)
        target = config.ledger_db()
        if target != foreign:
            target.write_bytes(foreign.read_bytes())
        with self.assertRaises(CfbError) as ctx:
            Ledger.open(config)
        self.assertEqual(ctx.exception.code, "CFB-D003")
        self.ledger = Ledger.open(self.config)

    def test_lg04_future_schema(self):
        self.ledger.close()
        con = self.raw()
        con.execute("PRAGMA user_version = 99")
        con.close()
        with self.assertRaises(CfbError) as ctx:
            Ledger.open(self.config)
        self.assertEqual(ctx.exception.code, "CFB-D002")
        con = self.raw()
        con.execute("PRAGMA user_version = 1")
        con.close()
        self.ledger = Ledger.open(self.config)

    def test_lg05_wal_unsupported(self):
        repo, cfg, config = support.make_env(self.tmp, "ledger-nowal")

        def fake_connect(db, *, readonly=False, timeout_ms=5000):
            con = ledger_mod.sqlite3.connect(str(db), isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA journal_mode=delete")
            return con

        with mock.patch("cc_fire_bridge.ledger.connect", side_effect=fake_connect):
            with self.assertRaises(CfbError) as ctx:
                Ledger.init(config, actor="tester", now=support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-D006")

    def test_lg06_root_mismatch(self):
        other_repo = support.make_root(self.tmp, name="repo-other")
        cfg = support.write_config(other_repo,
                                   ledger_dir=self.config.ledger_dir())
        from cc_fire_bridge.config import load_config
        config = load_config(cfg)
        with self.assertRaises(CfbError) as ctx:
            Ledger.open(config)
        self.assertEqual(ctx.exception.code, "CFB-D007")

    def test_lg07_audit_update_blocked(self):
        con = self.raw()
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute("UPDATE audit_events SET payload_json='{}' WHERE id=1")
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code, "CFB-D012")
        finally:
            con.close()

    def test_lg08_audit_delete_blocked(self):
        con = self.raw()
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute("DELETE FROM audit_events WHERE id=1")
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code, "CFB-D012")
        finally:
            con.close()

    def test_lg09_replace_blocked(self):
        task = self.task("lg09")
        attempt = self.planned(task)
        con = self.raw()
        try:
            row = con.execute("SELECT * FROM attempts WHERE attempt_id=?",
                              (attempt.attempt_id,)).fetchone()
            columns = [d[0] for d in con.execute(
                "SELECT * FROM attempts LIMIT 0").description]
            values = [row[c] for c in columns]
            sql = (f"INSERT OR REPLACE INTO attempts ({', '.join(columns)}) "
                   f"VALUES ({', '.join('?' for _ in columns)})")
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute(sql, values)
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code, "CFB-D012")
            still = con.execute("SELECT status FROM attempts WHERE attempt_id=?",
                                (attempt.attempt_id,)).fetchone()[0]
            self.assertEqual(still, "planned")
        finally:
            con.close()

    def test_lg10_illegal_transition(self):
        task = self.task("lg10")
        attempt = self.collected(task, "2" * 64)
        with self.assertRaises(CfbError) as ctx:
            self.ledger.transition(attempt.attempt_id, "fired", actor="t",
                                   now=support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-D010")

    def test_lg11_identity_update_blocked(self):
        task = self.task("lg11")
        attempt = self.planned(task)
        con = self.raw()
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute("UPDATE attempts SET attempt_id='att-" + "0" * 20 +
                            "' WHERE attempt_id=?", (attempt.attempt_id,))
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code, "CFB-D012")
        finally:
            con.close()

    def test_lg12_approval_second_use(self):
        from cc_fire_bridge.gate import make_approval
        task = self.task("lg12", forbidden_tags=["pay"])
        approval = make_approval(task, "a" * 64, "", mode="local",
                                 reason="승인 사유 테스트", expires_min=60,
                                 actor="t", now=support.NOW)
        self.ledger.add_approval(approval)
        first = self.planned(self.task("lg12b"))
        self.assertTrue(self.ledger.use_approval(approval.hash, first.attempt_id))
        second = self.planned(self.task("lg12c"), idem="9" * 64)
        self.assertFalse(self.ledger.use_approval(approval.hash, second.attempt_id))
        con = self.raw()
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute("UPDATE approvals SET used_attempt_id=? WHERE "
                            "approval_hash=?", (second.attempt_id, approval.hash))
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code, "CFB-D012")
        finally:
            con.close()

    def test_lg13_live_idem_duplicate(self):
        task = self.task("lg13")
        self.planned(task, idem="3" * 64)
        with self.assertRaises(CfbError) as ctx:
            self.planned(task, idem="3" * 64)
        self.assertEqual(ctx.exception.code, "CFB-G011")

    def test_lg14_failed_then_same_key(self):
        task = self.task("lg14")
        self.ledger.insert_blocked(task=task, mode="local", idem_key="4" * 64,
                                   error=CfbError("CFB-G006", detail="x"),
                                   actor="t", now=support.NOW)
        attempt = self.planned(task, idem="4" * 64)
        self.assertEqual(attempt.status, "planned")

    def test_lg15_attempt_seq(self):
        task = self.task("lg15")
        seqs = [self.planned(task, idem=f"{i}" * 64).attempt_seq for i in range(1, 4)]
        self.assertEqual(seqs, [1, 2, 3])

    def test_lg16_acceptance_revisions(self):
        task = self.task("lg16")
        attempt = self.planned(task)
        first = Acceptance(overall="pass",
                           results=(CriterionResult("AC1", "pass", "ok"),))
        self.assertEqual(self.ledger.add_acceptance(attempt.attempt_id, first,
                                                    now=support.NOW), 1)
        second = Acceptance(overall="fail",
                            results=(CriterionResult("AC1", "fail", "no"),))
        self.assertEqual(self.ledger.add_acceptance(attempt.attempt_id, second,
                                                    now=support.NOW), 2)
        self.assertEqual(self.ledger.acceptance_of(attempt.attempt_id).overall,
                         "fail")

    def test_lg17_chain_ok(self):
        status = self.ledger.verify_chain()
        self.assertTrue(status.ok)
        self.assertEqual(status.head, self.ledger.meta("chain_head"))
        self.assertEqual(status.anchor_status, "ok")

    def test_lg18_payload_tamper_detected(self):
        con = self.raw()
        con.execute("DROP TRIGGER audit_events_no_update")
        con.execute("UPDATE audit_events SET payload_json=payload_json || ' ' "
                    "WHERE id=1")
        con.close()
        status = self.ledger.verify_chain()
        self.assertFalse(status.ok)
        self.assertEqual(status.first_bad_id, 1)

    def test_lg19_anchor_truncated(self):
        total = self.ledger.stats()["events"]
        anchor = Path(self.config.ledger_dir()) / "chain.anchor"
        anchor.write_text(json.dumps({"chain": "cfb-chain/1", "seq": total + 3,
                                      "head": "0" * 64, "at_ms": 1}),
                          encoding="utf-8")
        status = self.ledger.verify_chain()
        self.assertEqual(status.anchor_status, "truncated")
        self.assertFalse(status.ok)

    def test_lg20_anchor_stale(self):
        total = self.ledger.stats()["events"]
        anchor = Path(self.config.ledger_dir()) / "chain.anchor"
        anchor.write_text(json.dumps({"chain": "cfb-chain/1", "seq": total - 1,
                                      "head": "0" * 64, "at_ms": 1}),
                          encoding="utf-8")
        status = self.ledger.verify_chain()
        self.assertEqual(status.anchor_status, "stale")
        self.assertIn("CFB-W022", status.warnings)

    def test_lg21_collected_requires_finished(self):
        task = self.task("lg21")
        attempt = self.planned(task, idem="5" * 64)
        self.ledger.transition(attempt.attempt_id, "fired", actor="t",
                               now=support.NOW)
        with self.assertRaises(CfbError) as ctx:
            self.ledger.transition(attempt.attempt_id, "collected", actor="t",
                                   now=support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-D013")

    def test_lg22_failed_requires_error(self):
        task = self.task("lg22")
        attempt = self.planned(task, idem="6" * 64)
        with self.assertRaises(CfbError) as ctx:
            self.ledger.transition(attempt.attempt_id, "failed", actor="t",
                                   now=support.NOW, finished_ms=support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-D013")

    def test_lg23_busy_retry(self):
        class Flaky:
            def __init__(self, inner):
                self.inner = inner
                self.fails = 2

            def execute(self, sql, *args, **kwargs):
                if sql.strip().upper().startswith("BEGIN IMMEDIATE") and self.fails:
                    self.fails -= 1
                    raise sqlite3.OperationalError("database is locked")
                return self.inner.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self.inner, name)

        self.ledger._con = Flaky(self.ledger._con)
        self.ledger.record_call(task_id="RETRY-1", attempt_id=None, mode="local",
                                outcome="fired", now=support.NOW)
        self.assertEqual(self.ledger.count_calls(task_id="RETRY-1",
                                                 since_ms=support.NOW - 10_000)[0], 1)

    def test_lg24_readonly_missing_file(self):
        repo, cfg, config = support.make_env(self.tmp, "ledger-ro")
        with self.assertRaises(CfbError) as ctx:
            Ledger.open(config, readonly=True)
        self.assertEqual(ctx.exception.code, "CFB-D001")
        self.assertFalse(config.ledger_db().exists())

    def test_lg25_count_calls_boundary(self):
        now = support.NOW
        window = 3600
        self.ledger.record_call(task_id="B-1", attempt_id=None, mode="local",
                                outcome="fired", now=now - window * 1000)
        self.ledger.record_call(task_id="B-1", attempt_id=None, mode="local",
                                outcome="fired", now=now - window * 1000 + 1)
        task_calls, _acct = self.ledger.count_calls(
            task_id="B-1", since_ms=now - window * 1000)
        self.assertEqual(task_calls, 1)

    def test_lg26_meta_head_updated(self):
        task = self.task("lg26")
        self.planned(task, idem="7" * 64)
        con = self.raw()
        last = con.execute("SELECT hash FROM audit_events ORDER BY id DESC "
                           "LIMIT 1").fetchone()[0]
        con.close()
        self.assertEqual(self.ledger.meta("chain_head"), last)

    def test_lg27_event_payload_redacted(self):
        secret = "sk-" + "q" * 24
        self.ledger.add_event("report", task_id=None, attempt_id=None,
                              actor="t", payload={"note": secret},
                              now=support.NOW)
        con = self.raw()
        payload = con.execute("SELECT payload_json FROM audit_events ORDER BY "
                              "id DESC LIMIT 1").fetchone()[0]
        con.close()
        self.assertNotIn(secret, payload)
        self.assertIn("REDACTED", payload)

    def test_lg28_approval_roundtrip(self):
        from cc_fire_bridge.gate import make_approval
        task = self.task("lg28", forbidden_tags=["pay"])
        approval = make_approval(task, "d" * 64, "e" * 40, mode="local",
                                 reason="왕복 검사 사유", expires_min=30,
                                 actor="tester", now=support.NOW)
        self.ledger.add_approval(approval)
        row = self.ledger.get_approval(approval.hash)
        self.assertIsNotNone(row)
        self.assertEqual(row.task_id, task.task_id)
        self.assertEqual(row.prompt_sha256, "d" * 64)
        self.assertEqual(tuple(row.forbidden_tags), ("pay",))
        self.assertEqual(row.expires_ms, approval.expires_ms)

    def test_lg29_two_task_versions(self):
        task_a = self.task("lg29a", prompt="첫 번째 요청")
        attempt_a = self.planned(task_a, idem="8" * 64)
        task_b = self.task("lg29b", prompt="두 번째 요청")
        attempt_b = self.planned(task_b, idem="9" * 64)
        self.assertNotEqual(attempt_a.task_fp, attempt_b.task_fp)
        con = self.raw()
        count = con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        first = con.execute("SELECT prompt_sha256 FROM tasks WHERE task_fp=?",
                            (attempt_a.task_fp,)).fetchone()[0]
        con.close()
        self.assertEqual(count, 2)
        from cc_fire_bridge.text import sha256_hex
        self.assertEqual(first, sha256_hex(task_a.prompt))

    def test_lg30_replace_off_still_blocked(self):
        task = self.task("lg30")
        attempt = self.planned(task, idem="a" * 64)
        con = sqlite3.connect(str(self.db), isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA recursive_triggers=OFF")
            row = con.execute("SELECT * FROM attempts WHERE attempt_id=?",
                              (attempt.attempt_id,)).fetchone()
            columns = [d[0] for d in con.execute(
                "SELECT * FROM attempts LIMIT 0").description]
            values = [row[c] for c in columns]
            sql = (f"INSERT OR REPLACE INTO attempts ({', '.join(columns)}) "
                   f"VALUES ({', '.join('?' for _ in columns)})")
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute(sql, values)
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code,
                             "CFB-D012")
            preserved = con.execute(
                "SELECT idem_key FROM attempts WHERE attempt_id=?",
                (attempt.attempt_id,)).fetchone()[0]
            self.assertEqual(preserved, "a" * 64)
        finally:
            con.close()

    def test_lg31_task_snapshot_content_differs(self):
        task = self.task("lg31")
        self.planned(task, idem="b" * 64)
        con = self.raw()
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute(
                    "INSERT INTO tasks(task_fp, task_id, title, prompt_sha256, "
                    "prompt_bytes, acceptance_hash, acceptance_json, "
                    "forbidden_tags_json, repo_head, max_cost_micros, notes_hash, "
                    "first_seen_ms, updated_at_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (task.sha256, task.task_id, task.title, "f" * 64, 10,
                     "0" * 64, "[]", "[]", "", 1, "0" * 64, 1, 1))
            self.assertEqual(ledger_mod.map_integrity(ctx.exception).code,
                             "CFB-D012")
        finally:
            con.close()

    def test_lg32_tasks_update_delete_blocked(self):
        task = self.task("lg32")
        self.planned(task, idem="c" * 64)
        con = self.raw()
        try:
            for sql in ("UPDATE tasks SET title='x'",
                        "DELETE FROM tasks"):
                with self.assertRaises(sqlite3.IntegrityError) as ctx:
                    con.execute(sql)
                self.assertEqual(ledger_mod.map_integrity(ctx.exception).code,
                                 "CFB-D012")
        finally:
            con.close()

    def test_lg33_pre_hashes_roundtrip(self):
        task = self.task("lg33")
        pre = {"README.md": "a" * 64, "src/x.py": "b" * 64}
        attempt = self.planned(task, idem="d" * 64, pre=pre)
        loaded = self.ledger.get_attempt(attempt.attempt_id)
        self.assertEqual(dict(loaded.pre_hashes), pre)

    def test_lg34_guard_one_to_one(self):
        task = self.task("lg34")
        self.planned(task, idem="e" * 64)
        con = self.raw()
        pairs = {}
        for kind, table in (("attempt", "attempts"), ("task", "tasks"),
                            ("approval", "approvals")):
            rows = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            guard = con.execute("SELECT COUNT(*) FROM immutability_guard "
                                "WHERE kind=?", (kind,)).fetchone()[0]
            pairs[kind] = (rows, guard)
        con.close()
        self.assertEqual(pairs["attempt"][0], pairs["attempt"][1])
        self.assertEqual(pairs["task"][0], pairs["task"][1])

    def test_lg35_finished_ms_missing_is_d013(self):
        task = self.task("lg35")
        attempt = self.planned(task, idem="f" * 64)
        self.ledger.transition(attempt.attempt_id, "fired", actor="t",
                               now=support.NOW)
        with self.assertRaises(CfbError) as ctx:
            self.ledger.transition(attempt.attempt_id, "collected", actor="t",
                                   now=support.NOW)
        self.assertEqual(ctx.exception.code, "CFB-D013")
        self.assertIn("finished_ms", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
