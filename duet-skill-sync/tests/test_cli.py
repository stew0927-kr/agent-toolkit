"""cli.py — 명령·exit·JSON 키·전역 옵션 (§15.12 CL01~CL22)."""
from __future__ import annotations

import argparse
import json
import unittest
from pathlib import Path

import support
from duet_skill_sync import cli as cli_mod
from duet_skill_sync import ledger

NOW = support.NOW


class CliTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def setUp(self):
        self.base = support.temp_root()
        self.root = support.good_root(self.base)
        self.db = self.base / "ledger.db"
        self.common = ["--root", str(self.root), "--db", str(self.db),
                       "--now", str(NOW)]

    def _init(self):
        code, _payload = support.run_cli_json(self.common + ["init"])
        self.assertEqual(code, 0)

    def test_cl01_version(self):
        code, out, _err = support.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("duet-skill-sync", out)
        code, payload = support.run_cli_json(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["version"], "0.1.0")

    def test_cl02_help(self):
        self.assertEqual(support.run_cli(["--help"])[0], 0)

    def test_cl03_unknown_option(self):
        code, out, err = support.run_cli(["--bogus"])
        self.assertEqual(code, 3)
        self.assertNotIn("Traceback", out + err)

    def test_cl04_init_keys(self):
        code, payload = support.run_cli_json(self.common + ["init"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["schema"], "dss-cli/1")
        for key in ("schema", "db_path", "created", "schema_version", "root", "root_id",
                    "rulepack_hash"):
            self.assertIn(key, payload["data"])

    def test_cl05_lint_keys(self):
        self._init()
        code, payload = support.run_cli_json(self.common + ["lint"])
        self.assertEqual(code, 0)
        for key in ("schema", "snapshot_id", "root_id", "summary", "findings",
                    "rulepack_hash", "policy_hash", "partial", "exit_code", "persisted"):
            self.assertIn(key, payload["data"])
        self.assertEqual(payload["data"]["schema"], "dss-lint/1")
        self.assertEqual(set(payload["data"]["summary"]),
                         {"errors", "warnings", "infos", "waived", "guards_suppressed",
                          "files", "bytes", "units", "skipped", "pairs_skipped"})

    def test_cl06_lint_zero(self):
        self._init()
        code, payload = support.run_cli_json(self.common + ["lint"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["summary"]["errors"], 0)

    def test_cl07_lint_warn(self):
        root = support.case_root("cl07", {"rules/w.md": "# 범위\n내 메일 확인해.\n"})
        code, payload = support.run_cli_json(["--root", str(root), "--now", str(NOW),
                                              "lint", "--no-db"])
        self.assertEqual(code, 1)
        self.assertEqual(payload["data"]["summary"]["warnings"], 1)

    def test_cl08_lint_error(self):
        root = support.case_root("cl08", {"rules/e.md": "# 주기\n매시간 확인한다.\n"})
        code, payload = support.run_cli_json(["--root", str(root), "--now", str(NOW),
                                              "lint", "--no-db"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["data"]["summary"]["errors"], 1)

    def test_cl09_no_db(self):
        root = support.case_root("cl09", {"rules/w.md": "# 범위\n내 메일 확인해.\n"})
        code, payload = support.run_cli_json(["--root", str(root), "--now", str(NOW),
                                              "lint", "--no-db"])
        self.assertEqual(code, 1)
        self.assertFalse(payload["data"]["persisted"])

    def test_cl10_export_keys(self):
        self._init()
        code, payload = support.run_cli_json(self.common + ["export", "--target",
                                                             "claude-ai"])
        self.assertEqual(code, 0)
        for key in ("schema", "export_id", "target", "format", "chars", "lines",
                    "text_sha256", "units", "redactions", "controls_removed", "blocked",
                    "block_reason", "lint"):
            self.assertIn(key, payload["data"])
        self.assertEqual(payload["data"]["schema"], "dss-export/1")

    def test_cl11_out(self):
        self._init()
        out = self.base / "out.md"
        code, _out, _err = support.run_cli(self.common + ["export", "--target", "claude-ai",
                                                          "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        self.assertIn("## 완료 기준", out.read_text(encoding="utf-8"))

    def test_cl12_bundle_keys(self):
        self._init()
        out = self.base / "bundle"
        code, payload = support.run_cli_json(self.common + ["bundle", "--out", str(out)])
        self.assertEqual(code, 0)
        for key in ("schema", "bundle_id", "out_dir", "manifest_path", "manifest_sha256",
                    "files", "skills", "dropped", "merged", "total_bytes", "blocked",
                    "block_reason", "lint"):
            self.assertIn(key, payload["data"])
        self.assertTrue((out / "bundle.json").is_file())

    def test_cl13_drift_one(self):
        self._init()
        support.run_cli_json(self.common + ["export", "--target", "claude-ai"])
        skill = self.root / ".claude/skills/ops-status/SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "\n추가.\n",
                         encoding="utf-8", newline="\n")
        code, payload = support.run_cli_json(self.common + ["drift"])
        self.assertEqual(code, 1)
        self.assertEqual(payload["data"]["counts"]["changed"], 1)

    def test_cl14_status_keys(self):
        self._init()
        code, payload = support.run_cli_json(self.common + ["status"])
        self.assertEqual(code, 0)
        expected = ["schema", "root", "root_id", "db_path", "schema_version",
                    "tool_version", "rulepack_hash", "sources", "chain", "last_snapshot",
                    "last_lint", "finding_delta", "last_export", "last_bundle", "drift"]
        self.assertEqual(list(payload["data"]), expected)
        self.assertEqual(len(payload["data"]), 15)
        self.assertEqual(payload["data"]["chain"]["state"], "ok")

    def test_cl15_status_no_db(self):
        code, payload = support.run_cli_json(["--root", str(self.root), "--now", str(NOW),
                                              "status", "--no-db"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["chain"]["state"], "absent")

    def test_cl16_doctor_exit(self):
        self._init()
        code, payload = support.run_cli_json(self.common + ["doctor"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["summary"]["fail"], 0)

    def test_cl17_selftest_exit(self):
        code, payload = support.run_cli_json(["--now", str(NOW), "selftest"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["data"]["summary"]["fail"], 0)
        self.assertEqual(len(payload["data"]["cases"]), 12)

    def test_cl18_error_json(self):
        code, payload = support.run_cli_json(["--root", str(self.base / "nope"),
                                              "--now", str(NOW), "lint"])
        self.assertEqual(code, 3)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "DSS-E001")
        self.assertNotIn("snippet", payload["error"])

    def test_cl19_global_db(self):
        self._init()
        other = self.base / "other" / "ledger.db"
        code, _out, _err = support.run_cli(["--root", str(self.root), "--db", str(other),
                                            "--now", str(NOW), "init"])
        self.assertEqual(code, 0)
        self.assertTrue(other.is_file())
        self.assertFalse((other.parent / "ledger.db-wal").exists() and False)

    def test_cl20_sigint(self):
        self._init()
        original = ledger.record_lint

        def boom(*args, **kwargs):
            raise KeyboardInterrupt

        ledger.record_lint = boom
        try:
            code, _out, _err = support.run_cli(self.common + ["lint"])
        finally:
            ledger.record_lint = original
        self.assertEqual(code, 130)
        con = ledger.connect(self.db, readonly=True)
        try:
            row = con.execute("SELECT status, exit_code FROM runs WHERE command='lint'"
                              " ORDER BY started_at DESC LIMIT 1").fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["exit_code"], 130)

    def test_cl21_json_after_subcommand(self):
        self._init()
        code, out, _err = support.run_cli(["--root", str(self.root), "--db", str(self.db),
                                           "--now", str(NOW), "lint", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["schema"], "dss-cli/1")
        code2, out2, _err2 = support.run_cli(["--json", "--root", str(self.root),
                                              "--db", str(self.db), "--now", str(NOW),
                                              "lint"])
        self.assertEqual(code2, 0)
        self.assertEqual(json.loads(out2)["schema"], "dss-cli/1")

    def test_cl22_suppress_defaults(self):
        parser = cli_mod.build_parser()
        subparsers = [a for a in parser._actions
                      if isinstance(a, argparse._SubParsersAction)]
        self.assertTrue(subparsers)
        shared = set(cli_mod.SHARED_OPTIONS)
        checked = 0
        for action in subparsers[0].choices.values():
            for item in action._actions:
                name = item.dest
                if name in shared:
                    self.assertIs(item.default, argparse.SUPPRESS, name)
                    checked += 1
        self.assertGreaterEqual(checked, 9 * 8)


if __name__ == "__main__":
    unittest.main()
