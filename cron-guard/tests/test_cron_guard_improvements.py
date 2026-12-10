"""cron-guard 개선 회귀 테스트.

- ``* * * * *`` 처럼 자주 도는 cron이 잘린 표본 때문에 거짓 경고를 내지 않는다.
- ``wrap --now``(재현 시계)에서 finished_at/last_success_at이 같은 시간축에 남는다.
- webhook 4xx(408/429 제외)는 재시도 대기줄이 아니라 즉시 dead로 닫힌다.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import sys
import tempfile
import unittest

from cron_guard.cronexpr import gaps_seconds, interval_warning
from cron_guard.ledger import Ledger
from cron_guard.migration import evaluate_job
from cron_guard.outbox import HttpSender, SendResult, flush
from cron_guard.runner import run_wrapped
from cron_guard.timeutil import iso, parse_ts

T0 = "2026-12-04T01:00:00+00:00"


class CronExpressionTests(unittest.TestCase):
    def test_every_minute_schedule_has_no_false_gap_warning(self) -> None:
        gaps = gaps_seconds("* * * * *")
        self.assertTrue(gaps)
        self.assertEqual(max(gaps), 60)
        self.assertIsNone(interval_warning("* * * * *", 60))

    def test_frequent_step_schedule_has_no_false_gap_warning(self) -> None:
        self.assertIsNone(interval_warning("*/5 * * * *", 300))

    def test_genuine_mismatch_still_warns(self) -> None:
        message = interval_warning("0 9 * * *", 1800)
        self.assertIsNotNone(message)
        self.assertIn("86400", message or "")

    def test_weekly_schedule_gap_is_one_week(self) -> None:
        gaps = gaps_seconds("30 3 * * mon")
        self.assertTrue(gaps)
        for gap in gaps:
            self.assertEqual(gap, 7 * 24 * 3600)


class WrapClockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "cg.db")
        self.ledger.register_job("job-a", expected_interval_sec=60, now=T0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_finished_at_follows_injected_clock(self) -> None:
        outcome = run_wrapped(
            self.ledger,
            "job-a",
            [sys.executable, "-c", "print('ok')"],
            now=parse_ts(T0),
        )
        run = self.ledger.get_run(outcome.run_id)
        started = parse_ts(run["started_at"])
        finished = parse_ts(run["finished_at"])
        assert started is not None and finished is not None
        self.assertEqual(started, parse_ts(T0))
        self.assertLess(abs((finished - started).total_seconds() * 1000 - outcome.duration_ms), 1000)
        job = self.ledger.get_job("job-a")
        self.assertEqual(parse_ts(job["last_success_at"]), finished)

    def test_check_after_injected_run_is_not_stale(self) -> None:
        run_wrapped(
            self.ledger,
            "job-a",
            [sys.executable, "-c", "print('ok')"],
            now=parse_ts(T0),
        )
        job = self.ledger.get_job("job-a")
        health = evaluate_job(job, now=parse_ts(T0) + timedelta(seconds=30))
        self.assertEqual(health.state, "OK")


class OutboxPermanentFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "cg.db")
        self.ledger.enqueue_outbox("check.alert", {"event": "x"}, now=T0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_permanent_failure_marks_dead_on_first_attempt(self) -> None:
        result = flush(
            self.ledger,
            url="https://hooks.example.com/x",
            now=parse_ts(T0),
            sender=type(
                "Sender",
                (),
                {"send": lambda self, envelope: SendResult(False, 403, "HTTP 403 forbidden", permanent=True)},
            )(),
        )
        self.assertEqual(result.dead, 1)
        self.assertEqual(result.failed, 0)
        row = self.ledger.list_outbox()[0]
        self.assertEqual(row["status"], "dead")
        self.assertEqual(row["attempts"], 1)

    def test_transient_failure_stays_retryable(self) -> None:
        result = flush(
            self.ledger,
            url="https://hooks.example.com/x",
            now=parse_ts(T0),
            sender=type(
                "Sender",
                (),
                {"send": lambda self, envelope: SendResult(False, 503, "HTTP 503 unavailable")},
            )(),
        )
        self.assertEqual(result.failed, 1)
        row = self.ledger.list_outbox()[0]
        self.assertEqual(row["status"], "failed")
        self.assertGreater(row["next_attempt_at"], T0)

    def test_http_429_stays_retryable(self) -> None:
        self.assertFalse(400 <= 429 < 500 and 429 not in (408, 429))  # 문서화용
        # HttpSender가 실제로 429를 영구 실패로 분류하지 않는지 확인한다.
        import urllib.error

        sender = HttpSender("https://hooks.example.com/x")
        error = urllib.error.HTTPError("https://hooks.example.com/x", 429, "Too Many Requests", {}, None)  # type: ignore[arg-type]
        try:
            import unittest.mock as mock

            with mock.patch("urllib.request.urlopen", side_effect=error):
                outcome = sender.send({"topic": "t"})
        finally:
            pass
        self.assertFalse(outcome.permanent)


if __name__ == "__main__":
    unittest.main()
