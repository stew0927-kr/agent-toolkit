"""S01~S10·D01~D16 스모크·waive 원장 D09 통과 (13)."""
from __future__ import annotations

import io
import json
import os
import contextlib
import unittest
from pathlib import Path

import support
from support import TempDir, run_cli

from compaction_gate import doctor as D
from compaction_gate import ledger as L
from compaction_gate.models import CheckStatus, StoreError


class SelftestDoctorTests(TempDir):
    # T-SD-01
    def test_T_SD_01_selftest_all_pass(self):
        result = run_cli("selftest")
        self.assertEqual(result.code, 0, result.out)
        self.assertIn("10/10 passed", result.out)

    # T-SD-02
    def test_T_SD_02_inject_failure(self):
        result = run_cli("selftest", "--inject-failure")
        self.assertEqual(result.code, 1)
        self.assertIn("FAIL", result.out)

    # T-SD-03
    def test_T_SD_03_keep(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            from compaction_gate.selftest import run_selftest
            cases = run_selftest(keep=True)
        self.assertTrue(all(c.ok for c in cases))
        self.assertIn("selftest 임시 경로", buffer.getvalue())

    # T-SD-04
    def test_T_SD_04_doctor_ok(self):
        db = self.ledger()
        src, summ, _ = self.files()
        run_cli("--root", self.root, "check", "--source", src, "--summary", summ,
                "--session", "s-doc")
        result = run_cli("--root", self.root, "--db", db, "doctor")
        self.assertEqual(result.code, 0, result.out)
        self.assertNotIn("FAIL", result.out)

    # T-SD-05
    def test_T_SD_05_doctor_missing_db(self):
        empty = self.root / "empty-root"
        empty.mkdir()
        result = run_cli("--root", empty, "doctor")
        self.assertEqual(result.code, 0)
        self.assertIn("D05", result.out)
        self.assertIn("WARN", result.out)

    # T-SD-06
    def test_T_SD_06_doctor_invariant_fail(self):
        db = self.ledger()
        src, summ, _ = self.files(support.long_source(), support.NO_TAIL_SUMMARY)
        for seq in (1, 2):
            run_cli("--root", self.root, "--db", db, "check", "--source", src,
                    "--summary", summ, "--session", f"s{seq}", "--seq", 1)
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                con.execute("DROP TRIGGER trg_runs_no_update")
                con.execute("UPDATE compaction_runs SET verdict='PASS', codes_json='[]'"
                            " WHERE run_id=1")
                con.execute("UPDATE compaction_runs SET consecutive=99 WHERE run_id=2")
        checks = D.run_doctor(root=self.root, db_path=db, policy_path=None)
        d09 = [c for c in checks if c.id == "D09"][0]
        self.assertIs(d09.status, CheckStatus.FAIL)
        self.assertEqual(D.doctor_exit(checks), 1)

    # T-SD-07
    def test_T_SD_07_doctor_chain_fail(self):
        db = self.ledger()
        with L.connect(db, mode="rw") as con:
            with L.transaction(con):
                con.execute("DROP TRIGGER trg_audit_no_update")
                con.execute("UPDATE audit_events SET entry_hash=? WHERE seq=1",
                            ("0" * 64,))
        checks = D.run_doctor(root=self.root, db_path=db, policy_path=None)
        d10 = [c for c in checks if c.id == "D10"][0]
        self.assertIs(d10.status, CheckStatus.FAIL)

    # T-SD-08
    def test_T_SD_08_doctor_ro_medium(self):
        db = self.ledger()
        original = L.connect

        @contextlib.contextmanager
        def fake_connect(path, *, mode="rw", **kwargs):
            if mode == "ro":
                raise L.LedgerError("unable to open database file: -shm 없음",
                                    code="CG-L001", hint="unable to open -shm")
            with original(path, mode=mode, **kwargs) as con:
                yield con

        L.connect = fake_connect
        try:
            checks = D.run_doctor(root=self.root, db_path=db, policy_path=None)
        finally:
            L.connect = original
        d14 = [c for c in checks if c.id == "D14"][0]
        self.assertIs(d14.status, CheckStatus.WARN)
        self.assertTrue(d14.hint)

    # T-SD-09
    def test_T_SD_09_doctor_write_fail(self):
        db = self.ledger()
        original = L.write_atomic

        def boom(path, text):
            raise StoreError("write failed", code="CG-S004")

        L.write_atomic = boom
        try:
            checks = D.run_doctor(root=self.root, db_path=db, policy_path=None)
        finally:
            L.write_atomic = original
        d16 = [c for c in checks if c.id == "D16"][0]
        self.assertIs(d16.status, CheckStatus.FAIL)
        self.assertEqual(D.doctor_exit(checks), 1)

    # T-SD-10
    def test_T_SD_10_doctor_json_keys(self):
        self.ledger()
        payload = json.loads(run_cli("--root", self.root, "doctor", "--json").out)
        self.assertTrue(payload["ok"])
        data = payload["data"]
        self.assertIn("checks", data)
        self.assertIn("summary", data)
        self.assertTrue(all({"id", "title", "status"} <= set(c) for c in data["checks"]))

    # T-SD-11
    def test_T_SD_11_doctor_event_written(self):
        db = self.ledger()
        run_cli("--root", self.root, "--db", db, "doctor")
        with L.connect(db, mode="ro") as con:
            kinds = [r[0] for r in con.execute("SELECT kind FROM audit_events")]
        self.assertIn("doctor", kinds)
        self.assertEqual(kinds.count("doctor"), 1)

    # T-SD-12
    def test_T_SD_12_doctor_temp_cleanup(self):
        db = self.ledger()
        run_cli("--root", self.root, "--db", db, "doctor")
        leftovers = [p.name for p in db.parent.glob(".cg-*")]
        self.assertEqual(leftovers, [])

    # T-SD-13
    def test_T_SD_13_doctor_accepts_waived(self):
        db = self.ledger()
        reason = ("보호 구간 금액이 요약에 없지만 계약서 원본에 별도 첨부되어 있어 손실이 아님")
        src, summ, _ = self.files(support.long_source(), support.NO_TAIL_SUMMARY)
        run_cli("--root", self.root, "--db", db, "check", "--source", src,
                "--summary", summ, "--session", "s-w", "--waive", "C005",
                "--reason", reason)
        checks = D.run_doctor(root=self.root, db_path=db, policy_path=None)
        d09 = [c for c in checks if c.id == "D09"][0]
        self.assertIs(d09.status, CheckStatus.PASS)


if __name__ == "__main__":
    unittest.main()
