"""test_audit_chain.py — C01~C14: 체인·트리거·export 검증·head."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path

import support
from hobble_audit import ledger

NOW = "2026-12-10T01:00:00.000Z"


def setup(self, name: str = "root"):
    return support.make_ledger(self.tmp, name, now=NOW)


def add_events(con, n: int = 2) -> None:
    with ledger.transaction(con):
        for i in range(n):
            ledger.append_audit(con, run_id=None, event_type="gate",
                                subject_id=f"s{i}", payload={"i": i}, now=NOW)


def drop_guard(con, name: str) -> None:
    con.execute(f"DROP TRIGGER IF EXISTS {name}")


class ChainTest(support.TempCase):
    def test_c01_genesis(self):
        root, db, con = setup(self)
        try:
            row = con.execute("SELECT * FROM audit_events ORDER BY id ASC LIMIT 1"
                              ).fetchone()
            self.assertEqual(row["prev_hash"], ledger.GENESIS)
            self.assertEqual(ledger.GENESIS, "0" * 64)
        finally:
            con.close()

    def test_c02_append_hash_formula(self):
        root, db, con = setup(self)
        try:
            add_events(con, 1)
            row = con.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 1"
                              ).fetchone()
            frames = "".join(ledger._f(v) for v in (
                ledger.CHAIN_VERSION, row["prev_hash"], row["run_id"] or "",
                row["event_type"], row["subject_id"], row["created_at"],
                row["payload_json"]))
            self.assertEqual(hashlib.sha256(frames.encode("utf-8")).hexdigest(),
                             row["hash"])
        finally:
            con.close()

    def test_c03_verify_ok(self):
        root, db, con = setup(self)
        try:
            add_events(con, 3)
            status = ledger.verify_chain(con)
            self.assertEqual(status.state, "ok")
            self.assertEqual(status.checked, 4)  # init + 3
        finally:
            con.close()

    def test_c04_payload_tamper_detected(self):
        root, db, con = setup(self)
        try:
            add_events(con, 2)
            drop_guard(con, "audit_events_no_update")
            con.execute("UPDATE audit_events SET payload_json='{\"i\":99}' "
                        "WHERE event_type='gate'")
            status = ledger.verify_chain(con)
            self.assertEqual(status.state, "broken")
            self.assertIsNotNone(status.broken_at)
        finally:
            con.close()

    def test_c05_delete_trigger_aborts(self):
        root, db, con = setup(self)
        try:
            add_events(con, 1)
            with self.assertRaises(Exception) as ctx:
                con.execute("DELETE FROM audit_events WHERE event_type='gate'")
            self.assertIn("append-only", str(ctx.exception))
        finally:
            con.rollback()
            con.close()

    def test_c06_update_trigger_aborts(self):
        root, db, con = setup(self)
        try:
            add_events(con, 1)
            with self.assertRaises(Exception) as ctx:
                con.execute("UPDATE audit_events SET subject_id='x'")
            self.assertIn("append-only", str(ctx.exception))
        finally:
            con.rollback()
            con.close()

    def test_c07_partial_state(self):
        root, db, con = setup(self)
        try:
            add_events(con, 5)
            status = ledger.verify_chain(con, limit=2)
            self.assertEqual(status.state, "partial")
            self.assertEqual(status.checked, 2)
            self.assertIsNotNone(status.head)
        finally:
            con.close()

    def test_c08_export_head_matches_last_record(self):
        root, db, con = setup(self)
        try:
            add_events(con, 2)
            out = self.tmp / "export.jsonl"
            result = ledger.export_jsonl(con, out, now=NOW)
            lines = out.read_text(encoding="utf-8").splitlines()
            header = json.loads(lines[0])
            audits = [json.loads(line) for line in lines[1:]
                      if json.loads(line)["type"] == "audit"]
            self.assertEqual(header["chain_head"], audits[-1]["hash"])
            self.assertEqual(result.chain_head, audits[-1]["hash"])
        finally:
            con.close()

    def test_c09_export_verify_detects_tamper(self):
        root, db, con = setup(self)
        try:
            add_events(con, 2)
            out = self.tmp / "export.jsonl"
            ledger.export_jsonl(con, out, now=NOW)
            lines = out.read_text(encoding="utf-8").splitlines()
            records = [json.loads(line) for line in lines]
            target = next(r for r in records if r["type"] == "audit")
            target["payload_json"] = "{\"tampered\":true}"
            lines[records.index(target)] = json.dumps(target, sort_keys=True,
                                                      ensure_ascii=False)
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")
            ok, _ = ledger.verify_export(out)
            self.assertFalse(ok)
        finally:
            con.close()

    def test_c10_last_row_deletion_is_not_detected(self):
        """문서화된 한계(§18.1-3): 마지막 행 삭제는 체인 안에서 탐지되지 않는다."""
        root, db, con = setup(self)
        try:
            add_events(con, 2)
            drop_guard(con, "audit_events_no_delete")
            last_id = con.execute("SELECT id FROM audit_events ORDER BY id DESC "
                                  "LIMIT 1").fetchone()[0]
            con.execute("DELETE FROM audit_events WHERE id=?", (last_id,))
            status = ledger.verify_chain(con)
            self.assertEqual(status.state, "ok")
        finally:
            con.close()
        # 원장 밖 head(`--head-file`)가 이 경우를 잡는다.
        root = self.tmp / "proj"
        root.mkdir(parents=True, exist_ok=True)
        (root / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                        encoding="utf-8")
        db = self.tmp / "proj.db"
        head_file = self.tmp / "head.txt"
        self.assertEqual(support.run_cli("--db", str(db), "init", "--root",
                                         str(root)).code, 0)
        self.assertEqual(support.run_cli("--db", str(db), "scan", "--root",
                                         str(root)).code, 0)
        first = support.run_cli("--db", str(db), "export-ledger", "--out",
                                str(self.tmp / "a.jsonl"), "--head-file",
                                str(head_file))
        self.assertEqual(first.code, 0, first.err)
        raw = sqlite3.connect(db, isolation_level=None)
        raw.execute("DROP TRIGGER audit_events_no_delete")
        last_id = raw.execute("SELECT max(id) FROM audit_events").fetchone()[0]
        raw.execute("DELETE FROM audit_events WHERE id=?", (last_id,))
        raw.close()
        second = support.run_cli("--db", str(db), "export-ledger", "--out",
                                 str(self.tmp / "b.jsonl"), "--head-file",
                                 str(head_file))
        self.assertEqual(second.code, 1)

    def test_c11_export_event_is_included(self):
        root, db, con = setup(self)
        try:
            add_events(con, 1)
            out = self.tmp / "export.jsonl"
            ledger.export_jsonl(con, out, now=NOW)
            records = [json.loads(line) for line in
                       out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(records[0]["type"], "header")
            self.assertEqual(records[0]["exported_at"], NOW)
            export_events = [r for r in records
                             if r["type"] == "audit" and r["event_type"] == "export"]
            self.assertEqual(len(export_events), 1)
            self.assertEqual(records[0]["chain_head"], export_events[0]["hash"])
            self.assertNotIn("exported_at",
                             [k for r in records[1:] for k in r if k == "exported_at"])
        finally:
            con.close()

    def test_c12_run_id_change_breaks_chain(self):
        root, db, con = setup(self)
        try:
            add_events(con, 2)
            drop_guard(con, "audit_events_no_update")
            with ledger.transaction(con):
                ledger.record_run_start(con, run_id="forged-run", command="gate",
                                        root="/r", args_json="{}", rules_hash=None,
                                        started_at=NOW)
            con.execute("UPDATE audit_events SET run_id='forged-run' "
                        "WHERE event_type='gate' AND id=(SELECT min(id) FROM audit_events "
                        "WHERE event_type='gate')")
            self.assertEqual(ledger.verify_chain(con).state, "broken")
        finally:
            con.close()

    def test_c13_newline_subject_cannot_forge_boundary(self):
        """v1.0의 '\\n'.join 위조를 재현: 옛 식으로 만든 행은 검증에서 깨진다."""
        root, db, con = setup(self)
        try:
            add_events(con, 1)
            last = con.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 1"
                               ).fetchone()
            drop_guard(con, "audit_events_no_update")
            forged_subject = "a\nb"
            forged_payload = "{\"x\":1}"
            naive = "\n".join([last["hash"], "", "gate", forged_subject, NOW,
                               forged_payload])
            naive_hash = hashlib.sha256(naive.encode("utf-8")).hexdigest()
            con.execute(
                "INSERT INTO audit_events(run_id,event_type,subject_id,payload_json,"
                "created_at,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
                (None, "gate", forged_subject, forged_payload, NOW, last["hash"],
                 naive_hash))
            self.assertEqual(ledger.verify_chain(con).state, "broken")
        finally:
            con.close()

    def test_c14_expect_head_mismatch_exits_one(self):
        root = self.tmp / "proj"
        root.mkdir(parents=True)
        (root / "CLAUDE.md").write_text("환불 후 주문을 다시 조회하라.\n",
                                        encoding="utf-8")
        db = self.tmp / "ha.db"
        self.assertEqual(support.run_cli("--db", str(db), "init", "--root",
                                         str(root)).code, 0)
        self.assertEqual(support.run_cli("--db", str(db), "scan", "--root",
                                         str(root)).code, 0)
        out = self.tmp / "ledger.jsonl"
        good = support.run_cli("--db", str(db), "export-ledger", "--out", str(out),
                               "--verify")
        self.assertEqual(good.code, 0, good.err)
        bad = support.run_cli("--db", str(db), "export-ledger", "--out", str(out),
                              "--verify", "--expect-head", "0" * 64)
        self.assertEqual(bad.code, 1)


if __name__ == "__main__":
    unittest.main()
