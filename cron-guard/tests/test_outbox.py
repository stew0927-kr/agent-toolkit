"""outbox.py 테스트 — dry-run, webhook 발송, 백오프, dead, 로컬 서버만 사용."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cron_guard.errors import ConfigError
from cron_guard.ledger import Ledger
from cron_guard.outbox import HttpSender, flush, format_flush
from cron_guard.timeutil import iso, parse_ts, utcnow

T0 = parse_ts("2026-12-04T01:00:00+00:00")
BASE = T0


def at(seconds: float = 0) -> str:
    assert BASE is not None
    return iso(BASE + timedelta(seconds=seconds))


class _Handler(BaseHTTPRequestHandler):
    status = 200
    received: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server 계약
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).received.append({"path": self.path, "body": json.loads(body)})
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args) -> None:  # 테스트 출력 조용히
        return


class OutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger = Ledger(Path(self._tmp.name) / "state.db")
        _Handler.status = 200
        _Handler.received = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"

    def enqueue(self, **kwargs):
        return self.ledger.enqueue_outbox(
            kwargs.pop("topic", "check.alert"),
            kwargs.pop("payload", {"event": "STALE_OR_SILENT", "detail": "2h 늦음"}),
            now=kwargs.pop("now", at(0)),
            **kwargs,
        )

    def test_dry_run_does_not_change_state(self) -> None:
        self.enqueue()
        result = flush(self.ledger, dry_run=True, now=T0)
        self.assertTrue(result.dry_run)
        self.assertEqual(result.due, 1)
        self.assertEqual(self.ledger.get_outbox(1)["status"], "pending")
        text = format_flush(result)
        self.assertIn("dry-run", text)
        self.assertIn("2h 늦음", text)

    def test_dry_run_ignores_not_due(self) -> None:
        self.enqueue(next_attempt_at=at(600))
        result = flush(self.ledger, dry_run=True, now=T0)
        self.assertEqual(result.due, 0)

    def test_flush_success(self) -> None:
        self.enqueue()
        result = flush(self.ledger, url=self.url, now=T0)
        self.assertEqual((result.due, result.sent, result.failed), (1, 1, 0))
        row = self.ledger.get_outbox(1)
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["http_status"], 200)
        self.assertEqual(len(_Handler.received), 1)
        envelope = _Handler.received[0]["body"]
        self.assertEqual(envelope["topic"], "check.alert")
        self.assertEqual(envelope["payload"]["event"], "STALE_OR_SILENT")

    def test_flush_failure_schedules_backoff(self) -> None:
        _Handler.status = 500
        self.enqueue()
        result = flush(self.ledger, url=self.url, now=T0)
        self.assertEqual((result.sent, result.failed), (0, 1))
        row = self.ledger.get_outbox(1)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["next_attempt_at"], at(30))
        self.assertIn("HTTP 500", row["last_error"])

        again = flush(self.ledger, url=self.url, now=parse_ts(at(10)))
        self.assertEqual(again.due, 0)

    def test_flush_retry_succeeds_after_backoff(self) -> None:
        _Handler.status = 500
        self.enqueue()
        flush(self.ledger, url=self.url, now=T0)
        _Handler.status = 200
        result = flush(self.ledger, url=self.url, now=parse_ts(at(31)))
        self.assertEqual(result.sent, 1)
        self.assertEqual(self.ledger.get_outbox(1)["status"], "sent")
        self.assertEqual(self.ledger.get_outbox(1)["attempts"], 2)

    def test_max_attempts_marks_dead(self) -> None:
        _Handler.status = 500
        self.enqueue()
        result = flush(self.ledger, url=self.url, now=T0, max_attempts=1)
        self.assertEqual(result.dead, 1)
        self.assertEqual(self.ledger.get_outbox(1)["status"], "dead")
        self.assertEqual(flush(self.ledger, url=self.url, now=parse_ts(at(1000))).due, 0)

    def test_requires_url_when_not_dry_run(self) -> None:
        self.enqueue()
        with self.assertRaises(ConfigError):
            flush(self.ledger, now=T0)

    def test_invalid_url(self) -> None:
        with self.assertRaises(ConfigError):
            HttpSender("ftp://example.com/hook")

    def test_limit(self) -> None:
        for index in range(3):
            self.enqueue(payload={"event": "X", "n": index}, now=at(index))
        result = flush(self.ledger, url=self.url, now=parse_ts(at(5)), limit=2)
        self.assertEqual(result.due, 2)
        self.assertEqual(self.ledger.count_outbox()["pending"], 1)

    def test_send_failure_is_recorded_not_raised(self) -> None:
        sender = HttpSender("http://127.0.0.1:1/hook", timeout_sec=0.5)
        self.enqueue()
        result = flush(self.ledger, sender=sender, now=T0)
        self.assertEqual(result.due, 1)
        self.assertEqual(result.failed, 1)
        self.assertIn("URLError", self.ledger.get_outbox(1)["last_error"])

    def test_format_flush_normal(self) -> None:
        self.enqueue()
        result = flush(self.ledger, url=self.url, now=T0)
        text = format_flush(result)
        self.assertIn("성공 1", text)


if __name__ == "__main__":
    unittest.main()
