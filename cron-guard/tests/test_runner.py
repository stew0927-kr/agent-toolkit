"""runner.py 테스트 — 성공/실패/타임아웃/절단/산출물/아웃박스."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from cron_guard.errors import ConfigError, NotFoundError, StateError
from cron_guard.ledger import Ledger
from cron_guard.runner import (
    EXIT_NOT_FOUND,
    EXIT_TIMEOUT,
    collect_artifacts,
    run_wrapped,
)
from cron_guard.timeutil import parse_ts

T0 = "2026-12-04T01:00:00+00:00"


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.ledger = Ledger(self.dir / "state.db")
        self.ledger.register_job(
            "job-a", expected_interval_sec=3600, done_line="이 줄이면 끝", now=T0
        )

    def test_success_records_output_and_stats(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py(
                "import sys; print('hello'); print('이 줄이면 끝'); "
                "print('oops', file=sys.stderr)"
            ),
            now=parse_ts(T0),
        )
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.status, "success")
        self.assertIn("hello", outcome.stdout_tail)
        self.assertIn("oops", outcome.stderr_tail)
        # The expected done line is recorded only because the command printed it.
        self.assertEqual(outcome.done_line, "이 줄이면 끝")

    def test_done_line_absent_from_output_is_not_recorded(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py("print('nothing to see')"),
            now=parse_ts(T0),
        )
        self.assertEqual(outcome.exit_code, 0)
        self.assertIsNone(outcome.done_line)
        self.assertIn("done_line missing", outcome.summary)
        self.assertIsNone(self.ledger.get_run(outcome.run_id)["done_line"])
        run = self.ledger.get_run(outcome.run_id)
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["stdout_sha256"] is not None, True)
        job = self.ledger.get_job("job-a")
        self.assertIsNotNone(job["last_success_at"])
        self.assertEqual(job["first_run_at"], T0)

    def test_failure_marks_failed_and_enqueues(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py("import sys; print('bad', file=sys.stderr); sys.exit(3)"),
            now=parse_ts(T0),
        )
        self.assertEqual(outcome.exit_code, 3)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(self.ledger.get_job("job-a")["consecutive_failures"], 1)
        self.assertEqual(self.ledger.count_outbox()["pending"], 1)
        payload = json.loads(self.ledger.list_outbox()[0]["payload"])
        self.assertEqual(payload["event"], "run.failed")
        self.assertEqual(payload["exit_code"], 3)
        self.assertIn("bad", payload["stderr_tail"])

    def test_failure_outbox_dedupes_within_hour(self) -> None:
        for offset in (0, 5):
            run_wrapped(
                self.ledger,
                "job-a",
                py("import sys; sys.exit(1)"),
                now=parse_ts(f"2026-12-04T01:{offset:02d}:00+00:00"),
            )
        self.assertEqual(self.ledger.count_outbox()["pending"], 1)
        self.assertEqual(self.ledger.get_job("job-a")["consecutive_failures"], 2)

    def test_timeout(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py("import time; print('start', flush=True); time.sleep(10)"),
            timeout=0.5,
            now=parse_ts(T0),
        )
        self.assertEqual(outcome.exit_code, EXIT_TIMEOUT)
        self.assertEqual(outcome.status, "error")
        self.assertIn("timeout", outcome.error or "")
        self.assertIn("start", outcome.stdout_tail)
        self.assertEqual(self.ledger.count_outbox()["pending"], 1)

    def test_output_truncation_keeps_total_bytes(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            # 바이트 계약을 보는 테스트다. 텍스트 print는 Windows에서 줄바꿈이 CRLF 2바이트가 된다.
            py("import sys; sys.stdout.buffer.write(b'A' * 5000 + b'\\n')"),
            stdout_tail_bytes=100,
            now=parse_ts(T0),
        )
        self.assertEqual(outcome.stdout_bytes, 5001)
        self.assertLessEqual(len(outcome.stdout_tail.encode("utf-8")), 100)

    def test_artifacts_found_and_missing(self) -> None:
        (self.dir / "out1.txt").write_text("one", encoding="utf-8")
        (self.dir / "out2.txt").write_text("two", encoding="utf-8")
        outcomes = run_wrapped(
            self.ledger,
            "job-a",
            py("pass"),
            cwd=str(self.dir),
            artifact_patterns=["*.txt", "none/*.csv"],
            now=parse_ts(T0),
        )
        found = [a for a in outcomes.artifacts if "sha256" in a]
        missing = [a for a in outcomes.artifacts if a.get("missing")]
        self.assertEqual(len(found), 2)
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["pattern"], "none/*.csv")

    def test_recursive_artifact_glob(self) -> None:
        nested = self.dir / "nested" / "deep"
        nested.mkdir(parents=True)
        (nested / "result.json").write_text("{}", encoding="utf-8")
        artifacts = collect_artifacts(["**/*.json"], base_dir=str(self.dir))
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]["path"], "nested/deep/result.json")

    def test_missing_command(self) -> None:
        outcome = run_wrapped(
            self.ledger, "job-a", ["cron-guard-binary-that-does-not-exist"], now=parse_ts(T0)
        )
        self.assertEqual(outcome.exit_code, EXIT_NOT_FOUND)
        self.assertEqual(outcome.status, "error")
        self.assertIn("명령 없음", outcome.error or "")

    def test_shell_mode(self) -> None:
        outcome = run_wrapped(
            self.ledger, "job-a", "echo hello-from-shell", shell=True, now=parse_ts(T0)
        )
        self.assertEqual(outcome.exit_code, 0)
        self.assertIn("hello-from-shell", outcome.stdout_tail)

    def test_registered_command_used_when_argv_missing(self) -> None:
        self.ledger.register_job(
            "job-b",
            command=f'"{sys.executable}" -c "print(123)"',
            expected_interval_sec=60,
            now=T0,
        )
        outcome = run_wrapped(self.ledger, "job-b", now=parse_ts(T0))
        self.assertEqual(outcome.exit_code, 0)
        self.assertIn("123", outcome.stdout_tail)

    def test_no_command_is_config_error(self) -> None:
        with self.assertRaises(ConfigError):
            run_wrapped(self.ledger, "job-a")

    def test_disabled_job_rejected(self) -> None:
        self.ledger.register_job("job-off", expected_interval_sec=60, enabled=False, now=T0)
        with self.assertRaises(StateError):
            run_wrapped(self.ledger, "job-off", py("pass"))

    def test_unknown_job(self) -> None:
        with self.assertRaises(NotFoundError):
            run_wrapped(self.ledger, "ghost", py("pass"))

    def test_invalid_timeout(self) -> None:
        with self.assertRaises(ConfigError):
            run_wrapped(self.ledger, "job-a", py("pass"), timeout=0)

    def test_measured_duration_preserved(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            py("import time; time.sleep(0.08)"),
            now=parse_ts(T0),
        )
        self.assertGreaterEqual(outcome.duration_ms, 60)
        self.assertEqual(self.ledger.get_run(outcome.run_id)["duration_ms"], outcome.duration_ms)

    def test_trigger_recorded(self) -> None:
        outcome = run_wrapped(self.ledger, "job-a", py("pass"), trigger="test", now=parse_ts(T0))
        self.assertEqual(self.ledger.get_run(outcome.run_id)["trigger"], "test")


if __name__ == "__main__":
    unittest.main()
