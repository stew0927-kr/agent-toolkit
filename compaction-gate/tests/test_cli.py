"""종료 코드·JSON 키·argparse·전역/서브·waive·배타·store-text·dry-run (21)."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDir, run_cli, summary_with, write

from compaction_gate import ledger as L
from compaction_gate.models import Verdict

LONG = support.long_source()


class CliTests(TempDir):
    def files_long(self):
        return (write(self.root / "long.txt", support.long_source()),
                write(self.root / "good.md", support.GOOD_SUMMARY),
                write(self.root / "bad.md", support.NO_TAIL_SUMMARY))

    def cli(self, *argv):
        return run_cli("--root", self.root, *argv)

    # T-CLI-01
    def test_T_CLI_01_pass_exit_zero(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good, "--json")
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(result.json["data"]["verdict"], "PASS")

    # T-CLI-02
    def test_T_CLI_02_warn_exit_ten(self):
        src, good, _ = self.files_long()
        self.cli("check", "--source", src, "--summary", good, "--session", "s-w")
        result = self.cli("check", "--source", src, "--summary", good,
                          "--session", "s-w", "--json")
        self.assertEqual(result.code, 10, result.out + result.err)
        self.assertEqual(result.json["data"]["verdict"], "WARN")
        self.assertTrue(any(f["sub_code"] == "consecutive_warn"
                            for f in result.json["data"]["findings"]))

    # T-CLI-03
    def test_T_CLI_03_blocked_exit_twenty(self):
        src, _, bad = self.files_long()
        result = self.cli("check", "--source", src, "--summary", bad, "--json")
        self.assertEqual(result.code, 20)
        self.assertEqual(result.json["data"]["verdict"], "BLOCKED")

    # T-CLI-04
    def test_T_CLI_04_missing_source(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--summary", good)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U002", result.err)

    # T-CLI-05
    def test_T_CLI_05_prev_and_no_prev(self):
        src, good, _ = self.files_long()
        prev = write(self.root / "prev.md", support.GOOD_SUMMARY)
        result = self.cli("check", "--source", src, "--summary", good,
                          "--prev", prev, "--no-prev")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U003", result.err)

    # T-CLI-06
    def test_T_CLI_06_json_error(self):
        result = self.cli("check", "--json")
        self.assertEqual(result.code, 2)
        payload = json.loads(result.out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "CG-U002")
        self.assertEqual(result.err, "")

    # T-CLI-07
    def test_T_CLI_07_json_keys(self):
        src, good, _ = self.files_long()
        payload = json.loads(self.cli("check", "--source", src, "--summary", good,
                                      "--json").out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["schema"], "cg-cli/1")
        self.assertEqual(payload["command"], "check")
        data = payload["data"]
        required = {"schema", "verdict", "exit_code", "counts", "truncated_blocks",
                    "session_id", "seq", "consecutive", "ratio", "tokens", "slots",
                    "evidence", "terms", "findings", "flips", "conflicts",
                    "prohibition_suspected", "carry_ratio", "policy", "inputs",
                    "created_at", "recorded", "run_id", "chain_head", "warnings",
                    "integrity_blocked"}
        self.assertTrue(required <= set(data))
        self.assertEqual(data["schema"], "cg-check/1")
        self.assertEqual(set(data["counts"]), {"block", "warn", "info", "waived"})

    # T-CLI-08
    def test_T_CLI_08_unknown_option(self):
        result = self.cli("check", "--nope")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U001", result.err)

    # T-CLI-09
    def test_T_CLI_09_version_json(self):
        result = run_cli("--version", "--json")
        self.assertEqual(result.code, 0)
        payload = json.loads(result.out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["version"], "0.1.0")

    # T-CLI-10
    def test_T_CLI_10_global_db_used(self):
        db = self.root / "global.db"
        src, good, _ = self.files_long()
        result = run_cli("--root", self.root, "--db", str(db), "check",
                         "--source", src, "--summary", good, "--session", "s-g")
        self.assertIn(result.code, (0, 10, 20), result.err)
        self.assertTrue(db.exists())
        self.assertFalse((self.root / ".compaction-gate" / "ledger.db").exists())
        self.assertEqual(len(L.history(db)), 1)

    # T-CLI-11
    def test_T_CLI_11_sub_db_wins(self):
        global_db = self.root / "global.db"
        sub_db = self.root / "sub.db"
        src, good, _ = self.files_long()
        result = run_cli("--root", self.root, "--db", str(global_db), "check",
                         "--source", src, "--summary", good, "--session", "s-s",
                         "--db", str(sub_db))
        self.assertIn(result.code, (0, 10, 20), result.err)
        self.assertTrue(sub_db.exists())
        self.assertFalse(global_db.exists())

    # T-CLI-12
    def test_T_CLI_12_waive_reason_too_short(self):
        src, _, bad = self.files_long()
        result = self.cli("check", "--source", src, "--summary", bad,
                          "--waive", "C005", "--reason", "짧은 사유")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U005", result.err)

    # T-CLI-13
    def test_T_CLI_13_waive_forbidden_code(self):
        src, good, _ = self.files_long()
        reason = "이 판정은 원장 무결성과 관련되어 있으므로 예외를 둘 수 없습니다 정말로"
        result = self.cli("check", "--source", src, "--summary", good,
                          "--waive", "C024", "--reason", reason)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U007", result.err)

    # T-CLI-14
    def test_T_CLI_14_waive_no_target(self):
        db = self.root / "w.db"
        src, good, _ = self.files_long()
        reason = "이 판정은 원장 무결성과 관련되어 있으므로 예외를 둘 수 없습니다 정말로"
        result = run_cli("--root", self.root, "--db", str(db), "check",
                         "--source", src, "--summary", good,
                         "--waive", "C005", "--reason", reason)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U004", result.err)
        self.assertEqual(len(L.history(db)) if db.exists() else 0, 0)

    # T-CLI-15
    def test_T_CLI_15_strict_ignores_waive(self):
        from test_evidence import base_source, evidence_summary
        src = write(self.root / "ev.txt", base_source())
        summ = write(self.root / "ev.md", evidence_summary(6))
        reason = "근거 없는 줄이 일부 있으나 도구 출력이 아니라 사람이 검토한 요약입니다"
        result = self.cli("check", "--source", src, "--summary", summ, "--strict",
                          "--waive", "C019", "--reason", reason, "--json")
        self.assertEqual(result.code, 20, result.out + result.err)
        codes = [f["code"] for f in result.json["data"]["findings"]]
        self.assertIn("C019", codes)
        self.assertTrue(all(not f["waived"] for f in result.json["data"]["findings"]))

    # T-CLI-16
    def test_T_CLI_16_out_equals_source(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good,
                          "--out", src)
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U003", result.err)

    # T-CLI-17
    def test_T_CLI_17_no_record(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good, "--no-record",
                          "--json")
        data = result.json["data"]
        self.assertIsNone(data["run_id"])
        self.assertFalse(data["recorded"])
        self.assertFalse((self.root / ".compaction-gate").exists())

    # T-CLI-18
    def test_T_CLI_18_enum_roundtrip(self):
        self.assertEqual(str(Verdict.PASS), "PASS")
        self.assertEqual(f"{Verdict.WARN}", "WARN")
        self.assertEqual("%s" % Verdict.BLOCKED, "BLOCKED")
        self.assertEqual(Verdict.PASS.exit_code, 0)

    # T-CLI-19
    def test_T_CLI_19_store_text_all(self):
        db = self.root / "all.db"
        src, good, _ = self.files_long()
        result = run_cli("--root", self.root, "--db", str(db), "check",
                         "--source", src, "--summary", good, "--session", "s-all",
                         "--store-text-all")
        self.assertIn(result.code, (0, 10, 20), result.err)
        with L.connect(db, mode="ro") as con:
            rows = con.execute("SELECT slot, text_stored FROM compaction_slots").fetchall()
        self.assertEqual({r["slot"] for r in rows if r["text_stored"]},
                         {"GOAL", "CONSTRAINTS", "PROGRESS", "DECISIONS", "OPEN", "NEXT"})

    # T-CLI-20
    def test_T_CLI_20_nonexistent_flag(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good, "--no-loss")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-U001", result.err)

    # T-CLI-21
    def test_T_CLI_21_dry_run_no_db_created(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good, "--dry-run",
                          "--json")
        self.assertFalse((self.root / ".compaction-gate").exists())
        self.assertIn("ledger_missing", result.json["data"]["warnings"])
        self.assertFalse(result.json["data"]["recorded"])

    # T-CLI-22
    def test_T_CLI_22_dry_run_honors_expect_head(self):
        db = self.root / "head.db"
        src, good, _ = self.files_long()
        first = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                        "--summary", good, "--session", "s-h", "--seq", "1", "--json")
        head = json.loads(first.out)["data"]["chain_head"]
        wrong = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                        "--summary", good, "--session", "s-h", "--seq", "2",
                        "--dry-run", "--expect-head", "f" * 64, "--json")
        self.assertEqual(wrong.code, 20)
        self.assertEqual(json.loads(wrong.out)["error"]["code"], "CG-L011")
        missing = run_cli("--root", self.root, "--db", self.root / "nope.db",
                          "check", "--source", src, "--summary", good,
                          "--session", "s-h", "--dry-run", "--expect-head", head,
                          "--json")
        self.assertEqual(missing.code, 20)
        right = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                        "--summary", good, "--session", "s-h", "--seq", "2",
                        "--dry-run", "--expect-head", head, "--json")
        self.assertIn(right.code, (0, 10), right.out + right.err)

    # T-CLI-23
    def test_T_CLI_23_no_record_warns(self):
        src, good, _ = self.files_long()
        data = json.loads(self.cli("check", "--source", src, "--summary", good,
                                   "--no-record", "--json").out)["data"]
        self.assertIn("unrecorded", data["warnings"])
        data = json.loads(self.cli("check", "--source", src, "--summary", good,
                                   "--no-record", "--expect-head", "a" * 64,
                                   "--json").out)["data"]
        self.assertIn("expect_head_ignored", data["warnings"])

    # T-CLI-24
    def test_T_CLI_24_negative_protect_tail(self):
        src, good, _ = self.files_long()
        result = self.cli("check", "--source", src, "--summary", good,
                          "--protect-tail", "-5", "--no-record")
        self.assertEqual(result.code, 2)
        self.assertIn("CG-V005", result.err)

    # T-CLI-25
    def test_T_CLI_25_waive_c022_consecutive_blocked(self):
        # OverrideRequest에는 sub_code가 없는데 apply_overrides가 req.sub_code를 읽어
        # CG-X001(내부 오류)로 죽었다 — C022(consecutive) 차단이 동작하지 않았다.
        db = self.root / "loop.db"
        src, good, _ = self.files_long()
        for seq in (1, 2):
            run_cli("--root", self.root, "--db", db, "check", "--source", src,
                    "--summary", good, "--session", "s-loop", "--seq", seq)
        reason = "이 판정은 루프 무결성과 관련되어 있으므로 예외를 둘 수 없습니다 정말로"
        result = run_cli("--root", self.root, "--db", db, "check", "--source", src,
                         "--summary", good, "--session", "s-loop", "--seq", "3",
                         "--waive", "C022", "--reason", reason, "--json")
        self.assertEqual(result.code, 2)
        self.assertEqual(json.loads(result.out)["error"]["code"], "CG-U007")
        self.assertEqual(len(L.history(db)), 2)


if __name__ == "__main__":
    unittest.main()
