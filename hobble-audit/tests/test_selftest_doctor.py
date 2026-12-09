"""test_selftest_doctor.py — D01~D11: doctor/selftest 케이스."""
from __future__ import annotations

import contextlib
import io
import shutil
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import doctor, ledger, selftest
from hobble_audit.errors import LedgerError
from hobble_audit.models import CheckStatus


class DoctorTest(support.TempCase):
    def healthy(self, name="doc"):
        root, db, con = support.make_ledger(self.tmp, name)
        con.close()
        support.write(root / "CLAUDE.md", "환불 후 주문을 다시 조회하라.\n")
        return root, db

    def doctor_checks(self, root, db):
        return doctor.run_doctor(root=root, db_path=db, rules_path=None)

    def test_d01_healthy_ledger_passes(self):
        root, db = self.healthy()
        checks = self.doctor_checks(root, db)
        failed = [c.id for c in checks if c.status is CheckStatus.FAIL]
        self.assertEqual(failed, [])
        self.assertEqual([c.id for c in checks],
                         [f"D{i:02d}" for i in range(1, 19)])

    def test_d02_future_schema_fails(self):
        root, db = self.healthy("future")
        con = sqlite3.connect(db)
        con.execute("PRAGMA user_version=2")
        con.commit()
        con.close()
        checks = {c.id: c for c in self.doctor_checks(root, db)}
        self.assertIs(checks["D05"].status, CheckStatus.FAIL)

    def test_d03_corrupt_ledger_fails(self):
        root, db = self.healthy("corrupt")
        con = sqlite3.connect(db)
        con.execute("DROP TABLE meta")
        con.commit()
        con.close()
        checks = {c.id: c for c in self.doctor_checks(root, db)}
        self.assertIs(checks["D05"].status, CheckStatus.FAIL)

    def test_d04_wal_unsupported_fails(self):
        root, db = self.healthy("nowal")

        class FakeCon:
            def execute(self, sql):
                class Result:
                    def fetchone(self_inner):
                        return ("delete",)
                return Result()

            def close(self):
                return None

        with mock.patch("sqlite3.connect", return_value=FakeCon()):
            checks = {c.id: c for c in self.doctor_checks(root, db)}
        self.assertIs(checks["D07"].status, CheckStatus.FAIL)

    def test_d05_vocabulary_and_unique_ids(self):
        root, db = self.healthy("vocab")
        checks = self.doctor_checks(root, db)
        vocabulary = {"PASS", "WARN", "FAIL", "SKIP"}
        self.assertEqual({c.status.value for c in checks} <= vocabulary, True)
        self.assertEqual(len({c.id for c in checks}), len(checks))
        rendered = doctor.render_checks(checks, verbose=True)
        self.assertIn("summary:", rendered)

    def test_d06_doctor_exit_code(self):
        root, db = self.healthy("exit")
        checks = self.doctor_checks(root, db)
        self.assertEqual(doctor.doctor_exit(checks), 0)
        from hobble_audit.doctor import Check
        failing = (Check("D99", "x", CheckStatus.FAIL),)
        self.assertEqual(doctor.doctor_exit(failing), 1)

    def test_d07_selftest_passes(self):
        cases = selftest.run_selftest()
        self.assertTrue(all(c.ok for c in cases), [c for c in cases if not c.ok])
        self.assertEqual(selftest.selftest_exit(cases), 0)
        self.assertEqual(len(cases), 10)

    def test_d08_selftest_detects_broken_fixture(self):
        original = selftest.scanner.scan_text

        def broken(*args, **kwargs):
            return []

        with mock.patch.object(selftest.scanner, "scan_text", side_effect=broken):
            cases = selftest.run_selftest()
        failed = [c.id for c in cases if not c.ok]
        self.assertIn("S02", failed)
        self.assertEqual(selftest.selftest_exit(cases), 1)
        self.assertIs(selftest.scanner.scan_text, original)

    def test_d09_selftest_keep_directory(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cases = selftest.run_selftest(keep=True)
        text = out.getvalue()
        self.assertIn("selftest workdir:", text)
        path = text.split("selftest workdir:", 1)[1].strip()
        workdir = Path(path)
        self.assertTrue(workdir.exists())
        shutil.rmtree(workdir, ignore_errors=True)
        self.assertTrue(all(c.ok for c in cases))

    def test_d10_readonly_wal_warning(self):
        root, db = self.healthy("rowal")
        with mock.patch.object(doctor.ledger, "connect",
                               side_effect=LedgerError("readonly fail",
                                                       code="HA-L008")):
            checks = {c.id: c for c in self.doctor_checks(root, db)}
        self.assertIs(checks["D17"].status, CheckStatus.WARN)

    def test_d11_selftest_global_guard_case(self):
        cases = {c.id: c for c in selftest.run_selftest()}
        self.assertIsNotNone(cases.get("S10"))
        self.assertTrue(cases["S10"].ok)
        self.assertIn("부정문", cases["S10"].detail)


if __name__ == "__main__":
    unittest.main()
