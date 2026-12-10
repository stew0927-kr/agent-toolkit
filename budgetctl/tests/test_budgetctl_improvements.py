"""budgetctl 개선 회귀 테스트.

- 시계가 뒤로 간 상황(미래 started_at 행)이 창 합산을 오염시키지 않는다(PLAN §17.3).
- --db 가 디렉터리일 때 SQLite 잡음 대신 사용법 오류로 알려 준다.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from budgetctl.cli import main
from budgetctl.errors import EXIT_USAGE, UsageError
from budgetctl.ledger import BudgetLedger
from budgetctl.money import parse_usd


class ClockSkewWindowTests(unittest.TestCase):
    def test_future_started_rows_are_not_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "skew.db")
            lg.init_db()
            lg.set_limit(scope_type="global", scope_key="global", window_type="total", max_nano=parse_usd("1.00"))

            # 호스트 A의 시계는 200, 호스트 B의 시계는 100 — B의 gate가 A의 예약을 자기 창에 넣으면 안 된다.
            future = lg.gate(job="a", model="test-model-a", est_nano=parse_usd("0.80"), now=200.0)
            self.assertTrue(future.allowed)

            earlier = lg.gate(job="b", model="test-model-a", est_nano=parse_usd("0.80"), now=100.0)
            self.assertTrue(earlier.allowed, earlier.reason)

            # 같은 시각(200)에서는 미래 행이 아니므로 다시 합산된다.
            same_time = lg.gate(job="c", model="test-model-a", est_nano=parse_usd("0.80"), now=200.0)
            self.assertFalse(same_time.allowed)
            self.assertEqual(same_time.code, "BC-D003")

    def test_reservation_started_now_still_counts_for_its_own_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lg = BudgetLedger(Path(tmp) / "now.db")
            lg.init_db()
            lg.set_limit(scope_type="job", scope_key="j", window_type="rolling", window_sec=60, max_calls=1)
            first = lg.gate(job="j", model="test-model-a", est_nano=0, now=100.0)
            self.assertTrue(first.allowed)
            second = lg.gate(job="j", model="test-model-a", est_nano=0, now=100.5)
            self.assertFalse(second.allowed)
            self.assertEqual(second.code, "BC-D004")


class DirectoryDbPathTests(unittest.TestCase):
    def test_ledger_rejects_directory_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UsageError) as ctx:
                BudgetLedger(Path(tmp))
            self.assertEqual(ctx.exception.code, "BC-U012")

    def test_cli_reports_usage_error_not_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["--db", tmp, "status"]), EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
