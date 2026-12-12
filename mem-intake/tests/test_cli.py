"""test_cli — 종료 코드·JSON 키·배타·dry-run·strict·전역/서브 (22)."""
from __future__ import annotations

import json
import unittest

from tests.support import Env, make_root, run_cli, write

from mem_intake import ledger


def state(subject="deploy.state.x", claim="배포가 성공했다", verified="2026-12-11T00:00:00Z",
          **kw):
    obj = {"subject": subject, "claim": claim, "kind": "state", "layer": "L0",
           "verified_at": verified}
    obj.update(kw)
    return obj


class TestCli(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_T_CLI_01_version(self):
        code, out, _ = run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "mem-intake 0.1.0")

    def test_T_CLI_02_version_json(self):
        code, out, _ = run_cli(["--json", "--version"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(json.loads(out)["data"]["version"], "0.1.0")

    def test_T_CLI_03_unknown_command(self):
        code, _, err = run_cli(["nope"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U001", err)

    def test_T_CLI_04_exclusive_from_json(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--from-json", "a.jsonl", "--subject", "a.b"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U002", err)

    def test_T_CLI_05_strict_with_reason(self):
        code, _, err = run_cli([
            "intake", "--root", str(self.env.root), "--db", str(self.env.db),
            "--subject", "a.b", "--claim", "배포는 화요일이다", "--kind", "state",
            "--strict", "--reason", "이유는 충분히 길게 적었습니다 정말로 열 개 넘게"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U002", err)

    def test_T_CLI_06_strict_escalates(self):
        write(self.env.root, "a.jsonl", json.dumps(state("deploy.state.a")) + "\n")
        write(self.env.root, "b.jsonl", json.dumps(state("deploy.state.b")) + "\n")
        code1, _, _ = self.env.cli(["intake", "--from-json", "a.jsonl"],
                                   now="2026-12-11T00:00:00Z")
        code2, _, _ = self.env.cli(["intake", "--from-json", "b.jsonl"],
                                   now="2026-12-11T00:00:00Z")
        self.assertEqual(code1, 0)
        self.assertEqual(code2, 10)
        code3, data, _ = self.env.json_cli(["intake", "--from-json", "b.jsonl",
                                            "--strict"],
                                           now="2026-12-11T00:00:00Z")
        self.assertIn(code3, (10, 20))
        if not data["data"]["replayed"]:
            self.assertEqual(code3, 20)
            self.assertTrue(data["data"]["strict_escalated"])

    def test_T_CLI_07_dry_run_duplicate(self):
        self.env.intake([state(verified="2026-12-10T12:00:00Z")],
                        now="2026-12-10T18:00:00Z")
        write(self.env.root, "b.jsonl",
              json.dumps(state(verified="2026-12-10T18:00:00Z")) + "\n")
        before = self.env.count("mem_accepted")
        code, data, _ = self.env.json_cli(["intake", "--from-json", "b.jsonl",
                                           "--dry-run"],
                                          now="2026-12-11T00:00:00Z")
        self.assertEqual(data["data"]["verdicts"][0]["code"], "C503")
        self.assertEqual(self.env.count("mem_accepted"), before)

    def test_T_CLI_08_dry_run_missing_ledger(self):
        root = make_root(self)
        write(root, "a.jsonl", json.dumps(state()) + "\n")
        db = root / "nope.db"
        code, out, _ = run_cli(["intake", "--root", str(root), "--db", str(db),
                                "--from-json", "a.jsonl", "--dry-run", "--json"])
        data = json.loads(out)["data"]
        self.assertIn("ledger_missing", data["warnings"])
        self.assertFalse(db.exists())

    def test_T_CLI_09_expect_policy_sha(self):
        code, _, err = run_cli([
            "intake", "--root", str(self.env.root), "--db", str(self.env.db),
            "--subject", "a.b", "--claim", "배포는 화요일이다", "--kind", "state",
            "--expect-policy-sha", "0" * 64])
        self.assertEqual(code, 2)
        self.assertIn("MI-P004", err)

    def test_T_CLI_10_intake_json_keys(self):
        code, data, _ = self.env.json_cli([
            "intake", "--subject", "deploy.state.x", "--claim", "배포가 성공했다",
            "--kind", "state", "--verified-at", "2026-12-11T00:00:00Z"])
        keys = set(data["data"])
        for key in ("schema", "batch_id", "form", "counts", "verdicts", "exit_code",
                    "replayed", "recorded", "chain_head", "audit_seq",
                    "policy_sha256", "strict_escalated", "elapsed_ms", "warnings"):
            self.assertIn(key, keys)

    def test_T_CLI_11_global_db_before_command(self):
        target = self.env.base / "explicit.db"
        root = make_root(self)
        write(root, "a.jsonl", json.dumps(state()) + "\n")
        init_code, _, init_err = run_cli(["--db", str(target), "--root", str(root),
                                          "init"])
        self.assertEqual(init_code, 0, init_err)
        code, _, err = run_cli(["--db", str(target), "--root", str(root),
                                "intake", "--from-json", "a.jsonl"])
        self.assertEqual(code, 0, err)
        self.assertTrue(target.exists())
        self.assertFalse((root / ".mem-intake" / "mem.db").exists())

    def test_T_CLI_12_out_same_as_input(self):
        write(self.env.root, "a.jsonl", json.dumps(state()) + "\n")
        code, _, err = self.env.cli(["intake", "--from-json", "a.jsonl",
                                     "--out", "a.jsonl"])
        self.assertEqual(code, 2)
        self.assertIn("MI-S005", err)

    def test_T_CLI_13_markdown_format(self):
        code, out, _ = self.env.cli(["intake", "--subject", "deploy.state.x",
                                     "--claim", "배포가 성공했다", "--kind", "state",
                                     "--format", "md"])
        self.assertIn("|", out)
        self.assertIn("decision", out)

    def test_T_CLI_14_quiet(self):
        root = make_root(self)
        write(root, "a.jsonl", json.dumps(state()) + "\n")
        code, out, _ = run_cli(["intake", "--root", str(root), "--db",
                                str(root / "nope.db"), "--from-json", "a.jsonl",
                                "--dry-run", "--quiet"])
        self.assertNotIn("warn  ledger_missing", out)

    def test_T_CLI_15_verify_chain_broken(self):
        self.env.intake([state()])
        with ledger.connect(self.env.db, mode="rw") as con:
            con.execute("DROP TRIGGER trg_audit_no_update")
            con.execute("UPDATE audit_events SET detail_json='{\"x\":1}' WHERE seq=1")
        code, _, err = self.env.cli(["verify-chain"])
        self.assertEqual(code, 21)

    def test_T_CLI_16_verify_chain_corrupt(self):
        bad = self.env.base / "bad.db"
        bad.write_bytes(b"not a database at all")
        code, _, err = run_cli(["verify-chain", "--root", str(self.env.root),
                                "--db", str(bad)])
        self.assertEqual(code, 21)

    def test_T_CLI_17_export_for_other(self):
        code, _, err = self.env.cli(["export-bridge", "--for", "other"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_18_export_out_dash_json(self):
        code, out, err = self.env.cli(["export-bridge", "--out", "-", "--json"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U006", out + err)

    def test_T_CLI_19_history_exclusive(self):
        code, _, err = self.env.cli(["history", "--live", "--all"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U002", err)

    def test_T_CLI_20_set_without_equals(self):
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--set", "gate.copy_ratio"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_21_json_error_no_data(self):
        code, out, _ = run_cli(["intake", "--root", str(self.env.root), "--json",
                                "--subject", "a.b"])
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertNotIn("data", payload)
        self.assertIn("error", payload)

    def test_T_CLI_22_now_reproduces_expiry(self):
        self.env.intake([state(verified="2026-12-10T00:00:00Z")])
        code1, d1, _ = self.env.json_cli(["history"], now="2026-12-10T12:00:00Z")
        code2, d2, _ = self.env.json_cli(["history"], now="2026-12-10T12:00:00Z")
        code3, d3, _ = self.env.json_cli(["history"], now="2026-12-11T12:00:00Z")
        self.assertEqual(len(d1["data"]["rows"]), 1)
        self.assertEqual(d1, d2)
        self.assertEqual(len(d3["data"]["rows"]), 0)

    # ---- V59~ 감독 감사 회귀 ----
    def test_T_CLI_23_verify_limit_range(self):
        for bad in ("0", "-1", "1000001"):
            code, _, err = self.env.cli(["verify-chain", "--limit", bad])
            self.assertEqual(code, 2, bad)
            self.assertIn("MI-U004", err)
        code, _, err = self.env.cli(["verify-chain", "--limit", "1"])
        self.assertIn(code, (0, 10))

    def test_T_CLI_24_expect_head_must_be_hex(self):
        code, _, err = self.env.cli(["verify-chain", "--expect-head", "zz"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)
        code, _, err = self.env.cli(["intake", "--subject", "a.b.c",
                                     "--claim", "배포는 화요일이다", "--kind", "state",
                                     "--expect-head", "xyz"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_25_export_min_layer_invalid(self):
        for bad in ("L9", "l1", ""):
            code, _, err = self.env.cli(["export-bridge", "--min-layer", bad])
            self.assertEqual(code, 2, bad)
            self.assertIn("MI-U004", err)

    def test_T_CLI_26_export_since_invalid(self):
        code, _, err = self.env.cli(["export-bridge", "--since", "garbage"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)
        code, data, _ = self.env.json_cli(["export-bridge", "--since", "2026-01-01"])
        self.assertEqual(code, 0)

    def test_T_CLI_27_history_kind_layer_invalid(self):
        code, _, err = self.env.cli(["history", "--kind", "zzz"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)
        code, _, err = self.env.cli(["history", "--layer", "L9"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_28_drift_only_invalid(self):
        code, _, err = self.env.cli(["drift", "--only", "DR999"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)
        code, _, err = self.env.cli(["drift", "--only", "X401"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_29_reverify_unknown_id_is_usage(self):
        code, _, err = self.env.cli(["drift", "--reverify-id", "0" * 16])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)
        code, _, err = self.env.cli(["drift", "--reverify-id", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)

    def test_T_CLI_30_empty_ledger_is_l002(self):
        (self.env.base / "zero.db").write_bytes(b"")
        code, _, err = run_cli(["intake", "--root", str(self.env.root),
                                "--db", str(self.env.base / "zero.db"),
                                "--subject", "a.b.c", "--claim", "배포는 화요일이다",
                                "--kind", "state"])
        self.assertEqual(code, 2)
        self.assertIn("MI-L002", err)

    def test_T_CLI_31_summary_phrase(self):
        base = ["intake", "--subject", "deploy.state.x", "--claim", "배포가 성공했다",
                "--kind", "state", "--verified-at", "2026-12-10T00:00:00Z"]
        code, out, _ = self.env.cli(base + ["--note", "first"])
        self.assertIn("all accepted", out)
        # 같은 사실(같은 주어·claim·verified_at)을 다른 배치로 → C503 동일 중복
        code, out, _ = self.env.cli(base + ["--note", "second"])
        self.assertIn("duplicates only (unchanged)", out)

    def test_T_CLI_32_now_uses_policy_offset(self):
        # 상태 1건: verified 12-09T00:00Z + ttl 1일 = 12-10T00:00Z 만료.
        # offset 540 → "2026-12-10"은 12-09T15:00Z(살아 있음) / offset 0 → 12-10T00:00Z(만료).
        self.env.intake([state(claim="배포가 곧 끝난다", verified="2026-12-09T00:00:00Z",
                               ttl_days=1)])
        code, d540, _ = self.env.json_cli(
            ["history", "--now", "2026-12-10"], now=None)
        code, d0, _ = self.env.json_cli(
            ["history", "--now", "2026-12-10", "--set", "time.local_offset_minutes=0"],
            now=None)
        self.assertEqual(code, 0)
        self.assertEqual(len(d540["data"]["rows"]), 1)
        self.assertEqual(len(d0["data"]["rows"]), 0)

    def test_T_CLI_33_export_kinds_empty(self):
        code, _, err = self.env.cli(["export-bridge", "--kinds", ""])
        self.assertEqual(code, 2)
        self.assertIn("MI-U004", err)


if __name__ == "__main__":
    unittest.main()
