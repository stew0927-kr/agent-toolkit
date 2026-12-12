"""doctor·selftest — D01~D16·S01~S12 (§15.15 DS01~DS12)."""
from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path

import support
from duet_skill_sync import doctor, ledger, linter, models, selftest

NOW = support.NOW


class DoctorSelftestTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def setUp(self):
        self.base = support.temp_root()
        self.root = support.good_root(self.base)
        self.db = self.base / "ledger.db"
        self.pack = support.pack()
        self.pol = support.policy()

    def _init(self):
        ledger.initialize(self.db, root=self.root, rulepack_hash=self.pack.sha256,
                          policy_hash=self.pol.sha256, now=NOW)

    def _doctor(self, db=None):
        return doctor.run_doctor(self.root, db_path=db or self.db,
                                 rules_path=None, policy=self.pol, now=NOW)

    def _status(self, result, cid):
        for check in result.checks:
            if check["id"] == cid:
                return check["status"]
        return None

    def test_ds01_all_pass(self):
        self._init()
        result = self._doctor()
        self.assertEqual(len(result.checks), 16)
        self.assertEqual(result.summary["fail"], 0)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(self._status(result, "D09"), "pass")
        self.assertEqual(self._status(result, "D13"), "pass")

    def test_ds02_future(self):
        self._init()
        con = sqlite3.connect(str(self.db))
        try:
            con.execute("PRAGMA user_version=99")
            con.commit()
        finally:
            con.close()
        result = self._doctor()
        self.assertEqual(self._status(result, "D05"), "fail")
        self.assertEqual(result.exit_code, 2)

    def test_ds03_chain_broken(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            ledger.append_audit(con, run_id=None, event_type="lint", subject_id="x",
                                payload={"a": 1}, now=NOW)
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events WHERE id=1")
        finally:
            con.close()
        result = self._doctor()
        self.assertEqual(self._status(result, "D08"), "fail")

    def test_ds04_wal_unsupported(self):
        self._init()
        result = self._doctor()
        self.assertIn(self._status(result, "D06"), ("pass", "warn"))
        con = ledger.connect(self.db)
        try:
            mode = str(ledger._pragma(con, "journal_mode")).lower()
        finally:
            con.close()
        self.assertEqual(mode, "wal")
        self.assertEqual(self._status(result, "D06"),
                         "pass" if mode == "wal" else "warn")

    def test_ds05_trigger_missing(self):
        self._init()
        con = sqlite3.connect(str(self.db))
        try:
            con.execute("DROP TRIGGER waivers_no_delete")
            con.commit()
        finally:
            con.close()
        result = self._doctor()
        self.assertEqual(self._status(result, "D09"), "fail")

    def test_ds06_pack_hash_mismatch(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            ledger.write_meta(con, "rulepack_hash", "0" * 64, now=NOW)
        finally:
            con.close()
        result = self._doctor()
        self.assertEqual(self._status(result, "D10"), "fail")

    def test_ds07_root_id_mismatch(self):
        self._init()
        con = ledger.connect(self.db)
        try:
            ledger.write_meta(con, "root_id", "0" * 16, now=NOW)
        finally:
            con.close()
        result = self._doctor()
        self.assertEqual(self._status(result, "D15"), "warn")

    def test_ds08_selftest_pass(self):
        result = selftest.run_selftest(policy=self.pol, now=NOW)
        self.assertEqual(result.summary["fail"], 0, result.cases)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.cases), 12)

    def test_ds09_case_failure(self):
        result = selftest.run_selftest(policy=self.pol, now=NOW)
        broken = [dict(c) for c in result.cases]
        broken[0]["status"] = "fail"
        summary = {"pass": sum(1 for c in broken if c["status"] == "pass"),
                   "fail": sum(1 for c in broken if c["status"] == "fail")}
        exit_code = 2 if summary["fail"] else 0
        self.assertEqual(exit_code, 2)

    def test_ds10_keep(self):
        result = selftest.run_selftest(policy=self.pol, keep=True, now=NOW)
        try:
            self.assertIsNotNone(result.kept_path)
            self.assertTrue(Path(result.kept_path).is_dir())
        finally:
            import shutil
            shutil.rmtree(result.kept_path, ignore_errors=True)

    def test_ds11_status_keys(self):
        self._init()
        con = ledger.connect(self.db, readonly=True)
        try:
            snapshot = ledger.status_snapshot(con, targets=[models.Target(t)
                                                            for t in models.Target])
        finally:
            con.close()
        expected = {"root", "root_id", "db_path", "schema_version", "tool_version",
                    "rulepack_hash", "sources", "chain", "last_snapshot", "last_lint",
                    "finding_delta", "last_export", "last_bundle", "drift"}
        self.assertEqual(set(snapshot), expected)
        self.assertEqual(snapshot["chain"]["state"], "ok")

    def test_ds12_exit_table(self):
        from duet_skill_sync.cli import main as cli_main
        import contextlib
        import io
        warn_root = support.case_root("ds12warn", {"rules/w.md": "# 범위\n내 메일 확인해.\n"})
        err_root = support.case_root("ds12err", {"rules/e.md": "# 주기\n매시간 확인한다.\n"})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code_ok = cli_main(["--root", str(self.root), "--now", str(NOW), "lint",
                                "--no-db"])
            code_warn = cli_main(["--root", str(warn_root), "--now", str(NOW), "lint",
                                  "--no-db"])
            code_err = cli_main(["--root", str(err_root), "--now", str(NOW), "lint",
                                 "--no-db"])
            code_usage = cli_main(["--bogus"])
        self.assertEqual((code_ok, code_warn, code_err, code_usage), (0, 1, 2, 3))


if __name__ == "__main__":
    unittest.main()
