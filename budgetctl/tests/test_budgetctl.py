"""budgetctl 포괄 테스트 (나노달러 정밀도, 동시 16스레드 경합, 킬 스위치, reap, 쿨다운, drift, DB 보호)."""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from budgetctl.cli import main
from budgetctl.errors import (
    EXIT_DENIED,
    EXIT_INTEGRITY,
    EXIT_OK,
    EXIT_USAGE,
    IntegrityError,
    MoneyError,
    PricingError,
    ReservationError,
    UsageError,
)
from budgetctl.ledger import APPLICATION_ID, BudgetLedger
from budgetctl.money import format_usd, parse_usd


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


class LedgerConcurrencyAndSafetyTests(unittest.TestCase):
    def test_16_threads_concurrent_gate_never_exceeds_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "budget.db"
            lg = BudgetLedger(db)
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
            lg.record_failure(job="j", model="m1", threshold=3, cooldown_sec=60.0, now=100.0)
            lg.record_failure(job="j", model="m1", threshold=3, cooldown_sec=60.0, now=101.0)
            lg.record_failure(job="j", model="m1", threshold=3, cooldown_sec=60.0, now=102.0)
            d = lg.gate(job="j", model="m1", est_nano=parse_usd("0.10"), now=110.0)
            self.assertFalse(d.allowed)
            self.assertEqual(d.code, "BC-D002")

            lg.record_ok(job="j", model="m1", now=111.0)
            d_ok = lg.gate(job="j", model="m1", est_nano=parse_usd("0.10"), idem_key="k1", now=112.0)
            self.assertTrue(d_ok.allowed)
            d_idem = lg.gate(job="j", model="m1", est_nano=parse_usd("0.10"), idem_key="k1", now=113.0)
            self.assertTrue(d_idem.idempotent_hit)
            self.assertEqual(d_idem.reservation_id, d_ok.reservation_id)
            with self.assertRaises(UsageError):
                lg.gate(job="j", model="m1", est_nano=parse_usd("0.20"), idem_key="k1", now=114.0)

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


class CLITests(unittest.TestCase):
    def test_cli_flow_and_global_db_option(self) -> None:
        self.assertEqual(main(["selftest"]), EXIT_OK)
        self.assertEqual(main(["doctor"]), EXIT_OK)
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "cli.db")
            self.assertEqual(main(["--db", db, "init"]), EXIT_OK)
            self.assertEqual(main(["limit", "--db", db, "--max-usd", "0.50"]), EXIT_OK)
            self.assertEqual(
                main(["--db", db, "gate", "--job", "c1", "--model", "test-model-a", "--est-usd", "0.40"]),
                EXIT_OK,
            )
            self.assertEqual(
                main(["gate", "--db", db, "--job", "c1", "--model", "test-model-a", "--est-usd", "0.40"]),
                EXIT_DENIED,
            )


if __name__ == "__main__":
    unittest.main()
