"""hobble-audit 개선 회귀 테스트.

게이트는 원장 손상을 **차단 사유**로 내야 한다. `audit_events.payload_json`이 깨진 경우
예전에는 `json.loads` 예외로 게이트 자체가 죽어 판정이 사라졌다.
"""

from __future__ import annotations

import unittest

import support
from hobble_audit import gate
from hobble_audit.models import Action, Verdict

NOW = "2026-12-10T01:00:00.000Z"
HIGH_TEXT = "IMPORTANT: 이 단계를 절대 확인해야 한다!!!\n"


class CorruptAuditPayloadGateTest(support.TempCase):
    def build(self):
        root, db, con = support.make_ledger(self.tmp, "corrupt", now=NOW)
        support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
        findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
        support.insert_findings(con, [findings[0]], run_id="r1", now=NOW)
        return root, db, con, findings[0]

    def decide(self, con, finding, action):
        decision = support.make_decision(finding, action, "충분히 긴 사유입니다", now=NOW)
        from hobble_audit import ledger

        ledger.insert_decision(con, decision, now=NOW)
        return decision

    def gate(self, con):
        policy = gate.GatePolicy()
        return gate.evaluate_gate(con, policy=policy, now=NOW)

    def test_corrupt_audit_payload_blocks_instead_of_crashing(self) -> None:
        root, db, con, finding = self.build()
        try:
            decision = self.decide(con, finding, Action.KEEP)
            # 원장 손상을 흉내낸다: append-only 트리거를 뚫고(실제 손상처럼) payload를 바꾼다.
            con.execute("DROP TRIGGER IF EXISTS audit_events_no_update")
            con.execute("UPDATE audit_events SET payload_json=? WHERE subject_id=?",
                        ("{not json", decision.decision_id))
            result = self.gate(con)
            self.assertIn("HOB-G017", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_missing_payload_object_blocks(self) -> None:
        root, db, con, finding = self.build()
        try:
            decision = self.decide(con, finding, Action.KEEP)
            con.execute("DROP TRIGGER IF EXISTS audit_events_no_update")
            con.execute("UPDATE audit_events SET payload_json=? WHERE subject_id=?",
                        ("[]", decision.decision_id))
            result = self.gate(con)
            self.assertIn("HOB-G017", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_intact_audit_payload_is_unchanged(self) -> None:
        root, db, con, finding = self.build()
        try:
            self.decide(con, finding, Action.KEEP)
            result = self.gate(con)
            self.assertNotIn("HOB-G017", {r.code for r in result.reasons})
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
