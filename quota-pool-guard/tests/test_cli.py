"""T-X01~T-X23 — CLI 표면·봉투·종료 코드·오류 표(§10·§11)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest

import support
from support import LedgerTest

from quota_pool_guard import cli as cli_module
from quota_pool_guard.errors import (
    ERROR_CODES,
    ERROR_TABLE,
    WARNING_CODES,
    WARNING_TABLE,
    ExitCode,
)


class CliTest(LedgerTest):
    def _init(self) -> None:
        code, out, err = support.cli("init", "--db", str(self.config.db_path), cwd=self.tmp)
        self.assertEqual(code, 0, err)

    def test_x01_version(self) -> None:
        code, out, err = support.cli("--version", cwd=self.tmp)
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "quota-pool-guard 0.1.0")

    def test_x02_no_command(self) -> None:
        code, out, err = support.cli(cwd=self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("QPG-E102", err)

    def test_x03_unknown_command(self) -> None:
        code, out, err = support.cli("nope", cwd=self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("QPG-E102", err)

    def test_x04_unknown_option(self) -> None:
        code, out, err = support.cli("check", "--nope", "--pool", "duet-brief", cwd=self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("QPG-E101", err)

    def test_x05_json_schema(self) -> None:
        self._init()
        code, out, err = support.cli(
            "--json", "snapshot", "--list", "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 0, err)
        payload = support.envelope(out)
        self.assertEqual(payload["schema"], "qpg-cli/1")
        self.assertTrue(payload["ok"])

    def test_x06_human_check_first_line(self) -> None:
        self._init()
        support.cli("snapshot", "--weekly-ppm", "950001", "--db", str(self.config.db_path),
                    cwd=self.tmp)
        code, out, err = support.cli(
            "check", "--pool", "duet-routine", "--db", str(self.config.db_path), cwd=self.tmp
        )
        first = out.splitlines()[0]
        self.assertTrue(first.startswith("HOLD"), first)
        self.assertEqual(code, 3)

    def test_x07_error_json(self) -> None:
        code, out, err = support.cli(
            "--json", "plan", "--db", str(self.tmp / "missing.db"), cwd=self.tmp
        )
        self.assertEqual(code, 5, err)
        payload = support.envelope(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "QPG-E501")
        self.assertTrue(payload["error"]["hint"])

    def test_x08_manual_and_ingest(self) -> None:
        self._init()
        code, out, err = support.cli(
            "snapshot", "--weekly", "1", "--ingest", "headless", "--db",
            str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1)
        self.assertIn("QPG-E114", err)

    def test_x09_list_with_weekly(self) -> None:
        self._init()
        code, out, err = support.cli(
            "snapshot", "--list", "--weekly", "1", "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1)
        self.assertIn("QPG-E116", err)

    def test_x10_est_ppm_and_pct(self) -> None:
        self._init()
        code, out, err = support.cli(
            "check", "--pool", "duet-brief", "--est-ppm", "1", "--est-pct", "1",
            "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1)
        self.assertIn("QPG-E112", err)

    def test_x11_bad_format(self) -> None:
        self._init()
        code, out, err = support.cli(
            "report", "--format", "xml", "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 1)
        self.assertIn("QPG-E109", err)

    def test_x12_keyboard_interrupt(self) -> None:
        original = cli_module.HANDLERS["init"]

        def _interrupt(ctx, args):
            raise KeyboardInterrupt

        cli_module.HANDLERS["init"] = _interrupt
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                code = cli_module.main(["--json", "init"])
        finally:
            cli_module.HANDLERS["init"] = original
        self.assertEqual(code, 130)
        payload = json.loads(buffer.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["error"]["code"], "QPG-E704")

    def test_x13_launcher_keeps_exit_code(self) -> None:
        self._init()
        support.cli("snapshot", "--weekly-ppm", "700001", "--db", str(self.config.db_path),
                    cwd=self.tmp)
        script = support.PROJECT_ROOT / "bin" / "quota-pool-guard"
        environ = dict(os.environ)
        environ.update({"PYTHONPATH": str(support.PROJECT_ROOT), "PYTHONIOENCODING": "utf-8"})
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", str(script), "check", "--pool", "duet-routine",
             "--db", str(self.config.db_path)],
            cwd=str(self.tmp), env=environ, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(completed.returncode, 3, completed.stderr)

    def test_x14_actor(self) -> None:
        self._init()
        support.cli("snapshot", "--weekly-ppm", "100000", "--db", str(self.config.db_path),
                    cwd=self.tmp)
        support.cli("check", "--pool", "duet-brief", "--actor", "A", "--db",
                    str(self.config.db_path), cwd=self.tmp)
        support.cli("check", "--pool", "duet-brief", "--db", str(self.config.db_path),
                    cwd=self.tmp, env={"QPG_ACTOR": "B"})
        import sqlite3

        con = sqlite3.connect(str(self.config.db_path))
        try:
            actors = [row[0] for row in con.execute("SELECT actor FROM decisions ORDER BY rowid")]
        finally:
            con.close()
        self.assertEqual(actors, ["A", "B"])

    def test_x15_db_precedence(self) -> None:
        other = self.tmp / "env.db"
        flag = self.tmp / "flag.db"
        code, out, err = support.cli(
            "init", "--db", str(flag), cwd=self.tmp, env={"QPG_DB": str(other)}
        )
        self.assertEqual(code, 0, err)
        self.assertTrue(flag.exists())
        self.assertFalse(other.exists())

    def test_x16_broken_config_doctor(self) -> None:
        (self.tmp / "qpg.json").write_text('{"version":1,', encoding="utf-8", newline="\n")
        code, out, err = support.cli(
            "--json", "doctor", "--db", str(self.config.db_path), cwd=self.tmp
        )
        payload = support.envelope(out)
        checks = {check["check_id"]: check for check in payload["data"]["checks"]}
        self.assertEqual(checks["D02"]["status"], "fail")
        self.assertIn(code, (1, 6))

    def test_x17_broken_config_selftest(self) -> None:
        (self.tmp / "qpg.json").write_text('{"version":1,', encoding="utf-8", newline="\n")
        code, out, err = support.cli("--json", "selftest", cwd=self.tmp)
        payload = support.envelope(out)
        self.assertEqual(code, 0, err)
        self.assertEqual(payload["data"]["failed"], 0)

    def test_x18_deadline(self) -> None:
        self._init()
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [{"total_cost_usd": 0.01}])
        code, out, err = support.cli(
            "snapshot", "--ingest", "headless", "--path", str(path), "--deadline", "0",
            "--db", str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 2, err)
        self.assertIn("QPG-E705", err)

    def test_x19_warnings_sorted(self) -> None:
        self._init()
        support.cli("snapshot", "--weekly-ppm", "950001", "--db", str(self.config.db_path),
                    cwd=self.tmp)
        code, out, err = support.cli(
            "--json", "check", "--pool", "cc-interactive", "--db", str(self.config.db_path),
            cwd=self.tmp,
        )
        payload = support.envelope(out)
        warnings = payload["warnings"]
        self.assertEqual(warnings, sorted(set(warnings)))
        self.assertIn("QPG-W020", warnings)
        self.assertIn("QPG-W006", warnings)

    def test_x20_stdout_single_line(self) -> None:
        self._init()
        code, out, err = support.cli(
            "--json", "snapshot", "--list", "--db", str(self.config.db_path), cwd=self.tmp
        )
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        json.loads(lines[0])

    def test_x21_bad_ingest_source(self) -> None:
        self._init()
        code, out, err = support.cli(
            "snapshot", "--ingest", "bogus", "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 1)
        self.assertIn("QPG-E115", err)

    def test_x22_unexpected_error(self) -> None:
        original = cli_module.HANDLERS["init"]

        def _boom(ctx, args):
            raise RuntimeError("boom")

        cli_module.HANDLERS["init"] = _boom
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                code = cli_module.main(["--json", "init"])
        finally:
            cli_module.HANDLERS["init"] = original
        self.assertEqual(code, 2)
        payload = json.loads(buffer.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["error"]["code"], "QPG-E703")

    def test_x23_error_table(self) -> None:
        self.assertEqual(len(ERROR_CODES), 82)
        self.assertEqual(len(WARNING_CODES), 22)
        self.assertEqual(len(ERROR_TABLE), len(set(ERROR_TABLE)))
        pattern = re.compile(r"^QPG-[EW]\d{3}$")
        for code in ERROR_CODES | WARNING_CODES:
            self.assertRegex(code, pattern)
        for code, spec in ERROR_TABLE.items():
            self.assertEqual(spec.code, code)
            self.assertIn(spec.exit_code, {int(value) for value in ExitCode})
            self.assertNotEqual(spec.exit_code, 0)
            self.assertTrue(spec.message)
        self.assertEqual(ERROR_TABLE["QPG-E101"].exit_code, 1)
        self.assertEqual(ERROR_TABLE["QPG-E501"].exit_code, 5)
        self.assertEqual(ERROR_TABLE["QPG-E601"].exit_code, 6)
        self.assertEqual(ERROR_TABLE["QPG-E704"].exit_code, 130)
        self.assertIn("QPG-W022", WARNING_TABLE)


if __name__ == "__main__":
    unittest.main()
