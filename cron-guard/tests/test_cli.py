"""cli.py 통합 테스트 — 종료 코드 0/10/20/2와 전 과정."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path

from cron_guard.cli import main
from cron_guard.ledger import Ledger
from cron_guard.timeutil import iso, utcnow


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, self._old_cwd)
        self.db = str(self.dir / "state.db")

    def invoke(self, *args: str) -> int:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return main(["--db", self.db, *args])

    def invoke_capture(self, *args: str) -> tuple[int, str]:
        buffer = io.StringIO()
        with redirect_stdout(buffer), redirect_stderr(io.StringIO()):
            code = main(["--db", self.db, *args])
        return code, buffer.getvalue()

    def ledger(self) -> Ledger:
        return Ledger(self.db)


class BasicTests(CliCase):
    def test_version(self) -> None:
        code, output = self.invoke_capture("version")
        self.assertEqual(code, 0)
        self.assertIn("cron-guard 1.0.0", output)

    def test_init_creates_wal(self) -> None:
        self.assertEqual(self.invoke("init"), 0)
        self.assertTrue(Path(self.db).exists())
        self.assertEqual(self.ledger().journal_mode().lower(), "wal")

    def test_init_is_idempotent(self) -> None:
        self.assertEqual(self.invoke("init"), 0)
        self.assertEqual(self.invoke("init"), 0)

    def test_check_empty_is_ok(self) -> None:
        self.assertEqual(self.invoke("check"), 0)

    def test_unknown_command_exits_2(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                main(["--db", self.db, "nope"])
        self.assertEqual(caught.exception.code, 2)


class RegisterTests(CliCase):
    def test_register_and_duplicate(self) -> None:
        self.assertEqual(
            self.invoke(
                "register", "--id", "job-a", "--interval", "30m", "--grace", "5m",
                "--done-line", "한 줄",
            ),
            0,
        )
        job = self.ledger().get_job("job-a")
        self.assertEqual(job["expected_interval_sec"], 1800)
        self.assertEqual(job["grace_sec"], 300)
        self.assertEqual(job["done_line"], "한 줄")
        self.assertEqual(self.invoke("register", "--id", "job-a", "--interval", "60"), 2)

    def test_register_update(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.assertEqual(
            self.invoke("register", "--id", "job-a", "--interval", "120", "--name", "새 이름", "--update"),
            0,
        )
        job = self.ledger().get_job("job-a")
        self.assertEqual(job["name"], "새 이름")
        self.assertEqual(job["expected_interval_sec"], 120)

    def test_register_disabled_then_enable(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60", "--disabled")
        self.assertEqual(self.ledger().get_job("job-a")["enabled"], 0)
        self.assertEqual(self.invoke("wrap", "job-a", "--", sys.executable, "-c", "pass"), 2)
        self.assertEqual(self.invoke("enable", "job-a"), 0)
        self.assertEqual(self.ledger().get_job("job-a")["enabled"], 1)

    def test_invalid_interval(self) -> None:
        self.assertEqual(self.invoke("register", "--id", "job-a", "--interval", "어제"), 2)
        self.assertEqual(self.invoke("register", "--id", "job-a", "--interval", "0"), 2)

    def test_disable_records_reason(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.assertEqual(self.invoke("disable", "job-a", "--reason", "이관"), 0)
        job = self.ledger().get_job("job-a")
        self.assertEqual(job["enabled"], 0)
        self.assertEqual(job["disabled_reason"], "이관")

    def test_unregister_requires_yes(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.assertEqual(self.invoke("unregister", "job-a"), 2)
        self.assertIsNotNone(self.ledger().get_job("job-a"))
        self.assertEqual(self.invoke("unregister", "job-a", "--yes"), 0)
        self.assertIsNone(self.ledger().get_job("job-a"))

    def test_unknown_job(self) -> None:
        self.assertEqual(self.invoke("disable", "ghost"), 2)
        self.assertEqual(self.invoke("enable", "ghost"), 2)


class WrapAndCheckTests(CliCase):
    def test_success_flow(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "30m", "--grace", "5m")
        code = self.invoke("wrap", "job-a", "--", sys.executable, "-c", "print('ok')")
        self.assertEqual(code, 0)

        code, output = self.invoke_capture("check")
        self.assertEqual(code, 0, output)
        self.assertIn("OK", output)

        future = iso(utcnow() + timedelta(minutes=40))
        code, output = self.invoke_capture("check", "--now", future)
        self.assertEqual(code, 10, output)
        self.assertIn("STALE_OR_SILENT", output)

        far = iso(utcnow() + timedelta(hours=4))
        self.assertEqual(self.invoke("check", "--now", far), 20)

    def test_failures_escalate(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60m")
        for _ in range(3):
            code = self.invoke("wrap", "job-a", "--", sys.executable, "-c", "import sys; sys.exit(1)")
            self.assertEqual(code, 1)
        code, output = self.invoke_capture("check")
        self.assertEqual(code, 10, output)
        self.assertIn("CONSECUTIVE_FAILURES", output)
        topics = {row["topic"] for row in self.ledger().list_outbox()}
        self.assertEqual(topics, {"run.failed", "check.alert"})
        self.assertEqual(self.ledger().count_outbox()["pending"], 2)

    def test_wrap_json_output(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        output_path = self.dir / "wrap.json"
        code = self.invoke(
            "wrap", "--json", str(output_path), "job-a", "--", sys.executable, "-c", "print('hi')"
        )
        self.assertEqual(code, 0)
        data = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["exit_code"], 0)

    def test_wrap_uses_registered_command(self) -> None:
        self.invoke(
            "register", "--id", "job-a", "--interval", "60",
            "--command", f'"{sys.executable}" -c "print(42)"',
        )
        self.assertEqual(self.invoke("wrap", "job-a"), 0)
        run = self.ledger().last_run("job-a")
        self.assertIn("42", run["stdout_tail"])

    def test_wrap_timeout(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        code = self.invoke(
            "wrap", "--timeout", "0.5", "job-a", "--",
            sys.executable, "-c", "import time; time.sleep(10)",
        )
        self.assertEqual(code, 124)
        run = self.ledger().last_run("job-a")
        self.assertEqual(run["status"], "error")
        self.assertIn("timeout", run["error"])

    def test_wrap_artifacts(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        (self.dir / "result.txt").write_text("x", encoding="utf-8")
        code = self.invoke(
            "wrap", "--artifact", "*.txt", "--cwd", str(self.dir), "job-a", "--",
            sys.executable, "-c", "pass",
        )
        self.assertEqual(code, 0)
        artifacts = json.loads(self.ledger().last_run("job-a")["artifacts"])
        self.assertEqual(artifacts[0]["path"], "result.txt")

    def test_check_json_file(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        path = self.dir / "check.json"
        code = self.invoke("check", "--json", str(path))
        self.assertEqual(code, 20)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "cron-guard/check/v1")
        self.assertEqual(data["verdict"], "CRITICAL_MISSING")
        self.assertEqual(data["jobs"][0]["state"], "REGISTERED_NEVER_RAN")
        self.assertEqual(data["outbox"]["enqueued"], 1)

    def test_check_no_enqueue(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.assertEqual(self.invoke("check", "--no-enqueue"), 20)
        self.assertEqual(self.ledger().count_outbox()["pending"], 0)

    def test_invalid_now(self) -> None:
        self.assertEqual(self.invoke("check", "--now", "내일"), 2)

    def test_wrap_options_after_job_rejected(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        code = self.invoke(
            "wrap", "job-a", "--timeout", "5", "--", sys.executable, "-c", "pass"
        )
        self.assertEqual(code, 2)

    def test_check_dedupes_outbox_within_day(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.assertEqual(self.invoke("check"), 20)
        self.assertEqual(self.invoke("check"), 20)
        self.assertEqual(self.ledger().count_outbox()["pending"], 1)


class MigrationCliTests(CliCase):
    def write_before(self, jobs) -> Path:
        path = self.dir / "before.json"
        path.write_text(json.dumps({"source": "legacy", "jobs": jobs}), encoding="utf-8")
        return path

    def test_audit_disabled_not_migrated_and_apply(self) -> None:
        before = self.write_before([{"id": "old", "enabled": False}])
        code, output = self.invoke_capture("migration-audit", "--before", str(before))
        self.assertEqual(code, 20, output)
        self.assertIn("DISABLED_NOT_MIGRATED", output)
        self.assertEqual(self.ledger().count_outbox()["pending"], 1)

        code = self.invoke(
            "migration-audit", "--before", str(before), "--apply", "--plan", "cutover"
        )
        self.assertEqual(code, 20)
        self.assertIsNotNone(self.ledger().get_plan("cutover"))

        self.assertEqual(
            self.invoke("migration-ack", "--plan", "cutover", "--legacy", "old", "--note", "폐기 확정"),
            0,
        )
        code, output = self.invoke_capture("migration-audit", "--before", str(before), "--plan", "cutover")
        self.assertEqual(code, 0, output)
        self.assertIn("verdict OK", output)

    def test_audit_registered_never_ran(self) -> None:
        self.invoke("register", "--id", "blog", "--interval", "24h")
        before = self.write_before([{"id": "blog", "enabled": True}])
        code, output = self.invoke_capture("migration-audit", "--before", str(before))
        self.assertEqual(code, 20)
        self.assertIn("REGISTERED_NEVER_RAN", output)

    def test_audit_invalid_before(self) -> None:
        path = self.dir / "bad.json"
        path.write_text("{nope", encoding="utf-8")
        self.assertEqual(self.invoke("migration-audit", "--before", str(path)), 2)

    def test_migration_verify(self) -> None:
        before = self.write_before([{"id": "old", "enabled": True}])
        self.invoke("register", "--id", "new", "--interval", "60")
        self.invoke("migration-audit", "--before", str(before), "--apply", "--plan", "p")
        code = self.invoke(
            "migration-verify", "--plan", "p", "--legacy", "old", "--new-job", "new",
            "--expected-first-run", "2026-12-05T00:30:00+09:00",
            "--verified-by", "junhyeok", "--mark-verified",
        )
        self.assertEqual(code, 0)
        item = self.ledger().get_item(self.ledger().get_plan("p")["plan_id"], "old")
        self.assertEqual(item["new_job_id"], "new")
        self.assertEqual(item["verified_by"], "junhyeok")
        self.assertIsNotNone(item["verified_at"])

    def test_migration_verify_unknown_plan(self) -> None:
        self.assertEqual(
            self.invoke("migration-verify", "--plan", "nope", "--legacy", "old", "--verified-by", "x"),
            2,
        )


class BoardAndOutboxTests(CliCase):
    def test_board_json_and_file(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.invoke("wrap", "job-a", "--", sys.executable, "-c", "print('ok')")
        out = self.dir / "reports" / "board.json"
        self.assertEqual(self.invoke("board", "--format", "json", "--out", str(out)), 0)
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "cron-guard/board/v1")
        self.assertEqual(data["jobs"][0]["job_id"], "job-a")

    def test_board_markdown_stdout(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        code, output = self.invoke_capture("board")
        self.assertEqual(code, 0)
        self.assertIn("# cron-guard 현황판", output)
        self.assertIn("job-a", output)

    def test_outbox_list(self) -> None:
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.invoke("wrap", "job-a", "--", sys.executable, "-c", "import sys; sys.exit(2)")
        code, output = self.invoke_capture("outbox", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("run.failed", output)

    def test_flush_outbox_requires_url(self) -> None:
        self.assertEqual(self.invoke("flush-outbox"), 2)
        self.invoke("register", "--id", "job-a", "--interval", "60")
        self.invoke("wrap", "job-a", "--", sys.executable, "-c", "import sys; sys.exit(1)")
        code, output = self.invoke_capture("flush-outbox", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("dry-run", output)
        self.assertIn("run.failed", output)


class ConfigCliTests(CliCase):
    def test_bad_config(self) -> None:
        path = self.dir / "bad.json"
        path.write_text('{"unknown_key": 1}', encoding="utf-8")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(["--config", str(path), "--db", self.db, "check"])
        self.assertEqual(code, 2)

    def test_missing_config(self) -> None:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(["--config", str(self.dir / "nope.json"), "--db", self.db, "check"])
        self.assertEqual(code, 2)

    def test_config_db_relative_to_config(self) -> None:
        config_dir = self.dir / "cfg"
        config_dir.mkdir()
        (config_dir / "cron-guard.json").write_text(
            json.dumps({"db_path": "data/x.db", "default_grace_sec": 42}), encoding="utf-8"
        )
        with redirect_stdout(io.StringIO()):
            code = main(["--config", str(config_dir / "cron-guard.json"), "init"])
        self.assertEqual(code, 0)
        self.assertTrue((config_dir / "data" / "x.db").exists())


if __name__ == "__main__":
    unittest.main()
