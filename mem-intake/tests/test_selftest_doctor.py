"""test_selftest_doctor — S01~S12·D01~D18 스모크·--fix-fts (16)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import Env, insert_fact, make_root, run_cli

from mem_intake import doctor, ledger, selftest


class TestSelftestDoctor(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_T_SD_01_selftest_all_pass(self):
        code, out, _ = run_cli(["selftest", "--json"])
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["summary"]["passed"], 12)

    def test_T_SD_02_inject_failure(self):
        code, out, _ = run_cli(["selftest", "--inject-failure", "--json"])
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["data"]["summary"]["failed"], 1)
        self.assertEqual(data["data"]["cases"][3]["id"], "S04")

    def test_T_SD_03_policy_changes_verdict(self):
        cases = selftest.run_selftest()
        self.assertTrue(any(c.id == "S12" and c.ok for c in cases))

    def test_T_SD_04_doctor_fresh(self):
        code, out, _ = run_cli(["doctor", "--root", str(self.env.root),
                                 "--db", str(self.env.db), "--json"])
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(data["data"]["summary"]["fail"], 0)

    def test_T_SD_05_fts_missing(self):
        import sqlite3
        with mock.patch("mem_intake.doctor.sqlite3.connect",
                        side_effect=sqlite3.OperationalError("no such module: fts5")):
            check = doctor._check_fts5()
        self.assertEqual(check.status, "FAIL")
        self.assertIn("MI-S007", check.hint)

    def test_T_SD_06_missing_ledger(self):
        root = make_root(self)
        checks = doctor.run_doctor(root=root, db_path=root / "none.db",
                                   policy_path=None)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D05"].status, "WARN")

    def test_T_SD_07_trigger_missing(self):
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("DROP TRIGGER trg_meta_no_delete")
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        self.assertEqual({c.id: c for c in checks}["D06"].status, "FAIL")

    def test_T_SD_08_slot_conflict(self):
        insert_fact(self.env, id="aaaaaaaaaaaaaaaa", subject="deploy.state.x",
                    claim="배포가 성공했다", kind="state", layer="L0")
        insert_fact(self.env, id="bbbbbbbbbbbbbbbb", subject="deploy.state.x",
                    claim="배포가 실패했다", kind="state", layer="L0")
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D09"].status, "FAIL")
        self.assertEqual(doctor.doctor_exit(checks), 21)

    def test_T_SD_09_chain_tamper(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("DROP TRIGGER trg_audit_no_update")
            con.execute("UPDATE audit_events SET detail_json='{\"x\":1}' WHERE seq=1")
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D10"].status, "FAIL")
        self.assertEqual(doctor.doctor_exit(checks), 21)

    def test_T_SD_10_fts_mismatch(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("INSERT INTO mem_fts(mem_fts) VALUES('delete-all')")
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D16"].status, "FAIL")
        self.assertEqual(doctor.doctor_exit(checks), 21)

    def test_T_SD_11_fix_fts(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("INSERT INTO mem_fts(mem_fts) VALUES('delete-all')")
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None, fix_fts=True)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D16"].status, "PASS")
        audit = self.env.count("audit_events")
        kinds = self.env.with_db(lambda con: [r[0] for r in con.execute(
            "SELECT kind FROM audit_events")])
        self.assertIn("rebuild_fts", kinds)

    def test_T_SD_12_volume_warn(self):
        self.env.intake([{"subject": "deploy.state.x", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-11T00:00:00Z"}])
        old = doctor.CAND_LIMIT
        doctor.CAND_LIMIT = 0
        self.addCleanup(setattr, doctor, "CAND_LIMIT", old)
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        self.assertEqual({c.id: c for c in checks}["D17"].status, "WARN")

    def test_T_SD_13_backup_age(self):
        bak = Path(str(self.env.db) + ".bak-old")
        bak.write_bytes(b"x")
        old = time.time() - 8 * 86400
        os.utime(bak, (old, old))
        checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                   policy_path=None)
        self.assertEqual({c.id: c for c in checks}["D14"].status, "WARN")

    def test_T_SD_14_doctor_cleans_temp(self):
        doctor.run_doctor(root=self.env.root, db_path=self.env.db, policy_path=None)
        leftovers = list(self.env.db.parent.glob(".d04-*"))
        self.assertEqual(leftovers, [])

    def test_T_SD_15_doctor_readonly_media(self):
        if os.name == "nt":
            self.skipTest("POSIX 권한 아님")
        parent = self.env.db.parent
        os.chmod(self.env.db, 0o400)
        os.chmod(parent, 0o500)
        try:
            checks = doctor.run_doctor(root=self.env.root, db_path=self.env.db,
                                       policy_path=None)
        finally:
            os.chmod(parent, 0o700)
            os.chmod(self.env.db, 0o600)
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["D04"].status, "FAIL")
        self.assertGreaterEqual(len(checks), 16)

    def test_T_SD_16_selftest_leaves_no_files(self):
        cwd = os.getcwd()
        tmp = tempfile.mkdtemp()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp)
        selftest.run_selftest()
        self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
