"""test_ledger.py — L01~L27: DDL·상태 전이·WAL·동시성·트리거·stale 범위."""
from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import ledger, scanner
from hobble_audit.errors import LedgerError, ValidationError
from hobble_audit.models import Action, Decision, FindingStatus, ScanStats
from hobble_audit.rules import load_rules

NOW = "2026-12-10T01:00:00.000Z"
LATER = "2026-12-10T02:00:00.000Z"


def finding_for(text: str, rel: str = "CLAUDE.md"):
    findings, _ = support.scan_file(text, rel)
    return findings[0]


def setup(self, name: str = "root"):
    return support.make_ledger(self.tmp, name, now=NOW)


def start_run(con, run_id: str, now: str = NOW, command: str = "scan") -> None:
    with ledger.transaction(con):
        ledger.record_run_start(con, run_id=run_id, command=command,
                                root="/r", args_json="{}", rules_hash=None,
                                started_at=now)


def decide(con, finding, action, reason="충분히 긴 사유입니다", *, now=NOW,
           decision_id=None, supersedes=None, **kwargs):
    decision = support.make_decision(finding, action, reason, now=now,
                                     decision_id=decision_id,
                                     supersedes=supersedes, **kwargs)
    ledger.insert_decision(con, decision, now=now)
    return decision


class LedgerTest(support.TempCase):
    def test_l01_initialize_creates_schema(self):
        root, db, con = setup(self)
        try:
            self.assertTrue(db.exists())
            names = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue(set(ledger.REQUIRED_TABLES) <= names)
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(con.execute("PRAGMA application_id").fetchone()[0],
                             ledger.APPLICATION_ID)
        finally:
            con.close()

    def test_l02_initialize_is_idempotent(self):
        root, db, con = setup(self)
        con.close()
        again = ledger.initialize(db, root=root, rules_hash="x" * 64, now=LATER)
        self.assertFalse(again.created)
        con = ledger.open_ledger(db)
        try:
            count = con.execute("SELECT count(*) FROM audit_events "
                                "WHERE event_type='init'").fetchone()[0]
            self.assertEqual(count, 1)
        finally:
            con.close()

    def test_l03_root_mismatch_rejected(self):
        root, db, con = setup(self)
        con.close()
        other = self.tmp / "other"
        other.mkdir()
        with self.assertRaises(ValidationError) as ctx:
            ledger.initialize(db, root=other, rules_hash="x" * 64, now=NOW)
        self.assertEqual(ctx.exception.code, "HA-V004")

    def test_l04_future_schema_rejected(self):
        root, db, con = setup(self)
        con.execute("PRAGMA user_version=2")
        con.close()
        with self.assertRaises(LedgerError) as ctx:
            ledger.open_ledger(db)
        self.assertEqual(ctx.exception.code, "HA-L003")

    def test_l05_foreign_db_rejected(self):
        path = self.tmp / "foreign.db"
        con = sqlite3.connect(path)
        con.execute("PRAGMA application_id=12345")
        con.execute("CREATE TABLE t(x)")
        con.commit()
        con.close()
        with self.assertRaises(LedgerError) as ctx:
            ledger.open_ledger(path)
        self.assertEqual(ctx.exception.code, "HA-L004")

    def test_l06_corrupt_ledger_rejected(self):
        root, db, con = setup(self)
        con.execute("DROP TABLE meta")
        con.close()
        with self.assertRaises(LedgerError) as ctx:
            ledger.open_ledger(db)
        self.assertEqual(ctx.exception.code, "HA-L002")

    def test_l07_wal_mode(self):
        root, db, con = setup(self)
        try:
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
        finally:
            con.close()

    def test_l08_foreign_keys_on(self):
        root, db, con = setup(self)
        try:
            self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute(
                    "INSERT INTO findings(finding_id,rule_id,file_path,line_start,"
                    "line_end,col_start,col_end,snippet_hash,snippet_preview,"
                    "confidence,status,occurrences,guarded,first_seen_at,"
                    "last_seen_at,first_run_id,last_run_id,updated_at) "
                    "VALUES('a'*16,'r','x.md',1,1,1,1,'h','p','high','open',1,0,"
                    "'t','t','missing-run','missing-run','t')")
        finally:
            con.rollback()
            con.close()

    def test_l09_new_findings_are_inserted(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                stats = ledger.upsert_findings(con, run_id="r1", findings=[finding],
                                               now=NOW)
            self.assertEqual(stats.fresh, 1)
            row = ledger.get_finding(con, finding.finding_id)
            self.assertEqual(row.status, FindingStatus.OPEN)
            self.assertIsNone(row.stale_since)
        finally:
            con.close()

    def test_l10_occurrences_replaced_on_rescan(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            start_run(con, "r2", LATER)
            from dataclasses import replace as dc_replace
            updated = dc_replace(finding, occurrences=4)
            with ledger.transaction(con):
                stats = ledger.upsert_findings(con, run_id="r2", findings=[updated],
                                               now=LATER)
            self.assertEqual(stats.updated, 1)
            row = ledger.get_finding(con, finding.finding_id)
            self.assertEqual(row.occurrences, 4)
            self.assertEqual(row.last_seen_at, LATER)
        finally:
            con.close()

    def test_l11_mark_stale_sets_timestamp(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            start_run(con, "r2", LATER)
            with ledger.transaction(con):
                count = ledger.mark_stale(con, run_id="r2", now=LATER,
                                          scanned_paths=frozenset({"CLAUDE.md"}),
                                          partial=False)
            self.assertEqual(count, 1)
            self.assertEqual(ledger.get_finding(con, finding.finding_id).stale_since,
                             LATER)
            self.assertEqual(ledger.current_findings(con), [])
            self.assertEqual(len(ledger.current_findings(con, include_stale=True)), 1)
        finally:
            con.close()

    def test_l12_reappearing_finding_clears_stale(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            start_run(con, "r2", LATER)
            with ledger.transaction(con):
                ledger.mark_stale(con, run_id="r2", now=LATER,
                                  scanned_paths=frozenset({"CLAUDE.md"}), partial=False)
            start_run(con, "r3", "2026-12-10T03:00:00.000Z")
            with ledger.transaction(con):
                stats = ledger.upsert_findings(con, run_id="r3", findings=[finding],
                                               now="2026-12-10T03:00:00.000Z")
            self.assertEqual(stats.restaled, 1)
            self.assertIsNone(ledger.get_finding(con, finding.finding_id).stale_since)
        finally:
            con.close()

    def test_l13_latest_decision(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            first = decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            second = decide(con, finding, Action.MEASURE, now=LATER,
                            decision_id="d" + "2" * 19, supersedes=first.decision_id)
            latest = ledger.latest_decisions(con)[finding.finding_id]
            self.assertEqual(latest.decision_id, second.decision_id)
            self.assertEqual(len(ledger.decisions_for(con, finding.finding_id)), 2)
            self.assertEqual(ledger.get_finding(con, finding.finding_id).status,
                             FindingStatus.MEASURING)
        finally:
            con.close()

    def test_l14_supersedes_is_unique(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            first = decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            # 같은 finding에서 분기: 두 번째 결정이 first를 덮은 뒤 또 덮으려 하면
            # 최신 결정 검사(HA-V009)가 먼저 막는다.
            decide(con, finding, Action.MEASURE, now=LATER,
                   decision_id="d" + "2" * 19, supersedes=first.decision_id)
            with self.assertRaises(ValidationError) as ctx:
                decide(con, finding, Action.KEEP, now="2026-12-10T03:00:00.000Z",
                       decision_id="d" + "3" * 19, supersedes=first.decision_id)
            self.assertEqual(ctx.exception.code, "HA-V009")
            unique = con.execute("SELECT count(*) FROM sqlite_master WHERE type='index' "
                                 "AND name='uq_decisions_supersedes'").fetchone()[0]
            self.assertEqual(unique, 1)
        finally:
            con.close()

    def test_l15_removed_cannot_defer_or_remove(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            before = support.eval_obj()
            after = support.eval_obj(accuracy=0.81)
            comparison = support.compare(before, after)
            remove = decide(con, finding, Action.REMOVE,
                            "동등한 측정이므로 제거합니다", decision_id="d" + "9" * 19,
                            eval_before_json=json.dumps(before),
                            eval_after_json=json.dumps(after),
                            eval_delta_json=support.comparison_json(comparison),
                            eval_verdict=comparison.verdict)
            with self.assertRaises(ValidationError) as ctx:
                decide(con, finding, Action.DEFER, now=LATER,
                       decision_id="d" + "8" * 19, supersedes=remove.decision_id,
                       defer_until="2026-12-20")
            self.assertEqual(ctx.exception.code, "HA-V006")
        finally:
            con.close()

    def test_l16_keep_then_remove_allowed(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            keep = decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            before = support.eval_obj()
            after = support.eval_obj(cost=1.02)
            comparison = support.compare(before, after)
            remove = decide(con, finding, Action.REMOVE, now=LATER,
                            decision_id="d" + "2" * 19, supersedes=keep.decision_id,
                            eval_before_json=json.dumps(before),
                            eval_after_json=json.dumps(after),
                            eval_delta_json=support.comparison_json(comparison),
                            eval_verdict=comparison.verdict)
            self.assertEqual(ledger.get_finding(con, finding.finding_id).status,
                             FindingStatus.REMOVED)
            self.assertEqual(remove.action, Action.REMOVE)
        finally:
            con.close()

    def test_l17_reason_length_enforced(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            with self.assertRaises(ValidationError) as ctx:
                decide(con, finding, Action.KEEP, "짧음")
            self.assertIn("CHECK", str(ctx.exception))
            self.assertEqual(con.execute("SELECT count(*) FROM decisions")
                             .fetchone()[0], 0)
        finally:
            con.close()

    def test_l18_defer_requires_until(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            with self.assertRaises(ValidationError) as ctx:
                decide(con, finding, Action.DEFER, defer_until=None)
            self.assertIn("CHECK", str(ctx.exception))
            self.assertEqual(con.execute("SELECT count(*) FROM decisions")
                             .fetchone()[0], 0)
        finally:
            con.close()

    def test_l19_remove_requires_eval_at_ddl(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            with self.assertRaises(ValidationError) as ctx:
                decide(con, finding, Action.REMOVE)
            self.assertIn("CHECK", str(ctx.exception))
            self.assertEqual(con.execute("SELECT count(*) FROM decisions")
                             .fetchone()[0], 0)
        finally:
            con.close()

    def test_l20_busy_retry(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise sqlite3.OperationalError("database is locked")
            return "ok"

        with mock.patch("time.sleep"):
            self.assertEqual(ledger._retry(flaky), "ok")
        self.assertEqual(calls["n"], 3)

        def always_busy():
            raise sqlite3.OperationalError("database is locked")

        with mock.patch("time.sleep"):
            with self.assertRaises(LedgerError) as ctx:
                ledger._retry(always_busy)
        self.assertEqual(ctx.exception.code, "HA-L005")

    def test_l21_export_counts(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            out = self.tmp / "ledger.jsonl"
            result = ledger.export_jsonl(con, out, now=NOW)
            self.assertTrue(out.exists())
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], json.dumps(json.loads(lines[0]),
                                                  ensure_ascii=False, sort_keys=True,
                                                  separators=(",", ":")))
            header = json.loads(lines[0])
            self.assertEqual(header["counts"]["findings"], 1)
            self.assertEqual(header["counts"]["runs"], 1)
            self.assertEqual(result.records, len(lines))
        finally:
            con.close()

    def test_l22_meta_roundtrip(self):
        root, db, con = setup(self)
        try:
            with ledger.transaction(con):
                ledger.write_meta(con, "custom", "값", now=NOW)
            self.assertEqual(ledger.read_meta(con, "custom"), "값")
            self.assertEqual(ledger.read_meta(con, "chain_version"), "ha-chain/2")
        finally:
            con.close()

    def test_l23_update_decisions_aborts(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE decisions SET reason='다른 사유로 바꿉니다'")
        finally:
            con.rollback()
            con.close()

    def test_l24_delete_decisions_aborts(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM decisions")
        finally:
            con.rollback()
            con.close()

    def test_l25_trace_rerecord_idempotent(self):
        from hobble_audit import trace as trace_mod
        root, db, con = setup(self)
        try:
            path = self.tmp / "t.jsonl"
            path.write_text(json.dumps({"event": "tool_call", "run_id": "r",
                                        "tool": "t", "args_hash": "a"}) + "\n",
                            encoding="utf-8")
            policy = support.policy(root, db)
            stats = trace_mod.TraceStats()
            events = list(trace_mod.iter_events(path, policy, stats=stats))
            summary = trace_mod.summarize_trace(events, window=5, fmt="neutral",
                                                file_name=path.name,
                                                file_sha256=stats.sha256)
            start_run(con, "r1")
            with ledger.transaction(con):
                first = ledger.record_trace(con, summary, run_id="r1", now=NOW)
            start_run(con, "r2", LATER)
            with ledger.transaction(con):
                second = ledger.record_trace(con, summary, run_id="r2", now=LATER)
            self.assertFalse(first.unchanged)
            self.assertTrue(second.unchanged)
        finally:
            con.close()

    def test_l26_concurrent_decide_detects_race(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            finding = finding_for("환불 후 주문을 다시 조회하라.\n")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[finding], now=NOW)
            stale_latest = ledger._latest_for(con, finding.finding_id)
            self.assertIsNone(stale_latest)
            decide(con, finding, Action.KEEP, decision_id="d" + "1" * 19)
            racing = support.make_decision(finding, Action.MEASURE, "경합 결정입니다",
                                           now=LATER, decision_id="d" + "2" * 19,
                                           supersedes=None)
            with self.assertRaises(ValidationError) as ctx:
                ledger.insert_decision(con, racing, now=LATER)
            self.assertEqual(ctx.exception.code, "HA-V009")
        finally:
            con.close()

    def test_l27_mark_stale_respects_scope(self):
        root, db, con = setup(self)
        try:
            start_run(con, "r1")
            a = finding_for("환불 후 주문을 다시 조회하라.\n", "a.md")
            b = finding_for("환불 후 주문을 다시 조회하라.\n", "b.md")
            with ledger.transaction(con):
                ledger.upsert_findings(con, run_id="r1", findings=[a, b], now=NOW)
            start_run(con, "r2", LATER)
            with ledger.transaction(con):
                count = ledger.mark_stale(con, run_id="r2", now=LATER,
                                          scanned_paths=frozenset({"a.md"}),
                                          partial=True)
            self.assertEqual(count, 1)
            self.assertIsNotNone(ledger.get_finding(con, a.finding_id).stale_since)
            self.assertIsNone(ledger.get_finding(con, b.finding_id).stale_since)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
