"""T-P01~T-P20 — 사다리·세션·행동표·판정 순서(§4.5, §6.2~§6.5)."""

from __future__ import annotations

import unittest

from support import NOW

from quota_pool_guard.errors import ConfigError, PolicyError
from quota_pool_guard.models import (
    Allocation,
    Anomaly,
    Hold,
    Ladder,
    Plan,
    Pool,
    Reason,
    SessionLevel,
    WindowReading,
)
from quota_pool_guard.params import Freshness, PolicyParams, QuotaParams, Thresholds
from quota_pool_guard.policy import (
    decide,
    ladder_for,
    pool_action,
    session_level,
)

TH = Thresholds()
FRESH = Freshness()


def plan_for(pool: str, budget: int, *, remaining: int = 500_000) -> Plan:
    allocations = tuple(
        Allocation(candidate.value, budget if candidate.value == pool else 0, 0, budget,
                   index + 1, "test")
        for index, candidate in enumerate(Pool)
    )
    return Plan(
        plan_id="a" * 32, created_at=NOW, snapshot_id="b" * 32,
        policy_version="qpg-policy/1", ladder="normal", weekly_used_ppm=1_000_000 - remaining,
        weekly_remaining_ppm=remaining, session_used_ppm=None, burn_day_ppm=0, horizon_days=7,
        distributable_ppm=remaining, allocations=allocations, created_by="test",
    )


def weekly(used: int, *, captured_at: int | None = None, reset_at: int | None = None) -> WindowReading:
    return WindowReading("weekly", used, NOW if captured_at is None else captured_at, reset_at,
                         "c" * 32, "manual")


def session(used: int, *, captured_at: int | None = None) -> WindowReading:
    return WindowReading("session5h", used, NOW if captured_at is None else captured_at, None,
                         "d" * 32, "manual")


def core(**kwargs):
    defaults = dict(
        pool=Pool.DUET_ROUTINE, now=NOW, weekly=weekly(500_000), session=None,
        thresholds=TH, freshness=FRESH, plan=plan_for("duet-routine", 100_000),
        active_holds=(), pool_enabled=True, pool_used_ppm=0, est_ppm=1_000, anomaly=None,
    )
    defaults.update(kwargs)
    return decide(**defaults)


class PolicyTest(unittest.TestCase):
    def test_p01_ladder_boundaries(self) -> None:
        cases = {
            300_000: Ladder.NORMAL,
            299_999: Ladder.GUARDED,
            150_000: Ladder.GUARDED,
            149_999: Ladder.TIGHT,
            50_000: Ladder.TIGHT,
            49_999: Ladder.CRITICAL,
        }
        for remaining, expected in cases.items():
            self.assertEqual(ladder_for(remaining, TH), expected, remaining)

    def test_p02_ladder_unknown(self) -> None:
        self.assertEqual(ladder_for(None, TH), Ladder.UNKNOWN)

    def test_p03_session_levels(self) -> None:
        cases = {799_999: SessionLevel.OK, 800_000: SessionLevel.HIGH,
                 949_999: SessionLevel.HIGH, 950_000: SessionLevel.CRITICAL}
        for used, expected in cases.items():
            self.assertEqual(session_level(used, TH), expected, used)
        self.assertEqual(session_level(None, TH), SessionLevel.UNKNOWN)

    def test_p04_action_table(self) -> None:
        expected = {
            ("normal", "ok"): {"cc-interactive": "allow", "cc-headless": "allow",
                               "duet-brief": "allow", "duet-routine": "allow"},
            ("guarded", "ok"): {"cc-interactive": "allow", "cc-headless": "allow",
                                "duet-brief": "throttle", "duet-routine": "hold"},
            ("tight", "ok"): {"cc-interactive": "allow", "cc-headless": "allow",
                              "duet-brief": "hold", "duet-routine": "hold"},
            ("critical", "ok"): {"cc-interactive": "allow", "cc-headless": "hold",
                                 "duet-brief": "hold", "duet-routine": "hold"},
            ("normal", "high"): {"cc-interactive": "allow", "cc-headless": "hold",
                                 "duet-brief": "hold", "duet-routine": "hold"},
            ("normal", "critical"): {"cc-interactive": "allow", "cc-headless": "hold",
                                     "duet-brief": "hold", "duet-routine": "hold"},
            ("guarded", "high"): {"cc-interactive": "allow", "cc-headless": "hold",
                                  "duet-brief": "hold", "duet-routine": "hold"},
            ("tight", "critical"): {"cc-interactive": "allow", "cc-headless": "hold",
                                    "duet-brief": "hold", "duet-routine": "hold"},
            ("critical", "high"): {"cc-interactive": "allow", "cc-headless": "hold",
                                   "duet-brief": "hold", "duet-routine": "hold"},
        }
        for (ladder_name, level_name), row in expected.items():
            ladder = Ladder(ladder_name)
            level = SessionLevel(level_name)
            for pool_name, action in row.items():
                actual, rule = pool_action(ladder, level, Pool.parse(pool_name))
                self.assertEqual(actual, action, (ladder_name, level_name, pool_name, rule))

    def test_p05_throttle_rule_is_none(self) -> None:
        action, rule = pool_action(Ladder.GUARDED, SessionLevel.OK, Pool.DUET_BRIEF)
        self.assertEqual((action, rule), ("throttle", None))

    def test_p06_interactive_never_held(self) -> None:
        for ladder in (Ladder.NORMAL, Ladder.GUARDED, Ladder.TIGHT, Ladder.CRITICAL):
            action, _ = pool_action(ladder, SessionLevel.OK, Pool.CC_INTERACTIVE)
            self.assertEqual(action, "allow", ladder)

    def test_p07_anomaly_overrides_duet(self) -> None:
        action, rule = pool_action(Ladder.NORMAL, SessionLevel.OK, Pool.DUET_BRIEF,
                                   anomaly_critical=True)
        self.assertEqual((action, rule), ("hold", "QPG-R09"))
        action, rule = pool_action(Ladder.CRITICAL, SessionLevel.OK, Pool.DUET_ROUTINE,
                                   anomaly_critical=True)
        self.assertEqual((action, rule), ("hold", "QPG-R01"))

    def test_p08_no_weekly(self) -> None:
        result = core(weekly=None)
        self.assertEqual(result.verdict, "fail_closed")
        self.assertEqual(result.rule, "fail_closed_no_snapshot")
        self.assertIsNone(result.expires_at)

    def test_p09_stale_weekly(self) -> None:
        stale = weekly(500_000, captured_at=NOW - 21_601)
        result = core(weekly=stale)
        self.assertEqual(result.rule, "fail_closed_stale_weekly")
        allowed = core(weekly=stale, allow_stale=True)
        self.assertIn("QPG-W003", allowed.warnings)
        self.assertNotEqual(allowed.verdict, "fail_closed")

    def test_p10_explicit_hold_wins(self) -> None:
        hold = Hold("e" * 32, "duet-routine", "manual", NOW, NOW + 600, "테스트 동결 사유",
                    "local-user", None, {})
        result = core(active_holds=(hold,))
        self.assertEqual((result.verdict, result.rule), ("hold", "QPG-R07"))
        self.assertEqual(result.expires_at, hold.expires_at)

    def test_p11_disabled_pool(self) -> None:
        result = core(pool_enabled=False)
        self.assertEqual((result.verdict, result.rule), ("hold", "QPG-R08"))
        self.assertEqual(result.expires_at, NOW + PolicyParams().policy_hold_minutes * 60)

    def test_p12_est_equals_headroom_allows(self) -> None:
        result = core(plan=plan_for("duet-routine", 60_000), pool_used_ppm=55_000, est_ppm=5_000)
        self.assertEqual(result.verdict, "allow")
        self.assertEqual(result.headroom_ppm, 5_000)

    def test_p13_est_over_headroom_holds(self) -> None:
        result = core(plan=plan_for("duet-routine", 60_000), pool_used_ppm=55_000, est_ppm=5_001)
        self.assertEqual((result.verdict, result.rule), ("hold", "QPG-R06"))

    def test_p14_r06_uses_weekly_reset(self) -> None:
        reset_at = NOW + 3_600
        result = core(
            weekly=weekly(500_000, reset_at=reset_at),
            plan=plan_for("duet-routine", 60_000), pool_used_ppm=60_000, est_ppm=5_000,
        )
        self.assertEqual(result.rule, "QPG-R06")
        self.assertEqual(result.expires_at, reset_at)

    def test_p15_est_default_per_pool(self) -> None:
        params = PolicyParams()
        result = core(pool=Pool.DUET_BRIEF, plan=plan_for("duet-brief", 100_000), est_ppm=None,
                      policy=params)
        self.assertEqual(result.verdict, "allow")
        brief_default = params.est_for(Pool.DUET_BRIEF)
        self.assertEqual(brief_default, 2_000)

    def test_p16_est_out_of_range(self) -> None:
        with self.assertRaises(PolicyError) as caught:
            core(est_ppm=100_001)
        self.assertEqual(caught.exception.code, "QPG-E409")

    def test_p17_reason_order(self) -> None:
        result = core(plan=plan_for("duet-routine", 60_000), pool_used_ppm=55_000, est_ppm=5_001)
        codes = [reason.code for reason in result.reasons]
        self.assertEqual(codes[:2], ["ladder", "session"])
        self.assertIn("budget", codes)
        self.assertEqual(codes[-1], "QPG-R06")

    def test_p18_warnings_sorted_unique(self) -> None:
        stale = weekly(500_000, captured_at=NOW - 21_601)
        result = core(weekly=stale, allow_stale=True, pool_used_ppm=None)
        self.assertEqual(list(result.warnings), sorted(set(result.warnings)))
        self.assertIn("QPG-W003", result.warnings)
        self.assertIn("QPG-W006", result.warnings)

    def test_p19_session_critical(self) -> None:
        for pool in (Pool.DUET_ROUTINE, Pool.DUET_BRIEF):
            result = core(pool=pool, session=session(950_000),
                          plan=plan_for(pool.value, 100_000))
            self.assertEqual((result.verdict, result.rule), ("hold", "QPG-R05"), pool)

    def test_p20_conversion_requires_config(self) -> None:
        quota = QuotaParams()
        self.assertIsNone(quota.cost_to_ppm(1_000))
        with self.assertRaises(ConfigError) as caught:
            quota.require_ppm(1_000)
        self.assertEqual(caught.exception.code, "QPG-E206")
        enabled = QuotaParams(weekly_nano=100_000_000_000)
        self.assertEqual(enabled.cost_to_ppm(5_000_000_000), 50_000)


if __name__ == "__main__":
    unittest.main()
