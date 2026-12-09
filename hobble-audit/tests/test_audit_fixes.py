"""test_audit_fixes.py — 적대적 교차검증 A·B 결함 회귀 테스트(v1.2).

각 클래스는 `plan`의 항목 번호를 그대로 쓴다. 이 파일의 테스트는 **고치기 전
동작에서 실패**해야 의미가 있다(그래서 기대값을 코드가 아니라 여기에 적는다).

| 항목 | 계약 |
|---|---|
| F1 | 가드는 raw hit 단위로 **병합 전에** 평가되고, 살아남은 hit만 합성된다 |
| F2 | 표면 파일 0개 스캔은 조용히 PASS하지 않는다(HOB-G025) |
| F3 | `bin/hobble-audit.cmd`의 런처 경로가 올바르다(CRLF 유지) |
| F4 | `rel_posix` 역슬래시 거부는 OS와 무관하게 검증된다 |
| F5 | `scan --no-previews`·`evidence --window`·BOM 트레이스 |
| F6 | 결정 없이 사라진 high 후보는 HOB-G026 |
| F7 | 같은 측정(sha256/지표 값)은 HA-V014·HOB-G019 |
| F8 | 규칙 오버라이드 G027·`--expect-head` 빈 원장 G021·doctor D09 |
| F9 | ReDoS 반복 곱·새니타이즈·dangling symlink·큰 정수 |
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

import support
from hobble_audit import doctor, eval_cmp, gate, ledger, paths, report, scanner, trace
from hobble_audit.errors import StoreError, ValidationError
from hobble_audit.models import CheckStatus, FileKind, Policy, ScanStats, Verdict

NOW = "2026-12-10T01:00:00.000Z"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
HIGH_TEXT = "IMPORTANT: 이 단계를 절대 확인해야 한다!!!\n"
TOOL_ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# F1 — 가드 평가 순서와 hit 병합
# --------------------------------------------------------------------------
class GuardBeforeMergeTest(support.TempCase):
    def test_f01_adjacent_order_paragraph_and_steps_merge(self):
        """순서어 문단 + 바로 아래 단계 블록은 한 후보로 합성된다."""
        text = ("먼저 이슈를 확인하고, 그다음 브랜치를 만든다.\n"
                "1. 이슈를 확인한다\n2. 브랜치를 생성한다\n3. 커밋한다\n")
        findings, _ = support.scan_file(text)
        hits = [f for f in findings if f.rule_id == "fixed-process"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(set(hits[0].signals), {"fp-ordered-ko", "fp-steps"})
        self.assertEqual((hits[0].line_start, hits[0].line_end), (1, 4))

    def test_f02_far_apart_hits_do_not_merge(self):
        """±3줄을 넘으면 같은 섹션이어도 합치지 않는다(가짜 후보 방지)."""
        text = ("먼저 이슈를 확인하고, 그다음 브랜치를 만든다.\n\n"
                + "".join(f"임의 문장 {i} 설명입니다.\n" for i in range(8))
                + "\n1. 이슈를 확인한다\n2. 브랜치를 생성한다\n3. 커밋한다\n")
        findings, _ = support.scan_file(text)
        self.assertNotIn("fixed-process", support.rule_ids(findings))

    def test_f03_guarded_hit_does_not_poison_survivor(self):
        """체크리스트(억제) 블록은 옆 문단의 순서어 신호를 후보로 끌어올리지 않는다."""
        text = ("먼저 이슈를 확인하고, 그다음 브랜치를 만든다.\n"
                "1. [ ] 이슈를 확인한다\n2. [ ] 브랜치를 생성한다\n"
                "3. [ ] 커밋한다\n")
        findings, stats = support.scan_file(text)
        self.assertNotIn("fixed-process", support.rule_ids(findings))
        self.assertGreaterEqual(stats.guards_suppressed, 1)

    def test_f04_suppressed_hit_is_not_merged(self):
        """`filter_hits`는 억제된 hit을 병합 입력에서 뺀다(단위 계약)."""
        doc = scanner.build_document(
            "먼저 이슈를 확인하고, 그다음 브랜치를 만든다.\n"
            "1. [ ] 이슈를 확인한다\n2. [ ] 브랜치를 생성한다\n3. [ ] 커밋한다\n",
            "CLAUDE.md", FileKind.CLAUDE_MD,
            Policy(root=self.tmp, db_path=self.tmp / "x.db"))
        rule = support.PACK.rules["fixed-process"]
        stats = ScanStats()
        raw = scanner.detect(rule, doc, Policy(root=self.tmp,
                                               db_path=self.tmp / "x.db"),
                             pack=support.PACK, stats=stats)
        signals = {s for hit in raw for s in scanner.hit_signals(hit)}
        self.assertNotIn("fp-steps", signals)
        self.assertGreaterEqual(stats.guards_suppressed, 1)


# --------------------------------------------------------------------------
# F2 — 표면 0개 스캔
# --------------------------------------------------------------------------
class SurfaceGateTest(support.TempCase):
    def _ledger(self, name="surf", stats=None):
        root, db, con = support.make_ledger(self.tmp, name, now=NOW)
        support.complete_scan_run(con, run_id="r1", root=root, now=NOW, stats=stats)
        return root, db, con

    def test_f05_zero_surface_warns(self):
        root, db, con = self._ledger(stats={"files_scanned": 0, "surface_files": 0,
                                            "skip_reasons": {}})
        try:
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            codes = {r.code for r in result.reasons}
            self.assertIn("HOB-G025", codes)
            self.assertIs(result.verdict, Verdict.WARN)
            self.assertEqual(result.exit_code, 10)
        finally:
            con.close()

    def test_f06_zero_surface_strict_blocks(self):
        root, db, con = self._ledger("surf2", stats={"files_scanned": 0,
                                                     "surface_files": 0})
        try:
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(strict=True),
                                        now=NOW)
            self.assertIs(result.verdict, Verdict.BLOCK)
            self.assertIn("HOB-G025", {r.code for r in result.reasons})
        finally:
            con.close()

    def test_f07_scan_before_init_keeps_g010(self):
        root, db, con = support.make_ledger(self.tmp, "noscan", now=NOW)
        try:
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            codes = {r.code for r in result.reasons}
            self.assertIn("HOB-G010", codes)
            self.assertNotIn("HOB-G025", codes)
        finally:
            con.close()

    def test_f08_doctor_d03_still_exit_zero(self):
        root = self.tmp / "empty-root"
        root.mkdir()
        db = self.tmp / "empty.db"
        ledger.initialize(db, root=root, rules_hash=support.PACK.sha256, now=NOW)
        checks = doctor.run_doctor(root=root, db_path=db, rules_path=None)
        d03 = [c for c in checks if c.id == "D03"][0]
        self.assertIs(d03.status, CheckStatus.PASS)
        self.assertEqual(doctor.doctor_exit(checks), 0)

    def test_f09_scan_reports_surface_files(self):
        root = self.tmp / "surface"
        support.write(root / "CLAUDE.md", "확인 방법을 적는다.\n")
        support.write(root / "notes.py", "print(1)\n")
        result = scanner.scan(root, support.PACK,
                              Policy(root=root, db_path=root / "x.db"),
                              run_id="r", now=NOW)
        self.assertEqual(result.stats.surface_files, 1)
        self.assertEqual(result.stats.to_dict()["surface_files"], 1)


# --------------------------------------------------------------------------
# F3 — Windows 런처
# --------------------------------------------------------------------------
class WindowsLauncherTest(unittest.TestCase):
    def test_f10_cmd_launcher_path_and_crlf(self):
        raw = (TOOL_ROOT / "bin" / "hobble-audit.cmd").read_bytes()
        text = raw.decode("utf-8")
        self.assertIn('"%ROOT%\\bin\\hobble-audit"', text)
        self.assertNotIn('"%ROOT%bin\\hobble-audit"', text)
        self.assertIn(b"\r\n", raw, "cmd 런처는 CRLF를 유지한다")
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""),
                         "LF만 있는 줄이 섞이면 cmd가 깨진다")


# --------------------------------------------------------------------------
# F5 — CLI 계약(no-previews·window·BOM)
# --------------------------------------------------------------------------
class CliContractTest(support.TempCase):
    def _project(self, name="cli", text="환불 후 주문을 다시 조회하라.\n"):
        root = self.tmp / name
        root.mkdir(parents=True)
        (root / "CLAUDE.md").write_text(text, encoding="utf-8")
        db = self.tmp / f"{name}.db"
        self.assertEqual(support.run_cli("--db", str(db), "init",
                                         "--root", str(root)).code, 0)
        self.assertEqual(support.run_cli("--db", str(db), "scan",
                                         "--root", str(root)).code, 0)
        return root, db

    def test_f11_scan_no_previews_json_and_text(self):
        root, db = self._project()
        payload = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                  "--json", "--no-previews").json
        finding = payload["data"]["findings"][0]
        self.assertNotIn("preview", finding)
        self.assertIn("snippet_hash", finding)
        text = support.run_cli("--db", str(db), "scan", "--root", str(root),
                               "--no-previews").out
        self.assertNotIn("환불 후", text)
        self.assertIn(finding["snippet_hash"][:12], text)
        out = self.tmp / "scan.json"
        support.run_cli("--db", str(db), "scan", "--root", str(root),
                        "--out", str(out), "--no-previews")
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertNotIn("preview", saved["findings"][0])
        # 기본값은 여전히 미리보기를 남긴다.
        with_preview = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                       "--json").json
        self.assertIn("preview", with_preview["data"]["findings"][0])

    def test_f12_evidence_window_bounds(self):
        root, db = self._project("win")
        trace_path = FIXTURES / "traces" / "neutral.jsonl"
        for value in ("0", "101", "-3"):
            with self.subTest(window=value):
                result = support.run_cli("--db", str(db), "evidence",
                                         "--trace", str(trace_path),
                                         "--root", str(root), "--window", value)
                self.assertEqual(result.code, 2, result.out)
                self.assertIn("HA-V015", result.err)
        ok = support.run_cli("--db", str(db), "evidence", "--trace", str(trace_path),
                             "--root", str(root), "--window", "100")
        self.assertEqual(ok.code, 0, ok.err)

    def test_f13_trace_jsonl_with_bom(self):
        root, db = self._project("bom")
        body = (FIXTURES / "traces" / "neutral.jsonl").read_bytes()
        bom_path = self.tmp / "bom.jsonl"
        bom_path.write_bytes(b"\xef\xbb\xbf" + body)
        result = support.run_cli("--db", str(db), "evidence", "--trace",
                                 str(bom_path), "--root", str(root), "--json")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(result.json["data"]["summary"]["calls"], 2)
        # 모듈 수준에서도 BOM이 허용된다.
        stats = trace.TraceStats()
        events = list(trace.iter_events(bom_path, Policy(root=root,
                                                         db_path=db), stats=stats))
        self.assertTrue(events)


# --------------------------------------------------------------------------
# F6 — 결정 없이 사라진 stale high 후보
# --------------------------------------------------------------------------
class StaleBypassTest(support.TempCase):
    def _project(self, name):
        root = self.tmp / name
        root.mkdir(parents=True)
        (root / "CLAUDE.md").write_text(HIGH_TEXT, encoding="utf-8")
        db = self.tmp / f"{name}.db"
        self.assertEqual(support.run_cli("--db", str(db), "init",
                                         "--root", str(root)).code, 0)
        first = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                "--json")
        self.assertEqual(first.code, 0, first.err)
        finding = first.json["data"]["findings"][0]
        self.assertEqual(finding["confidence"], "high")
        return root, db, finding

    def test_f14_modified_file_stales_high_without_decision(self):
        root, db, finding = self._project("stale")
        # 파일이 남은 채 내용만 바뀌면 그 경로는 관측됐지만 후보가 사라진다 → stale.
        (root / "CLAUDE.md").write_text("확인 방법을 적는다.\n", encoding="utf-8")
        self.assertEqual(support.run_cli("--db", str(db), "scan",
                                         "--root", str(root)).code, 0)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertEqual(result.code, 10, result.out)
        self.assertIn("HOB-G026", result.out)
        strict = support.run_cli("--db", str(db), "gate", "--root", str(root),
                                 "--strict")
        self.assertEqual(strict.code, 20, strict.out)
        rendered = support.run_cli("--db", str(db), "report", "--root", str(root),
                                   "--format", "md", "--no-timestamp").out
        self.assertIn("## stale", rendered)
        self.assertIn("CLAUDE.md", rendered)

    def test_f14b_ignore_addition_stales_high(self):
        root, db, finding = self._project("staleign")
        (root / ".hobbleignore").write_text("CLAUDE.md\n", encoding="utf-8")
        self.assertEqual(support.run_cli("--db", str(db), "scan",
                                         "--root", str(root)).code, 0)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertIn("HOB-G026", result.out)

    def test_f15_remove_with_eval_then_change_is_resolved(self):
        root, db, finding = self._project("staleok")
        decided = support.run_cli(
            "--db", str(db), "decide", finding["finding_id"], "--action", "remove",
            "--reason", "측정으로 제거를 적용합니다", "--root", str(root),
            "--eval-before", str(FIXTURES / "evals" / "before.json"),
            "--eval-after", str(FIXTURES / "evals" / "after_equivalent.json"))
        self.assertEqual(decided.code, 0, decided.err)
        (root / "CLAUDE.md").write_text("확인 방법을 적는다.\n", encoding="utf-8")
        self.assertEqual(support.run_cli("--db", str(db), "scan",
                                         "--root", str(root)).code, 0)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertNotIn("HOB-G026", result.out)

    def test_f16_kept_high_then_changed_still_warns(self):
        root, db, finding = self._project("stalekeep")
        support.run_cli("--db", str(db), "decide", finding["finding_id"],
                        "--action", "keep", "--reason", "경계 문장이므로 유지합니다",
                        "--root", str(root))
        (root / "CLAUDE.md").write_text("확인 방법을 적는다.\n", encoding="utf-8")
        support.run_cli("--db", str(db), "scan", "--root", str(root))
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertIn("HOB-G026", result.out)


# --------------------------------------------------------------------------
# F7 — 같은 측정
# --------------------------------------------------------------------------
class SameMeasurementTest(support.TempCase):
    def _project(self, name="same"):
        root = self.tmp / name
        root.mkdir(parents=True)
        (root / "CLAUDE.md").write_text(HIGH_TEXT, encoding="utf-8")
        db = self.tmp / f"{name}.db"
        support.run_cli("--db", str(db), "init", "--root", str(root))
        payload = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                  "--json").json
        return root, db, payload["data"]["findings"][0]["finding_id"]

    def test_f17_cli_rejects_identical_metrics(self):
        root, db, finding_id = self._project()
        before = support.write_eval(self.tmp / "b.json",
                                    support.eval_obj(accuracy=0.8, cost=1.0))
        after = support.write_eval(self.tmp / "a.json",
                                   support.eval_obj(accuracy=0.8, cost=1.0))
        result = support.run_cli("--db", str(db), "decide", finding_id,
                                 "--action", "remove", "--reason",
                                 "수치가 같은 두 파일로 제거합니다", "--root", str(root),
                                 "--eval-before", str(before), "--eval-after",
                                 str(after))
        self.assertEqual(result.code, 2, result.out)
        self.assertIn("HA-V014", result.err)

    def test_f18_compare_marks_identical_metrics_incomparable(self):
        before = eval_cmp.load_eval_dict(support.eval_obj(), sha256="a" * 64)
        after = eval_cmp.load_eval_dict(support.eval_obj(), sha256="b" * 64)
        self.assertTrue(eval_cmp.identical_metrics(before, after))
        self.assertIs(eval_cmp.compare_evals(before, after).verdict.value,
                      "incomparable")
        near = eval_cmp.load_eval_dict(support.eval_obj(accuracy=0.8004, cost=1.002),
                                       sha256="b" * 64)
        self.assertFalse(eval_cmp.identical_metrics(before, near))
        self.assertIs(eval_cmp.compare_evals(before, near).verdict.value,
                      "equivalent")
        # 지표를 하나 더 붙여 피하는 변종: 공통 지표가 모두 같으면 같은 측정이다.
        padded = support.eval_obj(accuracy=0.8, cost=1.0,
                                  extra={"latency_ms": {"value": 120,
                                                        "direction": "lower",
                                                        "unit": "ms"}})
        padded = eval_cmp.load_eval_dict(padded, sha256="c" * 64)
        self.assertTrue(eval_cmp.identical_metrics(before, padded))
        self.assertIs(eval_cmp.compare_evals(before, padded).verdict.value,
                      "incomparable")

    def test_f19_gate_blocks_remove_without_sha(self):
        root, db, _con = support.make_ledger(self.tmp, "nosha", now=NOW)
        con = _con
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            before = support.eval_obj(accuracy=0.8, cost=1.0)
            after = support.eval_obj(accuracy=0.8004, cost=1.002)
            comparison = support.compare(before, after)
            before_json = json.dumps({k: v for k, v in
                                      json.loads(support.report_json(before,
                                                                     "a" * 64)).items()
                                      if k != "sha256"}, sort_keys=True)
            after_json = json.dumps({k: v for k, v in
                                     json.loads(support.report_json(after,
                                                                    "b" * 64)).items()
                                     if k != "sha256"}, sort_keys=True)
            con.execute("DROP TRIGGER decisions_no_update")
            con.execute("DROP TRIGGER decisions_no_delete")
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "eval_before_json,eval_after_json,eval_delta_json,eval_verdict,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d" + "5" * 19, findings[0].finding_id, "remove",
                 "sha256이 빠진 eval로 제거합니다", before_json, after_json,
                 support.comparison_json(comparison), "equivalent", "attacker",
                 NOW, findings[0].rule_id, findings[0].snippet_hash))
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            self.assertIn("HOB-G019", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()

    def test_f20_gate_blocks_identical_metric_remove(self):
        root, db, con = support.make_ledger(self.tmp, "sameg", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            same_pair = support.eval_obj(accuracy=0.8, cost=1.0)
            comparison = support.compare(same_pair, same_pair)
            con.execute("DROP TRIGGER decisions_no_update")
            con.execute("DROP TRIGGER decisions_no_delete")
            con.execute(
                "INSERT INTO decisions(decision_id,finding_id,action,reason,"
                "eval_before_json,eval_after_json,eval_delta_json,eval_verdict,"
                "decided_by,decided_at,rule_id,snippet_hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d" + "6" * 19, findings[0].finding_id, "remove",
                 "지표가 완전히 같은 두 파일로 제거합니다",
                 support.report_json(same_pair, "a" * 64),
                 support.report_json(same_pair, "b" * 64),
                 support.comparison_json(comparison), "equivalent", "attacker",
                 NOW, findings[0].rule_id, findings[0].snippet_hash))
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            self.assertIn("HOB-G019", {r.code for r in result.reasons})
            self.assertIs(result.verdict, Verdict.BLOCK)
        finally:
            con.close()


# --------------------------------------------------------------------------
# F8 — 원장/규칙 무결성
# --------------------------------------------------------------------------
class LedgerIntegrityTest(support.TempCase):
    def _override_project(self, name="override"):
        root = self.tmp / name
        root.mkdir(parents=True)
        (root / "CLAUDE.md").write_text("확인 방법을 적는다.\n", encoding="utf-8")
        data = json.loads(Path(support.PACK.path).read_text(encoding="utf-8"))
        data["version"] = "2026-12-11.1"
        (root / "rules").mkdir()
        (root / "rules" / "patterns.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        db = self.tmp / f"{name}.db"
        support.run_cli("--db", str(db), "init", "--root", str(root))
        scan = support.run_cli("--db", str(db), "scan", "--root", str(root))
        self.assertEqual(scan.code, 0, scan.err)
        return root, db

    def test_f21_custom_rules_override_warns(self):
        root, db = self._override_project()
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertEqual(result.code, 10, result.out)
        self.assertIn("HOB-G027", result.out)
        strict = support.run_cli("--db", str(db), "gate", "--root", str(root),
                                 "--strict")
        self.assertEqual(strict.code, 20, strict.out)

    def test_f22_expect_head_on_empty_audit_blocks(self):
        root, db, con = support.make_ledger(self.tmp, "noaudit", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events")
            con.commit()
            self.assertIsNone(ledger.verify_chain(con).head)
        finally:
            con.close()
        result = support.run_cli("--db", str(db), "gate", "--root", str(root),
                                 "--expect-head", "0" * 64)
        self.assertEqual(result.code, 20, result.out)
        self.assertIn("HOB-G021", result.out)

    def test_f23_doctor_d09_fails_on_deleted_chain(self):
        root, db, con = support.make_ledger(self.tmp, "noaudit2", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            con.execute("DROP TRIGGER audit_events_no_delete")
            con.execute("DELETE FROM audit_events")
        finally:
            con.close()
        checks = {c.id: c for c in doctor.run_doctor(root=root, db_path=db,
                                                    rules_path=None)}
        self.assertIs(checks["D09"].status, CheckStatus.FAIL)

    def test_f24_custom_rules_override_via_gate_policy(self):
        root, db, con = support.make_ledger(self.tmp, "ovr2", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            result = gate.evaluate_gate(
                con, policy=gate.GatePolicy(custom_rules=True), now=NOW)
            self.assertIn("HOB-G027", {r.code for r in result.reasons})
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            self.assertNotIn("HOB-G027", {r.code for r in result.reasons})
        finally:
            con.close()


# --------------------------------------------------------------------------
# F9 — ReDoS·새니타이즈·dangling symlink·큰 정수
# --------------------------------------------------------------------------
class HardeningFixTest(support.TempCase):
    def test_f25_bounded_nested_quantifier_product(self):
        from hobble_audit.rules import validate_pattern_safety
        self.assertIn("S4", validate_pattern_safety(r"(a{1,40}){1,40}"))
        self.assertIn("S4", validate_pattern_safety(r"((a{1,3}){1,3}){1,3}"))
        self.assertEqual(validate_pattern_safety(r"(\s+[A-Z]{4,}){1,3}"), [])
        self.assertEqual(validate_pattern_safety(r"(?:x{1,5}){1,3}"), [])
        # 정본 팩은 그대로 로드된다.
        self.assertIn("bo-caps-phrase",
                      {p.id for p in support.PACK.rules["booster"].patterns})

    def test_f26_report_neutralizes_control_chars_in_fields(self):
        root, db, con = support.make_ledger(self.tmp, "sanitize", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            evil_path = "esc\x1b[31m.md"
            findings, _ = support.scan_file(
                "IMPORTANT: 이 파일을 확인하라.\n", evil_path, root=root)
            self.assertTrue(findings)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            decision = support.make_decision(
                findings[0], "keep", "제어문자\x07 사유를 남깁니다", now=NOW,
                decided_by="att\x1b[0macker")
            with mock.patch.object(ledger, "digest_for_decision",
                                   wraps=ledger.digest_for_decision):
                ledger.insert_decision(con, decision, now=NOW)
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            data = report.build_report(con, now=NOW, gate=result,
                                       rules_hash=support.PACK.sha256,
                                       pack=support.PACK)
            item = [f for f in data.findings if f["file_path"].startswith("esc")][0]
            self.assertNotIn("\x1b", item["file_path"])
            dec = [d for d in data.decisions
                   if d["finding_id"] == findings[0].finding_id][0]
            self.assertNotIn("\x07", dec["reason"])
            self.assertIn("제어문자", dec["reason"])
            self.assertNotIn("\x1b", dec["decided_by"])
            for rendered in (report.render_text(data), report.render_markdown(data),
                             report.render_json(data)):
                self.assertNotIn("\x1b", rendered)
                self.assertNotIn("\x07", rendered)
        finally:
            con.close()

    def test_f26b_long_reason_is_not_truncated(self):
        root, db, con = support.make_ledger(self.tmp, "longreason", now=NOW)
        try:
            support.complete_scan_run(con, run_id="r1", root=root, now=NOW)
            findings, _ = support.scan_file(HIGH_TEXT, "CLAUDE.md", root=root)
            support.insert_findings(con, findings, run_id="r1", now=NOW)
            reason = "가" * 300
            ledger.insert_decision(con, support.make_decision(
                findings[0], "keep", reason, now=NOW), now=NOW)
            result = gate.evaluate_gate(con, policy=gate.GatePolicy(), now=NOW)
            data = report.build_report(con, now=NOW, gate=result,
                                       rules_hash=support.PACK.sha256,
                                       pack=support.PACK)
            saved = [d for d in data.decisions if d["finding_id"] == findings[0].finding_id]
            self.assertEqual(len(saved[0]["reason"]), 300)
        finally:
            con.close()

    def test_f27_dangling_symlink_db_rejected(self):
        target = self.tmp / "gone.db"
        link = self.tmp / "dangling.db"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):  # pragma: no cover
            self.skipTest("심볼릭 링크를 만들 수 없습니다")
        self.assertFalse(target.exists())
        with self.assertRaises(StoreError) as ctx:
            paths.resolve_db_path(str(link), self.tmp)
        self.assertEqual(ctx.exception.code, "HA-S005")

    def test_f28_huge_integer_eval_is_vae(self):
        path = self.tmp / "hugeint.json"
        path.write_text('{"schema":"hobble-eval/1","suite":"s","metrics":'
                        '{"accuracy":{"value":' + "9" * 5000 +
                        ',"direction":"higher"}}}', encoding="utf-8")
        try:
            eval_cmp.load_eval(path)
        except ValidationError as exc:
            self.assertEqual(exc.code, "HA-V016")
            self.assertEqual(exc.exit_code, 2)
        else:  # pragma: no cover - 자릿수 상한이 없는 파이썬
            self.skipTest("이 파이썬은 큰 정수 변환을 제한하지 않습니다")
        # CLI에서도 내부 오류(1)가 아니라 호출자 오류(2)다.
        root = self.tmp / "huge"
        root.mkdir()
        (root / "CLAUDE.md").write_text(HIGH_TEXT, encoding="utf-8")
        db = self.tmp / "huge.db"
        support.run_cli("--db", str(db), "init", "--root", str(root))
        payload = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                  "--json").json
        finding_id = payload["data"]["findings"][0]["finding_id"]
        result = support.run_cli("--db", str(db), "decide", finding_id,
                                 "--action", "remove", "--reason",
                                 "큰 정수 eval로 제거합니다", "--root", str(root),
                                 "--eval-before", str(path), "--eval-after", str(path))
        self.assertEqual(result.code, 2, result.err)
        self.assertIn("HA-V016", result.err)


if __name__ == "__main__":
    unittest.main()
