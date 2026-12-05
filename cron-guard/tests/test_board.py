"""board.py 테스트 — Markdown/JSON 계약, 빈 원장, 상태 표시."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cron_guard.board import build_board, render_json, render_markdown
from cron_guard.ledger import Ledger
from cron_guard.timeutil import iso, parse_ts

T0 = "2026-12-04T01:00:00+00:00"
NOW = parse_ts("2026-12-04T03:00:00+00:00")


class BoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.ledger = Ledger(self.dir / "state.db")

    def test_empty_board(self) -> None:
        board = build_board(self.ledger, now=NOW)
        self.assertEqual(board["schema"], "cron-guard/board/v1")
        self.assertEqual(board["counts"]["jobs"], 0)
        self.assertEqual(board["jobs"], [])
        markdown = render_markdown(board)
        self.assertIn("cron-guard 현황판", markdown)
        self.assertIn("등록된 작업 없음", markdown)
        json.loads(render_json(board))

    def test_jobs_and_states(self) -> None:
        self.ledger.register_job("ok-job", expected_interval_sec=3600, now=T0)
        self.ledger.record_run(
            "ok-job", exit_code=0, started_at="2026-12-04T02:00:00+00:00",
            finished_at="2026-12-04T02:00:10+00:00",
        )
        self.ledger.register_job("never-job", expected_interval_sec=3600, now=T0)
        self.ledger.register_job("off-job", expected_interval_sec=3600, enabled=False, now=T0)

        board = build_board(self.ledger, now=NOW)
        states = {job["job_id"]: job["state"] for job in board["jobs"]}
        self.assertEqual(states["ok-job"], "OK")
        self.assertEqual(states["never-job"], "REGISTERED_NEVER_RAN")
        self.assertEqual(states["off-job"], "DISABLED")
        self.assertEqual(board["counts"]["enabled"], 2)
        self.assertEqual(board["counts"]["disabled"], 1)
        self.assertEqual(board["overall"], "critical")

        markdown = render_markdown(board)
        for job_id in ("ok-job", "never-job", "off-job"):
            self.assertIn(job_id, markdown)
        self.assertIn("REGISTERED_NEVER_RAN", markdown)

    def test_stale_job_and_next_due(self) -> None:
        self.ledger.register_job("slow", expected_interval_sec=60, grace_sec=0, now=T0)
        self.ledger.record_run(
            "slow", exit_code=0, started_at="2026-12-04T01:00:00+00:00",
            finished_at="2026-12-04T01:00:01+00:00",
        )
        board = build_board(self.ledger, now=NOW)
        job = board["jobs"][0]
        self.assertEqual(job["state"], "STALE_OR_SILENT")
        self.assertEqual(job["next_due_at"], "2026-12-04T01:01:01+00:00")

    def test_migration_gaps_from_plan(self) -> None:
        before = {
            "source": "legacy",
            "jobs": [
                {"id": "old", "enabled": False},
                {"id": "still-on", "enabled": True},
            ],
        }
        self.ledger.upsert_plan(
            "cutover", before_json=json.dumps(before), before_sha256="x", now=T0
        )
        board = build_board(self.ledger, now=NOW)
        self.assertIsNotNone(board["migration"])
        codes = {gap["code"] for gap in board["migration"]["gaps"]}
        self.assertEqual(codes, {"DISABLED_NOT_MIGRATED", "MISSING_ACTIVE_LEGACY"})
        self.assertEqual(board["migration"]["plan"], "cutover")
        markdown = render_markdown(board)
        self.assertIn("이관 대조", markdown)
        self.assertIn("DISABLED_NOT_MIGRATED", markdown)

    def test_migration_broken_plan_reports_error_without_crash(self) -> None:
        self.ledger.upsert_plan("broken", before_json="{oops", before_sha256="x", now=T0)
        board = build_board(self.ledger, now=NOW)
        self.assertIsNone(board["migration"])
        self.assertIn("JSON", board["migration_error"] or "")
        markdown = render_markdown(board)
        self.assertIn("대조할 수 없습니다", markdown)

    def test_outbox_and_recent_runs(self) -> None:
        self.ledger.register_job("job-a", expected_interval_sec=3600, now=T0)
        self.ledger.record_run(
            "job-a", exit_code=0, started_at="2026-12-04T02:50:00+00:00",
            finished_at="2026-12-04T02:50:01+00:00", summary="ok",
        )
        self.ledger.enqueue_outbox("check.alert", {"event": "X"}, now=T0)
        board = build_board(self.ledger, now=NOW)
        self.assertEqual(board["outbox"]["counts"]["pending"], 1)
        self.assertEqual(board["outbox"]["oldest_pending_age_sec"], 7200.0)
        self.assertEqual(len(board["recent_runs"]), 1)
        markdown = render_markdown(board)
        self.assertIn("아웃박스", markdown)
        self.assertIn("최근 실행", markdown)
        self.assertIn("2h 전", markdown)  # 오래된 대기 2시간

    def test_json_roundtrip(self) -> None:
        self.ledger.register_job("job-a", expected_interval_sec=60, now=T0)
        board = build_board(self.ledger, now=NOW)
        text = render_json(board)
        loaded = json.loads(text)
        self.assertEqual(loaded["schema"], "cron-guard/board/v1")
        self.assertEqual(loaded["jobs"][0]["job_id"], "job-a")
        self.assertIn("outbox", loaded)
        self.assertIn("recent_runs", loaded)


if __name__ == "__main__":
    unittest.main()
