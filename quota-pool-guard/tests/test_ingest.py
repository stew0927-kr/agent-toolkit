"""T-I01~T-I25 — 4종 입력 어댑터·멱등·경로 봉인(§7)."""

from __future__ import annotations

import os
import unittest

import support
from support import LedgerTest

from quota_pool_guard.config import load_config
from quota_pool_guard.errors import InputError
from quota_pool_guard.ingest import (
    PoolMapping,
    ReaderStats,
    iter_budgetctl,
    iter_cron_guard,
    iter_headless,
    iter_prefix_audit,
    seal,
)

BIG = 64 * 1024 * 1024


class IngestTest(LedgerTest):
    def _budget_rows(self, count: int = 3) -> list[dict]:
        return [
            {"id": f"r{index}", "job": f"job-{index}", "model": "claude", "session": "s1",
             "state": "settled" if index else "reserved", "est_nano": 1000 + index,
             "actual_nano": 2000 + index, "input_tokens": 10, "output_tokens": 5,
             "started_at": self.now - 100 + index}
            for index in range(count)
        ]

    def test_i01_budgetctl_three_rows(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", self._budget_rows())
        result = ledger.ingest("budgetctl", path=path)
        self.assertEqual(result.events_added, 3)
        self.assertEqual(support.row_count(ledger.store.raw, "usage_events"), 3)

    def test_i02_void_rows_excluded(self) -> None:
        ledger = self.open_ledger()
        rows = self._budget_rows(2)
        rows.append({"id": "void1", "state": "void", "est_nano": 10, "started_at": self.now})
        path = support.make_budgetctl_db(self.tmp / "budget.db", rows)
        result = ledger.ingest("budgetctl", path=path)
        self.assertEqual(result.events_added, 2)

    def test_i03_actual_cost_preferred(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", [
            {"id": "r1", "est_nano": 5, "actual_nano": 7, "started_at": self.now},
        ])
        ledger.ingest("budgetctl", path=path)
        row = ledger.store.raw.execute("SELECT cost_nano FROM usage_events").fetchone()
        self.assertEqual(row["cost_nano"], 7)

    def test_i04_real_started_at_rounded(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", [
            {"id": "r1", "est_nano": 5, "started_at": self.now + 0.7},
        ])
        ledger.ingest("budgetctl", path=path)
        row = ledger.store.raw.execute("SELECT at FROM usage_events").fetchone()
        self.assertEqual(row["at"], self.now + 1)

    def test_i05_foreign_application_id(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", self._budget_rows())
        other = support.make_budgetctl_db(self.tmp / "other.db", self._budget_rows(1))
        import sqlite3

        con = sqlite3.connect(str(other))
        con.execute("PRAGMA application_id=0")
        con.commit()
        con.close()
        with self.assertRaises(InputError) as caught:
            ledger.ingest("budgetctl", path=other)
        self.assertEqual(caught.exception.code, "QPG-E314")
        self.assertEqual(support.row_count(ledger.store.raw, "usage_events"), 0)

    def test_i06_missing_table(self) -> None:
        import sqlite3

        ledger = self.open_ledger()
        path = self.tmp / "empty.db"
        con = sqlite3.connect(str(path))
        con.execute("PRAGMA application_id=%d" % support.BUDGETCTL_APP_ID)
        con.commit()
        con.close()
        with self.assertRaises(InputError) as caught:
            ledger.ingest("budgetctl", path=path)
        self.assertEqual(caught.exception.code, "QPG-E315")

    def test_i07_headless_cost_nano(self) -> None:
        ledger = self.open_ledger()
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [{"total_cost_usd": 0.0042}])
        result = ledger.ingest("headless", path=path)
        self.assertEqual(result.events_added, 1)
        row = ledger.store.raw.execute("SELECT cost_nano FROM usage_events").fetchone()
        self.assertEqual(row["cost_nano"], 4_200_000)

    def test_i08_last_json_object(self) -> None:
        ledger = self.open_ledger()
        line = 'prefix text {"total_cost_usd":"0.01"} suffix'
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [line])
        ledger.ingest("headless", path=path)
        row = ledger.store.raw.execute("SELECT cost_nano FROM usage_events").fetchone()
        self.assertEqual(row["cost_nano"], 10_000_000)

    def test_i09_missing_cost_skipped(self) -> None:
        ledger = self.open_ledger()
        rows: list[dict] = [{"type": "result"}]
        rows.extend({"total_cost_usd": 0.01, "session_id": f"s{index}"} for index in range(19))
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", rows)
        result = ledger.ingest("headless", path=path)
        self.assertEqual(result.events_added, 19)
        self.assertEqual(result.counts.skipped, 1)
        self.assertIn("QPG-W014", result.warnings)

    def test_i10_no_cost_at_all(self) -> None:
        ledger = self.open_ledger()
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [
            {"type": "result"}, {"type": "result", "subtype": "x"},
        ])
        with self.assertRaises(InputError) as caught:
            ledger.ingest("headless", path=path)
        self.assertEqual(caught.exception.code, "QPG-E316")

    def test_i11_token_aliases(self) -> None:
        ledger = self.open_ledger()
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [
            {"total_cost_usd": 0.01, "usage": {"inputTokens": 100, "outputTokens": 5}},
        ])
        ledger.ingest("headless", path=path)
        row = ledger.store.raw.execute(
            "SELECT input_tokens, output_tokens FROM usage_events"
        ).fetchone()
        self.assertEqual(row["input_tokens"], 100)
        self.assertEqual(row["output_tokens"], 5)

    def test_i12_same_file_twice(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", self._budget_rows())
        first = ledger.ingest("budgetctl", path=path)
        second = ledger.ingest("budgetctl", path=path)
        self.assertEqual(first.events_added, 3)
        self.assertEqual(second.events_added, 0)
        self.assertEqual(second.events_skipped_duplicate, 3)
        self.assertIn("QPG-W013", second.warnings)

    def test_i13_prefix_only_request_records(self) -> None:
        ledger = self.open_ledger()
        path = support.make_prefix_audit(self.tmp / "audit.jsonl", [
            {"type": "run", "run_id": "r1"},
            {"type": "request", "run_id": "r1", "session": "s1", "seq": 1,
             "ts": "2026-12-14T03:00:00Z", "model": "claude", "usage": {"valid": True},
             "lost": 0, "cause": "none"},
            {"type": "session", "run_id": "r1", "session": "s1", "requests": 1},
            {"type": "run_end", "run_id": "r1"},
        ])
        result = ledger.ingest("prefix-guard", path=path)
        self.assertEqual(result.events_added, 1)
        row = ledger.store.raw.execute("SELECT model, source FROM usage_events").fetchone()
        self.assertEqual(row["model"], "claude")
        self.assertEqual(row["source"], "prefix_guard")

    def test_i14_prefix_lost_tokens(self) -> None:
        ledger = self.open_ledger()
        path = support.make_prefix_audit(self.tmp / "audit.jsonl", [
            {"type": "request", "run_id": "r1", "session": "s1", "seq": 1,
             "ts": "2026-12-14T03:00:00Z", "usage": {"valid": True}, "lost": 1200},
        ])
        ledger.ingest("prefix-guard", path=path)
        row = ledger.store.raw.execute("SELECT lost_tokens FROM usage_events").fetchone()
        self.assertEqual(row["lost_tokens"], 1200)

    def test_i15_prefix_corrupt_limit(self) -> None:
        good = {"type": "request", "run_id": "r1", "session": "s1", "seq": 99,
                "ts": "2026-12-14T03:00:00Z", "lost": 0}
        nine = ["not json"] * 9 + [good]
        path = support.make_prefix_audit(self.tmp / "nine.jsonl", nine)
        stats = ReaderStats()
        events = list(iter_prefix_audit(path, stats=stats))
        self.assertEqual(len(events), 1)
        self.assertEqual(stats.skipped, 9)
        self.assertIn("QPG-W014", stats.warnings)

        eleven = ["not json"] * 11 + [good]
        ledger = self.open_ledger()
        path2 = support.make_prefix_audit(self.tmp / "eleven.jsonl", eleven)
        with self.assertRaises(InputError) as caught:
            ledger.ingest("prefix-guard", path=path2)
        self.assertEqual(caught.exception.code, "QPG-E318")

    def test_i16_seal_errors(self) -> None:
        with self.assertRaises(InputError) as missing:
            seal(self.tmp / "nope.jsonl")
        self.assertEqual(missing.exception.code, "QPG-E308")
        folder = self.tmp / "dir"
        folder.mkdir()
        with self.assertRaises(InputError) as directory:
            seal(folder)
        self.assertEqual(directory.exception.code, "QPG-E309")
        target = self.tmp / "real.jsonl"
        target.write_text("{}\n", encoding="utf-8", newline="\n")
        link = self.tmp / "link.jsonl"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        with self.assertRaises(InputError) as symlink:
            seal(link)
        self.assertEqual(symlink.exception.code, "QPG-E311")
        big = self.tmp / "big.jsonl"
        with open(big, "wb") as handle:
            handle.truncate(BIG + 1)
        with self.assertRaises(InputError) as too_big:
            seal(big, max_bytes=BIG)
        self.assertEqual(too_big.exception.code, "QPG-E310")
        import sqlite3

        text = self.tmp / "notdb.db"
        text.write_text("x", encoding="utf-8", newline="\n")
        with self.assertRaises(InputError) as not_db:
            list(iter_budgetctl(text, since=0))
        self.assertEqual(not_db.exception.code, "QPG-E313")

    def test_i17_skip_ratio_rollback(self) -> None:
        ledger = self.open_ledger()
        rows: list[dict | str] = ["broken"] * 3 + [
            {"total_cost_usd": 0.01} for _ in range(7)
        ]
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", rows)
        with self.assertRaises(InputError) as caught:
            ledger.ingest("headless", path=path)
        self.assertEqual(caught.exception.code, "QPG-E321")
        self.assertEqual(support.row_count(ledger.store.raw, "usage_events"), 0)

    def test_i18_dry_run_writes_nothing(self) -> None:
        ledger = self.open_ledger()
        path = support.make_budgetctl_db(self.tmp / "budget.db", self._budget_rows())
        result = ledger.ingest("budgetctl", path=path, dry_run=True)
        self.assertTrue(result.dry_run)
        self.assertEqual(support.row_count(ledger.store.raw, "usage_events"), 0)
        self.assertEqual(support.row_count(ledger.store.raw, "ingest_runs"), 0)

    def test_i19_pool_mapping(self) -> None:
        from quota_pool_guard.config import RoutineBinding

        mapping = PoolMapping([
            RoutineBinding("brief", "duet-brief", "duet", "morning-brief", "claude-opus"),
            RoutineBinding("r1", "duet-routine", "duet", None, "claude-opus"),
        ])
        self.assertEqual(mapping.resolve(job="morning-brief", model=None), "duet-brief")
        pool, warnings = mapping.resolve_detail(job=None, model="claude-opus")
        self.assertIsNone(pool)
        self.assertIn("QPG-W022", warnings)
        self.assertEqual(mapping.resolve(job=None, model=None, source="headless"), "cc-headless")

    def test_i20_cron_guard_adapter(self) -> None:
        ledger = self.open_ledger()
        path = support.make_cron_guard_db(self.tmp / "cron.db", [
            {"job_id": "morning-brief-0800", "name": "아침", "enabled": True},
            {"job_id": "weekly-watch-sun", "enabled": False, "disabled_reason": "hold"},
        ])
        jobs = list(iter_cron_guard(path))
        self.assertEqual([job.job_id for job in jobs], ["morning-brief-0800", "weekly-watch-sun"])
        result = ledger.ingest("cron-guard", path=path)
        self.assertEqual(result.events_added, 0)
        self.assertEqual(support.row_count(ledger.store.raw, "usage_events"), 0)
        self.assertEqual(support.row_count(ledger.store.raw, "ingest_runs"), 0)

    def test_i21_prefix_request_fields(self) -> None:
        ledger = self.open_ledger()
        path = support.make_prefix_audit(self.tmp / "audit.jsonl", [
            {"type": "request", "run_id": "r1", "session": "sess", "seq": 4,
             "ts": "2026-12-14T03:00:00Z", "model": "claude-sonnet",
             "usage": {"valid": True, "input_total": 500, "cached_read": 100},
             "cause": "prefix_change", "lost": 42},
        ])
        ledger.ingest("prefix-guard", path=path)
        row = ledger.store.raw.execute(
            "SELECT at, model, lost_tokens, input_tokens, cached_tokens, raw_ref"
            " FROM usage_events"
        ).fetchone()
        self.assertEqual(row["model"], "claude-sonnet")
        self.assertEqual(row["at"], 1_797_217_200)
        self.assertEqual(row["lost_tokens"], 42)
        self.assertEqual(row["input_tokens"], 500)
        self.assertEqual(row["cached_tokens"], 100)
        self.assertIn("cause=prefix_change", row["raw_ref"])

    def test_i22_prefix_session_only(self) -> None:
        ledger = self.open_ledger()
        path = support.make_prefix_audit(self.tmp / "audit.jsonl", [
            {"type": "session", "run_id": "r1", "session": "s1", "requests": 5},
        ])
        result = ledger.ingest("prefix-guard", path=path)
        self.assertEqual(result.events_added, 0)

    def test_i23_same_second_two_requests(self) -> None:
        ledger = self.open_ledger()
        base = {"type": "request", "run_id": "r1", "session": "s1",
                "ts": "2026-12-14T03:00:00Z", "lost": 0}
        path = support.make_prefix_audit(self.tmp / "audit.jsonl", [
            {**base, "seq": 1}, {**base, "seq": 2},
        ])
        result = ledger.ingest("prefix-guard", path=path)
        self.assertEqual(result.events_added, 2)
        self.assertEqual(result.events_skipped_duplicate, 0)

    def test_i24_empty_file(self) -> None:
        ledger = self.open_ledger()
        path = self.tmp / "empty.jsonl"
        path.write_text("", encoding="utf-8", newline="\n")
        result = ledger.ingest("headless", path=path)
        self.assertEqual(result.events_added, 0)
        self.assertIn("QPG-W015", result.warnings)

    def test_i25_enabled_but_missing_path(self) -> None:
        support.make_config(self.tmp, {
            "version": 1,
            "db_path": "qpg.db",
            "ingest": {"budgetctl": {"enabled": True, "path": "missing.db"}},
        })
        config = load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        ledger = self.open_ledger(config=config)
        result = ledger.ingest("budgetctl")
        self.assertEqual(result.events_added, 0)
        self.assertIn("QPG-W021", result.warnings)
        self.assertIn("QPG-W021", ledger.take_warnings())


if __name__ == "__main__":
    unittest.main()
