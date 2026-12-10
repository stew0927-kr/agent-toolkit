"""DDL·식별·멱등·seq·계보·append-only·슬롯 PK·effective_severity·트랜잭션 (26)."""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
from unittest import mock

import support
from support import TempDir, run_cli, write

from compaction_gate import ledger as L


class LedgerTests(TempDir):
    def db(self, name: str = "ledger.db"):
        return self.ledger(name)

    def cli_check(self, db, *extra, source=None, summary=None, session="s", seq=None):
        src, summ, _ = self.files(source or support.SHORT_SOURCE,
                                  summary or support.SHORT_SUMMARY)
        argv = ["--root", self.root, "--db", db, "check", "--source", src,
                "--summary", summ, "--session", session]
        if seq is not None:
            argv += ["--seq", seq]
        return run_cli(*argv, *extra)

    # T-LED-01
    def test_T_LED_01_init_schema(self):
        db = self.db()
        with L.connect(db, mode="ro") as con:
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            views = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='view'")}
            triggers = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'")}
            version = con.execute("PRAGMA user_version").fetchone()[0]
            app_id = con.execute("PRAGMA application_id").fetchone()[0]
        self.assertTrue(set(L.TABLE_NAMES) <= tables)
        self.assertTrue(set(L.VIEW_NAMES) <= views)
        self.assertEqual(len(triggers & set(L.TRIGGER_NAMES)), 19)
        self.assertEqual(version, 1)
        self.assertEqual(app_id, 1129270599)

    # T-LED-02
    def test_T_LED_02_init_idempotent(self):
        db = self.db()
        second = L.initialize(db, root=self.root, policy=self.policy)
        self.assertFalse(second.created)
        self.assertEqual(second.schema_version, 1)

    # T-LED-03
    def test_T_LED_03_empty_file(self):
        path = write(self.root / "empty.db", "")
        self.assertEqual(L.identify(path).kind, "empty")

    # T-LED-04
    def test_T_LED_04_not_ours(self):
        path = self.root / "foreign.db"
        con = sqlite3.connect(path)
        con.execute("PRAGMA application_id = 1234")
        con.execute("CREATE TABLE x(a)")
        con.commit()
        con.close()
        self.assertEqual(L.identify(path).kind, "not_ours")
        with self.assertRaises(L.LedgerError) as ctx:
            L.initialize(path, root=self.root, policy=self.policy)
        self.assertEqual(ctx.exception.code, "CG-L002")

    # T-LED-05
    def test_T_LED_05_future_schema(self):
        path = self.root / "future.db"
        con = sqlite3.connect(path)
        con.execute("PRAGMA application_id = 1129270599")
        con.execute("PRAGMA user_version = 99")
        con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        con.commit()
        con.close()
        self.assertEqual(L.identify(path).kind, "future")
        with self.assertRaises(L.LedgerError) as ctx:
            L.initialize(path, root=self.root, policy=self.policy)
        self.assertEqual(ctx.exception.code, "CG-L003")

    # T-LED-06
    def test_T_LED_06_check_then_history(self):
        db = self.db()
        result = self.cli_check(db)
        self.assertIn(result.code, (0, 10, 20), result.err)
        rows = L.history(db)
        self.assertEqual(len(rows), 1)
        self.assertIn(str(rows[0].verdict), ("PASS", "WARN", "BLOCKED"))

    # T-LED-07
    def test_T_LED_07_idempotent(self):
        db = self.db()
        self.cli_check(db, seq=1)
        second = json.loads(self.cli_check(db, "--json", seq=1).out)
        self.assertTrue(second["data"]["recorded"] is False)
        self.assertEqual(len(L.history(db)), 1)

    # T-LED-08
    def test_T_LED_08_seq_autoincrement(self):
        db = self.db()
        for _ in range(3):
            self.cli_check(db)
        seqs = sorted(r.seq for r in L.history(db, last=10))
        self.assertEqual(seqs, [1, 2, 3])

    # T-LED-09
    def test_T_LED_09_consecutive(self):
        db = self.db()
        for _ in range(3):
            self.cli_check(db)
        consecutive = {r.seq: r.consecutive for r in L.history(db, last=10)}
        self.assertEqual(consecutive, {1: 1, 2: 2, 3: 3})

    # T-LED-10
    def test_T_LED_10_parent_lineage(self):
        db = self.db()
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                L.ensure_session(con, session_id="parent", parent_id=None,
                                 root=str(self.root.resolve()), at="2026-12-11T00:00:00+09:00")
            with L.transaction(con):
                L.ensure_session(con, session_id="child", parent_id="parent",
                                 root=str(self.root.resolve()), at="2026-12-11T00:00:00+09:00")
                con.execute(
                    "INSERT OR IGNORE INTO compaction_policies(policy_id, name, sha256,"
                    " source, json, created_at) VALUES ('p','default',?,'default','{}',?)",
                    (self.policy.sha256, "2026-12-11T00:00:00+09:00"))
                policy_id = con.execute(
                    "SELECT policy_id FROM compaction_policies").fetchone()[0]
                con.execute(
                    "INSERT INTO compaction_runs(session_id, seq, consecutive, created_at,"
                    " source_path, source_sha256, source_chars, summary_path, summary_sha256,"
                    " summary_chars, policy_id, policy_sha256, verdict, exit_code,"
                    " codes_json, block_count, warn_count, slot_found, slot_required,"
                    " lines_total, lines_unevidenced, unevidenced_ratio, tool_version,"
                    " schema_version, elapsed_ms, args_json) VALUES"
                    " ('parent',1,1,?, 's',?,'1','m',?,'1',?,?,'PASS',0,'[]',0,0,6,6,1,0,0,"
                    " '0.1.0',1,0,'{}')",
                    ("2026-12-11T00:00:00+09:00", "a" * 64, "b" * 64, policy_id,
                     self.policy.sha256))
        self.cli_check(db, "--parent", "parent", session="child", seq=1)
        rows = {r.session_id: r for r in L.history(db, last=10)}
        # 부모 세션은 seq 1 하나, 자식은 부모 마지막 +1 → consecutive 2
        child = [r for r in L.history(db, last=10) if r.session_id == "child"][0]
        self.assertEqual(child.consecutive, 2)

    # T-LED-11
    def test_T_LED_11_runs_append_only(self):
        db = self.db()
        self.cli_check(db)
        with L.connect(db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE compaction_runs SET verdict='PASS'")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE meta SET value='x' WHERE key='db_identity'")

    # T-LED-12
    def test_T_LED_12_findings_delete_blocked(self):
        db = self.db()
        self.cli_check(db, source=support.long_source(),
                       summary=support.NO_TAIL_SUMMARY)
        with L.connect(db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM compaction_findings")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM compaction_slots")

    # T-LED-13
    def test_T_LED_13_sessions_delete_blocked(self):
        db = self.db()
        self.cli_check(db)
        with L.connect(db, mode="rw") as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM compaction_sessions")

    # T-LED-14
    def test_T_LED_14_sessions_update_allowed(self):
        db = self.db()
        self.cli_check(db)
        with L.connect(db, mode="rw") as con:
            con.execute("UPDATE compaction_sessions SET ended_at=?",
                        ("2099-12-11T01:00:00+09:00",))
            row = con.execute("SELECT ended_at FROM compaction_sessions").fetchone()
        self.assertEqual(row[0], "2099-12-11T01:00:00+09:00")

    # T-LED-15
    def test_T_LED_15_two_records_same_seq(self):
        db = self.db()
        self.cli_check(db, seq=1)
        other = support.summary_with(goal="다른 목표", constraints="다른 제약",
                                     progress="다른 진행", decisions="다른 결정",
                                     open="다른 질문", next="다른 다음")
        result = json.loads(self.cli_check(db, "--json", summary=other, seq=1).out)
        self.assertEqual(result["data"]["verdict"], "BLOCKED")
        self.assertFalse(result["data"]["recorded"])
        self.assertEqual(len(L.history(db)), 1)

    # T-LED-16
    def test_T_LED_16_history_last(self):
        db = self.db()
        for _ in range(4):
            self.cli_check(db)
        rows = L.history(db, last=3)
        self.assertEqual(len(rows), 3)
        created = [(r.created_at, r.run_id) for r in rows]
        self.assertEqual(created, sorted(created, reverse=True))

    # T-LED-17
    def test_T_LED_17_history_code_filter(self):
        db = self.db()
        self.cli_check(db, source=support.long_source(),
                       summary=support.NO_TAIL_SUMMARY)
        self.cli_check(db, seq=1, session="clean")
        found = L.history(db, code="C005")
        self.assertEqual(len(found), 1)
        self.assertIn("C005", found[0].codes)

    # T-LED-18
    def test_T_LED_18_stats_top_codes(self):
        db = self.db()
        self.cli_check(db, source=support.long_source(),
                       summary=support.NO_TAIL_SUMMARY)
        stats = L.stats(db)
        self.assertEqual(stats["runs"], 1)
        self.assertEqual(stats["blocked"], 1)
        self.assertTrue(all(code.startswith("C0") for code, _ in stats["top_codes"]))

    # T-LED-19
    def test_T_LED_19_export_bridge_keys(self):
        db = self.db()
        self.cli_check(db)
        result = L.export_bridge(db, run_id=1, last=1, target="bridge-mem", out=None)
        allowed = {"summary", "detail", "kind", "session_id", "ts", "source_ref",
                   "vector", "rule_source", "rule_topic"}
        lines = [json.loads(line) for line in result.text.splitlines() if line]
        self.assertTrue(lines)
        for obj in lines:
            self.assertTrue(set(obj) <= allowed)
            self.assertIn("summary", obj)
            self.assertIn(obj["kind"], ("decision", "rule", "observation"))

    # T-LED-20
    def test_T_LED_20_export_without_text(self):
        db = self.db()
        self.cli_check(db, "--no-store-text")
        with self.assertRaises(L.StoreError) as ctx:
            L.export_bridge(db, run_id=1, last=1, target="bridge-mem", out=None)
        self.assertEqual(ctx.exception.code, "CG-U008")

    # T-LED-21
    def test_T_LED_21_export_deterministic(self):
        db = self.db()
        self.cli_check(db)
        first = L.export_bridge(db, run_id=1, last=1, target="bridge-mem", out=None)
        second = L.export_bridge(db, run_id=1, last=1, target="bridge-mem", out=None)
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.text, second.text)

    # T-LED-22
    def test_T_LED_22_db_symlink_rejected(self):
        target = self.db("real.db")
        link = self.root / "link.db"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        with self.assertRaises(L.StoreError) as ctx:
            L.resolve_db_path(link, self.root)
        self.assertEqual(ctx.exception.code, "CG-S005")

    # T-LED-23
    def test_T_LED_23_verifier_does_not_import_ledger(self):
        source = (support._ROOT / "compaction_gate" / "verifier.py").read_text(
            encoding="utf-8")
        self.assertNotIn("import ledger", source)
        self.assertNotIn("from .ledger", source)

    # T-LED-24
    def test_T_LED_24_json_slots_rows(self):
        payload = {s: [f"{s} 하나", f"{s} 둘"] for s in
                   ("GOAL", "CONSTRAINTS", "PROGRESS", "DECISIONS", "OPEN", "NEXT")}
        src = write(self.root / "source.txt", support.SHORT_SOURCE)
        summ = write(self.root / "slots.json", json.dumps(payload, ensure_ascii=False))
        db = self.db()
        result = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                         "--summary", summ, "--session", "s-json",
                         "--input-format", "json-slots")
        self.assertIn(result.code, (0, 10, 20), result.err)
        with L.connect(db, mode="ro") as con:
            rows = con.execute("SELECT slot, line_no FROM compaction_slots").fetchall()
        self.assertEqual(len(rows), 12)

    # T-LED-25
    def test_T_LED_25_waived_finding(self):
        db = self.db()
        reason = ("보호 구간 금액이 요약에 없지만 계약서 원본에 별도 첨부되어 있어 정보 손실이 아니라고 판단했습니다")
        src, summ, _ = self.files(support.long_source(), support.NO_TAIL_SUMMARY)
        result = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                         "--summary", summ, "--session", "s-waive",
                         "--waive", "C005", "--reason", reason)
        self.assertEqual(result.code, 10, result.err)
        with L.connect(db, mode="ro") as con:
            row = con.execute("SELECT severity, effective_severity, waived, code "
                              "FROM compaction_findings").fetchone()
            verdict = con.execute("SELECT verdict FROM compaction_runs").fetchone()[0]
        self.assertEqual(row["severity"], "BLOCK")
        self.assertEqual(row["effective_severity"], "WARN")
        self.assertEqual(row["waived"], 1)
        self.assertEqual(verdict, "WARN")

    # T-LED-26
    def test_T_LED_26_append_audit_outside_transaction(self):
        db = self.db()
        with L.connect(db, mode="rw") as con:
            with self.assertRaises(L.InternalError) as ctx:
                L.append_audit(con, kind="check", run_id=None, subject="x",
                               detail={}, at="2026-12-11T00:00:00+09:00", actor="local")
        self.assertEqual(ctx.exception.code, "CG-X001")

    # T-LED-27
    def test_T_LED_27_chain_head_after_waive(self):
        # waive 이벤트가 check 이벤트 뒤에 붙는다면 보고하는 chain_head는 **마지막 머리**다.
        # 그 값이 실제 머리와 다르면 README의 CI 절차(다음 실행의 --expect-head)가 거짓으로 죽는다.
        db = self.db()
        reason = ("보호 구간 금액이 요약에 없지만 계약서 원본에 별도 첨부되어 있어 정보 손실이 아니라고 판단했습니다")
        src, summ, _ = self.files(support.long_source(), support.NO_TAIL_SUMMARY)
        result = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                         "--summary", summ, "--session", "s-head", "--json",
                         "--waive", "C005", "--reason", reason)
        self.assertEqual(result.code, 10, result.err)
        data = json.loads(result.out)["data"]
        self.assertEqual(data["chain_head"], L.head(db)[0])
        follow = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                         "--summary", summ, "--session", "s-head", "--seq", "2",
                         "--json", "--expect-head", data["chain_head"])
        self.assertNotIn("CG-L011", follow.out + follow.err)
        self.assertIn(follow.code, (0, 10, 20), follow.err)
        self.assertTrue(json.loads(follow.out)["data"]["recorded"])

    # T-LED-28
    def test_T_LED_28_insert_race_retries_to_unchanged(self):
        from compaction_gate import cli
        db = self.db()

        def record():
            report = support.run_check(support.SHORT_SOURCE, support.SHORT_SUMMARY,
                                       self.policy, session="s-race", seq=1)
            slots, terms = cli._record_payload(report, self.policy, False, False)
            return L.record_run(
                db, report=report, policy=self.policy, session_id="s-race", seq=1,
                parent_id=None, root=self.root,
                source=support._meta(support.SHORT_SOURCE, "source.txt"),
                summary=support._meta(support.SHORT_SUMMARY, "summary.md"),
                prev_sha=None, prev_decisions=0, slots=slots, terms=terms,
                overrides=[], args={}, elapsed_ms=0)

        first = record()
        self.assertTrue(first.recorded)
        real = L.find_run_by_seq
        calls = {"n": 0}

        def flaky(con, session_id, seq):
            calls["n"] += 1
            if calls["n"] == 1:
                return None      # 다른 프로세스가 방금 끼어들었다고 가정
            return real(con, session_id, seq)

        with mock.patch.object(L, "find_run_by_seq", flaky):
            second = record()
        self.assertTrue(second.unchanged)
        self.assertEqual(second.run_id, first.run_id)
        self.assertEqual(len(L.history(db)), 1)


if __name__ == "__main__":
    unittest.main()
