"""DDL·append-only·기준선·체인 보고·동시성·값 변환 (T-LED-01..30)."""
from __future__ import annotations

import json
import sqlite3
import threading
import unittest
from contextlib import closing

import support
from fetch_sentry import ledger as L
from fetch_sentry import policy as P
from fetch_sentry.models import IntegrityError_, LedgerError, StoreError


def table_names(db):
    with closing(L.connect(db, readonly=True)) as conn:
        return {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}


def view_names(db):
    with closing(L.connect(db, readonly=True)) as conn:
        return {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view'")}


def trigger_names(db):
    with closing(L.connect(db, readonly=True)) as conn:
        return {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'")}


def setup(tmp, *, contract=None):
    db = support.init_ledger(tmp)
    contract = contract or support.load_contract()
    support.register(db, contract)
    return db, contract


class LedgerTests(unittest.TestCase):
    def test_led01_init_schema(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            tables = table_names(db)
            self.assertTrue({"meta", "fetch_contracts", "fetch_targets", "fetch_runs",
                             "fetch_extracts", "fetch_findings", "fetch_baselines",
                             "fetch_snapshots", "fetch_robots", "audit_events"} <= tables)
            self.assertEqual(len(view_names(db)), 3)
            self.assertGreaterEqual(len(trigger_names(db)), 20)

    def test_led02_init_twice(self):
        with support.temp_dir() as tmp:
            first = support.init_ledger(tmp)
            result = L.initialize(first, root=tmp,
                                  policy_default_sha=P.policy_hash(support.policy_obj()))
            self.assertFalse(result.created)

    def test_led03_identify_missing(self):
        with support.temp_dir() as tmp:
            identity = L.identify(tmp / "nope.db")
            self.assertEqual(identity.kind, "missing")

    def test_led04_not_ours(self):
        with support.temp_dir() as tmp:
            path = tmp / "other.db"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE x (a INTEGER)")
                conn.execute("PRAGMA application_id = 1234")
                conn.commit()
            self.assertEqual(L.identify(path).kind, "not_ours")

    def test_led05_future_schema(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                conn.execute("PRAGMA user_version = 99")
            self.assertEqual(L.identify(db).kind, "future")

    def test_led06_record_run(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            extracts = (L.ExtractRow(0, "k0", "title", "a", "text:abc", None,
                                     "selector", False, None),)
            findings = (L.FindingRow("a" * 16, "F002", 12, "BLOCK", "some_items",
                                     "title", 0, "missing", None, "", False, None),)
            outcome = L.record_run(db, support.make_record(
                contract, exit_code=12, verdict="PARTIAL", primary="F002",
                codes=["F002"], extracts=extracts, findings=findings))
            self.assertTrue(outcome.recorded)
            with closing(L.connect(db, readonly=True)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fetch_runs"
                                              ).fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fetch_extracts"
                                              ).fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fetch_findings"
                                              ).fetchone()[0], 1)
                self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM audit_events"
                                                     ).fetchone()[0], 2)

    def test_led07_seq_increments(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            first = L.record_run(db, support.make_record(contract))
            second = L.record_run(db, support.make_record(contract, body_sha="x"))
            self.assertEqual((first.seq, second.seq), (1, 2))

    def test_led08_duplicate_seq(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(contract))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fetch_runs(target_id, seq, mode, started_at,"
                        " finished_at, elapsed_ms, source, contract_id, contract_sha256,"
                        " policy_sha256, verdict, exit_code, tool_version, schema_version)"
                        " VALUES (1,1,'html','2026-12-11T05:12:00Z','2026-12-11T05:12:00Z',"
                        "1,'x',(SELECT contract_id FROM fetch_contracts LIMIT 1),"
                        "?,?,'OK',0,'0.1.0',1)",
                        (contract.sha256, "0" * 64))
                    conn.execute("COMMIT")

    def test_led09_audit_before_run_fails(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    L.append_audit(conn, at=support.NOW, kind="check", run_id=999,
                                   subject="x", detail={}, now_id=support.NOW)

    def test_led10_rollback_on_finding_error(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            bad = (L.FindingRow("b" * 16, "F002", 12, "BLOCK", "some_items", "title",
                                0, "missing", None, "", True, None),)
            with self.assertRaises(Exception):
                L.record_run(db, support.make_record(contract, findings=bad))
            with closing(L.connect(db, readonly=True)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fetch_runs"
                                              ).fetchone()[0], 0)

    def test_led11_update_runs_blocked(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(contract))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fetch_runs SET item_count=99")
                    conn.execute("COMMIT")

    def test_led12_delete_findings_blocked(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            findings = (L.FindingRow("c" * 16, "F002", 12, "BLOCK", "some",
                                     "title", 0, "missing", None, "", False, None),)
            L.record_run(db, support.make_record(contract, exit_code=12,
                                                 verdict="PARTIAL", primary="F002",
                                                 findings=findings))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM fetch_findings")
                    conn.execute("COMMIT")

    def test_led13_accept_not_allowed_code(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            bad = (L.FindingRow("d" * 16, "F001", 11, "BLOCK", "zero", None, None,
                                "missing", None, "", True, "r" * 45),)
            with self.assertRaises((sqlite3.IntegrityError, LedgerError)):
                L.record_run(db, support.make_record(contract, exit_code=11,
                                                     primary="F001", findings=bad))

    def test_led14_baseline_upsert(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(
                contract, update_baseline=support.baseline_update(contract)))
            L.record_run(db, support.make_record(
                contract, body_sha="b2", update_baseline=support.baseline_update(
                    contract, now="2026-12-11T06:00:00Z", item_count=4)))
            with closing(L.connect(db, readonly=True)) as conn:
                rows = conn.execute("SELECT * FROM fetch_baselines WHERE scope='target'"
                                    ).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["item_count"], 4)

    def test_led15_delete_baseline_blocked(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(
                contract, update_baseline=support.baseline_update(contract)))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM fetch_baselines")
                    conn.execute("COMMIT")

    def test_led16_tampered_chain_refuses(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(contract))
            with closing(L.connect(db)) as conn:
                conn.execute("DROP TRIGGER trg_audit_no_update")
                conn.execute("UPDATE audit_events SET entry_hash=? WHERE seq=1",
                             ("e" * 64,))
            self.assertFalse(L.verify_chain(db).ok)
            with self.assertRaises(IntegrityError_) as ctx:
                L.record_run(db, support.make_record(contract, body_sha="zz"))
            self.assertEqual(ctx.exception.code, "FS-L011")

    def test_led17_chain_len_mismatch_refuses(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(contract))
            with closing(L.connect(db)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE meta SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT),"
                             " updated_at=? WHERE key='chain_len'", (support.NOW,))
                conn.execute("COMMIT")
            with self.assertRaises(IntegrityError_):
                L.record_run(db, support.make_record(contract, body_sha="zz"))

    def test_led18_find_run_by_input(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            body = support.M.sha256_hex("abc")
            outcome = L.record_run(db, support.make_record(contract, body_sha=body))
            found = L.find_run_by_input(db, "price-watch", body, contract.sha256)
            self.assertEqual(found, outcome.run_id)
            self.assertIsNone(L.find_run_by_input(db, "price-watch", "nope",
                                                  contract.sha256))

    def test_led19_recent_runs(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            extracts = (L.ExtractRow(0, "k0", "price", "1,000원", "KRW:1000", "KRW",
                                     "selector", False, None),)
            L.record_run(db, support.make_record(contract, extracts=extracts))
            runs = L.recent_runs(db, "price-watch", 3)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].values["price"]["k0"], "KRW:1000")

    def test_led20_load_report(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            findings = (L.FindingRow("e" * 16, "F002", 12, "BLOCK", "some",
                                     "title", 0, "missing", None, "", False, None),)
            outcome = L.record_run(db, support.make_record(
                contract, exit_code=12, verdict="PARTIAL", primary="F002",
                codes=["F002"], findings=findings))
            report = L.load_report(db, outcome.run_id)
            self.assertEqual(int(report.exit), 12)
            self.assertEqual(len(report.findings), 1)

    def test_led21_memory_db_refused(self):
        with self.assertRaises(StoreError) as ctx:
            L.resolve_db_path(":memory:", support.ROOT)
        self.assertEqual(ctx.exception.code, "FS-S002")

    def test_led22_meta_unknown_key(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("INSERT INTO meta(key, value, updated_at)"
                                 " VALUES ('x','1',?)", (support.NOW,))

    def test_led23_target_name_immutable(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fetch_targets SET name='other'")
                    conn.execute("COMMIT")

    def test_led24_concurrent_records(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            results: list[object] = []

            def worker(tag):
                try:
                    results.append(L.record_run(db, support.make_record(
                        contract, body_sha=tag)))
                except LedgerError as exc:
                    results.append(exc.code)

            threads = [threading.Thread(target=worker, args=(f"t{i}",)) for i in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            recorded = sum(1 for item in results if isinstance(item, L.RecordResult))
            self.assertGreaterEqual(recorded, 1)
            with closing(L.connect(db, readonly=True)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM fetch_runs"
                                              ).fetchone()[0], recorded)

    def test_led25_ok_run_primary_code_empty(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            outcome = L.record_run(db, support.make_record(contract))
            with closing(L.connect(db, readonly=True)) as conn:
                row = conn.execute("SELECT primary_code, exit_code FROM fetch_runs"
                                   ).fetchone()
            self.assertEqual(row[0], "")
            self.assertEqual(row[1], 0)

    def test_led26_timestamp_format_check(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fetch_runs(target_id, seq, mode, started_at,"
                        " finished_at, elapsed_ms, source, contract_id, contract_sha256,"
                        " policy_sha256, verdict, exit_code, tool_version, schema_version)"
                        " VALUES (1,7,'html','2026-12-11T14:12:00+09:00',"
                        "'2026-12-11T05:12:00Z',1,'x',"
                        "(SELECT contract_id FROM fetch_contracts LIMIT 1),?,?,"
                        "'OK',0,'0.1.0',1)", (contract.sha256, "0" * 64))
                    conn.execute("COMMIT")

    def test_led27_large_count_ratio_allowed(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            record = support.make_record(contract, item_count=1001)
            record = L.RunRecord(**{**{f: getattr(record, f) for f in record.__slots__},
                                    "count_delta_ratio": 1999.0})
            outcome = L.record_run(db, record)
            self.assertTrue(outcome.recorded)

    def test_led28_bad_finding_code(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            bad = (L.FindingRow("f" * 16, "F0199", 20, "BLOCK", "x", None, None,
                                "d", None, "", False, None),)
            with self.assertRaises((sqlite3.IntegrityError, LedgerError)):
                L.record_run(db, support.make_record(contract, exit_code=20,
                                                     verdict="INTEGRITY", findings=bad))

    def test_led29_snapshot_content_type_immutable(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            outcome = L.record_run(db, support.make_record(contract))
            L.register_snapshot(db, run_id=outcome.run_id, snapshot_root=tmp / "snaps",
                                root=tmp, body=b"<html></html>",
                                sha256="a" * 64, content_type="text/html",
                                policy=support.policy_obj(), now=support.NOW)
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fetch_snapshots SET content_type='text/plain'")
                    conn.execute("COMMIT")

    def test_led30_baseline_last_ok_fk(self):
        with support.temp_dir() as tmp:
            db, contract = setup(tmp)
            L.record_run(db, support.make_record(
                contract, update_baseline=support.baseline_update(contract)))
            with closing(L.connect(db)) as conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fetch_baselines SET last_ok_run_id=999999")
                    conn.execute("COMMIT")


if __name__ == "__main__":
    unittest.main()
