"""T-H01~T-H16 — `doctor` D01~D22·`selftest` S01~S12(§9.3·§9.4)."""

from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

import support
from support import LedgerTest

from quota_pool_guard import doctor as doctor_module
from quota_pool_guard import selftest as selftest_module
from quota_pool_guard.store import Store


class DoctorTest(LedgerTest):
    def _doctor(self, ledger):
        return doctor_module.run(store=ledger.store, config=ledger.config, now=self.now)

    def test_h01_fresh_ledger_warns_only(self) -> None:
        ledger = self.open_ledger()
        report = self._doctor(ledger)
        self.assertEqual(report.fail, 0)
        self.assertEqual(report.warn, 1)
        self.assertEqual(report.exit_code(), 1)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D20"], "warn")

    def test_h02_foreign_db(self) -> None:
        target = self.tmp / "foreign.db"
        con = sqlite3.connect(str(target))
        con.execute("PRAGMA user_version=1")
        con.commit()
        con.close()
        code, out, err = support.cli("--json", "doctor", "--db", str(target), cwd=self.tmp)
        payload = support.envelope(out)
        checks = {check["check_id"]: check for check in payload["data"]["checks"]}
        self.assertEqual(checks["D04"]["status"], "fail")
        self.assertEqual(code, 6)

    def test_h03_missing_trigger(self) -> None:
        ledger = self.open_ledger()
        ledger.store.raw.execute("DROP TRIGGER snapshots_no_update")
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D09"], "fail")
        self.assertEqual(report.exit_code(), 6)

    def test_h04_probe_ok(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=100_000)
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D11"], "ok")

    def test_h05_probe_detects_missing_guard(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=100_000)
        ledger.store.raw.execute("DROP TRIGGER snapshots_no_update")
        report = self._doctor(ledger)
        statuses = {check.check_id: (check.status, check.detail) for check in report.checks}
        self.assertEqual(statuses["D11"][0], "fail")
        self.assertEqual(report.exit_code(), 6)
        self.assertEqual(doctor_module.FAIL_CODES["D11"], "QPG-E604")

    def test_h06_hold_without_expiry(self) -> None:
        ledger = self.open_ledger()
        for name in ("holds_expiry_required", "holds_no_replace", "holds_guard_record"):
            ledger.store.raw.execute(f"DROP TRIGGER IF EXISTS {name}")
        ledger.store.raw.execute("PRAGMA ignore_check_constraints=ON")
        ledger.store.raw.execute(
            "INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason, actor,"
            " decision_id, scope_json, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("a" * 32, "duet-brief", "manual", self.now, self.now, "만료가 없는 동결",
             "local-user", None, "{}", self.now * 1000),
        )
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D13"], "fail")
        self.assertEqual(doctor_module.FAIL_CODES["D13"], "QPG-E605")

    def test_h07_weight_sum_warns(self) -> None:
        ledger = self.open_ledger()
        ledger.store.raw.execute("PRAGMA ignore_check_constraints=ON")
        ledger.store.raw.execute("UPDATE pools SET weight_ppm = 0 WHERE pool = 'duet-routine'")
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D17"], "warn")

    def test_h08_stale_snapshot(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=100_000, at=self.now - 7 * 3_600)
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D20"], "warn")
        self.assertEqual(report.exit_code(), 1)

    def test_h09_multiple_fails(self) -> None:
        ledger = self.open_ledger()
        ledger.store.raw.execute("DROP TRIGGER plans_no_update")
        code, out, err = support.cli("--json", "doctor", "--db", str(ledger.store.path), cwd=self.tmp)
        self.assertEqual(code, 6, err)

    def test_h13_duplicate_releases(self) -> None:
        ledger = self.open_ledger()
        con = ledger.store.raw
        con.execute("INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason,"
                    " actor, decision_id, scope_json, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("b" * 32, "duet-brief", "manual", self.now, self.now + 600,
                     "중복 해제 검사용 동결", "local-user", None, "{}", self.now * 1000))
        for name in ("releases_no_double", "releases_no_replace", "releases_guard_record",
                     "releases_after_hold"):
            con.execute(f"DROP TRIGGER IF EXISTS {name}")
        con.execute("DROP INDEX IF EXISTS uq_releases_hold")
        for index in range(2):
            con.execute(
                "INSERT INTO releases (release_id, hold_id, released_at, reason, actor, created_ms)"
                " VALUES (?,?,?,?,?,?)",
                (f"{index + 1:032x}", "b" * 32, self.now, "중복 해제 사유", "local-user",
                 self.now * 1000),
            )
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D14"], "fail")
        self.assertEqual(doctor_module.FAIL_CODES["D14"], "QPG-E606")

    def test_h14_guard_row_missing(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=100_000)
        con = ledger.store.raw
        con.execute("DROP TRIGGER immutability_guard_no_delete")
        con.execute("DELETE FROM immutability_guard WHERE kind = 'snapshot'")
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D11"], "fail")
        self.assertEqual(doctor_module.FAIL_CODES["D11"], "QPG-E604")

    def test_h15_foreign_key_violation(self) -> None:
        ledger = self.open_ledger()
        con = ledger.store.raw
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("DROP TRIGGER allocations_no_replace")
        con.execute("DROP TRIGGER allocations_guard_record")
        con.execute(
            "INSERT INTO allocations (plan_id, pool, budget_ppm, floor_ppm, cap_ppm, priority,"
            " rationale) VALUES (?,?,?,?,?,?,?)",
            ("f" * 32, "duet-brief", 1, 0, 1, 1, "고아 참조"),
        )
        report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D15"], "fail")
        self.assertEqual(doctor_module.FAIL_CODES["D15"], "QPG-E608")

    def test_h16_python_version_fail(self) -> None:
        ledger = self.open_ledger()
        fake_sys = mock.Mock()
        fake_sys.version_info = (3, 9, "final", 0)
        fake_sys.version = "3.9.0"
        with mock.patch.object(doctor_module, "sys", fake_sys):
            report = self._doctor(ledger)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D01"], "fail")
        self.assertEqual(report.exit_code(), 6)
        self.assertEqual(report.first_fail_code(), "QPG-E609")


class SelftestTest(LedgerTest):
    def test_h10_selftest_passes(self) -> None:
        code, out, err = support.cli("--json", "selftest", cwd=self.tmp)
        payload = support.envelope(out)
        self.assertEqual(code, 0, err)
        self.assertEqual(payload["data"]["passed"], 12)
        self.assertEqual(payload["data"]["failed"], 0)
        self.assertEqual(len(payload["data"]["cases"]), 12)

    def test_h11_selftest_keep(self) -> None:
        report = selftest_module.run(keep=True)
        try:
            self.assertTrue(report.root)
            self.assertTrue(report.root.startswith("/") or ":" in report.root)
        finally:
            import shutil

            shutil.rmtree(report.root, ignore_errors=True)

    def test_h12_selftest_failure_exit(self) -> None:
        from pathlib import Path

        def _boom(ctx):
            raise AssertionError("주입된 실패")

        original = selftest_module.CASES
        selftest_module.CASES = (("S01", "주입된 실패", _boom),)
        import contextlib
        import io
        import json

        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                code = __import__("quota_pool_guard.cli", fromlist=["main"]).main(
                    ["--json", "selftest"]
                )
        finally:
            selftest_module.CASES = original
        payload = json.loads(buffer.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["data"]["failed"], 1)
        self.assertEqual(code, 7)


if __name__ == "__main__":
    unittest.main()
