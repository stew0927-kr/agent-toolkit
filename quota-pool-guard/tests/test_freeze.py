"""T-F01~T-F19 — 시한부 동결·해제·체크리스트(§8)."""

from __future__ import annotations

import sqlite3
import unittest

import support
from support import LedgerTest

from quota_pool_guard.checklist import build, journal_lines
from quota_pool_guard.config import load_config
from quota_pool_guard.errors import HoldError, UsageError
from quota_pool_guard.models import Hold, Pool
from quota_pool_guard.timeutil import iso_z


class FreezeTest(LedgerTest):
    def test_f01_default_minutes(self) -> None:
        ledger = self.open_ledger()
        result = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="기본 시간 동결 테스트", now=self.now)
        self.assertEqual(result.hold.expires_at - result.hold.created_at, 7_200)
        self.assertEqual(result.hold.kind, "manual")

    def test_f02_minutes(self) -> None:
        ledger = self.open_ledger()
        result = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="240분 동결 테스트", minutes=240,
                               now=self.now)
        self.assertEqual(result.hold.expires_at - result.hold.created_at, 14_400)

    def test_f03_until(self) -> None:
        ledger = self.open_ledger()
        until = self.now + 3_600
        result = ledger.freeze(pool=Pool.DUET_BRIEF, reason="시각 지정 동결 테스트", until=until,
                               now=self.now)
        self.assertEqual(result.hold.expires_at, until)

    def test_f04_minutes_and_until(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.freeze(pool=Pool.DUET_BRIEF, reason="둘 다 지정한 동결 테스트", minutes=10,
                          until=self.now + 600, now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E108")

    def test_f05_short_reason(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(HoldError) as caught:
            ledger.freeze(pool=Pool.DUET_BRIEF, reason="짧다", now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E107")

    def test_f06_minutes_range(self) -> None:
        ledger = self.open_ledger()
        for minutes in (0, 10_081):
            with self.assertRaises(UsageError) as caught:
                ledger.freeze(pool=Pool.DUET_BRIEF, reason="범위 밖 동결 테스트", minutes=minutes,
                              now=self.now)
            self.assertEqual(caught.exception.code, "QPG-E106")

    def test_f07_expiry_required_by_trigger(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.store.raw.execute(
                "INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason, actor,"
                " decision_id, scope_json, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("a" * 32, "duet-brief", "manual", self.now, None, "만료 없는 동결",
                 "local-user", None, "{}", self.now * 1000),
            )

    def test_f08_dry_run(self) -> None:
        ledger = self.open_ledger()
        before = (support.row_count(ledger.store.raw, "holds"),
                  support.row_count(ledger.store.raw, "freeze_effects"),
                  ledger.store.chain_tip()[0])
        result = ledger.freeze(pool=Pool.DUET_BRIEF, reason="미리보기 동결 테스트", now=self.now,
                               dry_run=True)
        after = (support.row_count(ledger.store.raw, "holds"),
                 support.row_count(ledger.store.raw, "freeze_effects"),
                 ledger.store.chain_tip()[0])
        self.assertTrue(result.dry_run)
        self.assertEqual(before, after)

    def test_f09_freeze_twice(self) -> None:
        ledger = self.open_ledger()
        first = ledger.freeze(pool=Pool.DUET_BRIEF, reason="첫 번째 동결 사유입니다", now=self.now)
        second = ledger.freeze(pool=Pool.DUET_BRIEF, reason="두 번째 동결 사유입니다", minutes=600,
                               now=self.now + 60)
        self.assertIn("QPG-W011", second.warnings)
        self.assertEqual(second.hold.hold_id, first.hold.hold_id)
        self.assertEqual(support.row_count(ledger.store.raw, "holds"), 1)
        self.assertFalse(second.created)
        self.assertEqual(second.hold.expires_at, first.hold.expires_at)

    def _routine_config(self, job_id: str = "weekly-watch-sun"):
        support.make_config(self.tmp, {
            "version": 1,
            "db_path": "qpg.db",
            "routines": [
                {"id": "weekly-watch", "pool": "duet-routine", "tool": "cron-guard",
                 "job_id": job_id},
                {"id": "pause-all", "pool": "duet-routine", "tool": "duet"},
            ],
            "ingest": {"cron_guard": {"enabled": True, "path": "cron.db"}},
        })
        return load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)

    def test_f10_effects_exact_commands(self) -> None:
        config = self._routine_config()
        support.make_cron_guard_db(self.tmp / "cron.db", [
            {"job_id": "weekly-watch-sun", "name": "주간 감사"},
        ])
        ledger = self.open_ledger(config=config)
        result = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="체크리스트 동결 테스트", now=self.now)
        self.assertEqual(len(result.effects), 2)
        commands = [effect.command for effect in result.effects]
        expires = iso_z(result.hold.expires_at)
        self.assertIn(
            f'cron-guard --db {self.tmp / "cron.db"} disable weekly-watch-sun'
            f' --reason "QPG hold {result.hold.hold_id} until {expires}"',
            commands,
        )
        self.assertIn(
            f"duet: 앱에서 Settings → Scheduled tasks → Pause all "
            f"(hold {result.hold.hold_id} until {expires})",
            commands,
        )
        self.assertEqual(
            [effect.target_tool for effect in result.effects], ["cron-guard", "duet"]
        )

    def test_f11_with_breaker(self) -> None:
        config = self._routine_config()
        support.make_cron_guard_db(self.tmp / "cron.db", [{"job_id": "weekly-watch-sun"}])
        ledger = self.open_ledger(config=config)
        result = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="서킷 포함 동결 테스트", now=self.now,
                               with_breaker="claude-api")
        tripped = [effect for effect in result.effects if effect.target_tool == "circuit-guard"]
        self.assertEqual(len(tripped), 1)
        self.assertIn("trip claude-api", tripped[0].command)

    def test_f12_cron_job_missing(self) -> None:
        config = self._routine_config(job_id="ghost-job")
        support.make_cron_guard_db(self.tmp / "cron.db", [{"job_id": "other-job"}])
        ledger = self.open_ledger(config=config)
        result = ledger.freeze(pool=Pool.DUET_ROUTINE, reason="없는 job 동결 테스트", now=self.now)
        self.assertIn("QPG-W019", result.warnings)
        tools = {effect.target_tool for effect in result.effects}
        self.assertNotIn("cron-guard", tools)

    def test_f13_unfreeze_by_hold(self) -> None:
        ledger = self.open_ledger()
        frozen = ledger.freeze(pool=Pool.DUET_BRIEF, reason="해제 대상 동결 사유입니다", now=self.now)
        result = ledger.unfreeze(reason="동결 해제 사유입니다", hold_id=frozen.hold.hold_id,
                                 now=self.now + 60)
        self.assertEqual(len(result.released), 1)
        self.assertEqual(support.row_count(ledger.store.raw, "releases"), 1)
        self.assertEqual(result.released[0][0], frozen.hold.hold_id)

    def test_f14_unfreeze_twice(self) -> None:
        ledger = self.open_ledger()
        frozen = ledger.freeze(pool=Pool.DUET_BRIEF, reason="해제 대상 동결 사유입니다", now=self.now)
        ledger.unfreeze(reason="동결 해제 사유입니다", hold_id=frozen.hold.hold_id, now=self.now + 60)
        second = ledger.unfreeze(reason="동결 해제 사유입니다", hold_id=frozen.hold.hold_id,
                                 now=self.now + 120)
        self.assertIn("QPG-W012", second.warnings)
        self.assertEqual(second.released, ())
        self.assertEqual(support.row_count(ledger.store.raw, "releases"), 1)

    def test_f15_unfreeze_expired(self) -> None:
        ledger = self.open_ledger()
        frozen = ledger.freeze(pool=Pool.DUET_BRIEF, reason="만료될 동결 사유입니다", until=self.now + 1,
                               now=self.now)
        result = ledger.unfreeze(reason="동결 해제 사유입니다", hold_id=frozen.hold.hold_id,
                                 now=self.now + 100)
        self.assertIn("QPG-W010", result.warnings)
        self.assertEqual(result.released, ())
        self.assertEqual(support.row_count(ledger.store.raw, "releases"), 0)

    def test_f16_unfreeze_all(self) -> None:
        ledger = self.open_ledger()
        ledger.freeze(pool=Pool.DUET_BRIEF, reason="브리프 동결 사유입니다", now=self.now)
        ledger.freeze(pool=Pool.DUET_ROUTINE, reason="루틴 동결 사유입니다", now=self.now)
        result = ledger.unfreeze(reason="전체 해제 사유입니다", all_holds=True, now=self.now + 30)
        self.assertEqual(len(result.released), 2)
        self.assertEqual(support.row_count(ledger.store.raw, "releases"), 2)

    def test_f17_journal_lines(self) -> None:
        hold = Hold("a" * 32, "duet-brief", "manual", self.now, self.now + 60,
                    "테스트 동결 사유", "local-user", None, {})
        lines = journal_lines(hold)
        # 실측(run-journal CLI): `step`은 `start`가 만든 run에서만 동작하므로 첫 줄이 start다.
        self.assertEqual(len(lines), 4)
        self.assertIn("run-journal start", lines[0])
        self.assertIn("--steps freeze:duet-brief", lines[0])
        self.assertIn("run-journal step", lines[1])
        self.assertIn("run-journal intent", lines[2])
        self.assertIn("run-journal complete", lines[3])
        self.assertIn(f'qpg:{hold.hold_id}', lines[1])

    def test_f18_scope_immutable(self) -> None:
        ledger = self.open_ledger()
        ledger.freeze(pool=Pool.DUET_BRIEF, reason="scope 고정 확인 사유", now=self.now)
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.store.raw.execute("UPDATE holds SET scope_json = '{\"pool\": \"x\"}'")

    def test_f19_unfreeze_selectors(self) -> None:
        ledger = self.open_ledger()
        with self.assertRaises(UsageError) as caught:
            ledger.unfreeze(reason="선택자 없음 사유입니다", now=self.now)
        self.assertEqual(caught.exception.code, "QPG-E103")
        with self.assertRaises(UsageError) as caught2:
            ledger.unfreeze(reason="선택자 충돌 사유입니다", pool=Pool.DUET_BRIEF, all_holds=True,
                            now=self.now)
        self.assertEqual(caught2.exception.code, "QPG-E104")


if __name__ == "__main__":
    unittest.main()
