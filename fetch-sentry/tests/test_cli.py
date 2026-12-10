"""7명령·종료 코드·JSON·argparse·dry-run·출력 봉인 (T-CLI-01..25)."""
from __future__ import annotations

import json
import unittest

import support
from fetch_sentry import cli
from fetch_sentry import ledger as L


def prepare(tmp, *, items: int = 3):
    support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
    support.write_text(tmp / "p.html", support.list_html(items))


class CliTests(unittest.TestCase):
    def test_cli01_version_flag(self):
        code, out, _err = support.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "fetch-sentry 0.1.0 (schema 1)")

    def test_cli02_version_command(self):
        code, out, _err = support.run_cli(["version"])
        self.assertEqual(code, 0)
        self.assertIn("0.1.0", out)
        code2, payload, _err2 = support.run_json(["version", "--json"])
        self.assertEqual(payload["data"]["version"], "0.1.0")

    def test_cli03_init(self):
        with support.temp_dir() as tmp:
            code, out, _err = support.run_cli(["init", "--root", ".", "--db", "l.db"],
                                              cwd=tmp)
            self.assertEqual(code, 0, out)
            self.assertTrue((tmp / "l.db").exists())

    def test_cli04_init_register(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            code, out, _err = support.run_cli(
                ["init", "--root", ".", "--db", "l.db", "--register", "t",
                 "--contract", "c.json"], cwd=tmp)
            self.assertEqual(code, 0, out)
            row = L.get_target(tmp / "l.db", "t")
            self.assertIsNotNone(row)

    def test_cli05_missing_target(self):
        code, _out, err = support.run_cli(["check", "--html", "x.html"])
        self.assertEqual(code, 2)
        self.assertIn("FS-C001", err)

    def test_cli06_two_inputs(self):
        code, _out, err = support.run_cli(
            ["check", "--target", "t", "--url", "https://x.test/", "--html", "p.html"])
        self.assertEqual(code, 2)
        self.assertIn("FS-U001", err)

    def test_cli07_global_db_used(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            code, out, _err = support.run_cli(
                ["--db", "g.db", "--root", ".", "check", "--target", "t",
                 "--html", "p.html", "--contract", "c.json"], cwd=tmp)
            self.assertEqual(code, 0, out)
            self.assertTrue((tmp / "g.db").exists())

    def test_cli08_json_schema(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            code, payload, _err = support.run_json(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--json"], cwd=tmp)
            self.assertEqual(code, 0)
            self.assertEqual(payload["schema"], "fs-cli/1")
            self.assertTrue(payload["ok"])
            for key in ("target", "contract", "verdict", "codes", "findings",
                        "metrics", "warnings", "run_id", "recorded"):
                self.assertIn(key, payload["data"])

    def test_cli09_no_timestamp(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            _code, payload, _err = support.run_json(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--json", "--no-timestamp"], cwd=tmp)
            self.assertIsNone(payload["data"]["generated_at"])

    def test_cli10_sub_db_wins(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            code, out, _err = support.run_cli(
                ["--db", "a.db", "--root", ".", "check", "--target", "t",
                 "--html", "p.html", "--contract", "c.json", "--db", "b.db"], cwd=tmp)
            self.assertEqual(code, 0, out)
            self.assertTrue((tmp / "b.db").exists())

    def test_cli11_empty_exit(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "e.html", "<p>없음</p>")
            code, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "e.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 11)

    def test_cli12_blocked_exit(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "b.html",
                               "<p>we saw unusual traffic from your network today</p>")
            code, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "b.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 13)

    def test_cli13_drift_exit(self):
        with support.temp_dir() as tmp:
            prepare(tmp, items=12)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            support.write_text(tmp / "p.html", support.list_html(4))
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 14, out)

    def test_cli14_history_text_bytes(self):
        row = L.HistoryRow(seq=3, at="2026-12-11T05:12:00Z", mode="url", http_status=200,
                           item_count=12, anchor_count=12, exit_code=0, verdict="OK",
                           primary_code="", codes=(), elapsed_ms=812,
                           consecutive_fail=0, needs_attention=False, same_content=False)
        table = L.HistoryTable(target="price-watch", contract="price@b71c2e0a",
                               rows=(row,), baseline=None)
        expected = ("price-watch  contract price@b71c2e0a  last 1 runs\n"
                    "  seq  at(Z)                 mode  http  items  exit  verdict       "
                    "primary  ms    flag\n"
                    "    3  2026-12-11T05:12:00Z  url    200     12     0  OK            "
                    "-        812\n\n"
                    "  baseline none\n")
        self.assertEqual(cli._render_history_text(table, drift=False), expected)

    def test_cli15_history_json(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            code, payload, _err = support.run_json(
                ["history", "--target", "t", "--root", ".", "--db", "l.db", "--json"],
                cwd=tmp)
            self.assertEqual(code, 0)
            self.assertIsInstance(payload["data"]["runs"], list)
            self.assertEqual(len(payload["data"]["runs"]), 1)

    def test_cli16_last_artifact(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--save-snapshot", "snaps", "--root", ".",
                             "--db", "l.db"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["history", "--target", "t", "--last-artifact", "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 0)
            self.assertRegex(out.strip(), r"snaps/[0-9a-f]{16}\.html")

    def test_cli17_baseline_transitions(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["baseline", "show", "--target", "t", "--root", ".", "--db", "l.db"],
                cwd=tmp)
            self.assertEqual(code, 0)
            self.assertIn("baseline", out)
            reason = "2026-12-11 기준선을 현재 상태로 다시 잡는 이유를 자세히 적습니다"
            code2, out2, _err2 = support.run_cli(
                ["baseline", "set", "--target", "t", "--reason", reason, "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code2, 0, out2)
            code3, out3, _err3 = support.run_cli(
                ["baseline", "reset", "--target", "t", "--reason", reason, "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code3, 0, out3)
            state = L.load_baseline(tmp / "l.db", "t")
            self.assertEqual(state.consecutive_fail, 0)

    def test_cli18_exit_verdict_mapping(self):
        from fetch_sentry.models import EXIT_TO_VERDICT
        expected = {0: "OK", 11: "EMPTY", 12: "PARTIAL", 13: "BLOCKED_PAGE",
                    14: "DRIFT", 15: "SUSPECT", 16: "POLICY", 20: "INTEGRITY"}
        for code, verdict in expected.items():
            self.assertEqual(str(EXIT_TO_VERDICT[code]), verdict)

    def test_cli19_dry_run_creates_nothing(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            code, out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--dry-run"], cwd=tmp)
            self.assertEqual(code, 0, out)
            self.assertFalse((tmp / "l.db").exists())

    def test_cli20_no_record(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            _code, payload, _err = support.run_json(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--no-record", "--json"], cwd=tmp)
            self.assertIn("unrecorded", payload["data"]["warnings"])
            self.assertFalse((tmp / "l.db").exists())

    def test_cli21_doctor_exit_codes(self):
        with support.temp_dir() as tmp:
            support.init_ledger(tmp)
            code, _out, _err = support.run_cli(
                ["doctor", "--root", ".", "--db", ".fetch-sentry/ledger.db"], cwd=tmp)
            self.assertIn(code, (0, 10, 20))
        with support.temp_dir() as tmp:
            db = support.init_ledger(tmp)
            with L.closing(L.connect(db)) as conn:
                conn.execute("DROP TRIGGER IF EXISTS trg_audit_no_update")
                conn.execute("UPDATE audit_events SET entry_hash=? WHERE seq=1",
                             ("a" * 64,))
            code2, _out2, _err2 = support.run_cli(
                ["doctor", "--root", ".", "--db", str(db)], cwd=tmp)
            self.assertEqual(code2, 20)

    def test_cli22_offline_url(self):
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--url", "https://x.test/", "--contract",
                 "c.json", "--root", ".", "--db", "l.db"],
                cwd=tmp, env={"FS_OFFLINE": "1"})
            self.assertEqual(code, 2)
            self.assertIn("FS-N002", err)

    def test_cli23_out_outside_root(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--out", "../x.json"], cwd=tmp)
            self.assertEqual(code, 2)
            self.assertIn("FS-S010", err)

    def test_cli24_verify_chain_without_ledger(self):
        with support.temp_dir() as tmp:
            code, payload, _err = support.run_json(
                ["verify-chain", "--root", ".", "--db", "nope.db", "--json"], cwd=tmp)
            self.assertEqual(code, 0)
            self.assertFalse(payload["data"]["present"])

    def test_cli25_no_artifact(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["history", "--target", "t", "--last-artifact", "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 0)
            self.assertEqual(out.strip(), "(none)")

    def test_cli26_out_sibling_prefix_is_outside(self):
        """`--root sub`에 `../subx/x`는 접두사가 같아도 밖이다 — commonpath로 판정한다."""
        with support.temp_dir() as tmp:
            (tmp / "sub").mkdir()
            (tmp / "subx").mkdir()
            support.write_text(tmp / "sub" / "c.json", json.dumps(support.contract_dict()))
            support.write_text(tmp / "sub" / "p.html", support.list_html(3))
            code, _out, err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db", "--out", "../subx/leak.txt"],
                cwd=tmp / "sub")
            self.assertEqual(code, 2)
            self.assertIn("FS-S010", err)
            self.assertFalse((tmp / "subx" / "leak.txt").exists())

    def test_cli27_record_flags_are_mutually_exclusive(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            for extra in (["--record-once", "--dry-run"],
                          ["--no-record", "--dry-run"]):
                code, _out, err = support.run_cli(
                    ["check", "--target", "t", "--html", "p.html", "--contract",
                     "c.json", "--root", ".", "--db", "l.db", *extra], cwd=tmp)
                self.assertEqual(code, 2, extra)
                self.assertIn("FS-U006", err)

    def test_cli28_contract_change_is_integrity_not_usage(self):
        """등록된 계약과 다른 계약 파일은 `FS-T003`(2)이 아니라 F021(contract_sha) 20이다."""
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.write_text(tmp / "b.json",
                               json.dumps(support.contract_dict(min_items=2)))
            first, _out, _err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "c.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(first, 0)
            second, out, err = support.run_cli(
                ["check", "--target", "t", "--html", "p.html", "--contract", "b.json",
                 "--root", ".", "--db", "l.db"], cwd=tmp)
            self.assertEqual(second, 20, out + err)
            self.assertIn("F021", out)
            self.assertIn("contract_sha", out)
            with L.closing(L.connect(tmp / "l.db", readonly=True)) as conn:
                rows = [tuple(r) for r in conn.execute(
                    "SELECT seq, exit_code, primary_code, integrity_blocked"
                    " FROM fetch_runs ORDER BY seq")]
                registered = conn.execute(
                    "SELECT contract_id FROM fetch_targets").fetchone()[0]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1], (2, 20, "F021", 1))
            self.assertTrue(registered.endswith(support.load_contract().sha256[:16]))

    def test_cli29_missing_artifact_is_refused(self):
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["check", "--target", "t", "--html", "p.html", "--contract",
                             "c.json", "--root", ".", "--db", "l.db",
                             "--save-snapshot", "snaps"], cwd=tmp)
            code, out, _err = support.run_cli(
                ["history", "--target", "t", "--last-artifact", "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code, 0, out)
            artifact = tmp / out.strip()
            self.assertTrue(artifact.exists(), artifact)
            artifact.unlink()
            code2, _out2, err2 = support.run_cli(
                ["history", "--target", "t", "--last-artifact", "--root", ".",
                 "--db", "l.db"], cwd=tmp)
            self.assertEqual(code2, 1)
            self.assertIn("FS-L022", err2)

    def test_cli30_dry_run_url_on_fresh_tree(self):
        """`--dry-run`은 원장을 만들지 않는다 — robots 캐시도 쓰지 않는다(§2.4)."""
        with support.temp_dir() as tmp:
            support.write_text(tmp / "c.json", json.dumps(support.contract_dict()))
            with support.fake_network({"https://x.test/list":
                                       support.response(support.list_html(3))}):
                code, out, err = support.run_cli(
                    ["check", "--target", "t", "--url", "https://x.test/list",
                     "--contract", "c.json", "--root", ".", "--db", "l.db", "--dry-run",
                     "--json"], cwd=tmp)
            self.assertEqual(code, 0, out + err)
            payload = json.loads(out)
            self.assertTrue(payload["data"]["dry_run"])
            self.assertIsNone(payload["data"]["run_id"])
            self.assertFalse((tmp / "l.db").exists())

    def test_cli31_db_as_input_is_refused(self):
        """원장 파일을 입력으로 넘기면 판정 대신 사용법 오류다(`--db == 입력`)."""
        with support.temp_dir() as tmp:
            prepare(tmp)
            support.run_cli(["init", "--root", ".", "--db", "l.db"], cwd=tmp)
            for flag in ("--file", "--html"):
                code, _out, err = support.run_cli(
                    ["check", "--target", "t", flag, "l.db", "--contract", "c.json",
                     "--root", ".", "--db", "l.db"], cwd=tmp)
                self.assertEqual(code, 2, err)
                self.assertIn("FS-U001", err)


if __name__ == "__main__":
    unittest.main()
