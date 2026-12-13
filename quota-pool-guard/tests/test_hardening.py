"""T-Z01~T-Z21 — 보안·경화(§12)."""

from __future__ import annotations

import os
import sqlite3
import unittest

import support
from support import LedgerTest

from quota_pool_guard import jsonio
from quota_pool_guard.config import load_config
from quota_pool_guard.errors import ConfigError, HoldError, InputError, UsageError
from quota_pool_guard.models import Pool
from quota_pool_guard.store import Store


class HardeningTest(LedgerTest):
    def test_z01_sql_injection_pool(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "check", "--pool", "x'; DROP TABLE pools; --", "--db", str(self.config.db_path),
            cwd=self.tmp,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E111", err)
        con = sqlite3.connect(str(self.config.db_path))
        try:
            names = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}
        finally:
            con.close()
        self.assertIn("pools", names)

    def test_z02_control_chars_removed(self) -> None:
        self.assertEqual(jsonio.sanitize("a\x1b[2Jb"), "ab")
        self.assertEqual(jsonio.sanitize("a\x1b]52;c;ZXZpbA==\x07b"), "ab")
        self.assertEqual(jsonio.one_line("x\nHOLD  가짜"), "x HOLD 가짜")
        self.assertNotIn("\x1b", jsonio.one_line("\x1b[31mHOLD\x1b[0m"))

    def test_z03_note_osc52(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.record_snapshot(
                support.snapshot_input(weekly=1, note="x\x1b]52;c;ZXZpbA==\x07")
            )
        self.assertEqual(caught.exception.code, "QPG-E322")

    def test_z04_note_length_boundary(self) -> None:
        ledger = self.open_ledger()
        ok = ledger.record_snapshot(support.snapshot_input(weekly=1, note="가" * 200))
        self.assertEqual(len(ok.snapshot.note), 200)
        with self.assertRaises(UsageError) as caught:
            ledger.record_snapshot(support.snapshot_input(weekly=2, note="가" * 201))
        self.assertEqual(caught.exception.code, "QPG-E110")

    def test_z05_reason_control_char(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(HoldError) as caught:
            ledger.freeze(pool=Pool.DUET_BRIEF, reason="동결 사유\x07입니다", now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E107")

    def test_z06_symlink_audit_log(self) -> None:
        ledger = self.open_ledger()
        real = support.make_prefix_audit(self.tmp / "real.jsonl", [
            {"type": "request", "run_id": "r", "session": "s", "seq": 1,
             "ts": "2026-12-14T03:00:00Z", "lost": 0},
        ])
        link = self.tmp / "link.jsonl"
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("심볼릭 링크를 만들 수 없는 환경")
        with self.assertRaises(InputError) as caught:
            ledger.ingest("prefix-guard", path=link)
        self.assertEqual(caught.exception.code, "QPG-E311")

    def test_z07_out_equals_input(self) -> None:
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", [{"total_cost_usd": 0.01}])
        support.make_config(self.tmp, {
            "version": 1, "db_path": "qpg.db",
            "ingest": {"headless": {"enabled": True, "path": "h.jsonl"}},
        })
        code, out, err = support.cli(
            "report", "--out", str(path), "--db", str(self.tmp / "qpg.db"), cwd=self.tmp
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E105", err)

    def test_z08_oversized_input(self) -> None:
        ledger = self.open_ledger()
        big = self.tmp / "big.jsonl"
        with open(big, "wb") as handle:
            handle.truncate(64 * 1024 * 1024 + 1)
        with self.assertRaises(InputError) as caught:
            ledger.ingest("headless", path=big)
        self.assertEqual(caught.exception.code, "QPG-E310")

    def test_z09_duplicate_snapshot_keeps_chain(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000)
        chain = ledger.store.chain_tip()[0]
        rows = support.row_count(ledger.store.raw, "snapshots")
        self.snapshot(ledger, weekly=400_000)
        self.assertEqual(ledger.store.chain_tip()[0], chain)
        self.assertEqual(support.row_count(ledger.store.raw, "snapshots"), rows)

    def test_z10_chain_tamper_detected(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000)
        copy = support.copy_database(ledger.store.path, self.tmp / "tampered.db")
        con = sqlite3.connect(str(copy))
        try:
            support.drop_triggers(con, "chain")
            con.execute("UPDATE chain SET entity_id = 'evil' WHERE seq = 1")
            con.commit()
        finally:
            con.close()
        store = Store.open_raw(copy)
        try:
            from quota_pool_guard import doctor

            report = doctor.run(store=store, config=self.config, now=self.now)
        finally:
            store.close()
        self.assertEqual(report.exit_code(), 6)
        statuses = {check.check_id: check.status for check in report.checks}
        self.assertEqual(statuses["D12"], "fail")
        reviewed = Store.connect(copy, create=False)
        try:
            from quota_pool_guard.ledger import QpgLedger
            from quota_pool_guard.clock import ManualClock

            ledger2 = QpgLedger(reviewed, self.config, clock=ManualClock(self.now))
            self.assertIn("QPG-E601", ledger2.report(now=self.now).warnings)
        finally:
            reviewed.close()

    def test_z11_replace_attack_preserved(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=400_000)
        original = ledger.list_snapshots(limit=1)[0]
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.store.raw.execute(
                "INSERT OR REPLACE INTO snapshots (snapshot_id, captured_at, weekly_used_ppm,"
                " session_used_ppm, weekly_reset_at, session_reset_at, promo_credit_micro,"
                " plan_limit_micro, paid_credit_micro, source, source_ref, note, origin_sha256,"
                " created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (original.snapshot_id, self.now, 1, None, None, None, None, None, None,
                 "manual", None, None, original.origin_sha256, self.now * 1000),
            )
        rows = ledger.list_snapshots(limit=5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].weekly_used_ppm, 400_000)

    def test_z12_longer_freeze_keeps_hold(self) -> None:
        ledger = self.open_ledger()
        first = ledger.freeze(pool=Pool.DUET_BRIEF, reason="짧은 동결 사유입니다", minutes=60,
                              now=self.now)
        second = ledger.freeze(pool=Pool.DUET_BRIEF, reason="더 긴 동결 사유입니다", minutes=600,
                               now=self.now + 60)
        self.assertEqual(second.hold.hold_id, first.hold.hold_id)
        self.assertEqual(second.hold.expires_at, first.hold.expires_at)
        self.assertIn("QPG-W011", second.warnings)

    def test_z13_unfreeze_short_reason(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(HoldError) as caught:
            ledger.unfreeze(reason="짧음", all_holds=True, now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E107")

    def test_z14_weekly_ppm_range(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "snapshot", "--weekly-ppm", "1000001", "--db", str(self.config.db_path), cwd=self.tmp
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E304", err)

    def test_z15_est_ppm_range(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "check", "--pool", "duet-brief", "--est-ppm", "200000", "--db",
            str(self.config.db_path), cwd=self.tmp,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E409", err)

    def test_z16_negative_cost_skipped(self) -> None:
        ledger = self.open_ledger()
        rows: list[dict] = [{"total_cost_usd": -1}]
        rows.extend({"total_cost_usd": 0.01, "session_id": f"s{index}"} for index in range(20))
        path = support.make_headless_jsonl(self.tmp / "h.jsonl", rows)
        result = ledger.ingest("headless", path=path)
        self.assertEqual(result.events_added, 20)
        self.assertEqual(result.counts.skipped, 1)
        self.assertIn("QPG-W014", result.warnings)

    def test_z17_non_utf8_file(self) -> None:
        ledger = self.open_ledger()
        path = self.tmp / "bad.jsonl"
        path.write_bytes(b"\xff\xfe\x00\x01")
        with self.assertRaises(InputError) as caught:
            ledger.ingest("headless", path=path)
        self.assertEqual(caught.exception.code, "QPG-E312")

    def test_z18_config_nan(self) -> None:
        (self.tmp / "qpg.json").write_text(
            '{"version": 1, "busy_timeout_ms": NaN}', encoding="utf-8", newline="\n"
        )
        with self.assertRaises(ConfigError) as caught:
            load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        self.assertEqual(caught.exception.code, "QPG-E202")

    def test_z19_scope_too_long(self) -> None:
        routines = [
            {"id": f"routine-{index:03d}-" + "x" * 40, "pool": "duet-brief", "tool": "duet"}
            for index in range(150)
        ]
        support.make_config(self.tmp, {"version": 1, "db_path": "qpg.db", "routines": routines})
        config = load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        ledger = self.open_ledger(config=config)
        with self.assertRaises(UsageError) as caught:
            ledger.freeze(pool=Pool.DUET_BRIEF, reason="scope 상한 확인 사유", now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E110")

    def test_z20_redaction(self) -> None:
        self.assertEqual(jsonio.redact("token=abc123"), "token=***")
        self.assertEqual(jsonio.redact("api_key: sk-1234"), "api_key: ***")
        secret = "sk-live-SECRET"
        error = UsageError(code="QPG-E105", detail="--source bogus")
        self.assertNotIn(secret, str(error))
        self.assertNotIn("프롬프트", error.to_dict()["message"])

    def test_z21_out_outside_root(self) -> None:
        self.open_ledger()
        code, out, err = support.cli(
            "report", "--out", "../outside/report.md", "--db", str(self.config.db_path),
            cwd=self.tmp,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("QPG-E212", err)


if __name__ == "__main__":
    unittest.main()
