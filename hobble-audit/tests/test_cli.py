"""test_cli.py — CL01~CL21: 명령·exit·JSON 키·전역 옵션."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from hobble_audit import cli
from hobble_audit.models import Action, Confidence, FileKind, FindingStatus
from hobble_audit import models as model_mod

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class CliTest(support.TempCase):
    def project(self, text: str | None = "환불 후 주문을 다시 조회하라.\n",
                name: str = "proj"):
        root = self.tmp / name
        root.mkdir(parents=True, exist_ok=True)
        if text is not None:
            (root / "CLAUDE.md").write_text(text, encoding="utf-8")
        db = self.tmp / f"{name}.db"
        code = support.run_cli("--db", str(db), "init", "--root", str(root)).code
        self.assertEqual(code, 0)
        return root, db

    def scan(self, root, db):
        result = support.run_cli("--db", str(db), "scan", "--root", str(root))
        self.assertEqual(result.code, 0, result.err)
        return result

    def test_cl01_version_and_enum_roundtrip(self):
        result = support.run_cli("--version")
        self.assertEqual(result.code, 0)
        self.assertIn("hobble-audit 0.1.0", result.out)
        again = support.run_cli("version", "--json")
        self.assertEqual(again.json["data"]["version"], "0.1.0")
        enums = (Action, Confidence, FindingStatus, FileKind,
                 model_mod.Recommendation, model_mod.Verdict, model_mod.EvalVerdict,
                 model_mod.CheckStatus)
        for enum in enums:
            for member in enum:
                with self.subTest(enum=enum.__name__, value=member.value):
                    self.assertEqual(str(member), member.value)
                    self.assertEqual(f"{member}", member.value)
                    self.assertEqual(json.loads(json.dumps(member.value)), member.value)

    def test_cl02_init_json(self):
        root = self.tmp / "proj"
        root.mkdir()
        db = self.tmp / "ledger.db"
        result = support.run_cli("--db", str(db), "init", "--root", str(root), "--json")
        self.assertEqual(result.code, 0)
        data = result.json["data"]
        self.assertEqual(set(data), {"db_path", "created", "schema_version", "root",
                                     "rules_hash"})
        self.assertTrue(data["created"])
        self.assertEqual(result.json["schema"], "hobble-cli/1")

    def test_cl03_scan_json_keys(self):
        root, db = self.project()
        result = self.scan(root, db)
        payload = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                  "--json").json
        self.assertEqual(payload["ok"], True)
        self.assertEqual(set(payload["data"]),
                         {"run_id", "findings", "stats", "warnings"})
        finding = payload["data"]["findings"][0]
        self.assertIn("preview", finding)
        self.assertNotIn("snippet", finding)

    def test_cl04_scan_with_findings_still_exits_zero(self):
        root, db = self.project()
        result = self.scan(root, db)
        self.assertEqual(result.code, 0)
        self.assertIn("findings 1", result.out)

    def test_cl05_missing_ledger_exits_one(self):
        root = self.tmp / "proj"
        root.mkdir()
        result = support.run_cli("--db", str(self.tmp / "none.db"), "scan",
                                 "--root", str(root))
        self.assertEqual(result.code, 1)
        self.assertIn("HA-L001", result.err)

    def test_cl06_scan_init_creates_ledger(self):
        root = self.tmp / "proj"
        root.mkdir()
        (root / "CLAUDE.md").write_text("확인 방법을 적는다.\n", encoding="utf-8")
        db = self.tmp / "auto.db"
        result = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                 "--init")
        self.assertEqual(result.code, 0, result.err)
        self.assertTrue(db.exists())

    def test_cl07_evidence(self):
        root, db = self.project()
        trace = FIXTURES / "traces" / "neutral.jsonl"
        result = support.run_cli("--db", str(db), "evidence", "--trace", str(trace),
                                 "--root", str(root), "--json")
        self.assertEqual(result.code, 0, result.err)
        data = result.json["data"]
        self.assertEqual(set(data), {"trace_id", "summary", "warnings", "unchanged"})
        self.assertEqual(data["summary"]["calls"], 2)
        self.assertFalse(data["unchanged"])

    def test_cl08_decide(self):
        root, db = self.project()
        self.scan(root, db)
        finding_id = json.loads(support.run_cli(
            "--db", str(db), "scan", "--root", str(root), "--json").out
        )["data"]["findings"][0]["finding_id"]
        result = support.run_cli("--db", str(db), "decide", finding_id, "--action",
                                 "keep", "--reason", "경계 문장이므로 유지합니다",
                                 "--root", str(root), "--json")
        self.assertEqual(result.code, 0, result.err)
        data = result.json["data"]
        self.assertEqual(set(data), {"decision_id", "action", "finding_id",
                                     "eval_verdict", "supersedes_id", "unchanged"})
        self.assertEqual(data["action"], "keep")

    def test_cl09_unknown_finding_exits_two(self):
        root, db = self.project()
        result = support.run_cli("--db", str(db), "decide", "0" * 16, "--action",
                                 "keep", "--reason", "존재하지 않는 후보입니다",
                                 "--root", str(root))
        self.assertEqual(result.code, 2)
        self.assertIn("HA-V013", result.err)

    def test_cl10_remove_without_eval_and_identical_eval(self):
        root, db = self.project()
        self.scan(root, db)
        finding_id = json.loads(support.run_cli(
            "--db", str(db), "scan", "--root", str(root), "--json").out
        )["data"]["findings"][0]["finding_id"]
        missing = support.run_cli("--db", str(db), "decide", finding_id, "--action",
                                  "remove", "--reason", "측정 없이 제거합니다",
                                  "--root", str(root))
        self.assertEqual(missing.code, 2)
        self.assertIn("HA-V011", missing.err)
        same = FIXTURES / "evals" / "before.json"
        identical = support.run_cli("--db", str(db), "decide", finding_id, "--action",
                                    "remove", "--reason", "같은 파일로 제거합니다",
                                    "--eval-before", str(same), "--eval-after",
                                    str(same), "--root", str(root))
        self.assertEqual(identical.code, 2)
        self.assertIn("HA-V014", identical.err)

    def test_cl11_gate_pass(self):
        root, db = self.project(text="확인 방법을 적는다.\n")
        self.scan(root, db)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertEqual(result.code, 0)
        self.assertIn("gate: PASS", result.out)

    def test_cl12_gate_warn(self):
        root, db = self.project()
        self.scan(root, db)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertEqual(result.code, 10)
        self.assertIn("HOB-G002", result.out)

    def test_cl13_gate_block(self):
        root, db = self.project("IMPORTANT: 이 단계를 절대 확인해야 한다!!!\n")
        self.scan(root, db)
        result = support.run_cli("--db", str(db), "gate", "--root", str(root))
        self.assertEqual(result.code, 20)
        self.assertIn("HOB-G001", result.out)

    def test_cl14_report_markdown_out(self):
        root, db = self.project()
        self.scan(root, db)
        out = self.tmp / "report.md"
        result = support.run_cli("--db", str(db), "report", "--root", str(root),
                                 "--format", "md", "--out", str(out),
                                 "--no-timestamp")
        self.assertEqual(result.code, 0, result.err)
        text = out.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# hobble-audit 보고서"))
        self.assertIn("## 게이트", text)
        self.assertIn("## 한계", text)

    def test_cl15_export_ledger(self):
        root, db = self.project()
        self.scan(root, db)
        out = self.tmp / "ledger.jsonl"
        result = support.run_cli("--db", str(db), "export-ledger", "--out", str(out),
                                 "--verify", "--json")
        self.assertEqual(result.code, 0, result.err)
        data = result.json["data"]
        self.assertEqual(set(data), {"path", "records", "sha256", "chain_head",
                                     "verified"})
        self.assertTrue(data["verified"])

    def test_cl16_doctor(self):
        root, db = self.project()
        result = support.run_cli("--db", str(db), "doctor", "--root", str(root),
                                 "--json")
        self.assertEqual(result.code, 0, result.err)
        data = result.json["data"]
        self.assertEqual(len(data["checks"]), 18)
        self.assertEqual(data["summary"]["FAIL"], 0)
        self.assertEqual({c["status"] for c in data["checks"]} - {"PASS", "WARN",
                                                                 "SKIP", "FAIL"}, set())

    def test_cl17_selftest(self):
        result = support.run_cli("selftest", "--json")
        self.assertEqual(result.code, 0, result.out)
        data = result.json["data"]
        self.assertEqual(data["summary"], {"passed": 10, "total": 10})

    def test_cl18_unknown_option_and_json_error(self):
        result = support.run_cli("--db", "x", "scan", "--nope")
        self.assertEqual(result.code, 2)
        self.assertIn("HA-U001", result.err)
        payload = support.run_cli("scan", "--nope", "--json")
        self.assertEqual(payload.code, 2)
        self.assertEqual(payload.json["ok"], False)
        self.assertEqual(payload.json["error"]["code"], "HA-U001")

    def test_cl19_global_db_wins_over_subparser_default(self):
        root = self.tmp / "proj"
        root.mkdir()
        global_db = self.tmp / "global.db"
        result = support.run_cli("--db", str(global_db), "init", "--root", str(root))
        self.assertEqual(result.code, 0, result.err)
        self.assertTrue(global_db.exists())
        self.assertFalse((root / ".hobble" / "ledger.db").exists())

    def test_cl20_scan_out_schema(self):
        root, db = self.project()
        out = self.tmp / "scan.json"
        result = support.run_cli("--db", str(db), "scan", "--root", str(root),
                                 "--out", str(out))
        self.assertEqual(result.code, 0, result.err)
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "hobble-scan/1")
        self.assertEqual(set(payload) >= {"schema", "run_id", "findings", "stats"}, True)
        md = support.run_cli("--db", str(db), "scan", "--root", str(root),
                             "--format", "md")
        self.assertEqual(md.code, 2)

    def test_cl21_evidence_needs_ledger_unless_init(self):
        root = self.tmp / "proj"
        root.mkdir()
        trace = FIXTURES / "traces" / "neutral.jsonl"
        db = self.tmp / "ev.db"
        missing = support.run_cli("--db", str(db), "evidence", "--trace", str(trace),
                                  "--root", str(root))
        self.assertEqual(missing.code, 1)
        self.assertIn("HA-L001", missing.err)
        created = support.run_cli("--db", str(db), "evidence", "--trace", str(trace),
                                  "--root", str(root), "--init")
        self.assertEqual(created.code, 0, created.err)


if __name__ == "__main__":
    unittest.main()
