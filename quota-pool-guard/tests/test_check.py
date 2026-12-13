"""T-K01~T-K25 — `check` 판정 경로·종료 코드(§6.5, §9.5)."""

from __future__ import annotations

import unittest

import support
from support import LedgerTest

from quota_pool_guard.config import load_config
from quota_pool_guard.models import Pool


class CheckTest(LedgerTest):
    def _weekly(self, ledger, remaining: int, *, session: int | None = None,
                at: int | None = None):
        return self.snapshot(ledger, weekly=1_000_000 - remaining, session=session, at=at)

    def test_k01_allow_normal(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, now=self.now)
        self.assertEqual(decision.verdict, "allow")
        self.assertEqual(decision.rule, "allow_ok")
        self.assertEqual(decision.exit_code(), 0)

    def test_k02_missing_plan_created(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        self.assertIsNone(ledger.latest_plan(now=self.now))
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertIsNotNone(decision.plan_id)
        self.assertEqual(support.row_count(ledger.store.raw, "plans"), 1)

    def test_k03_no_write_without_plan(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        before = (support.row_count(ledger.store.raw, "plans"),
                  support.row_count(ledger.store.raw, "decisions"))
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now, write=False)
        after = (support.row_count(ledger.store.raw, "plans"),
                 support.row_count(ledger.store.raw, "decisions"))
        self.assertEqual(decision.rule, "fail_closed_no_plan")
        self.assertEqual(decision.exit_code(), 4)
        self.assertEqual(before, after)

    def test_k04_routine_hold(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 299_999)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R01"))
        self.assertEqual(decision.exit_code(), 3)

    def test_k05_brief_hold(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 149_999)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R02"))

    def test_k06_headless_hold(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 49_999)
        decision = ledger.check(pool=Pool.CC_HEADLESS, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R03"))

    def test_k07_interactive_protected(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 49_999)
        decision = ledger.check(pool=Pool.CC_INTERACTIVE, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("allow", "QPG-R10"))
        self.assertIn("QPG-W020", decision.warnings)

    def test_k08_session_high_holds(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 500_000, session=800_000)
        for pool in (Pool.CC_HEADLESS, Pool.DUET_BRIEF, Pool.DUET_ROUTINE):
            decision = ledger.check(pool=pool, now=self.now)
            self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R04"), pool)

    def test_k09_session_critical_interactive(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 500_000, session=950_000)
        decision = ledger.check(pool=Pool.CC_INTERACTIVE, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("allow", "QPG-R10"))

    def test_k10_explicit_freeze(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 500_000)
        freeze = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="테스트 동결 사유",
                               minutes=60, now=self.now)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, now=self.now + 60)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R07"))
        self.assertEqual(decision.expires_at, freeze.hold.expires_at)
        self.assertEqual(decision.hold_id, freeze.hold.hold_id)

    def test_k11_disabled_pool(self) -> None:
        support.make_config(self.tmp, {
            "version": 1, "db_path": "qpg.db",
            "pools": {"duet-brief": {"enabled": False}},
        })
        config = load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        ledger = self.open_ledger(config=config)
        self._weekly(ledger, 900_000)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R08"))

    def test_k12_est_over_headroom(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 500_000)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, est_ppm=100_000, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R06"))

    def test_k13_est_equals_headroom(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 500_000)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, est_ppm=50_000, now=self.now)
        self.assertEqual(decision.verdict, "allow")
        self.assertEqual(decision.headroom_ppm, 50_000)

    def test_k14_stale_weekly(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000, at=self.now - 21_601)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual(decision.rule, "fail_closed_stale_weekly")
        self.assertEqual(decision.exit_code(), 4)

    def test_k15_allow_stale(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000, at=self.now - 21_601)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now, allow_stale=True)
        self.assertIn("QPG-W003", decision.warnings)
        self.assertNotEqual(decision.verdict, "fail_closed")

    def test_k16_no_session_no_warning(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertNotIn("QPG-W004", decision.warnings)

    def test_k17_stale_session(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, session=100_000, at=self.now - 7_200)
        self._weekly(ledger, 900_000, at=self.now)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertIn("QPG-W004", decision.warnings)
        self.assertIsNone(decision.session_used_ppm)

    def test_k18_pool_used_unknown(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertIn("QPG-W006", decision.warnings)
        self.assertIsNone(decision.pool_used_ppm)
        self.assertEqual(decision.headroom_ppm, decision.pool_budget_ppm)

    def test_k19_two_checks_append(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        ledger.check(pool=Pool.DUET_BRIEF, now=self.now + 1)
        self.assertEqual(support.row_count(ledger.store.raw, "decisions"), 2)

    def test_k20_hold_has_expiry(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 299_999)
        decision = ledger.check(pool=Pool.DUET_ROUTINE, now=self.now)
        row = ledger.store.raw.execute(
            "SELECT expires_at, at FROM decisions WHERE decision_id = ?", (decision.decision_id,)
        ).fetchone()
        self.assertGreater(row["expires_at"], row["at"])
        policy_minutes = (row["expires_at"] - row["at"]) // 60
        self.assertEqual(policy_minutes, 720)

    def test_k21_json_envelope(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        code, out, err = support.cli(
            "check", "--pool", "duet-brief", "--json", "--db", str(self.config.db_path),
            cwd=self.tmp,
        )
        self.assertIn(code, (0, 3, 4), err)
        payload = support.envelope(out)
        self.assertEqual(payload["schema"], "qpg-cli/1")
        for key in ("schema", "ok", "command", "at", "data", "error", "warnings"):
            self.assertIn(key, payload)

    def test_k22_exit_codes(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        allow = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual(allow.exit_code(), 0)
        self._weekly(ledger, 299_999, at=self.now + 1)
        hold = ledger.check(pool=Pool.DUET_ROUTINE, now=self.now + 1)
        self.assertEqual(hold.exit_code(), 3)
        other = self.tmp / "other"
        other.mkdir()
        empty = self.open_ledger(create=True, config=support.base_config(other))  # 새 원장
        closed = empty.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual(closed.exit_code(), 4)

    def test_k23_anomaly_critical_holds_brief(self) -> None:
        ledger = self.open_ledger()
        self._weekly(ledger, 900_000)
        ledger.store.raw.execute(
            "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
            " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence,"
            " snapshot_id, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("a" * 32, self.now - 60, "weekly", self.now - 86_400, 90_000, 25_000, 3_600_000,
             "critical", "[]", "brief_checkin", "low", None, self.now * 1000),
        )
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual((decision.verdict, decision.rule), ("hold", "QPG-R09"))

    def test_k24_numbers_match_sources(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=640_000, session=120_000)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertEqual(decision.weekly_remaining_ppm, 360_000)
        self.assertEqual(decision.session_used_ppm, 120_000)
        self.assertEqual(decision.est_ppm, 2_000)
        plan = ledger.latest_plan(now=self.now)
        self.assertEqual(decision.pool_budget_ppm, plan.allocation(Pool.DUET_BRIEF).budget_ppm)

    def test_k25_session_decrease_warns(self) -> None:
        ledger = self.open_ledger()
        self.snapshot(ledger, session=100_000, at=self.now - 3_600)
        self._weekly(ledger, 900_000, session=50_000, at=self.now)
        decision = ledger.check(pool=Pool.DUET_BRIEF, now=self.now)
        self.assertIn("QPG-W009", decision.warnings)
        self.assertIn(decision.verdict, ("allow", "hold"))


if __name__ == "__main__":
    unittest.main()
