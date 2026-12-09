"""test_gate.py — G01~G25: 0/10/20·strict·체인·eval 무결성."""
from __future__ import annotations

import json
import os
import sqlite3
import unittest
from pathlib import Path

import support
from hobble_audit import gate, ledger
from hobble_audit.models import Action, Verdict

NOW = "2026-12-10T01:00:00.000Z"
HIGH_TEXT = "IMPORTANT: 이 단계를 절대 확인해야 한다!!!\n"
MEDIUM_TEXT = "환불 후 주문을 다시 조회하라.\n"


def loose_ddl() -> str:
    ddl = ledger.CORE_STATEMENTS
    ddl = ddl.replace(
        """  CHECK (action <> 'remove' OR (eval_before_json IS NOT NULL
                                AND eval_after_json  IS NOT NULL
                                AND eval_delta_json  IS NOT NULL
                                AND eval_verdict     IS NOT NULL
                                AND eval_verdict IN ('improved','equivalent'))),\n""",
        "")
    ddl = ddl.replace(
        "  reason           TEXT NOT NULL CHECK (length(reason) BETWEEN 8 AND 500),",
        "  reason           TEXT NOT NULL,")
    return ddl


class GateTest(support.TempCase):
    counter = 0

    def build(self, *, text=MEDIUM_TEXT, stats=None, complete_scan=True,
              name=None):
        GateTest.counter += 1
        name = name or f"root{GateTest.counter}"
        root, db, con = support.make_ledger(self.tmp, name, now=NOW)
        if complete_scan:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW,
                                      stats=stats)
        finding = None
        if text:
            findings, _ = support.scan_file(text, "CLAUDE.md", root=root)
            finding = findings[0]
            support.insert_findings(con, [finding],
                                    run_id="r1" if complete_scan else "r0", now=NOW)
        return root, db, con, finding

    def decide(self, con, finding, action, *, reason="충분히 긴 사유입니다", now=NOW,
               **kwargs):
        decision = support.make_decision(finding, action, reason, now=now, **kwargs)
        ledger.insert_decision(con, decision, now=now)
        return decision

    def loose(self, name):
        root = self.tmp / name
        root.mkdir()
        db = self.tmp / f"{name}.db"
        con = sqlite3.connect(db, isolation_level=None)
        con.execute(f"PRAGMA application_id={ledger.APPLICATION_ID}")
        con.execute("PRAGMA user_version=1")
        con.executescript(loose_ddl())
        st = os.stat(db)
        values = {
            "schema_version": "1", "tool_version": "0.1.0", "root": str(root),
            "rules_hash": "r" * 64, "created_at": NOW, "chain_version": "ha-chain/2",
            "db_identity": f"{st.st_dev}:{st.st_ino}", "db_path": str(db),
            "ignore_hash": "0" * 64, "last_scan_partial": "0",
            "last_scan_run_id": "", "last_scan_at": "",
        }
        for key, value in values.items():
            con.execute("INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)",
                        (key, value, NOW))
        con.execute("INSERT INTO audit_events(run_id,event_type,subject_id,"
                    "payload_json,created_at,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
                    (None, "init", str(root), "{}", NOW, "0" * 64, "1" * 64))
        con.row_factory = sqlite3.Row
        return root, db, con

    def gate(self, con, **policy_kwargs):
        return gate.evaluate_gate(con, policy=gate.GatePolicy(**policy_kwargs), now=NOW)

    # ---------------------------------------------------------------- G01~G08
    def test_g01_clean_pass(self):
        root, db, con, _ = self.build(text=None)
        try:
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.PASS)
            self.assertEqual(result.exit_code, 0)
        finally:
            con.close()

    def test_g02_high_without_decision_blocks(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.BLOCK)
            self.assertEqual(result.exit_code, 20)
            self.assertIn("HOB-G001", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g03_medium_without_decision_warns(self):
        root, db, con, _ = self.build()
        try:
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertIn("HOB-G002", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g04_strict_promotes_medium(self):
        root, db, con, _ = self.build()
        try:
            self.assertEqual(self.gate(con, strict=True).exit_code, 20)
        finally:
            con.close()

    def test_g05_low_is_notice_only(self):
        text = json.dumps({"agent": {"timeout": 600}}, indent=2)
        root, db, con = support.make_ledger(self.tmp, "low")
        support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
        try:
            findings, _ = support.scan_file(text, "agent-config.json",
                                           kind=__import__("hobble_audit.models",
                                                           fromlist=["FileKind"]).FileKind.HARNESS_CFG,
                                           root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.PASS)
            self.assertIn("HOB-G014", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g06_keep_passes(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            self.decide(con, finding, Action.KEEP)
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.PASS)
            self.assertEqual(result.exit_code, 0)
        finally:
            con.close()

    def test_g07_measure_warns(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            self.decide(con, finding, Action.MEASURE)
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertIn("HOB-G006", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g08_measure_strict_blocks(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            self.decide(con, finding, Action.MEASURE)
            self.assertEqual(self.gate(con, strict=True).exit_code, 20)
        finally:
            con.close()

    # ---------------------------------------------------------------- G09~G13
    def _remove_kwargs(self, *, equivalent=True, delta_json=None, before_sha=None,
                       after_sha=None):
        before = support.eval_obj(accuracy=0.8, cost=1.0)
        # “동등”은 tolerance 안의 **미세한 변화**다. 수치가 완전히 같은 것은
        # 같은 측정이므로 v1.2부터 HA-V014/G019로 거부된다(A C-2).
        after = (support.eval_obj(accuracy=0.8005, cost=1.004) if equivalent
                 else support.eval_obj(accuracy=0.7, cost=1.0))
        comparison = support.compare(before, after,
                                     sha_before=before_sha or "a" * 64,
                                     sha_after=after_sha or "b" * 64)
        return {
            "eval_before_json": support.report_json(before, before_sha or "a" * 64),
            "eval_after_json": support.report_json(after, after_sha or "b" * 64),
            "eval_delta_json": delta_json or support.comparison_json(comparison),
            "eval_verdict": comparison.verdict,
        }

    def test_g09_remove_without_eval_blocks(self):
        root, db, con = self.loose("loose9")
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("d" + "1" * 19, findings[0].finding_id, "remove",
                 "eval 없이 지운 결정입니다", "attacker", NOW,
                 findings[0].rule_id, findings[0].snippet_hash))
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.BLOCK)
            self.assertIn("HOB-G003", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g10_regressed_blocks(self):
        root, db, con = self.loose("loose10")
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            kwargs = self._remove_kwargs(equivalent=False)
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "eval_before_json,eval_after_json,eval_delta_json,eval_verdict,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d" + "2" * 19, findings[0].finding_id, "remove",
                 "측정이 나빴지만 지운 결정입니다", kwargs["eval_before_json"],
                 kwargs["eval_after_json"], kwargs["eval_delta_json"], "regressed",
                 "attacker", NOW, findings[0].rule_id, findings[0].snippet_hash))
            result = self.gate(con)
            self.assertIn("HOB-G004", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_g11_remove_pending_warns(self):
        root, db, con, finding = self.build()
        try:
            self.decide(con, finding, Action.REMOVE, **self._remove_kwargs())
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertIn("HOB-G005", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g12_defer_expired_blocks(self):
        root, db, con, finding = self.build()
        try:
            support.make_decision  # noqa: B018 - 문서화
            decision = support.make_decision(finding, Action.DEFER,
                                             "잠시 미루는 결정입니다", now=NOW,
                                             defer_until="2026-12-05")
            # DDL: defer_until >= decided_at date → 오늘 기준 미래만 저장 가능.
            # 만료 판정은 "그 UTC 날짜의 끝" 기준이므로 어제 날짜를 직접 넣는다.
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "decided_by,decided_at,supersedes_id,defer_until,rule_id,"
                "snippet_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("d" + "3" * 19, finding.finding_id, "defer",
                 "기한이 지난 미루기 결정입니다", "tester", "2026-12-04T01:00:00.000Z",
                 None, "2026-12-05", finding.rule_id, finding.snippet_hash))
            result = self.gate(con)
            self.assertIn("HOB-G007", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_g13_defer_valid_warns(self):
        root, db, con, finding = self.build()
        try:
            decision = support.make_decision(finding, Action.DEFER,
                                             "다음 주에 다시 봅니다", now=NOW,
                                             defer_until="2026-12-20")
            ledger.insert_decision(con, decision, now=NOW)
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertIn("HOB-G008", {r.code for r in result.reasons})
        finally:
            con.close()

    # ---------------------------------------------------------------- G14~G19
    def test_g14_broken_chain_blocks(self):
        root, db, con, _ = self.build(text=None)
        try:
            con.execute("DROP TRIGGER audit_events_no_update")
            con.execute("UPDATE audit_events SET payload_json='{}'")
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.BLOCK)
            self.assertIn("HOB-G009", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g15_no_completed_scan_warns(self):
        root, db, con, _ = self.build(text=None, complete_scan=False)
        try:
            result = self.gate(con)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertIn("HOB-G010", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g16_stale_scan_warns(self):
        root, db, con, _ = self.build(text=None)
        try:
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(max_scan_age_days=0),
                                        now="2026-12-20T01:00:00.000Z")
            self.assertIn("HOB-G011", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g17_incomplete_scan_warns(self):
        root, db, con, _ = self.build(
            text=None, stats={"files_scanned": 3, "unexpected_skips": 3,
                              "skip_reasons": {"size": 2, "encoding": 1}})
        try:
            result = self.gate(con)
            self.assertIn("HOB-G012", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.WARN)
        finally:
            con.close()

    def test_g18_rules_changed_warns(self):
        root, db, con, _ = self.build(text=None)
        try:
            result = self.gate(con, rules_hash="f" * 64)
            self.assertIn("HOB-G013", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_g19_corrupt_keep_blocks(self):
        root, db, con = self.loose("loose19")
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(MEDIUM_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("d" + "4" * 19, findings[0].finding_id, "keep", "짧음", "tester",
                 NOW, findings[0].rule_id, findings[0].snippet_hash))
            result = self.gate(con)
            self.assertIn("HOB-G016", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_g20_gate_does_not_import_scanner(self):
        self.assertFalse(hasattr(gate, "scanner"))
        source = Path(gate.__file__).read_text(encoding="utf-8")
        imports = [line for line in source.splitlines()
                   if line.startswith(("import ", "from "))]
        self.assertFalse(any("scanner" in line or "import paths" in line
                             for line in imports), imports)

    # ---------------------------------------------------------------- G21~G25
    def test_g21_excluded_only_scan_warns_no_surface(self):
        root, db, con, _ = self.build(
            text=None, stats={"files_scanned": 0, "surface_files": 0,
                              "skip_reasons": {"excluded": 1200, "not_surface": 40}})
        try:
            result = self.gate(con)
            # `excluded`로 건너뛴 것은 계상 오류가 아니다(G012 아님).
            self.assertNotIn("HOB-G012", {r.code for r in result.reasons})
            # 그러나 표면 0개는 “스캔할 것이 없었다”는 사실이다 — WARN으로 알린다(B H-2).
            self.assertIn("HOB-G025", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertEqual(result.exit_code, 10)
        finally:
            con.close()

    def test_g22_delta_mismatch_blocks(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            self.decide(con, finding, Action.REMOVE,
                        **self._remove_kwargs(delta_json="{\"fake\":1}"))
            result = self.gate(con)
            self.assertIn("HOB-G018", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_g23_identical_eval_shas_block(self):
        root, db, con = self.loose("loose23")
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            same = "c" * 64
            before = support.eval_obj(accuracy=0.8, cost=1.0)
            after = support.eval_obj(accuracy=0.8005, cost=1.004)
            comparison = support.compare(before, after)
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "eval_before_json,eval_after_json,eval_delta_json,eval_verdict,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d" + "7" * 19, findings[0].finding_id, "remove",
                 "같은 파일을 두 번 쓴 제거 결정입니다",
                 support.report_json(before, same), support.report_json(after, same),
                 support.comparison_json(comparison), "equivalent", "attacker", NOW,
                 findings[0].rule_id, findings[0].snippet_hash))
            result = self.gate(con)
            self.assertIn("HOB-G019", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_g24_expect_head_mismatch_blocks(self):
        root, db, con, _ = self.build(text=None)
        try:
            result = self.gate(con, expect_head="0" * 64)
            self.assertIn("HOB-G021", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
            real_head = ledger.verify_chain(con).head
            self.assertIs(self.gate(con, expect_head=real_head).verdict, Verdict.PASS)
        finally:
            con.close()

    def test_g25_reason_tamper_blocks(self):
        root, db, con, finding = self.build(text=HIGH_TEXT)
        try:
            self.decide(con, finding, Action.KEEP)
            con.execute("DROP TRIGGER decisions_no_update")
            con.execute("UPDATE decisions SET reason='수기로 바꾼 사유입니다'")
            result = self.gate(con)
            self.assertIn("HOB-G017", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
