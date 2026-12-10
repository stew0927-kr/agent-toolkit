"""ledger.py 단위 테스트 — WAL, 트랜잭션 원자성, 동시 쓰기, 아웃박스 클레임."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path

from cron_guard.errors import ConfigError, JobExistsError, NotFoundError, StateError
from cron_guard.ledger import Ledger
from cron_guard.timeutil import iso, parse_ts, utcnow

T0 = "2026-12-04T00:00:00+00:00"


def at(minutes: float = 0, seconds: float = 0) -> str:
    base = parse_ts(T0)
    assert base is not None
    return iso(base + timedelta(minutes=minutes, seconds=seconds))


class LedgerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "state.db"
        self.ledger = Ledger(self.path)

    def new_job(self, job_id: str = "job-a", **kwargs):
        params = {
            "expected_interval_sec": 1800,
            "grace_sec": 300,
            "now": T0,
        }
        params.update(kwargs)
        return self.ledger.register_job(job_id, **params)


class SchemaTests(LedgerTestCase):
    def test_wal_mode_and_schema_version(self) -> None:
        self.assertEqual(self.ledger.journal_mode().lower(), "wal")
        self.assertEqual(self.ledger.schema_version(), "1")

    def test_initialize_is_idempotent(self) -> None:
        self.ledger.initialize()
        self.ledger.initialize()
        self.assertEqual(self.ledger.schema_version(), "1")

    def test_tables_exist(self) -> None:
        conn = self.ledger.connect()
        try:
            names = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
        finally:
            conn.close()
        for table in ("jobs", "runs", "migration_plans", "migration_items", "outbox", "schema_meta"):
            self.assertIn(table, names)

    def test_foreign_keys_are_enforced(self) -> None:
        conn = self.ledger.connect()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO runs (job_id, status, started_at) VALUES ('ghost','running',?)",
                    (T0,),
                )
        finally:
            conn.close()

    def test_creates_parent_directory(self) -> None:
        nested = Path(self._tmp.name) / "a" / "b" / "state.db"
        Ledger(nested)
        self.assertTrue(nested.exists())

    def test_directory_as_db_path_is_a_config_error(self) -> None:
        # sqlite3는 디렉터리를 "unable to open database file"로 돌려주고, 그대로 두면
        # CLI가 "내부 오류: OperationalError"(exit 3)로 나왔다.
        target = Path(self._tmp.name) / "adir"
        target.mkdir()
        with self.assertRaises(ConfigError) as caught:
            Ledger(target)
        self.assertIn("디렉터리", str(caught.exception))


class JobTests(LedgerTestCase):
    def test_register_and_get(self) -> None:
        job = self.new_job(owner="junhyeok", done_line="예약 1건")
        self.assertEqual(job["job_id"], "job-a")
        self.assertEqual(job["expected_interval_sec"], 1800)
        self.assertEqual(job["enabled"], 1)
        self.assertIsNone(job["first_run_at"])
        self.assertEqual(job["done_line"], "예약 1건")

    def test_duplicate_job_rejected(self) -> None:
        self.new_job()
        with self.assertRaises(JobExistsError):
            self.new_job()

    def test_duplicate_migrated_from_rejected(self) -> None:
        self.new_job("job-a", migrated_from="legacy-1")
        with self.assertRaises(JobExistsError):
            self.new_job("job-b", migrated_from="legacy-1")

    def test_validation(self) -> None:
        with self.assertRaises(ConfigError):
            self.ledger.register_job("", expected_interval_sec=60)
        with self.assertRaises(ConfigError):
            self.ledger.register_job("x", expected_interval_sec=0)
        with self.assertRaises(ConfigError):
            self.ledger.register_job("x", expected_interval_sec=60, grace_sec=-1)
        with self.assertRaises(ConfigError):
            self.ledger.register_job("bad id", expected_interval_sec=60)

    def test_disable_and_enable_keep_history(self) -> None:
        self.new_job()
        self.ledger.record_run("job-a", exit_code=0, started_at=at(1), finished_at=at(2))
        disabled = self.ledger.disable_job("job-a", reason="이관", now=at(3))
        self.assertEqual(disabled["enabled"], 0)
        self.assertEqual(disabled["disabled_reason"], "이관")
        self.assertEqual(disabled["last_success_at"], at(2))
        self.assertEqual(disabled["disabled_at"], at(3))

        enabled = self.ledger.enable_job("job-a", now=at(4))
        self.assertEqual(enabled["enabled"], 1)
        self.assertIsNone(enabled["disabled_at"])
        self.assertEqual(enabled["last_success_at"], at(2))

    def test_disable_unknown(self) -> None:
        with self.assertRaises(NotFoundError):
            self.ledger.disable_job("nope")

    def test_update_job_fields(self) -> None:
        self.new_job()
        updated = self.ledger.update_job("job-a", name="새 이름", grace_sec=60, now=at(1))
        self.assertEqual(updated["name"], "새 이름")
        self.assertEqual(updated["grace_sec"], 60)
        with self.assertRaises(ConfigError):
            self.ledger.update_job("job-a", job_id="other")
        with self.assertRaises(ConfigError):
            self.ledger.update_job("job-a", expected_interval_sec=0)

    def test_delete_cascades_runs(self) -> None:
        self.new_job()
        self.ledger.record_run("job-a", exit_code=0, started_at=at(1), finished_at=at(2))
        self.assertEqual(self.ledger.count_runs("job-a"), 1)
        self.assertTrue(self.ledger.delete_job("job-a"))
        self.assertIsNone(self.ledger.get_job("job-a"))
        self.assertEqual(self.ledger.count_runs("job-a"), 0)
        self.assertFalse(self.ledger.delete_job("job-a"))

    def test_list_jobs_filter(self) -> None:
        self.new_job("a")
        self.new_job("b")
        self.ledger.disable_job("b", now=at(1))
        self.assertEqual([j["job_id"] for j in self.ledger.list_jobs()], ["a", "b"])
        self.assertEqual([j["job_id"] for j in self.ledger.list_jobs(enabled=True)], ["a"])
        self.assertEqual([j["job_id"] for j in self.ledger.list_jobs(enabled=False)], ["b"])


class RunTests(LedgerTestCase):
    def test_success_updates_job_stats(self) -> None:
        self.new_job()
        run = self.ledger.record_run(
            "job-a",
            exit_code=0,
            started_at=at(1),
            finished_at=at(1, 30),
            stdout=b"done\n",
            stderr=b"",
            done_line="예약 1건",
            artifacts=[{"path": "out.txt", "bytes": 3, "sha256": "abc"}],
        )
        self.assertEqual(run["status"], "success")
        self.assertEqual(run["duration_ms"], 30_000)
        self.assertEqual(run["stdout_bytes"], 5)
        self.assertEqual(run["done_line"], "예약 1건")
        job = self.ledger.get_job("job-a")
        self.assertEqual(job["first_run_at"], at(1))
        self.assertEqual(job["last_success_at"], at(1, 30))
        self.assertEqual(job["consecutive_failures"], 0)

    def test_failure_increments_and_success_resets(self) -> None:
        self.new_job()
        for index in range(3):
            self.ledger.record_run(
                "job-a",
                exit_code=1,
                started_at=at(index + 1),
                finished_at=at(index + 1, 5),
                stderr=b"boom",
            )
        job = self.ledger.get_job("job-a")
        self.assertEqual(job["consecutive_failures"], 3)
        self.assertEqual(job["last_exit_code"], 1)
        self.assertIsNone(job["last_success_at"])

        self.ledger.record_run("job-a", exit_code=0, started_at=at(10), finished_at=at(10, 2))
        job = self.ledger.get_job("job-a")
        self.assertEqual(job["consecutive_failures"], 0)
        self.assertEqual(job["last_success_at"], at(10, 2))

    def test_start_run_sets_first_run_before_finish(self) -> None:
        self.new_job()
        run_id = self.ledger.start_run("job-a", trigger="scheduled", now=at(1))
        job = self.ledger.get_job("job-a")
        self.assertEqual(job["first_run_at"], at(1))
        self.assertIsNone(job["last_success_at"])
        self.assertEqual(self.ledger.get_run(run_id)["status"], "running")

    def test_finish_unknown_run(self) -> None:
        with self.assertRaises(NotFoundError):
            self.ledger.finish_run(999, exit_code=0)

    def test_finish_twice_rejected(self) -> None:
        self.new_job()
        run_id = self.ledger.start_run("job-a", now=at(1))
        self.ledger.finish_run(run_id, exit_code=0, finished_at=at(2))
        with self.assertRaises(StateError):
            self.ledger.finish_run(run_id, exit_code=1, finished_at=at(3))

    def test_disabled_job_cannot_start(self) -> None:
        self.new_job(enabled=False)
        with self.assertRaises(StateError):
            self.ledger.start_run("job-a")

    def test_invalid_trigger(self) -> None:
        self.new_job()
        with self.assertRaises(ConfigError):
            self.ledger.start_run("job-a", trigger="whatever")

    def test_tail_truncation_keeps_byte_count(self) -> None:
        self.new_job()
        run_id = self.ledger.start_run("job-a", now=at(1))
        payload = b"x" * 100 + "끝".encode("utf-8")
        run = self.ledger.finish_run(
            run_id, exit_code=0, stdout=payload, finished_at=at(2), stdout_tail_bytes=10
        )
        self.assertEqual(run["stdout_bytes"], len(payload))
        self.assertTrue(run["stdout_tail"].endswith("끝"))
        self.assertLessEqual(len(run["stdout_tail"].encode("utf-8")), 16)

    def test_explicit_duration_wins_over_timestamps(self) -> None:
        self.new_job()
        run_id = self.ledger.start_run("job-a", now=at(1))
        run = self.ledger.finish_run(
            run_id, exit_code=0, finished_at=at(2), duration_ms=123
        )
        self.assertEqual(run["duration_ms"], 123)

    def test_error_status_from_timeout(self) -> None:
        self.new_job()
        run = self.ledger.record_run(
            "job-a",
            exit_code=124,
            error="timeout",
            started_at=at(1),
            finished_at=at(11),
        )
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["error"], "timeout")
        self.assertEqual(self.ledger.get_job("job-a")["consecutive_failures"], 1)

    def test_list_runs_order_and_limit(self) -> None:
        self.new_job()
        for index in range(3):
            self.ledger.record_run(
                "job-a", exit_code=0, started_at=at(index), finished_at=at(index, 1)
            )
        runs = self.ledger.list_runs(job_id="job-a", limit=2)
        self.assertEqual(len(runs), 2)
        self.assertGreaterEqual(parse_ts(runs[0]["started_at"]), parse_ts(runs[1]["started_at"]))
        with self.assertRaises(ConfigError):
            self.ledger.list_runs(limit=0)

    def test_running_since(self) -> None:
        self.new_job()
        self.assertIsNone(self.ledger.running_since("job-a"))
        self.ledger.start_run("job-a", now=at(5))
        self.assertEqual(self.ledger.running_since("job-a"), at(5))


class ConcurrencyTests(unittest.TestCase):
    def test_concurrent_wal_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            ledger = Ledger(path)
            ledger.register_job("job-a", expected_interval_sec=60, now=T0)

            workers = 8
            per_worker = 25
            errors: list[BaseException] = []
            barrier = threading.Barrier(workers)

            def worker(index: int) -> None:
                try:
                    local = Ledger(path)
                    barrier.wait()
                    for turn in range(per_worker):
                        # 이 테스트는 WAL 동시 쓰기 자체를 본다. 같은 job의
                        # 동시 실행은 기본으로 거부되므로(별도 테스트) 명시한다.
                        local.record_run(
                            "job-a",
                            exit_code=0 if turn % 2 == 0 else 1,
                            started_at=at(index * 100 + turn),
                            finished_at=at(index * 100 + turn, 1),
                            allow_overlap=True,
                        )
                except BaseException as exc:  # pragma: no cover - 실패 시 원인 수집
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            self.assertEqual(ledger.count_runs("job-a"), workers * per_worker)

    def test_concurrent_initialize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            errors: list[BaseException] = []
            barrier = threading.Barrier(6)

            def worker() -> None:
                try:
                    barrier.wait()
                    Ledger(path)
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(Ledger(path).schema_version(), "1")


class OutboxTests(LedgerTestCase):
    def test_enqueue_dedupe(self) -> None:
        first = self.ledger.enqueue_outbox("check.stale", {"a": 1}, dedupe_key="k1", now=T0)
        second = self.ledger.enqueue_outbox("check.stale", {"a": 2}, dedupe_key="k1", now=T0)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(self.ledger.count_outbox()["pending"], 1)
        self.assertEqual(self.ledger.list_outbox()[0]["payload"], '{"a": 1}')

    def test_enqueue_without_dedupe_allows_duplicates(self) -> None:
        self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.assertEqual(self.ledger.count_outbox()["pending"], 2)

    def test_claim_marks_sending_and_increments_attempts(self) -> None:
        self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        claimed = self.ledger.claim_outbox(now=T0)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["status"], "sending")
        self.assertEqual(claimed[0]["attempts"], 1)
        self.assertEqual(self.ledger.claim_outbox(now=T0), [])

    def test_claim_respects_next_attempt_at_and_order(self) -> None:
        late = self.ledger.enqueue_outbox("t", {"n": "late"}, now=T0, next_attempt_at=at(10))
        early = self.ledger.enqueue_outbox("t", {"n": "early"}, now=T0)
        claimed = self.ledger.claim_outbox(now=at(5))
        self.assertEqual([row["id"] for row in claimed], [early])
        self.assertEqual(self.ledger.get_outbox(late)["status"], "pending")

    def test_complete_marks_sent(self) -> None:
        outbox_id = self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.ledger.claim_outbox(now=T0)
        row = self.ledger.complete_outbox(outbox_id, http_status=204, now=at(1))
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["http_status"], 204)
        self.assertIsNone(row["claimed_at"])

    def test_fail_backoff_then_dead(self) -> None:
        outbox_id = self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.ledger.claim_outbox(now=T0)
        row = self.ledger.fail_outbox(
            outbox_id, error="500", now=T0, max_attempts=2, base_backoff_sec=30
        )
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["next_attempt_at"], at(0, 30))
        self.assertEqual(self.ledger.claim_outbox(now=at(0, 10)), [])

        claimed = self.ledger.claim_outbox(now=at(0, 30))
        self.assertEqual(claimed[0]["attempts"], 2)
        row = self.ledger.fail_outbox(
            outbox_id, error="500", now=at(0, 31), max_attempts=2, base_backoff_sec=30
        )
        self.assertEqual(row["status"], "dead")
        self.assertEqual(self.ledger.claim_outbox(now=at(60)), [])

    def test_stuck_sending_reclaimed(self) -> None:
        outbox_id = self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.ledger.claim_outbox(now=T0)
        self.assertEqual(self.ledger.get_outbox(outbox_id)["status"], "sending")
        reclaimed = self.ledger.reclaim_stuck(now=at(0, 10), claim_ttl_sec=30)
        self.assertEqual(reclaimed, 0)
        reclaimed = self.ledger.reclaim_stuck(now=at(0, 10), claim_ttl_sec=5)
        self.assertEqual(reclaimed, 1)
        self.assertEqual(self.ledger.get_outbox(outbox_id)["status"], "failed")

    def test_pending_age(self) -> None:
        self.assertIsNone(self.ledger.pending_outbox_age(now=T0))
        self.ledger.enqueue_outbox("t", {"n": 1}, now=T0)
        self.assertEqual(self.ledger.pending_outbox_age(now=at(5)), 300.0)

    def test_count_outbox_shape(self) -> None:
        counts = self.ledger.count_outbox()
        self.assertEqual(counts["total"], 0)
        for status in ("pending", "sending", "sent", "failed", "dead"):
            self.assertEqual(counts[status], 0)


class MigrationStorageTests(LedgerTestCase):
    def test_plan_upsert_and_items(self) -> None:
        plan_id = self.ledger.upsert_plan(
            "cutover-1",
            before_json='{"jobs": []}',
            before_sha256="deadbeef",
            source_label="legacy",
            cutover_at=T0,
            now=T0,
        )
        same = self.ledger.upsert_plan(
            "cutover-1",
            before_json='{"jobs": [1]}',
            before_sha256="cafe",
            now=at(1),
        )
        self.assertEqual(plan_id, same)
        plan = self.ledger.get_plan("cutover-1")
        self.assertEqual(plan["before_sha256"], "cafe")
        self.assertEqual(plan["cutover_at"], T0)  # COALESCE로 보존

        self.ledger.sync_items(plan_id, [{"id": "old-1", "name": "옛 작업", "enabled": False}])
        items = self.ledger.get_items(plan_id)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["legacy_enabled"], 0)

    def test_set_item_mapping_and_retired(self) -> None:
        plan_id = self.ledger.upsert_plan(
            "p", before_json="{}", before_sha256="x", now=T0
        )
        self.new_job("new-1")
        item = self.ledger.set_item(
            plan_id,
            "old-1",
            new_job_id="new-1",
            expected_first_run_at=at(60),
            verified_by="junhyeok",
            now=T0,
        )
        self.assertEqual(item["new_job_id"], "new-1")
        self.assertEqual(item["verified_by"], "junhyeok")
        self.assertEqual(item["retired"], 0)

        item = self.ledger.set_item(plan_id, "old-1", retired=1, note="폐기", now=at(1))
        self.assertEqual(item["retired"], 1)
        self.assertEqual(item["new_job_id"], "new-1")

    def test_set_item_unknown_job(self) -> None:
        plan_id = self.ledger.upsert_plan("p", before_json="{}", before_sha256="x", now=T0)
        with self.assertRaises(NotFoundError):
            self.ledger.set_item(plan_id, "old", new_job_id="ghost")

    def test_sync_items_preserves_mapping(self) -> None:
        plan_id = self.ledger.upsert_plan("p", before_json="{}", before_sha256="x", now=T0)
        self.new_job("new-1")
        self.ledger.sync_items(plan_id, [{"id": "old-1", "name": "옛 이름", "enabled": True}], now=T0)
        self.ledger.set_item(plan_id, "old-1", new_job_id="new-1", verified_by="me", now=T0)
        self.ledger.sync_items(plan_id, [{"id": "old-1", "name": "바뀐 이름", "enabled": True}], now=at(1))
        item = self.ledger.get_item(plan_id, "old-1")
        self.assertEqual(item["legacy_name"], "바뀐 이름")
        self.assertEqual(item["new_job_id"], "new-1")
        self.assertEqual(item["verified_by"], "me")

    def test_reapply_keeps_verified_status(self) -> None:
        plan_id = self.ledger.upsert_plan("p", before_json="{}", before_sha256="x", now=T0)
        self.ledger.set_plan_status("p", "verified", now=T0)
        self.ledger.upsert_plan("p", before_json="{}", before_sha256="y", now=at(1))
        plan = self.ledger.get_plan("p")
        self.assertEqual(plan["status"], "verified")
        self.assertEqual(plan["before_sha256"], "y")
        self.assertEqual(plan_id, plan["plan_id"])

    def test_latest_plan(self) -> None:
        self.assertIsNone(self.ledger.latest_plan())
        self.ledger.upsert_plan("p1", before_json="{}", before_sha256="x", now=T0)
        self.ledger.upsert_plan("p2", before_json="{}", before_sha256="y", now=at(10))
        self.assertEqual(self.ledger.latest_plan()["name"], "p2")

    def test_delete_job_nulls_item_mapping(self) -> None:
        plan_id = self.ledger.upsert_plan("p", before_json="{}", before_sha256="x", now=T0)
        self.new_job("new-1")
        self.ledger.set_item(plan_id, "old-1", new_job_id="new-1", now=T0)
        self.ledger.delete_job("new-1")
        self.assertIsNone(self.ledger.get_item(plan_id, "old-1")["new_job_id"])


if __name__ == "__main__":
    unittest.main()
