"""test_gate_q1 — 재조회 가능 (14)."""
from __future__ import annotations

import json
import unittest

from tests.support import Env, default_policy, make_root, parse, run_cli

from mem_intake import gate
from mem_intake.models import Severity

REASON = "이 값은 사용자가 명시적으로 요청한 예외이며 매일 다시 확인하기로 합의했다"


class TestGateQ1(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.policy = default_policy(self.root)

    def _q1(self, obj, **kw):
        c = parse(obj, policy=self.policy)
        return gate.check_q1(c, self.policy, **kw)

    def test_T_Q1_01_re_readable_declared(self):
        found = self._q1({"subject": "a.b", "claim": "택배가 오늘 도착한다",
                          "kind": "fact", "layer": "L1", "re_readable": "parcel"})
        self.assertEqual([f.code for f in found], ["Q101"])
        self.assertEqual(found[0].severity, Severity.BLOCK)

    def test_T_Q1_02_allow_downgrades(self):
        found = self._q1({"subject": "a.b", "claim": "택배가 오늘 도착한다",
                          "kind": "fact", "layer": "L1", "re_readable": "parcel"},
                         allow=True, reason=REASON)
        self.assertEqual([f.code for f in found], ["Q103"])
        self.assertEqual(found[0].severity, Severity.WARN)

    def test_T_Q1_03_allow_without_reason(self):
        code, _, err = run_cli([
            "intake", "--root", str(self.root), "--subject", "a.b",
            "--claim", "택배가 오늘 도착한다", "--kind", "fact",
            "--re-readable", "parcel", "--allow-re-readable"])
        self.assertEqual(code, 2)
        self.assertIn("MI-U005", err)

    def test_T_Q1_04_state_calendar(self):
        found = self._q1({"subject": "calendar.today", "claim": "오늘 일정이 세 개다",
                          "kind": "state"})
        self.assertEqual([f.code for f in found], ["Q102"])

    def test_T_Q1_05_state_inbox(self):
        found = self._q1({"subject": "inbox.unread_count", "claim": "안 읽은 메일이 다섯",
                          "kind": "state"})
        self.assertEqual([f.code for f in found], ["Q102"])

    def test_T_Q1_06_fact_calendar_ignored(self):
        found = self._q1({"subject": "calendar.today", "claim": "회의는 매주 월요일이다",
                          "kind": "fact", "layer": "L1"})
        self.assertEqual(found, [])

    def test_T_Q1_07_state_non_vocab(self):
        found = self._q1({"subject": "deploy.last_failure", "claim": "마지막 배포가 실패했다",
                          "kind": "state"})
        self.assertEqual(found, [])

    def test_T_Q1_08_state_plural_not_matched(self):
        found = self._q1({"subject": "parcels.count", "claim": "택배가 세 개 왔다",
                          "kind": "state"})
        self.assertEqual(found, [])

    def test_T_Q1_09_two_segments(self):
        found = self._q1({"subject": "parcel.tracking", "claim": "택배가 이동 중이다",
                          "kind": "state"})
        self.assertEqual([f.code for f in found], ["Q102"])

    def test_T_Q1_10_policy_changes_vocab(self):
        pol = gate.load_policy(path=None, root=self.root,
                               set_items=('gate.re_readable_subjects=["deploy"]',))
        c = parse({"subject": "deploy.state.result", "claim": "배포가 성공했다",
                   "kind": "state"}, policy=pol)
        self.assertEqual([f.code for f in gate.check_q1(c, pol)], ["Q102"])

    def test_T_Q1_11_case_folded(self):
        found = self._q1({"subject": "Calendar.Today", "claim": "오늘 일정이 두 개다",
                          "kind": "state"})
        self.assertEqual([f.code for f in found], ["Q102"])

    def test_T_Q1_12_empty_declaration(self):
        found = self._q1({"subject": "a.b", "claim": "택배가 오늘 도착한다",
                          "kind": "fact", "layer": "L1", "re_readable": ""})
        self.assertEqual(found, [])

    def test_T_Q1_13_waiver_recorded(self):
        env = Env(self)
        env.intake([{"subject": "deploy.state.result", "claim": "배포가 성공했다",
                     "kind": "state", "re_readable": "parcel"}],
                   allow_re_readable=True, reason=REASON)
        raw = env.scalar("SELECT waivers_json FROM mem_accepted LIMIT 1")
        waivers = json.loads(raw)
        self.assertEqual(waivers[0]["code"], "Q102")

    def test_T_Q1_14_state_and_declaration_one_finding(self):
        found = self._q1({"subject": "calendar.today", "claim": "오늘 일정이 하나다",
                          "kind": "state", "re_readable": "calendar"})
        self.assertEqual([f.code for f in found], ["Q101"])


if __name__ == "__main__":
    unittest.main()
