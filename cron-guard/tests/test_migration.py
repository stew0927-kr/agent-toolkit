"""migration.py 테스트 — 갭 4종, 경계값, 이관 플랜 매칭, 아웃박스 적재."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from cron_guard.errors import ConfigError, NotFoundError
from cron_guard.ledger import Ledger
from cron_guard.migration import (
    EXIT_CRITICAL,
    EXIT_OK,
    Issue,
    Policy,
    audit,
    check_jobs,
    enqueue_issues,
    evaluate_job,
    load_before,
    parse_before,
    summarize,
)
from cron_guard.timeutil import iso, parse_ts

T0 = "2026-12-04T00:00:00+00:00"
BASE = parse_ts(T0)


def at(seconds: float = 0) -> str:
    assert BASE is not None
    return iso(BASE + timedelta(seconds=seconds))


def seconds_at(minutes: float) -> str:
    return at(minutes * 60)


BEFORE_A = {
    "source": "legacy-vps",
    "captured_at": "2026-12-03T23:40:00+09:00",
    "jobs": [
        {"id": "old-publish", "name": "블로그 발행", "schedule": "30 0 * * *", "enabled": False},
        {"id": "hourly-report", "name": "리포트", "schedule": "5 * * * *", "enabled": True},
        {"id": "blog-nightly", "name": "야간 블로그", "enabled": True},
        {"id": "old-backup", "name": "백업", "enabled": False},
    ],
}


class BeforeParseTests(unittest.TestCase):
    def test_parse_dict_and_list(self) -> None:
        snapshot = parse_before(json.dumps(BEFORE_A))
        self.assertEqual(len(snapshot.jobs), 4)
        self.assertEqual(snapshot.source, "legacy-vps")
        self.assertFalse(snapshot.jobs[0].enabled)
        self.assertEqual(snapshot.jobs[0].schedule, "30 0 * * *")

        as_list = parse_before(json.dumps(BEFORE_A["jobs"]))
        self.assertEqual(len(as_list.jobs), 4)
        self.assertIsNone(as_list.source)

    def test_enabled_accepts_strings_and_ints(self) -> None:
        snapshot = parse_before(
            json.dumps([{"id": "a", "enabled": "false"}, {"id": "b", "enabled": 0}, {"id": "c"}])
        )
        self.assertEqual([job.enabled for job in snapshot.jobs], [False, False, True])

    def test_errors(self) -> None:
        with self.assertRaises(ConfigError):
            parse_before("{not json")
        with self.assertRaises(ConfigError):
            parse_before(json.dumps({"jobs": []}))
        with self.assertRaises(ConfigError):
            parse_before(json.dumps([{"name": "no-id"}]))
        with self.assertRaises(ConfigError):
            parse_before(json.dumps([{"id": "a"}, {"id": "a"}]))
        with self.assertRaises(ConfigError):
            parse_before(json.dumps([{"id": "a", "enabled": "maybe"}]))
        with self.assertRaises(ConfigError):
            parse_before(json.dumps([{"id": "a", "last_success_at": "어제"}]))
        with self.assertRaises(ConfigError):
            parse_before("42")

    def test_load_before_missing_file(self) -> None:
        with self.assertRaises(ConfigError):
            load_before("/nonexistent/before.json")

    def test_sha_is_stable_for_key_order(self) -> None:
        one = parse_before(json.dumps({"jobs": [{"id": "a", "enabled": True}]}))
        two = parse_before(json.dumps({"jobs": [{"enabled": True, "id": "a"}]}))
        self.assertEqual(one.sha256, two.sha256)


class EvaluateJobTests(unittest.TestCase):
    def make_job(self, **overrides):
        job = {
            "job_id": "job-a",
            "enabled": 1,
            "expected_interval_sec": 3600,
            "grace_sec": 300,
            "first_run_at": at(0),
            "last_success_at": at(0),
            "last_run_at": at(0),
            "consecutive_failures": 0,
        }
        job.update(overrides)
        return job

    def test_disabled_is_ignored(self) -> None:
        health = evaluate_job(self.make_job(enabled=0), now=parse_ts(at(10_000)))
        self.assertEqual(health.state, "DISABLED")
        self.assertEqual(health.severity, "ok")
        self.assertEqual(health.issues, [])

    def test_never_ran(self) -> None:
        health = evaluate_job(self.make_job(first_run_at=None, last_success_at=None))
        self.assertEqual(health.state, "REGISTERED_NEVER_RAN")
        self.assertEqual(health.severity, "critical")

    def test_expected_first_run_in_future_is_info(self) -> None:
        health = evaluate_job(
            self.make_job(first_run_at=None, last_success_at=None),
            now=parse_ts(T0),
            expected_first_run_at=at(3600),
        )
        self.assertEqual(health.state, "FIRST_RUN_PENDING")
        self.assertEqual(health.severity, "info")

    def test_expected_first_run_passed_is_critical(self) -> None:
        health = evaluate_job(
            self.make_job(first_run_at=None, last_success_at=None),
            now=parse_ts(T0),
            expected_first_run_at=at(-60),
        )
        self.assertEqual(health.state, "REGISTERED_NEVER_RAN")
        self.assertEqual(health.severity, "critical")

    def test_on_deadline_is_ok(self) -> None:
        health = evaluate_job(self.make_job(), now=parse_ts(at(3900)))
        self.assertEqual(health.state, "OK")

    def test_one_second_past_deadline_is_warn(self) -> None:
        health = evaluate_job(self.make_job(), now=parse_ts(at(3901)))
        self.assertEqual(health.state, "STALE_OR_SILENT")
        self.assertEqual(health.severity, "warn")
        self.assertAlmostEqual(health.silence_sec, 3901, delta=1)

    def test_three_times_deadline_is_critical(self) -> None:
        health = evaluate_job(self.make_job(), now=parse_ts(at(3900 * 3)))
        self.assertEqual(health.severity, "critical")
        self.assertEqual(health.issues[0].code, "STALE_OR_SILENT")

    def test_never_succeeded_past_deadline_is_critical(self) -> None:
        health = evaluate_job(
            self.make_job(first_run_at=at(0), last_success_at=None),
            now=parse_ts(at(4000)),
        )
        self.assertEqual(health.state, "STALE_OR_SILENT")
        self.assertEqual(health.severity, "critical")
        self.assertIn("성공 0회", health.issues[0].detail)

    def test_failures_thresholds(self) -> None:
        warn = evaluate_job(
            self.make_job(consecutive_failures=3, last_success_at=at(3500)), now=parse_ts(at(3600))
        )
        self.assertEqual(warn.state, "CONSECUTIVE_FAILURES")
        self.assertEqual(warn.severity, "warn")

        critical = evaluate_job(
            self.make_job(consecutive_failures=5, last_success_at=at(3500)), now=parse_ts(at(3600))
        )
        self.assertEqual(critical.severity, "critical")

        none = evaluate_job(
            self.make_job(consecutive_failures=2, last_success_at=at(3500)), now=parse_ts(at(3600))
        )
        self.assertEqual(none.state, "OK")

    def test_policy_override(self) -> None:
        policy = Policy(failure_threshold=1, critical_failure_threshold=1)
        health = evaluate_job(
            self.make_job(consecutive_failures=1, last_success_at=at(3500)),
            now=parse_ts(at(3600)),
            policy=policy,
        )
        self.assertEqual(health.severity, "critical")

    def test_run_stuck(self) -> None:
        health = evaluate_job(
            self.make_job(), now=parse_ts(at(5000)), running_since=at(0)
        )
        # running past the deadline means the job is not producing results.
        self.assertEqual(health.severity, "critical")
        self.assertIn("RUN_STUCK", [issue.code for issue in health.issues])


class AuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "state.db"
        self.ledger = Ledger(self.path)
        self.snapshot = parse_before(json.dumps(BEFORE_A))

    def codes(self, result) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for issue in result.issues:
            target = issue.job_id or issue.data.get("legacy_id")
            grouped.setdefault(issue.code, []).append(target)
        return grouped

    def test_disabled_not_migrated(self) -> None:
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        self.assertIn("old-publish", self.codes(result)["DISABLED_NOT_MIGRATED"])
        self.assertEqual(result.exit_code, EXIT_CRITICAL)
        self.assertIn("DISABLED_NOT_MIGRATED", result.as_dict()["counts"])

    def test_missing_active_legacy(self) -> None:
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        self.assertIn("hourly-report", self.codes(result)["MISSING_ACTIVE_LEGACY"])

    def test_registered_never_ran(self) -> None:
        self.ledger.register_job("blog-nightly", expected_interval_sec=86400, now=T0)
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        self.assertEqual(self.codes(result)["REGISTERED_NEVER_RAN"], ["blog-nightly"])

    def test_stale_and_failures_propagate(self) -> None:
        snapshot = parse_before(json.dumps({"jobs": [{"id": "blog-nightly", "enabled": True}]}))
        self.ledger.register_job("blog-nightly", expected_interval_sec=3600, grace_sec=300, now=T0)
        self.ledger.record_run("blog-nightly", exit_code=0, started_at=at(0), finished_at=at(60))
        for index in range(3):
            self.ledger.record_run(
                "blog-nightly",
                exit_code=1,
                started_at=at(100 + index),
                finished_at=at(110 + index),
            )
        now = parse_ts(at(60 + 4000))
        result = audit(self.ledger, snapshot, now=now)
        self.assertEqual(self.codes(result)["STALE_OR_SILENT"], ["blog-nightly"])
        self.assertEqual(self.codes(result)["CONSECUTIVE_FAILURES"], ["blog-nightly"])
        self.assertEqual(result.severity, "warn")
        self.assertEqual(result.exit_code, 10)

    def test_retired_item_is_excluded(self) -> None:
        plan_id = self.ledger.upsert_plan(
            "cutover", before_json=self.snapshot.raw_json, before_sha256=self.snapshot.sha256, now=T0
        )
        self.ledger.sync_items(plan_id, [job.as_dict() for job in self.snapshot.jobs], now=T0)
        self.ledger.set_item(plan_id, "old-backup", retired=1, note="폐기 확정", now=T0)
        result = audit(
            self.ledger, self.snapshot, plan_name="cutover", now=parse_ts(T0)
        )
        self.assertEqual(result.retired, ["old-backup"])
        self.assertNotIn("old-backup", self.codes(result).get("DISABLED_NOT_MIGRATED", []))

    def test_plan_item_mapping_beats_same_id(self) -> None:
        plan_id = self.ledger.upsert_plan(
            "cutover", before_json=self.snapshot.raw_json, before_sha256=self.snapshot.sha256, now=T0
        )
        self.ledger.sync_items(plan_id, [job.as_dict() for job in self.snapshot.jobs], now=T0)
        self.ledger.register_job("new-blog", expected_interval_sec=86400, now=T0)
        self.ledger.set_item(
            plan_id,
            "blog-nightly",
            new_job_id="new-blog",
            expected_first_run_at=at(86400),
            now=T0,
        )
        result = audit(self.ledger, self.snapshot, plan_name="cutover", now=parse_ts(T0))
        item = next(i for i in result.items if i["legacy_id"] == "blog-nightly")
        self.assertEqual(item["new_job_id"], "new-blog")
        self.assertEqual(item["match"], "plan-item")
        self.assertEqual(item["status"], "pending-first-run")
        self.assertNotIn("REGISTERED_NEVER_RAN", self.codes(result))

    def test_migrated_from_matching(self) -> None:
        self.ledger.register_job(
            "blog-new", expected_interval_sec=86400, migrated_from="blog-nightly", now=T0
        )
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        item = next(i for i in result.items if i["legacy_id"] == "blog-nightly")
        self.assertEqual(item["match"], "migrated-from")
        self.assertEqual(item["new_job_id"], "blog-new")

    def test_new_job_disabled_is_gap(self) -> None:
        self.ledger.register_job(
            "blog-nightly", expected_interval_sec=86400, enabled=False, now=T0
        )
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        self.assertEqual(self.codes(result)["NEW_JOB_DISABLED"], ["blog-nightly"])

    def test_legacy_and_new_both_disabled_is_quiet(self) -> None:
        self.ledger.register_job(
            "old-publish", expected_interval_sec=86400, enabled=False, now=T0
        )
        result = audit(self.ledger, self.snapshot, now=parse_ts(T0))
        self.assertNotIn("old-publish", self.codes(result).get("DISABLED_NOT_MIGRATED", []))

    def test_two_legacy_mapping_to_same_job_reports_issue_once(self) -> None:
        snapshot = parse_before(
            json.dumps(
                {
                    "jobs": [
                        {"id": "old-publish", "enabled": True},
                        {"id": "blog-nightly", "enabled": True},
                    ]
                }
            )
        )
        plan_id = self.ledger.upsert_plan(
            "p", before_json=snapshot.raw_json, before_sha256=snapshot.sha256, now=T0
        )
        self.ledger.sync_items(plan_id, [j.as_dict() for j in snapshot.jobs], now=T0)
        self.ledger.register_job("blog-nightly", expected_interval_sec=60, grace_sec=0, now=T0)
        self.ledger.record_run("blog-nightly", exit_code=0, started_at=at(0), finished_at=at(1))
        self.ledger.set_item(plan_id, "old-publish", new_job_id="blog-nightly", now=T0)

        result = audit(self.ledger, snapshot, plan_name="p", now=parse_ts(at(600)))
        stale = [issue for issue in result.issues if issue.code == "STALE_OR_SILENT"]
        self.assertEqual(len(stale), 1)
        # 같은 id로 매칭된 legacy에 귀속된다.
        self.assertEqual(stale[0].data["legacy_id"], "blog-nightly")

    def test_unknown_plan(self) -> None:
        with self.assertRaises(NotFoundError):
            audit(self.ledger, self.snapshot, plan_name="nope")

    def test_verdict_without_issues(self) -> None:
        snapshot = parse_before(json.dumps([{"id": "only", "enabled": False}]))
        plan_id = self.ledger.upsert_plan("p", before_json=snapshot.raw_json, before_sha256="x", now=T0)
        self.ledger.sync_items(plan_id, [j.as_dict() for j in snapshot.jobs], now=T0)
        self.ledger.set_item(plan_id, "only", retired=1, now=T0)
        result = audit(self.ledger, snapshot, plan_name="p", now=parse_ts(T0))
        self.assertEqual(result.verdict, "OK")
        self.assertEqual(result.exit_code, EXIT_OK)


class CheckTests(unittest.TestCase):
    def test_check_jobs_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "s.db")
            ledger.register_job("a", expected_interval_sec=300, grace_sec=0, now=T0)
            ledger.register_job("b", expected_interval_sec=300, grace_sec=0, now=T0)
            ledger.register_job("off", expected_interval_sec=60, enabled=False, now=T0)
            ledger.record_run("a", exit_code=0, started_at=at(0), finished_at=at(1))
            health = check_jobs(ledger, now=parse_ts(at(120)))
            states = {item.job_id: item.state for item in health}
            self.assertEqual(states, {"a": "OK", "b": "REGISTERED_NEVER_RAN"})
            summary = summarize(health)
            self.assertEqual(summary["ok"], 1)
            self.assertEqual(summary["critical"], 1)
            self.assertEqual(summary["disabled"], 0)


class EnqueueTests(unittest.TestCase):
    def test_enqueue_dedupes_per_day_and_skips_info(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "s.db")
            issues = [
                Issue("STALE_OR_SILENT", "warn", "job-a", "늦음"),
                Issue("FIRST_RUN_PENDING", "info", "job-b", "대기"),
                Issue("DISABLED_NOT_MIGRATED", "critical", None, "없음", {"legacy_id": "old"}),
            ]
            first = enqueue_issues(ledger, issues, now=parse_ts(T0), source="test")
            self.assertEqual(first, {"enqueued": 2, "skipped_duplicates": 0})
            second = enqueue_issues(ledger, issues, now=parse_ts(at(3600)), source="test")
            self.assertEqual(second, {"enqueued": 0, "skipped_duplicates": 2})

            next_day = enqueue_issues(ledger, issues, now=parse_ts(at(86400)), source="test")
            self.assertEqual(next_day["enqueued"], 2)

            payloads = [json.loads(row["payload"]) for row in ledger.list_outbox()]
            self.assertEqual({p["event"] for p in payloads}, {"STALE_OR_SILENT", "DISABLED_NOT_MIGRATED"})

    def test_migration_topic_marks_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "s.db")
            enqueue_issues(
                ledger,
                [Issue("REGISTERED_NEVER_RAN", "critical", "job-a", "0회")],
                now=parse_ts(T0),
                topic="migration.gap",
            )
            payload = json.loads(ledger.list_outbox()[0]["payload"])
            self.assertEqual(payload["event"], "migration.gap")
            self.assertEqual(payload["gap"], "REGISTERED_NEVER_RAN")


if __name__ == "__main__":
    unittest.main()
