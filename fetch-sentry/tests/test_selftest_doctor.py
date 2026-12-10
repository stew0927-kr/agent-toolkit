"""S01~S12·D01~D19·읽기 전용·수리 명령 (T-SEL-01..14)."""
from __future__ import annotations

import json
import os
import socket
import unittest
from contextlib import closing

import support
from fetch_sentry import doctor
from fetch_sentry import ledger as L
from fetch_sentry import policy as P
from fetch_sentry import selftest as S


def run_doctor(tmp, *extra):
    code, out, err = support.run_cli(["doctor", "--root", ".", "--db",
                                      str(tmp / ".fetch-sentry" / "ledger.db"), *extra],
                                     cwd=tmp)
    return code, out, err


class SelftestDoctorTests(unittest.TestCase):
    def test_sel01_selftest_no_network(self):
        original = socket.socket

        def _boom(*args, **kwargs):
            raise AssertionError("network in selftest")

        socket.socket = _boom                        # type: ignore[assignment]
        try:
            results = S.run_selftest(root=support.ROOT)
        finally:
            socket.socket = original                 # type: ignore[assignment]
        self.assertTrue(all(check.status == "PASS" for check in results), results)

    def test_serv02_selftest_cli(self):
        code, out, _err = support.run_cli(["selftest", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        ids = [check["id"] for check in payload["data"]["checks"]]
        self.assertEqual(ids, [f"S{i:02d}" for i in range(1, 13)])

    def test_sel03_fresh_ledger_clean(self):
        with support.temp_dir() as tmp:
            support.init_ledger(tmp)
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 0, out)

    def test_sel04_corrupt_ledger(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            db.write_bytes(b"this is not a sqlite database")
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 20)
            self.assertIn("D01", out)
            self.assertIn("FAIL", out)

    def test_sel05_chain_tampered(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                conn.execute("DROP TRIGGER IF EXISTS trg_audit_no_update")
                conn.execute("UPDATE audit_events SET entry_hash=? WHERE seq=1",
                             ("a" * 64,))
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 20)
            self.assertIn("D04", out)

    def test_sel06_verdict_mismatch(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract = support.load_contract()
            support.register(db, contract)
            support.L.record_run(db, support.make_record(contract, exit_code=11,
                                                         primary="F001"))
            with closing(L.connect(db)) as conn:
                conn.execute("DROP TRIGGER IF EXISTS trg_runs_no_update")
                conn.execute("UPDATE fetch_runs SET verdict='OK'")
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 20)
            self.assertIn("D09", out)

    def test_sel07_seq_gap(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract = support.load_contract()
            support.register(db, contract)
            support.L.record_run(db, support.make_record(contract))
            with closing(L.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO fetch_runs(target_id, seq, mode, started_at, finished_at,"
                    " elapsed_ms, source, contract_id, contract_sha256, policy_sha256,"
                    " verdict, exit_code, primary_code, tool_version, schema_version)"
                    " VALUES (1,5,'html','2026-12-11T05:12:00Z','2026-12-11T05:12:00Z',1,"
                    "'x',(SELECT contract_id FROM fetch_contracts LIMIT 1),?,?,'OK',0,'',"
                    "'0.1.0',1)", (contract.sha256, "0" * 64))
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 10)
            self.assertIn("D06", out)

    def test_sel08_accept_ratio(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract = support.load_contract()
            support.register(db, contract)
            findings = []
            for index in range(10):
                findings.append(L.FindingRow(
                    f"{index:016x}", "F002", 12, "BLOCK", "some_items", "title", index,
                    "missing", None, "", index < 7,
                    "테스트에서 수용 사유를 길게 적어 둡니다 " * 2))
            support.L.record_run(db, support.make_record(
                contract, exit_code=12, verdict="PARTIAL", primary="F002",
                findings=tuple(findings)))
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 10)
            self.assertIn("D12", out)

    def test_sel09_robots_crosscheck(self):
        checks = doctor.run_doctor(support.Path("/nonexistent/db.db"),
                                   root=support.ROOT)
        by_id = {check.id: check for check in checks}
        self.assertEqual(by_id["D08"].status, "PASS")

    def test_sel10_readonly_ledger(self):
        with support.temp_dir() as tmp:
            support.init_ledger(tmp)
            db = tmp / ".fetch-sentry" / "ledger.db"
            if os.name != "nt":
                os.chmod(db, 0o444)
            try:
                checks = doctor.run_doctor(db, root=tmp)
            finally:
                if os.name != "nt":
                    os.chmod(db, 0o644)
            statuses = {check.status for check in checks}
            self.assertTrue(statuses <= {"PASS", "WARN", "FAIL", "SKIP"})
            self.assertEqual(doctor.exit_for_checks(checks) in (0, 10, 20), True)

    def test_sel11_fix_chain_len(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE meta SET value='99' WHERE key='chain_len'")
                conn.execute("COMMIT")
            reason = "2026-12-11 체인 길이를 실제 최대 seq로 복구하며 근거를 남깁니다"
            code, out, _err = run_doctor(tmp, "--fix-chain-len", "--reason", reason)
            self.assertIn(code, (10, 20), out)
            with closing(L.connect(db, readonly=True)) as conn:
                value = conn.execute("SELECT value FROM meta WHERE key='chain_len'"
                                     ).fetchone()[0]
                audit = conn.execute("SELECT COUNT(*) FROM audit_events WHERE kind='policy'"
                                     ).fetchone()[0]
            self.assertNotEqual(value, "99")
            self.assertGreaterEqual(audit, 1)

    def test_sel12_doctor_exit_values(self):
        with support.temp_dir() as tmp:
            support.init_ledger(tmp)
            code, _out, _err = run_doctor(tmp)
            self.assertIn(code, (0, 10, 20))
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            db.write_bytes(b"garbage")
            code2, _out2, _err2 = run_doctor(tmp)
            self.assertIn(code2, (0, 10, 20))

    def test_sel13_baseline_counter_drift(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            contract = support.load_contract()
            support.register(db, contract)
            L.record_run(db, support.make_record(
                contract, update_baseline=support.baseline_update(contract)))
            for index in range(3):
                L.record_run(db, support.make_record(
                    contract, exit_code=11, verdict="EMPTY", primary="F001",
                    body_sha=f"fail{index}"))
            with closing(L.connect(db)) as conn:
                conn.execute("UPDATE fetch_baselines SET consecutive_fail=1")
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 10, out)
            self.assertIn("D19", out)

    def test_sel14_fix_policy_sha(self):
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with closing(L.connect(db)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE meta SET value=? WHERE key='policy_default_sha'",
                             ("0" * 16,))
                conn.execute("COMMIT")
            code, out, _err = run_doctor(tmp)
            self.assertEqual(code, 10)
            self.assertIn("D13", out)
            reason = "2026-12-11 기본 정책이 바뀌어 해시를 갱신합니다"
            code2, out2, _err2 = run_doctor(tmp, "--fix-policy-sha", "--reason", reason)
            self.assertIn(code2, (0, 10))
            with closing(L.connect(db, readonly=True)) as conn:
                value = conn.execute("SELECT value FROM meta WHERE key='policy_default_sha'"
                                     ).fetchone()[0]
                audit = conn.execute("SELECT COUNT(*) FROM audit_events WHERE kind='policy'"
                                     ).fetchone()[0]
            self.assertEqual(value, P.policy_hash(P.default_policy()))
            self.assertGreaterEqual(audit, 1)

    def test_sel15_doctor_d08_reports_disagreements(self):
        """D08은 패스여도 불일치 수를 **사실대로** 적는다(예전엔 늘 `agree`)."""
        with support.temp_dir() as tmp:
            code, out, _err = run_doctor(tmp)
        self.assertEqual(code, 0)
        line = next(item for item in out.splitlines() if "D08" in item)
        self.assertIn("disagreement", line)
        self.assertNotIn("fixtures agree", line)


if __name__ == "__main__":
    unittest.main()
