"""test_dedupe — 결정표 15행 + 정책 스위치 (28)."""
from __future__ import annotations

import unittest

from tests.support import (default_policy, evaluate_objs, make_root, nb, parse,
                           row)

from mem_intake import gate
from mem_intake.models import Decision
from mem_intake.simhash import make_key

NOW = "2026-12-11T00:00:00Z"
EARLIER = "2026-12-10T00:00:00Z"
LATER = "2026-12-12T00:00:00Z"


class TestDedupe(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.pol = default_policy(self.root)

    def _c(self, **kw):
        base = {"subject": "deploy.fact.release-day", "claim": "배포는 매주 화요일이다",
                "kind": "fact", "layer": "L1", "verified_at": NOW}
        base.update(kw)
        return parse(base, policy=self.pol)

    def _conflict(self, c=None, *, policy=None, allow_coexist=False, **nbh_kw):
        pol = policy or self.pol
        c = c or self._c()
        key = make_key(c, pol)
        return gate.decide_conflict(c, key, nb(**nbh_kw), pol, now=NOW,
                                    allow_coexist=allow_coexist)

    def test_T_DUP_01_same_claim_same_slot(self):
        r = self._conflict(by_claim=(row(subject="deploy.fact.release-day",
                                         claim="배포는 매주 화요일이다"),))
        self.assertEqual(r.code, "C503")
        self.assertTrue(r.unchanged)
        self.assertEqual(r.decision, Decision.DUPLICATE)

    def test_T_DUP_02_same_claim_other_slot(self):
        r = self._conflict(by_claim=(row(subject="other.fact.day",
                                         claim="배포는 매주 화요일이다"),))
        self.assertEqual(r.code, "C505")
        self.assertEqual(r.existing_id, "0123456789abcdef")

    def test_T_DUP_03_rule_conflict(self):
        c = self._c(kind="rule", layer="L3", claim="force push를 쓰지 않는다")
        r = self._conflict(c, slot=row(kind="rule", layer="L3",
                                       claim="force push는 main에만 금지"))
        self.assertEqual(r.code, "C507")
        self.assertEqual(r.decision, Decision.REJECT)

    def test_T_DUP_04_reject_mode(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("gate.conflict_mode=reject",))
        r = self._conflict(policy=pol, slot=row(claim="배포는 수요일이다"))
        self.assertEqual(r.code, "C501")

    def test_T_DUP_05_coexist(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("gate.allow_coexist=true",))
        r = self._conflict(policy=pol, allow_coexist=True,
                           slot=row(claim="배포는 수요일이다"))
        self.assertEqual(r.code, "C508")
        self.assertEqual(r.decision, Decision.ACCEPT)

    def test_T_DUP_06_default_supersede(self):
        r = self._conflict(slot=row(claim="배포는 수요일이다", verified_at=EARLIER))
        self.assertEqual(r.code, "C502")
        self.assertEqual(r.decision, Decision.SUPERSEDE)
        self.assertEqual(r.supersedes_id, "0123456789abcdef")

    def test_T_DUP_07_near_duplicate(self):
        c = self._c()
        key = make_key(c, self.pol)
        r = self._conflict(c, near=(row(subject="x.y", claim=c.claim,
                                        simhash_value=key.simhash),))
        self.assertEqual(r.code, "C504")

    def test_T_DUP_08_alias_warns(self):
        c = self._c(subject="deploy.rule.release-day")
        key = make_key(c, self.pol)
        r = self._conflict(c, near=(row(subject="deploy.rules.release-day",
                                        claim="배포는 매주 수요일이다",
                                        simhash_value=key.simhash),))
        self.assertEqual(r.code, "C506")
        self.assertEqual(r.decision, Decision.ACCEPT)

    def test_T_DUP_09_alias_supersede_policy(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("gate.subject_alias_mode=supersede",))
        c = self._c(subject="deploy.rule.release-day")
        key = make_key(c, pol)
        r = self._conflict(c, policy=pol,
                           near=(row(subject="deploy.rules.release-day",
                                     claim="배포는 매주 수요일이다",
                                     simhash_value=key.simhash),))
        self.assertEqual(r.code, "C502")
        self.assertEqual(r.decision, Decision.SUPERSEDE)

    def test_T_DUP_10_near_conflict(self):
        c = self._c(claim="배포는 매주 화요일이다")
        key = make_key(c, self.pol)
        r = self._conflict(c, near=(row(subject="x.y", claim="테스트는 금요일에 한다",
                                        simhash_value=key.simhash),))
        self.assertEqual(r.code, "C509")
        self.assertEqual(r.decision, Decision.ACCEPT)

    def test_T_DUP_11_unrelated(self):
        r = self._conflict()
        self.assertEqual(r.code, "")
        self.assertEqual(r.decision, Decision.ACCEPT)
        self.assertEqual(r.detail, "")

    def test_T_DUP_12_reverified(self):
        c = self._c(supersedes="aaaaaaaaaaaaaaaa")
        key = make_key(c, self.pol)
        target = row(id="aaaaaaaaaaaaaaaa", claim=c.claim)
        r = self._conflict(c, explicit=target)
        self.assertEqual(r.code, "C502")
        self.assertEqual(r.detail, "REVERIFIED")
        self.assertNotEqual(key.fact_id, target.id)

    def test_T_DUP_13_updated(self):
        c = self._c(claim="배포는 매주 수요일이다", supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=row(id="aaaaaaaaaaaaaaaa",
                                           claim="배포는 매주 화요일이다"))
        self.assertEqual(r.code, "C502")
        self.assertEqual(r.detail, "UPDATED")

    def test_T_DUP_14_unknown_target(self):
        c = self._c(supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=None)
        self.assertEqual(r.code, "X407")

    def test_T_DUP_15_kind_mismatch(self):
        c = self._c(supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=row(id="aaaaaaaaaaaaaaaa", kind="state",
                                           layer="L0"))
        self.assertEqual(r.code, "X408")

    def test_T_DUP_16_retired_target(self):
        c = self._c(supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=row(id="aaaaaaaaaaaaaaaa", retired=True))
        self.assertEqual(r.code, "X409")

    def test_T_DUP_17_self_target(self):
        c = self._c()
        key = make_key(c, self.pol)
        c2 = self._c(supersedes=key.fact_id)
        r = self._conflict(c2, explicit=row(id=key.fact_id, claim=c.claim))
        self.assertEqual(r.code, "X410")

    def test_T_DUP_18_same_batch_duplicate(self):
        obj = {"subject": "deploy.state.result", "claim": "배포가 성공했다",
               "kind": "state", "verified_at": NOW}
        report = evaluate_objs([obj, dict(obj)])
        self.assertEqual(report.verdicts[0].decision, Decision.ACCEPT)
        self.assertEqual(report.verdicts[1].decision_code, "C503")

    def test_T_DUP_19_retired_same_claim_new_verified(self):
        c = self._c()
        key = make_key(c, self.pol)
        # retired 행은 어느 채널에도 오지 않는다(ledger가 제외한다)
        r = self._conflict(c)
        self.assertEqual(r.decision, Decision.ACCEPT)

    def test_T_DUP_20_expired_same_id(self):
        c = self._c()
        key = make_key(c, self.pol)
        r = self._conflict(c, same_id=row(id=key.fact_id, claim=c.claim,
                                          expires_at="2026-12-01T00:00:00Z"))
        self.assertEqual(r.code, "C503")
        self.assertTrue(r.unchanged)
        self.assertIn("expired", r.detail)

    def test_T_DUP_21_rule_explicit_supersede(self):
        c = self._c(kind="rule", layer="L3", claim="force push를 쓰지 않는다",
                    supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=row(id="aaaaaaaaaaaaaaaa", kind="rule",
                                           layer="L3", claim="force push는 main만 금지"))
        self.assertEqual(r.code, "C502")
        self.assertEqual(r.decision, Decision.SUPERSEDE)

    def test_T_DUP_22_near_check_off(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("dedupe.near_check=false",))
        c = self._c()
        key = make_key(c, pol)
        r = self._conflict(c, policy=pol,
                           near=(row(subject="x.y", claim=c.claim,
                                     simhash_value=key.simhash),))
        self.assertEqual(r.decision, Decision.ACCEPT)
        self.assertEqual(r.code, "")

    def test_T_DUP_23_cross_subject_allow(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=("dedupe.cross_subject_claim=allow",))
        r = self._conflict(policy=pol,
                           by_claim=(row(subject="other.fact.day", claim=self._c().claim),))
        self.assertEqual(r.decision, Decision.ACCEPT)

    def test_T_DUP_24_batch_three_same_slot(self):
        objs = [{"subject": "deploy.state.s", "claim": f"배포 상태 {i}번째다",
                 "kind": "state", "verified_at": f"2026-12-1{i}T00:00:00Z"}
                for i in range(3)]
        report = evaluate_objs(objs)
        decisions = [v.decision for v in report.verdicts]
        self.assertEqual(decisions[0], Decision.ACCEPT)
        self.assertEqual(decisions[1], Decision.SUPERSEDE)
        self.assertEqual(decisions[2], Decision.SUPERSEDE)
        self.assertEqual(report.verdicts[2].supersedes_id, report.verdicts[1].id)

    def test_T_DUP_25_batch_supersedes_first(self):
        objs = [{"subject": "deploy.state.s", "claim": "배포가 성공했다",
                 "kind": "state", "verified_at": EARLIER}]
        first = evaluate_objs(objs).verdicts[0]
        second = {"subject": "deploy.state.s", "claim": "배포가 실패했다",
                  "kind": "state", "verified_at": NOW, "supersedes": first.id}
        report = evaluate_objs(objs + [second])
        self.assertEqual(report.verdicts[0].decision, Decision.ACCEPT)
        v = report.verdicts[1]
        self.assertEqual(v.decision, Decision.SUPERSEDE)
        self.assertEqual(v.supersedes_id, first.id)

    def test_T_DUP_26_batch_supersedes_rejected(self):
        rejected = {"subject": "deploy.state.s", "claim": "배포가 성공했다",
                    "kind": "state", "verified_at": EARLIER, "re_readable": "parcel"}
        c1 = parse(rejected, policy=self.pol, now=NOW, seq=1)
        missing = make_key(c1, self.pol).fact_id
        second = {"subject": "deploy.state.s", "claim": "배포가 실패했다",
                  "kind": "state", "verified_at": NOW, "supersedes": missing}
        report = evaluate_objs([rejected, second])
        self.assertEqual(report.verdicts[0].decision, Decision.REJECT)
        v = report.verdicts[1]
        self.assertEqual(v.decision_code, "X407")
        detail = next(f.detail for f in v.findings if f.code == "X407")
        self.assertIn("배치 1번", detail)

    def test_T_DUP_27_stale_overwrite(self):
        r = self._conflict(slot=row(claim="배포는 수요일이다", verified_at=LATER))
        self.assertEqual(r.code, "C510")
        self.assertEqual(r.decision, Decision.REJECT)

    def test_T_DUP_28_stale_with_explicit(self):
        c = self._c(supersedes="aaaaaaaaaaaaaaaa")
        r = self._conflict(c, explicit=row(id="aaaaaaaaaaaaaaaa",
                                           claim="배포는 수요일이다",
                                           verified_at=LATER))
        self.assertEqual(r.code, "C502")


if __name__ == "__main__":
    unittest.main()
