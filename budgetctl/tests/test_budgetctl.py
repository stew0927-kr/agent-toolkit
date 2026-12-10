"""budgetctl 회귀 테스트.

감사(audit_9_10 A/B) 항목 BC-01~BC-07, BC-A1~A9, BC-A13/A15의 회귀를 포함한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import budgetctl.ledger as ledger_module  # noqa: E402
from budgetctl.cli import main  # noqa: E402
from budgetctl.errors import (
    EXIT_DENIED,
    EXIT_INTEGRITY,
    EXIT_OK,
    EXIT_RESERVATION,
    EXIT_USAGE,
    ConfigError,
    IntegrityError,
    MoneyError,
    PricingError,
    StoreBusy,
    UsageError,
)
from budgetctl.ledger import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    BudgetLedger,
    _as_store_error,
    _window_start,
)
from budgetctl.money import MAX_AMOUNT_NANO, format_usd, parse_usd

# Windows tzdata 부재와 무관하게 고정 오프셋(+09:00)을 쓴다.
KST = timezone(timedelta(hours=9), "KST")


def _ts(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> float:
    return datetime(year, month, day, hour, minute, second, tzinfo=KST).timestamp()


def _make_foreign_db(path: Path, *, app_id: int = 0, user_version: int = 1) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(f"PRAGMA application_id = {app_id}")
    conn.execute(f"PRAGMA user_version = {user_version}")
    conn.execute("CREATE TABLE journal (x INT)")
    conn.execute("INSERT INTO journal VALUES (42)")
    conn.commit()
    conn.close()


def _identity(path: Path) -> tuple[int, int, set[str]]:
    from urllib.parse import quote

    uri = f"file:{quote(path.resolve().as_posix(), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        app_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
        uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    return app_id, uv, tables


class MoneyTests(unittest.TestCase):
    def test_exact_nanodollar_no_float_drift(self) -> None:
        self.assertEqual(sum(parse_usd("0.1") for _ in range(10)), parse_usd("1.00"))
        self.assertEqual(parse_usd("0.1") + parse_usd("0.2"), parse_usd("0.3"))
        self.assertEqual(parse_usd(Decimal("0.000000001")), 1)
        self.assertEqual(format_usd(1_500_000_000), "1.50")
        self.assertEqual(format_usd(1), "0.000000001")

    def test_rejects_float_int_nan_excess_precision(self) -> None:
        with self.assertRaises(UsageError) as ctx1:
            parse_usd(0.1)
        self.assertEqual(ctx1.exception.code, "BC-U007")

        with self.assertRaises(UsageError) as ctx2:
            parse_usd(10)
        self.assertEqual(ctx2.exception.code, "BC-U008")

        for bad in ("NaN", "Infinity", "-1", "0.0000000001", ""):
            with self.assertRaises(MoneyError):
                parse_usd(bad)

    def test_rejects_non_ascii_underscore_plus_exponent(self) -> None:
        """BC-A13: 유니코드 숫자·언더스코어·+부호·지수 표기를 거부한다."""
        for bad in ("1_000", "+1", "1e3", "1_0.5", "١٢٣", "1.", ".5", "1.0000000001"):
            with self.subTest(bad=bad), self.assertRaises(MoneyError):
                parse_usd(bad)


class LedgerConcurrencyAndSafetyTests(unittest.TestCase):
    def test_16_threads_concurrent_gate_never_exceeds_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "budget.db")
            lg.init_db()
            lg.set_limit(
                scope_type="global",
                scope_key="global",
                window_type="day",
                max_nano=parse_usd("5.00"),
            )

            allowed_ids: list[str] = []
            lock = threading.Lock()
            barrier = threading.Barrier(16)

            def worker() -> None:
                barrier.wait()
                d = lg.gate(job="race", model="test-model-a", est_nano=parse_usd("1.00"))
                if d.allowed and d.reservation_id:
                    with lock:
                        allowed_ids.append(d.reservation_id)

            threads = [threading.Thread(target=worker) for _ in range(16)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(len(allowed_ids), 5)

    def test_unknown_model_rejected_and_kill_switch_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "b.db")
            lg.init_db()
            with self.assertRaises(PricingError):
                lg.gate(job="j1", model="no-such-model", input_tokens=100, output_tokens=50)

            lg.kill("job:j1", "emergency stop")
            d = lg.gate(job="j1", model="free-local", est_nano=0)
            self.assertFalse(d.allowed)
            self.assertEqual(d.code, "BC-D001")

            lg.unkill("job:j1")
            d2 = lg.gate(job="j1", model="free-local", est_nano=0)
            self.assertTrue(d2.allowed)

    def test_reap_expired_settle_est_and_void(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg1 = BudgetLedger(Path(tmp) / "b1.db", reap_policy="settle_est")
            lg1.init_db()
            lg1.set_limit(scope_type="global", scope_key="global", window_type="day", max_nano=parse_usd("1.00"))
            d1 = lg1.gate(job="j", model="test-model-a", est_nano=parse_usd("0.80"), ttl_sec=5.0, now=100.0)
            self.assertTrue(d1.allowed)
            # 만료 후(now=200.0): settle_est로 확정되므로 0.80 남아서 0.30 거절
            d2 = lg1.gate(job="j", model="test-model-a", est_nano=parse_usd("0.30"), now=200.0)
            self.assertFalse(d2.allowed)
            self.assertEqual(d2.reaped, 1)

            lg2 = BudgetLedger(Path(tmp) / "b2.db", reap_policy="void")
            lg2.init_db()
            lg2.set_limit(scope_type="global", scope_key="global", window_type="day", max_nano=parse_usd("1.00"))
            lg2.gate(job="j", model="test-model-a", est_nano=parse_usd("0.80"), ttl_sec=5.0, now=100.0)
            d3 = lg2.gate(job="j", model="test-model-a", est_nano=parse_usd("0.80"), now=200.0)
            self.assertTrue(d3.allowed)
            self.assertEqual(d3.reaped, 1)

    def test_cooldown_and_idempotency_and_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "b.db")
            lg.init_db()

            # 3회 연속 실패 -> 쿨다운
            lg.record_failure(job="j", model="test-model-a", threshold=3, cooldown_sec=60.0, now=100.0)
            lg.record_failure(job="j", model="test-model-a", threshold=3, cooldown_sec=60.0, now=101.0)
            lg.record_failure(job="j", model="test-model-a", threshold=3, cooldown_sec=60.0, now=102.0)
            d = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), now=110.0)
            self.assertFalse(d.allowed)
            self.assertEqual(d.code, "BC-D002")

            lg.record_ok(job="j", model="test-model-a", now=111.0)
            d_ok = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="k1", now=112.0)
            self.assertTrue(d_ok.allowed)
            d_idem = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="k1", now=113.0)
            self.assertTrue(d_idem.idempotent_hit)
            self.assertEqual(d_idem.reservation_id, d_ok.reservation_id)
            with self.assertRaises(UsageError):
                lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.20"), idem_key="k1", now=114.0)

            lg.settle(d_ok.reservation_id, actual_nano=parse_usd("0.15"), now=115.0)
            dr = lg.drift(job="j")
            self.assertEqual(dr["count"], 1)
            self.assertEqual(dr["p50_ratio"], 1.5)

    def test_foreign_sqlite_application_id_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            foreign = Path(tmp) / "other.db"
            c = sqlite3.connect(str(foreign))
            c.execute("PRAGMA application_id = 123456")
            c.execute("CREATE TABLE t (x INT)")
            c.commit()
            c.close()

            lg = BudgetLedger(foreign)
            with self.assertRaises(IntegrityError) as ctx:
                lg.status()
            self.assertEqual(ctx.exception.code, "BC-S404")


class DatabaseIdentityTests(unittest.TestCase):
    """BC-01: application_id 하나가 아니라 application_id + user_version + 표/열로 판정한다."""

    def test_init_refuses_run_journal_shape_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "journal.db"
            _make_foreign_db(db, app_id=0, user_version=1)  # run-journal과 같은 형상
            lg = BudgetLedger(db)

            with self.assertRaises(IntegrityError) as ctx:
                lg.init_db()
            self.assertEqual(ctx.exception.code, "BC-S404")

            app_id, uv, tables = _identity(db)
            self.assertEqual(app_id, 0)
            self.assertEqual(uv, 1)
            self.assertEqual(tables, {"journal"})
            conn = sqlite3.connect(str(db))
            try:
                self.assertEqual(conn.execute("SELECT x FROM journal").fetchall(), [(42,)])
            finally:
                conn.close()

            for call in (lambda: lg.status(), lambda: lg.drift()):
                with self.assertRaises(IntegrityError) as ctx2:
                    call()
                self.assertEqual(ctx2.exception.code, "BC-S404")
            with self.assertRaises(IntegrityError) as ctx3:
                lg.gate(job="j", model="free-local", est_nano=0)
            self.assertEqual(ctx3.exception.code, "BC-S404")

    def test_init_refuses_user_tables_with_zero_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "other.db"
            conn = sqlite3.connect(str(db))
            conn.execute("CREATE TABLE t (x INT)")
            conn.commit()
            conn.close()
            with self.assertRaises(IntegrityError) as ctx:
                BudgetLedger(db).init_db()
            self.assertEqual(ctx.exception.code, "BC-S404")
            self.assertIn("t", _identity(db)[2])

    def test_init_refuses_other_application_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "appid.db"
            _make_foreign_db(db, app_id=0x12345678, user_version=1)
            with self.assertRaises(IntegrityError) as ctx:
                BudgetLedger(db).init_db()
            self.assertEqual(ctx.exception.code, "BC-S404")

    def test_init_twice_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "ok.db")
            self.assertEqual(lg.init_db(), "initialized")
            self.assertEqual(lg.init_db(), "already_initialized")
            app_id, uv, tables = _identity(Path(tmp) / "ok.db")
            self.assertEqual(app_id, APPLICATION_ID)
            self.assertEqual(uv, SCHEMA_VERSION)
            self.assertTrue({"limits", "reservations", "cooldowns", "kill_switches", "pricing"} <= tables)

    def test_status_rejects_missing_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "damaged.db"
            lg = BudgetLedger(db)
            lg.init_db()
            conn = sqlite3.connect(str(db))
            conn.execute("DROP TABLE pricing")
            conn.commit()
            conn.close()
            with self.assertRaises(IntegrityError) as ctx:
                lg.status()
            self.assertEqual(ctx.exception.code, "BC-S404")
            self.assertIn("pricing", ctx.exception.message)

    def test_corrupt_file_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "garbage.db"
            db.write_bytes(b"this is not sqlite" * 100)
            with self.assertRaises(IntegrityError) as ctx:
                BudgetLedger(db).status()
            self.assertIn(ctx.exception.code, ("BC-S404", "BC-S504"))


class ReadPathTests(unittest.TestCase):
    """BC-02: 읽기 명령이 파일을 만들지 않고, 미초기화 DB는 구조화된 오류로 끝난다."""

    def test_status_does_not_create_missing_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "missing.db"
            lg = BudgetLedger(db)
            with self.assertRaises(IntegrityError) as ctx:
                lg.status()
            self.assertEqual(ctx.exception.code, "BC-S404")
            self.assertFalse(db.exists())

    def test_drift_and_status_on_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "empty.db"
            db.touch()
            lg = BudgetLedger(db)
            for call in (lg.status, lg.drift):
                with self.assertRaises(IntegrityError) as ctx:
                    call()
                self.assertEqual(ctx.exception.code, "BC-S404")
            self.assertEqual(db.stat().st_size, 0)

    def test_gate_on_uninitialized_db_does_not_create(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "missing2.db"
            with self.assertRaises(IntegrityError):
                BudgetLedger(db).gate(job="j", model="free-local", est_nano=0)
            self.assertFalse(db.exists())


class DoctorTests(unittest.TestCase):
    """BC-03: doctor가 --db를 실제로 점검한다."""

    def test_doctor_ok_on_initialized_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "good.db"
            lg = BudgetLedger(db)
            lg.init_db()
            result = lg.doctor()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["failed"], [])

    def test_doctor_fails_on_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = BudgetLedger(Path(tmp) / "nope.db").doctor()
            self.assertFalse(result["ok"])
            self.assertIn("D01", result["failed"])

    def test_doctor_fails_on_foreign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "journal.db"
            _make_foreign_db(db, app_id=0, user_version=1)
            result = BudgetLedger(db).doctor()
            self.assertFalse(result["ok"])
            self.assertTrue({"D03", "D04"} & set(result["failed"]))

    def test_doctor_fails_on_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "garbage.db"
            db.write_bytes(b"\x00not a database" * 50)
            result = BudgetLedger(db).doctor()
            self.assertFalse(result["ok"])
            self.assertIn("D02", result["failed"])

    def test_cli_doctor_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.db")
            self.assertEqual(main(["--db", db, "doctor"]), EXIT_INTEGRITY)
            self.assertEqual(main(["--db", db, "init"]), EXIT_OK)
            self.assertEqual(main(["--db", db, "doctor"]), EXIT_OK)

    def test_version_flag_and_subcommand_agree(self) -> None:
        # 다른 12개 도구처럼 `--version`을 받는다(argparse가 SystemExit(0)으로 끝난다).
        import contextlib
        import io

        from budgetctl import __version__

        for argv in (["--version"], ["version"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try:
                    code = main(argv)
                except SystemExit as exc:      # --version
                    code = exc.code
            self.assertEqual(EXIT_OK, code)
            self.assertIn(__version__, buf.getvalue())


class LimitUpdateTests(unittest.TestCase):
    """BC-04: 지정하지 않은 상한은 보존하고, 명시적 해제만 NULL로 만든다."""

    def test_partial_update_preserves_other_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.db"
            lg = BudgetLedger(db)
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", max_nano=parse_usd("5.00"), max_calls=10)
            lg.set_limit(scope_type="global", scope_key="global", max_nano=parse_usd("2.00"))
            status = lg.status()
            row = status["limits"][0]
            self.assertEqual(row["max_nano"], parse_usd("2.00"))
            self.assertEqual(row["max_calls"], 10)

            lg.set_limit(scope_type="global", scope_key="global", max_calls=None)
            row = lg.status()["limits"][0]
            self.assertEqual(row["max_nano"], parse_usd("2.00"))
            self.assertIsNone(row["max_calls"])

    def test_cli_limit_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.db")
            self.assertEqual(main(["--db", db, "init"]), EXIT_OK)
            self.assertEqual(main(["--db", db, "limit", "--max-usd", "5.00", "--max-calls", "10"]), EXIT_OK)
            self.assertEqual(main(["--db", db, "limit", "--max-usd", "2.00"]), EXIT_OK)
            lg = BudgetLedger(db)
            row = lg.status()["limits"][0]
            self.assertEqual((row["max_nano"], row["max_calls"]), (parse_usd("2.00"), 10))
            self.assertEqual(main(["--db", db, "limit", "--clear-max-calls"]), EXIT_OK)
            row = lg.status()["limits"][0]
            self.assertIsNone(row["max_calls"])

    def test_invalid_limits_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "l.db")
            lg.init_db()
            with self.assertRaises(UsageError):
                lg.set_limit(scope_type="global", scope_key="global", max_calls=0)
            with self.assertRaises(ConfigError):
                lg.set_limit(scope_type="global", scope_key="global", window_type="rolling", window_sec=0)
            with self.assertRaises(ConfigError):
                lg.set_limit(scope_type="global", scope_key="global", window_type="day", window_sec=60)


class StoreErrorMappingTests(unittest.TestCase):
    """BC-05: 락/busy는 BC-S501, 권한은 BC-S502, 손상은 BC-S504로 구분한다."""

    def test_mapping(self) -> None:
        busy = _as_store_error(sqlite3.OperationalError("database is locked"))
        self.assertIsInstance(busy, StoreBusy)
        self.assertEqual(busy.code, "BC-S501")

        readonly = _as_store_error(sqlite3.OperationalError("attempt to write a readonly database"))
        self.assertEqual(readonly.code, "BC-S502")

        corrupt = _as_store_error(sqlite3.DatabaseError("file is not a database"))
        self.assertEqual(corrupt.code, "BC-S504")

    @unittest.skipIf(os.name == "nt", "Windows locking semantics differ; mapping unit test covers BC-05")
    def test_init_on_locked_db_is_busy_not_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "locked.db"
            db.touch()
            holder = sqlite3.connect(str(db), isolation_level=None)
            holder.execute("BEGIN EXCLUSIVE")
            try:
                lg = BudgetLedger(db, busy_timeout_ms=50)
                with self.assertRaises(StoreBusy) as ctx:
                    lg.init_db()
                self.assertEqual(ctx.exception.code, "BC-S501")
            finally:
                holder.execute("ROLLBACK")
                holder.close()


class AtomicInitTests(unittest.TestCase):
    """BC-06: executescript 없이 문장별 DDL + 마지막 user_version, 실패 시 반쪽 스키마 없음."""

    def test_failed_ddl_leaves_no_partial_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "partial.db"
            broken = (
                "CREATE TABLE leaked (x INT)",
                "CREATE TABLE broken (",  # 구문 오류
            )
            with mock.patch.object(ledger_module, "SCHEMA_STATEMENTS", broken):
                with self.assertRaises(Exception):
                    BudgetLedger(db).init_db()
            app_id, uv, tables = _identity(db)
            self.assertEqual(app_id, 0)
            self.assertEqual(uv, 0)
            self.assertNotIn("leaked", tables)


class TimezoneWindowTests(unittest.TestCase):
    """BC-07: 일/월 창은 UTC가 아니라 설정 시간대(KST)의 벽시계 자정 기준."""

    def test_plan_boundary_examples(self) -> None:
        now = 1796560550  # 2026-12-06 21:35:50 KST
        self.assertEqual(_window_start("day", 0, now, KST), 1796482800)   # 12-06 00:00 KST
        self.assertEqual(_window_start("month", 0, now, KST), 1796050800)  # 12-01 00:00 KST
        self.assertEqual(_window_start("rolling", 3600, now, KST), 1796556950)
        self.assertEqual(_window_start("total", 0, now, KST), 0.0)

    def test_day_window_resets_at_kst_midnight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tz.db"
            lg = BudgetLedger(db, timezone_name=None, utc_offset_minutes=540)
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", window_type="day", max_nano=parse_usd("1.00"))
            late = _ts(2026, 12, 6, 23, 59, 59)
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=parse_usd("1.00"), now=late).allowed)
            self.assertFalse(lg.gate(job="j", model="test-model-a", est_nano=parse_usd("1.00"), now=late + 0.5).allowed)
            # KST 자정 직후에는 새 창이다.
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=parse_usd("1.00"), now=late + 2).allowed)

    def test_month_window_calendar_rollover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "tz2.db"
            lg = BudgetLedger(db, timezone_name=None, utc_offset_minutes=540)
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", window_type="month", max_nano=parse_usd("1.00"))
            dec31 = _ts(2026, 12, 31, 23, 0, 0)
            jan1 = _ts(2027, 1, 1, 0, 0, 1)
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.60"), now=dec31).allowed)
            self.assertFalse(
                lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.60"), now=dec31 + 60).allowed
            )
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.60"), now=jan1).allowed)


class TtlAndInputValidationTests(unittest.TestCase):
    """BC-A1/A3/A8/A9: ttl·window_sec·토큰·금액 경계 검증."""

    def test_ttl_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "ttl.db", reap_policy="void")
            lg.init_db()
            for bad in (0, -1, float("nan"), float("inf"), 86400.1, 90000):
                with self.subTest(bad=bad), self.assertRaises(UsageError) as ctx:
                    lg.gate(job="j", model="test-model-a", est_nano=0, ttl_sec=bad)
                self.assertEqual(ctx.exception.code, "BC-U005")
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=0, ttl_sec=1).allowed)
            self.assertTrue(lg.gate(job="j", model="test-model-a", est_nano=0, ttl_sec=86400).allowed)

    def test_void_policy_cannot_be_bypassed_by_negative_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "void.db", reap_policy="void")
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", max_nano=parse_usd("1.00"), max_calls=1)
            with self.assertRaises(UsageError):
                lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.90"), ttl_sec=-1)
            first = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.90"), ttl_sec=1, now=100.0)
            self.assertTrue(first.allowed)
            second = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.90"), now=200.0)
            self.assertFalse(second.allowed)

    def test_huge_tokens_rejected_not_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "tok.db")
            lg.init_db()
            with self.assertRaises(UsageError) as ctx:
                lg.gate(job="j", model="test-model-a", input_tokens=10**18)
            self.assertEqual(ctx.exception.code, "BC-U011")
            with self.assertRaises(UsageError):
                lg.gate(job="j", model="test-model-a", output_tokens=-1)

    def test_est_above_max_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "max.db")
            lg.init_db()
            with self.assertRaises(MoneyError) as ctx:
                lg.gate(job="j", model="test-model-a", est_nano=MAX_AMOUNT_NANO + 1)
            self.assertEqual(ctx.exception.code, "BC-E123")

    def test_failure_guard_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "f.db")
            lg.init_db()
            with self.assertRaises(UsageError):
                lg.record_failure(job="j", threshold=0)
            with self.assertRaises(UsageError):
                lg.record_failure(job="j", threshold=3, cooldown_sec=0)

    def test_cooldown_scope_keys_do_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "collide.db")
            lg.init_db()
            a = lg.record_failure(job="a", model="b:c", now=100.0)
            b = lg.record_failure(job="a:b", model="c", now=100.0)
            self.assertNotEqual(a["scope_key"], b["scope_key"])

    def test_rejection_reason_strips_terminal_escapes(self) -> None:
        self.assertNotIn("\x1b", ledger_module._safe("a\x1b[31mEVIL\x1b[0m"))
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "esc.db")
            lg.init_db()
            # 제어문자가 든 이름은 DB·사유에 들어가기 전에 거부된다.
            with self.assertRaises(UsageError) as ctx:
                lg.gate(job="j\x1b[31mEVIL", model="test-model-a", est_nano=0)
            self.assertEqual(ctx.exception.code, "BC-U010")


class IdempotencyTests(unittest.TestCase):
    """BC-A2: 멱등키 재사용이 상태를 무시한 무과금 통과가 되지 않는다."""

    def test_in_flight_hit_allowed_but_settled_hit_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "idem.db")
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", max_nano=parse_usd("1.00"), max_calls=1)
            first = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K", now=100.0)
            self.assertTrue(first.allowed)
            hit = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K", now=101.0)
            self.assertTrue(hit.idempotent_hit)
            self.assertEqual(hit.reservation_id, first.reservation_id)

            lg.settle(first.reservation_id, actual_nano=parse_usd("0.10"), now=102.0)
            reused = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K", now=103.0)
            self.assertFalse(reused.allowed)
            self.assertEqual(reused.code, "BC-D005")
            self.assertEqual(lg.status()["reservations"], {"settled": 1})

    def test_settled_estimated_key_is_not_free_forever(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "idem2.db")
            lg.init_db()
            first = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K2", ttl_sec=1, now=100.0)
            lg.reap_expired(now=200.0)
            reused = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K2", now=201.0)
            self.assertFalse(reused.allowed)
            self.assertEqual(reused.code, "BC-D005")
            self.assertEqual(first.reservation_id, reused.reservation_id)

    def test_void_key_can_make_new_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "idem3.db")
            lg.init_db()
            first = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K3", now=100.0)
            lg.void(first.reservation_id, now=101.0)
            second = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.10"), idem_key="K3", now=102.0)
            self.assertTrue(second.allowed)
            self.assertNotEqual(second.reservation_id, first.reservation_id)


class ModelAndPricingTests(unittest.TestCase):
    """BC-A4/A5: 모델명 정규화·미등록 모델 거절·price set/list."""

    def test_model_whitespace_is_normalized_for_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "m.db")
            lg.init_db()
            lg.set_limit(scope_type="model", scope_key="gpt-4o-mini", window_type="day", max_nano=parse_usd("0.10"))
            d = lg.gate(job="j", model="gpt-4o-mini ", est_nano=parse_usd("5.00"), now=100.0)
            self.assertFalse(d.allowed)
            self.assertEqual(d.code, "BC-D003")
            self.assertEqual(d.scope_usage[0]["scope"], "model:gpt-4o-mini/day")

    def test_unknown_model_with_explicit_estimate_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "m2.db")
            lg.init_db()
            for est in (0, parse_usd("0.10")):
                with self.subTest(est=est), self.assertRaises(PricingError):
                    lg.gate(job="j", model="totally-unknown-model", est_nano=est)

    def test_price_set_changes_estimation_and_listing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "p.db"
            lg = BudgetLedger(db)
            lg.init_db()
            self.assertEqual(main(["--db", str(db), "price", "set", "my-model", "--in", "0.25", "--out", "1.00"]), EXIT_OK)
            d = lg.gate(job="j", model="my-model", input_tokens=1_000_000, output_tokens=0, now=100.0)
            self.assertEqual(d.est_nano, parse_usd("0.25"))
            entries = {row["model"]: row for row in lg.list_prices()}
            self.assertEqual(entries["my-model"]["source"], "db")
            self.assertEqual(entries["my-model"]["input_nano_per_1m"], parse_usd("0.25"))
            self.assertEqual(main(["--db", str(db), "price", "list", "--json"]), EXIT_OK)

    def test_price_set_normalizes_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "p2.db")
            lg.init_db()
            lg.set_price("  my-model  ", 1, 2)
            self.assertTrue(lg.load_pricing().has("my-model"))


class LateSettlementTests(unittest.TestCase):
    """BC-A7: reap(settle_est) 뒤 실측 settle이 BC-E302로 버려지지 않고 drift에 반영된다."""

    def test_actual_settle_reconciles_estimated_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "late.db")
            lg.init_db()
            d = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.50"), ttl_sec=1, now=100.0)
            self.assertEqual(lg.reap_expired(now=200.0), 1)
            before = lg.drift()
            self.assertEqual(before["count"], 0)
            self.assertEqual(before["skipped_estimated"], 1)

            res = lg.settle(d.reservation_id, actual_nano=parse_usd("0.90"), now=201.0)
            self.assertTrue(res["reconciled"])
            self.assertTrue(any("BC-W030" in w for w in res["warnings"]))

            after = lg.drift()
            self.assertEqual(after["count"], 1)
            self.assertEqual(after["total_est_nano"], parse_usd("0.50"))
            self.assertEqual(after["total_actual_nano"], parse_usd("0.90"))
            self.assertEqual(after["p50_ratio"], 1.8)

            again = lg.settle(d.reservation_id, actual_nano=parse_usd("0.90"), now=202.0)
            self.assertTrue(again["idempotent"])
            with self.assertRaises(Exception):
                lg.settle(d.reservation_id, actual_nano=parse_usd("0.95"), now=203.0)

    def test_same_amount_after_reap_also_reconciles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "late2.db")
            lg.init_db()
            d = lg.gate(job="j", model="test-model-a", est_nano=parse_usd("0.50"), ttl_sec=1, now=100.0)
            lg.reap_expired(now=200.0)
            res = lg.settle(d.reservation_id, actual_nano=parse_usd("0.50"), now=201.0)
            self.assertTrue(res["reconciled"])
            self.assertEqual(lg.drift()["count"], 1)


class CLIContractTests(unittest.TestCase):
    """CLI 계약: argparse 오류 exit 1, traceback 없음, 구조화된 오류."""

    def test_argparse_errors_exit_1_not_2(self) -> None:
        self.assertEqual(main(["bogus-command"]), EXIT_USAGE)
        self.assertEqual(main(["gate", "--job", "j"]), EXIT_USAGE)
        self.assertEqual(main(["--db", "/tmp/x.db", "limit", "--max-usd", "1_000"]), EXIT_USAGE)

    def test_structured_errors_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "nope.db")
            self.assertEqual(main(["--db", db, "status"]), EXIT_INTEGRITY)
            self.assertFalse(Path(db).exists())
            self.assertEqual(main(["--db", db, "init"]), EXIT_OK)
            self.assertEqual(main(["--db", db, "settle", "res_deadbeef", "--actual-usd", "0.10"]), EXIT_RESERVATION)

    def test_cli_flow_and_global_db_option(self) -> None:
        self.assertEqual(main(["selftest"]), EXIT_OK)
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.db")
            self.assertEqual(main(["--db", db, "init"]), EXIT_OK)
            self.assertEqual(main(["--db", db, "doctor"]), EXIT_OK)
            self.assertEqual(main(["limit", "--db", db, "--max-usd", "0.50"]), EXIT_OK)
            self.assertEqual(
                main(["--db", db, "gate", "--job", "c1", "--model", "test-model-a", "--est-usd", "0.40"]),
                EXIT_OK,
            )
            self.assertEqual(
                main(["gate", "--db", db, "--job", "c1", "--model", "test-model-a", "--est-usd", "0.40"]),
                EXIT_DENIED,
            )


class LauncherTests(unittest.TestCase):
    """bin/ 런처: POSIX에서 실행되고, .cmd는 CRLF만 쓴다(cmd 파서가 LF에서 깨진다)."""

    ROOT = Path(__file__).resolve().parent.parent

    def test_posix_launcher_is_executable_and_runs(self) -> None:
        sh = self.ROOT / "bin" / "budgetctl"
        self.assertTrue(sh.is_file())
        if os.name != "posix":
            self.skipTest("POSIX 실행 권한은 POSIX에서만 검사합니다")
        self.assertTrue(os.access(sh, os.X_OK), "bin/budgetctl에 실행 권한이 없다")
        out = subprocess.run([str(sh), "--version"], capture_output=True, text=True, timeout=60)
        self.assertEqual(0, out.returncode, out.stderr)
        self.assertIn("budgetctl", out.stdout)

    def test_windows_launcher_uses_crlf_only(self) -> None:
        raw = (self.ROOT / "bin" / "budgetctl.cmd").read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        text = raw.decode("utf-8")
        invocations = [line.strip() for line in text.splitlines() if "-m budgetctl" in line]
        self.assertEqual(["%PY% -m budgetctl %*"], invocations)


if __name__ == "__main__":
    unittest.main()
