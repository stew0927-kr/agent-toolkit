"""T-R01~T-R10 — 리포트 절·키·읽기 전용·행 상한(§9.1·§9.2)."""

from __future__ import annotations

import unittest

import support
from support import LedgerTest

from quota_pool_guard.report import render_markdown

SECTION_KEYS = (
    "generated_at", "generated_at_iso", "since", "weekly", "session", "burn", "ladder",
    "pools", "holds", "anomalies", "ingestion", "chain", "warnings",
)


class ReportTest(LedgerTest):
    def test_r01_sections(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000, session=120_000)
        text = render_markdown(ledger.report(now=self.now))
        for number in range(1, 10):
            self.assertIn(f"## {number}.", text)

    def test_r02_json_keys(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        data = ledger.report(now=self.now).to_dict()
        self.assertEqual(tuple(sorted(data)), tuple(sorted(SECTION_KEYS)))
        self.assertIn("ppm", data["burn"]["last24h"])

    def test_r03_empty_report(self) -> None:
        ledger = self.open_ledger()
        report = ledger.report(now=self.now)
        text = render_markdown(report)
        self.assertIn("## 1.", text)
        self.assertIn("- 없음", text)
        self.assertIsNone(report.weekly)

    def test_r04_since_filters(self) -> None:
        ledger = self.open_ledger()
        con = ledger.store.raw
        for index, offset in enumerate((3_600, 3 * support.DAY)):
            con.execute(
                "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
                " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence,"
                " snapshot_id, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{index:032x}", self.now - offset, "weekly", self.now - offset - support.DAY,
                 50_000, 20_000, 2_500_000, "warning", "[]", "unknown", "low", None,
                 self.now * 1000),
            )
            con.execute(
                "INSERT INTO ingest_runs (run_id, started_at, finished_at, source, path,"
                " path_sha256, lines_seen, accepted, skipped, failed, error_code, exit_code)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{index + 10:032x}", self.now - offset, self.now - offset, "headless",
                 "p.jsonl", "0" * 64, 1, 1, 0, 0, None, 0),
            )
        report = ledger.report(since="24h", now=self.now)
        self.assertEqual(len(report.anomalies), 1)
        self.assertEqual(len(report.ingestion), 1)

    def test_r05_out_writes_lf(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        out = self.tmp / "reports" / "r.md"
        code, stdout, stderr = support.cli(
            "report", "--out", str(out), "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 0, stderr)
        data = out.read_bytes()
        self.assertNotIn(b"\r\n", data)
        self.assertIn("## 1.".encode(), data)

    def test_r06_out_equals_db(self) -> None:
        ledger = self.open_ledger()
        code, stdout, stderr = support.cli(
            "report", "--out", str(self.config.db_path), "--db", str(self.config.db_path),
            cwd=self.tmp,
        )
        self.assertEqual(code, 1, stderr)
        self.assertIn("QPG-E105", stderr)

    def test_r07_read_only(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        before = {table: support.row_count(ledger.store.raw, table)
                  for table in ("snapshots", "plans", "decisions", "anomalies", "holds")}
        chain = ledger.store.chain_tip()[0]
        ledger.report(now=self.now)
        after = {table: support.row_count(ledger.store.raw, table) for table in before}
        self.assertEqual(before, after)
        self.assertEqual(ledger.store.chain_tip()[0], chain)

    def test_r08_chain_verified(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        report = ledger.report(now=self.now)
        self.assertTrue(report.chain_verified)
        self.assertGreaterEqual(report.chain_seq, 2)

    def test_r09_pools_rows(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        ledger.plan(now=self.now)
        data = ledger.report(now=self.now).to_dict()
        self.assertEqual(len(data["pools"]), 4)
        for row in data["pools"]:
            for key in ("budget_ppm", "used_ppm", "headroom_ppm", "pool"):
                self.assertIn(key, row)

    def test_r10_max_rows_truncates(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000)
        con = ledger.store.raw
        for index in range(300):
            con.execute(
                "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
                " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence,"
                " snapshot_id, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{index:032x}", self.now - index, "weekly", 1_000 + index, 50_000, 20_000,
                 2_500_000, "warning", "[]", "unknown", "low", None, self.now * 1000),
            )
        report = ledger.report(now=self.now)
        text = render_markdown(report, max_rows=200)
        shown = [line for line in text.splitlines() if line.startswith("- ") and "warning" in line]
        self.assertEqual(len(shown), 200)
        self.assertIn("100건 생략", text)


if __name__ == "__main__":
    unittest.main()
