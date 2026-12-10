"""test_lifecycle — TTL·만료·승격/강등·은퇴 (20)."""
from __future__ import annotations

import unittest

from tests.support import Env, write

from mem_intake import ledger
from mem_intake.models import add_days

NOW = "2026-12-11T00:00:00Z"


def state(subject: str, claim: str, verified: str, ttl: int = 1):
    return {"subject": subject, "claim": claim, "kind": "state", "layer": "L0",
            "verified_at": verified, "ttl_days": ttl}


def fact(subject: str, claim: str, verified: str, quote: str, path: str = "s.md",
         layer: str = "L1", ttl: int = 90):
    return {"subject": subject, "claim": claim, "kind": "fact", "layer": layer,
            "verified_at": verified, "ttl_days": ttl,
            "source": {"path": path, "quote": quote}}


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def _source(self, text=None):
        self.env.source("s.md", text or
                        "pytest 실행은 3분 걸린다\n"
                        "pytest 실행은 4분 걸린다\n"
                        "pytest 실행은 5분 걸린다\n"
                        "배포 전에는 반드시 테스트를 실행한다\n")

    def test_T_LIFE_01_expires_computed(self):
        self._source()
        self.env.intake([fact("deploy.fact.pytest", "pytest 실행은 세 분 걸린다",
                              "2026-12-10T00:00:00Z", "pytest 실행은 3분 걸린다")])
        row = self.env.with_db(lambda con: con.execute(
            "SELECT ttl_days, expires_at FROM mem_accepted").fetchone())
        self.assertEqual(row["ttl_days"], 90)
        self.assertEqual(row["expires_at"], "2027-03-10T00:00:00Z")

    def test_T_LIFE_02_expires_equal_now(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -1))])
        result = self.env.with_db(lambda con: ledger.history(con, now=NOW))
        self.assertEqual(len(result.rows), 0)

    def test_T_LIFE_03_expires_after_now(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다", NOW)])
        result = self.env.with_db(lambda con: ledger.history(con, now=NOW))
        self.assertEqual(len(result.rows), 1)

    def test_T_LIFE_04_gc_reports_expired(self):
        objs = [state(f"deploy.state.k{i}", f"배포 상태 {i}번째다",
                      "2026-12-01T00:00:00Z") for i in range(12)]
        self.env.intake(objs)
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertEqual(code, 10)
        self.assertEqual(data["data"]["expired"], 12)
        self.assertEqual(self.env.count("mem_supersedes"), 0)

    def test_T_LIFE_05_retire_expired_after_grace(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -9))])
        code, data, _ = self.env.json_cli(["gc", "--retire-expired"], now=NOW)
        self.assertEqual(len(data["data"]["applied"]), 1)
        self.assertEqual(self.env.count("mem_supersedes"), 1)

    def test_T_LIFE_06_retire_expired_within_grace(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -4))])
        code, data, _ = self.env.json_cli(["gc", "--retire-expired"], now=NOW)
        self.assertEqual(len(data["data"]["applied"]), 0)
        self.assertEqual(self.env.count("mem_supersedes"), 0)

    def test_T_LIFE_07_gc_dry_run_preview(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -9))])
        code, data, _ = self.env.json_cli(["gc", "--retire-expired", "--dry-run"],
                                          now=NOW)
        self.assertEqual(len(data["data"]["applied"]), 1)
        self.assertTrue(data["data"]["applied"][0]["dry_run"])
        self.assertEqual(self.env.count("mem_supersedes"), 0)

    def test_T_LIFE_08_gc_flags_exclusive(self):
        code, _, err = self.env.cli(["gc", "--retire-expired", "--apply-promotions"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U002", err)

    def _three_writes(self):
        self._source("pytest 실행은 3분 걸린다\npytest 실행은 4분 걸린다\n"
                     "pytest 실행은 5분 걸린다\n")
        write(self.env.root, "s2.md", "테스트 실행은 사 분 걸린다\n")
        self.env.intake([
            fact("deploy.fact.pytest", "pytest 실행은 삼 분 걸린다",
                 "2026-12-01T00:00:00Z", "pytest 실행은 3분 걸린다"),
            fact("deploy.fact.pytest", "테스트 실행에 사 분이 걸린다",
                 "2026-12-02T00:00:00Z", "테스트 실행은 사 분 걸린다", "s2.md"),
            fact("deploy.fact.pytest", "pytest 실행은 오 분 걸린다",
                 "2026-12-03T00:00:00Z", "pytest 실행은 5분 걸린다"),
        ])

    def test_T_LIFE_09_promotion_suggested(self):
        self._three_writes()
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertEqual(len(data["data"]["promote"]), 1)
        self.assertEqual(code, 10)

    def test_T_LIFE_10_promotion_needs_three(self):
        self._source()
        self.env.intake([
            fact("deploy.fact.pytest", "pytest 실행은 3분 걸린다",
                 "2026-12-01T00:00:00Z", "pytest 실행은 3분 걸린다"),
            fact("deploy.fact.pytest", "pytest 실행은 4분 걸린다",
                 "2026-12-02T00:00:00Z", "pytest 실행은 4분 걸린다"),
        ])
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertEqual(data["data"]["promote"], [])

    def test_T_LIFE_11_apply_promotion(self):
        self._three_writes()
        code, data, _ = self.env.json_cli(["gc", "--apply-promotions"], now=NOW)
        self.assertEqual(len(data["data"]["applied"]), 1)
        row = self.env.with_db(lambda con: con.execute(
            "SELECT layer, origin FROM mem_accepted WHERE origin='promote'").fetchone())
        self.assertEqual(row["layer"], "L2")
        edge = self.env.with_db(lambda con: con.execute(
            "SELECT relation FROM mem_supersedes WHERE relation='promote'").fetchone())
        self.assertEqual(edge["relation"], "promote")
        live = self.env.with_db(lambda con: ledger.history(
            con, now=NOW, subject="deploy.fact.pytest"))
        self.assertEqual(len(live.rows), 1)

    def test_T_LIFE_12_rule_never_promoted(self):
        self.env.source("r.md", "force push 하지 마 — main은 보호 브랜치\n")
        self.env.intake([{"subject": "deploy.rule.no-force-push", "claim": "main에 force push를 쓰지 않는다",
                          "kind": "rule", "layer": "L3",
                          "verified_at": "2026-12-01T00:00:00Z",
                          "source": {"path": "r.md", "quote": "force push 하지 마 — main은 보호 브랜치"}}])
        with ledger.connect(self.env.db, mode="ro") as con:
            rows = ledger.promotion_candidates(con, now=NOW, policy=self.env.policy)
        self.assertEqual(rows, ())

    def _l2_drift_fact(self):
        self.env.source("t.md", "기말 과제 마감은 12월 15일이다\n")
        self.env.intake([fact("deadline.term-paper", "기말 과제 마감은 십이월 십오일이다",
                              "2026-12-10T00:00:00Z", "기말 과제 마감은 12월 15일이다",
                              "t.md", layer="L2")])
        self.env.source("t.md", "다른 내용만 남았다\n")

    def test_T_LIFE_13_demote_suggested(self):
        self._l2_drift_fact()
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertEqual(len(data["data"]["demote"]), 1)
        self.assertEqual(data["data"]["demote"][0]["code"], "DR702")

    def test_T_LIFE_14_apply_demotion(self):
        self._l2_drift_fact()
        code, data, _ = self.env.json_cli(["gc", "--apply-promotions"], now=NOW)
        row = self.env.with_db(lambda con: con.execute(
            "SELECT layer, origin FROM mem_accepted WHERE origin='demote'").fetchone())
        self.assertEqual(row["layer"], "L1")
        edge = self.env.with_db(lambda con: con.execute(
            "SELECT relation FROM mem_supersedes WHERE relation='demote'").fetchone())
        self.assertEqual(edge["relation"], "demote")

    def test_T_LIFE_15_retire_twice_fails(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다", NOW)])
        fid = self.env.scalar("SELECT id FROM mem_accepted LIMIT 1")
        with ledger.connect(self.env.db, mode="rw") as con:
            with ledger.transaction(con) as tx:
                ledger.retire_fact(tx, fid, reason_code="MANUAL", reason="test",
                                   at=NOW)
            with self.assertRaises(ledger.LedgerError) as ctx:
                with ledger.transaction(con) as tx:
                    ledger.retire_fact(tx, fid, reason_code="MANUAL", reason="again",
                                       at=NOW)
        self.assertEqual(ctx.exception.code, "MI-L009")

    def _superseded_setup(self):
        self.env.source("t.md", "배포 전에는 반드시 테스트를 실행한다\n")
        first = self.env.intake([fact("deploy.fact.check", "배포 전 테스트를 실행한다",
                                      "2026-12-01T00:00:00Z",
                                      "배포 전에는 반드시 테스트를 실행한다", "t.md")])
        old_id = first.verdicts[0].id
        self.env.intake([fact("deploy.fact.check", "배포 전 테스트를 반드시 실행한다",
                              "2026-12-05T00:00:00Z",
                              "배포 전에는 반드시 테스트를 실행한다", "t.md")])
        return old_id

    def test_T_LIFE_16_history_live_hides_retired(self):
        old_id = self._superseded_setup()
        result = self.env.with_db(lambda con: ledger.history(con, now=NOW))
        self.assertNotIn(old_id, [r["id"] for r in result.rows])
        self.assertEqual(len(result.rows), 1)

    def test_T_LIFE_17_history_expired(self):
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -3))])
        result = self.env.with_db(lambda con: ledger.history(
            con, now=NOW, live=False, expired=True))
        self.assertEqual(len(result.rows), 1)
        self.assertIn("expires_at", result.rows[0])

    def test_T_LIFE_18_history_retired(self):
        old_id = self._superseded_setup()
        result = self.env.with_db(lambda con: ledger.history(
            con, now=NOW, retired=True))
        self.assertEqual(result.rows[0]["id"], old_id)
        self.assertEqual(result.rows[0]["relation"], "supersede")
        self.assertTrue(result.rows[0]["new_id"])
        self.assertTrue(result.rows[0]["new_claim"])

    def test_T_LIFE_19_history_all(self):
        old_id = self._superseded_setup()
        self.env.intake([state("deploy.state.k", "배포가 성공했다",
                               add_days(NOW, -3))])
        code, data, _ = self.env.json_cli(["history", "--all"], now=NOW)
        ids = [row["id"] for row in data["data"]["rows"]]
        self.assertIn(old_id, ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_T_LIFE_20_reverify_keeps_old_expiry(self):
        self.env.source("t.md", "배포 전에는 반드시 테스트를 실행한다\n")
        first = self.env.intake([fact("deploy.fact.check", "배포 전 테스트를 실행한다",
                                      "2026-12-01T00:00:00Z",
                                      "배포 전에는 반드시 테스트를 실행한다", "t.md",
                                      ttl=30)])
        old_id = first.verdicts[0].id
        old_exp = first.verdicts[0].expires_at
        self.env.intake([fact("deploy.fact.check", "배포 전 테스트를 실행한다",
                              "2026-12-10T00:00:00Z",
                              "배포 전에는 반드시 테스트를 실행한다", "t.md", ttl=30,
                              ) | {"supersedes": old_id}])
        row = self.env.with_db(lambda con: con.execute(
            "SELECT expires_at FROM mem_accepted WHERE id=?", (old_id,)).fetchone())
        self.assertEqual(row["expires_at"], old_exp)
        live = self.env.with_db(lambda con: ledger.history(con, now=NOW))
        self.assertEqual(len(live.rows), 1)
        self.assertNotEqual(live.rows[0]["id"], old_id)

    # ---- V59~ 감독 감사 회귀: 승격 제안은 드리프트 없는 사실만 ----
    def test_T_LIFE_21_promotion_skips_drifted(self):
        quote = "배포 전에는 반드시 테스트를 실행한다"
        self.env.source("t1.md", quote + "\n")
        self.env.source("t2.md", quote + " 그리고 리뷰도 한다\n")
        rows = (("2026-12-01T00:00:00Z", "t1.md"), ("2026-12-05T00:00:00Z", "t2.md"),
                ("2026-12-10T00:00:00Z", "t1.md"))
        for i, (verified, path) in enumerate(rows):
            self.env.intake([fact("deploy.fact.pytest", f"pytest 실행은 {i}분 걸린다",
                                  verified, quote, path)], now=verified)
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertTrue(data["data"]["promote"], "승격 제안이 나와야 한다")
        # 근거가 사라진다(DR702) → 승격 제안에서 빠진다
        self.env.source("t1.md", "배포 이야기가 사라졌다\n")
        code, data, _ = self.env.json_cli(["gc"], now=NOW)
        self.assertEqual(data["data"]["promote"], [])


if __name__ == "__main__":
    unittest.main()
