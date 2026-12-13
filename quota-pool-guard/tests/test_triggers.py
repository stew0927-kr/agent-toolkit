"""T-G01~T-G25 — append-only·도메인 불변식·REPLACE 우회 차단(§5.4)."""

from __future__ import annotations

import sqlite3
import unittest

import support
from support import LedgerTest

SNAPSHOT_SQL = (
    "INSERT INTO snapshots (snapshot_id, captured_at, weekly_used_ppm, session_used_ppm,"
    " weekly_reset_at, session_reset_at, promo_credit_micro, plan_limit_micro,"
    " paid_credit_micro, source, source_ref, note, origin_sha256, created_ms)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
DECISION_SQL = (
    "INSERT INTO decisions (decision_id, at, pool, verdict, rule, reasons_json, snapshot_id,"
    " plan_id, weekly_remaining_ppm, session_used_ppm, pool_budget_ppm, pool_used_ppm,"
    " headroom_ppm, est_ppm, hold_id, expires_at, actor, note, created_ms)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
HOLD_SQL = (
    "INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason, actor,"
    " decision_id, scope_json, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)"
)
EVENT_SQL = (
    "INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano, input_tokens,"
    " output_tokens, cached_tokens, lost_tokens, model, job, window_kind, raw_ref, created_ms)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
ANOMALY_SQL = (
    "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
    " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence, snapshot_id,"
    " created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
PLAN_SQL = (
    "INSERT INTO plans (plan_id, created_at, snapshot_id, policy_version, ladder,"
    " weekly_used_ppm, weekly_remaining_ppm, session_used_ppm, burn_day_ppm, horizon_days,"
    " distributable_ppm, payload_json, payload_sha256, created_by)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)
ALLOCATION_SQL = (
    "INSERT INTO allocations (plan_id, pool, budget_ppm, floor_ppm, cap_ppm, priority, rationale)"
    " VALUES (?,?,?,?,?,?,?)"
)
RELEASE_SQL = (
    "INSERT INTO releases (release_id, hold_id, released_at, reason, actor, created_ms)"
    " VALUES (?,?,?,?,?,?)"
)
EFFECT_SQL = (
    "INSERT INTO freeze_effects (hold_id, target_tool, target_id, action, command, created_ms)"
    " VALUES (?,?,?,?,?,?)"
)


class TriggerTest(LedgerTest):
    def setUp(self) -> None:
        super().setUp()
        self.ledger = self.open_ledger()
        self.con = self.ledger.store.raw
        self.now = self.now

    # --- 행 만들기 ----------------------------------------------------
    def add_snapshot(self, sid: str = "a" * 32, origin: str = "b" * 64,
                     weekly: int = 1_000) -> None:
        self.con.execute(
            SNAPSHOT_SQL,
            (sid, self.now, weekly, None, None, None, None, None, None, "manual",
             None, None, origin, self.now * 1000),
        )

    def add_decision(self, did: str = "c" * 32, verdict: str = "allow",
                     rule: str = "allow_ok", expires_at: int | None = None) -> None:
        self.con.execute(
            DECISION_SQL,
            (did, self.now, "duet-brief", verdict, rule, "[]", None, None, None, None,
             None, None, None, 100, None, expires_at, "local-user", None, self.now * 1000),
        )

    def add_hold(self, hid: str = "d" * 32, created: int | None = None,
                 expires: int | None = None, pool: str = "duet-brief") -> None:
        created = self.now if created is None else created
        expires = created + 3_600 if expires is None else expires
        self.con.execute(
            HOLD_SQL,
            (hid, pool, "manual", created, expires, "테스트 동결 사유", "local-user", None,
             "{}", self.now * 1000),
        )

    def add_event(self, eid: str = "e" * 32, key: str = "f" * 64) -> None:
        self.con.execute(
            EVENT_SQL,
            (eid, self.now, "manual", key, None, 1, None, None, None, None, None, None,
             "unknown", None, self.now * 1000),
        )

    def add_anomaly(self, aid: str = "a1" * 16, day: int = 1, severity: str = "warning",
                    ratio: int = 2_100_000) -> None:
        self.con.execute(
            ANOMALY_SQL,
            (aid, self.now, "weekly", day, 50_000, 20_000, ratio, severity, "[]",
             "unknown", "low", None, self.now * 1000),
        )

    def add_plan(self, pid: str = "b1" * 16) -> None:
        self.con.execute(
            PLAN_SQL,
            (pid, self.now, None, "qpg-policy/1", "normal", 100_000, 900_000, None, 0, 7,
             850_000, "{}", "0" * 64, "local-user"),
        )

    def add_allocation(self, pid: str = "b1" * 16, pool: str = "duet-brief") -> None:
        self.con.execute(ALLOCATION_SQL, (pid, pool, 10_000, 0, 10_000, 1, "test"))

    def _blocked(self, sql: str, params: tuple = ()) -> bool:
        try:
            self.con.execute(sql, params)
        except sqlite3.IntegrityError:
            return True
        return False

    # --- T-G01~T-G11 ---------------------------------------------------
    def test_g01_update_snapshots(self) -> None:
        self.add_snapshot()
        self.assertTrue(self._blocked("UPDATE snapshots SET weekly_used_ppm = 1"))

    def test_g02_delete_snapshots(self) -> None:
        self.add_snapshot()
        self.assertTrue(self._blocked("DELETE FROM snapshots"))
        self.assertEqual(support.row_count(self.con, "snapshots"), 1)

    def test_g03_replace_snapshot_pk(self) -> None:
        self.add_snapshot()
        blocked = self._blocked(
            SNAPSHOT_SQL,
            ("a" * 32, self.now, 2_000, None, None, None, None, None, None, "manual",
             None, None, "b" * 64, self.now * 1000),
        )
        self.assertTrue(blocked)
        self.assertEqual(support.row_count(self.con, "snapshots"), 1)

    def test_g04_replace_decision_pk(self) -> None:
        self.add_decision()
        blocked = self._blocked(
            DECISION_SQL,
            ("c" * 32, self.now, "duet-brief", "allow", "allow_ok", "[]", None, None, None,
             None, None, None, None, 100, None, None, "local-user", None, self.now * 1000),
        )
        self.assertTrue(blocked)

    def test_g05_replace_hold_pk(self) -> None:
        self.add_hold()
        blocked = self._blocked(
            HOLD_SQL,
            ("d" * 32, "duet-brief", "manual", self.now, self.now + 60, "테스트 동결 사유",
             "local-user", None, "{}", self.now * 1000),
        )
        self.assertTrue(blocked)

    def test_g06_replace_event_pk(self) -> None:
        self.add_event()
        blocked = self._blocked(
            EVENT_SQL,
            ("e" * 32, self.now, "manual", "f" * 64, None, 9, None, None, None, None, None,
             None, "unknown", None, self.now * 1000),
        )
        self.assertTrue(blocked)

    def test_g07_replace_anomaly_pk(self) -> None:
        self.add_anomaly()
        blocked = self._blocked(
            ANOMALY_SQL,
            ("a1" * 16, self.now, "weekly", 1, 60_000, 20_000, 2_100_000, "warning", "[]",
             "unknown", "low", None, self.now * 1000),
        )
        self.assertTrue(blocked)

    def test_g08_replace_plan_pk(self) -> None:
        self.add_plan()
        blocked = self._blocked(
            PLAN_SQL,
            ("b1" * 16, self.now, None, "qpg-policy/1", "normal", 100_000, 900_000, None, 0,
             7, 850_000, "{}", "0" * 64, "local-user"),
        )
        self.assertTrue(blocked)

    def test_g09_replace_allocation_pk(self) -> None:
        self.add_plan()
        self.add_allocation()
        blocked = self._blocked(ALLOCATION_SQL, ("b1" * 16, "duet-brief", 20_000, 0, 20_000, 1, "x"))
        self.assertTrue(blocked)

    def test_g10_replace_release_pk(self) -> None:
        self.add_hold()
        self.con.execute(RELEASE_SQL, ("aa" * 16, "d" * 32, self.now, "테스트 해제 사유", "local-user",
                                       self.now * 1000))
        blocked = self._blocked(RELEASE_SQL, ("aa" * 16, "d" * 32, self.now, "다른 해제 사유",
                                              "local-user", self.now * 1000))
        self.assertTrue(blocked)

    def test_g11_chain_update_delete(self) -> None:
        self.assertTrue(self._blocked("UPDATE chain SET at = 1"))
        self.assertTrue(self._blocked("DELETE FROM chain"))

    # --- T-G12~T-G14 ---------------------------------------------------
    def _chain_insert(self, seq: int, prev: str, digest: str) -> bool:
        return self._blocked(
            "INSERT INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash, hash)"
            " VALUES (?,?,?,?,?,?,?)",
            (seq, self.now, "repair", "x", "0" * 64, prev, digest),
        )

    def test_g12_chain_gap(self) -> None:
        tip_seq, tip_hash = self.ledger.store.chain_tip()
        self.assertFalse(self._chain_insert(tip_seq + 1, tip_hash, "1" * 64))
        self.assertTrue(self._chain_insert(tip_seq + 5, "2" * 64, "3" * 64))

    def test_g13_chain_prev_mismatch(self) -> None:
        tip_seq, _ = self.ledger.store.chain_tip()
        self.assertTrue(self._chain_insert(tip_seq + 1, "9" * 64, "4" * 64))

    def test_g14_immutability_guard_append_only(self) -> None:
        self.add_snapshot()
        self.assertTrue(self._blocked("UPDATE immutability_guard SET guard_key = 'x'"))
        self.assertTrue(self._blocked("DELETE FROM immutability_guard"))

    # --- T-G15~T-G19 ---------------------------------------------------
    def test_g15_hold_expiry_required(self) -> None:
        self.assertTrue(self._blocked(
            HOLD_SQL,
            ("f" * 32, "duet-brief", "manual", self.now, None, "테스트 동결 사유", "local-user",
             None, "{}", self.now * 1000),
        ))

    def test_g16_hold_zero_length(self) -> None:
        self.assertTrue(self._blocked(
            HOLD_SQL,
            ("f" * 32, "duet-brief", "manual", self.now, self.now, "테스트 동결 사유",
             "local-user", None, "{}", self.now * 1000),
        ))

    def test_g17_hold_eight_days(self) -> None:
        self.assertTrue(self._blocked(
            HOLD_SQL,
            ("f" * 32, "duet-brief", "manual", self.now, self.now + 691_200,
             "테스트 동결 사유", "local-user", None, "{}", self.now * 1000),
        ))

    def test_g18_decision_hold_needs_expiry(self) -> None:
        self.assertTrue(self._blocked(
            DECISION_SQL,
            ("dd" * 16, self.now, "duet-brief", "hold", "QPG-R01", "[]", None, None, None,
             None, None, None, None, 100, None, None, "local-user", None, self.now * 1000),
        ))

    def test_g19_fail_closed_rule_prefix(self) -> None:
        self.assertTrue(self._blocked(
            DECISION_SQL,
            ("de" * 16, self.now, "duet-brief", "fail_closed", "QPG-R01", "[]", None, None,
             None, None, None, None, None, 100, None, None, "local-user", None,
             self.now * 1000),
        ))

    # --- T-G20~T-G25 ---------------------------------------------------
    def test_g20_insert_or_ignore_aborts_on_duplicate(self) -> None:
        self.add_event()
        blocked = self._blocked(
            "INSERT OR IGNORE INTO usage_events (event_id, at, source, source_key, pool,"
            " cost_nano, input_tokens, output_tokens, cached_tokens, lost_tokens, model, job,"
            " window_kind, raw_ref, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("e" * 32, self.now, "manual", "f" * 64, None, 5, None, None, None, None, None,
             None, "unknown", None, self.now * 1000),
        )
        self.assertTrue(blocked)
        self.assertEqual(support.row_count(self.con, "usage_events"), 1)

    def test_g21_recursive_triggers_modes_match(self) -> None:
        self.add_snapshot()
        outcomes: dict[int, list[bool]] = {}
        for mode in (0, 1):
            self.con.execute(f"PRAGMA recursive_triggers={mode}")
            outcomes[mode] = [
                self._blocked("UPDATE snapshots SET weekly_used_ppm = 5"),
                self._blocked("DELETE FROM snapshots"),
                self._blocked(
                    SNAPSHOT_SQL,
                    ("a" * 32, self.now, 5, None, None, None, None, None, None, "manual",
                     None, None, "b" * 64, self.now * 1000),
                ),
            ]
        self.assertEqual(outcomes[0], [True, True, True])
        self.assertEqual(outcomes[0], outcomes[1])
        self.con.execute("PRAGMA recursive_triggers=1")

    def test_g22_anomaly_critical_requires_ratio(self) -> None:
        self.assertTrue(self._blocked(
            ANOMALY_SQL,
            ("cc" * 16, self.now, "weekly", 5, 50_000, 20_000, 2_500_000, "critical", "[]",
             "unknown", "low", None, self.now * 1000),
        ))

    def test_g23_real_values_rejected(self) -> None:
        self.assertTrue(self._blocked(
            SNAPSHOT_SQL,
            ("ab" * 16, self.now, 4242.5, None, None, None, None, None, None, "manual", None,
             None, "cc" * 32, self.now * 1000),
        ))
        self.assertTrue(self._blocked(
            SNAPSHOT_SQL,
            ("ac" * 16, 100.7, 1, None, None, None, None, None, None, "manual", None, None,
             "cd" * 32, self.now * 1000),
        ))
        self.assertTrue(self._blocked(
            EVENT_SQL,
            ("ad" * 16, self.now, "manual", "ee" * 32, None, 7.5, None, None, None, None,
             None, None, "unknown", None, self.now * 1000),
        ))
        self.assertTrue(self._blocked("UPDATE pools SET weight_ppm = 30.5 WHERE pool = 'cc-headless'"))

    def test_g24_secondary_unique_key_replace(self) -> None:
        self.add_snapshot(origin="1" * 64)
        self.add_event(key="2" * 64)
        self.add_anomaly(day=9)
        tip_seq, tip_hash = self.ledger.store.chain_tip()
        statements = [
            (SNAPSHOT_SQL, ("f1" * 16, self.now, 3, None, None, None, None, None, None,
                            "manual", None, None, "1" * 64, self.now * 1000)),
            (EVENT_SQL, ("f2" * 16, self.now, "manual", "2" * 64, None, 3, None, None, None,
                         None, None, None, "unknown", None, self.now * 1000)),
            (ANOMALY_SQL, ("f3" * 16, self.now, "weekly", 9, 70_000, 20_000, 3_500_000,
                           "warning", "[]", "unknown", "low", None, self.now * 1000)),
            ("INSERT INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash, hash)"
             " VALUES (?,?,?,?,?,?,?)",
             (tip_seq + 1, self.now, "repair", "y", "3" * 64, tip_hash, tip_hash)),
        ]
        for mode in (0, 1):
            self.con.execute(f"PRAGMA recursive_triggers={mode}")
            for sql, params in statements:
                self.assertTrue(self._blocked(sql, params), f"mode={mode}")
        self.con.execute("PRAGMA recursive_triggers=1")
        self.assertEqual(support.row_count(self.con, "snapshots"), 1)
        self.assertEqual(support.row_count(self.con, "usage_events"), 1)
        self.assertEqual(support.row_count(self.con, "anomalies"), 1)

    def test_g25_reserve_only_interactive(self) -> None:
        self.assertTrue(self._blocked(
            "INSERT INTO pools (pool, weight_ppm, reserve_ppm, priority, enabled, updated_at)"
            " VALUES ('cc-headless', 1, 1, 4, 1, ?)", (self.now,)
        ))
        self.assertTrue(self._blocked(
            "UPDATE pools SET reserve_ppm = 1 WHERE pool = 'cc-headless'"
        ))


if __name__ == "__main__":
    unittest.main()
