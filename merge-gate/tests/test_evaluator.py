import json
import tempfile
import unittest
from pathlib import Path

from merge_gate.config import DEFAULT_CONFIG, ConfigError
from merge_gate.diff_guard import DiffReport, FileChange
from merge_gate.evaluator import (
    CheckResult,
    DoneReport,
    TestSummary,
    check_done,
    evaluate,
    isolation_from_record,
    load_test_report,
    parse_test_output,
    summary_from_isolation,
    summary_from_report,
)
from merge_gate.isolation import IsolationResult
from merge_gate.model import Finding
from merge_gate.scorecard import render_console, to_json, to_markdown


def diff_report(findings=None) -> DiffReport:
    changes = [FileChange(path="src/app.py", added=3, deleted=1)]
    return DiffReport(source="test", changes=changes, findings=findings or [], stats={"files": 1, "added": 3, "deleted": 1, "binary": 0, "deletion_ratio": 0.25})


def passed_tests() -> TestSummary:
    return TestSummary(executed=True, passed=True, returncode=0, ran=42, failed=0, errors=0)


def clean_isolation() -> IsolationResult:
    return IsolationResult(
        executed=True,
        ok=True,
        layers={"workdir": True, "env": True, "readonly": True, "state": True},
        findings=[],
    )


def done_ok() -> DoneReport:
    return DoneReport(declared=True, line="finish", status="pass", evidence_verified=True, evidence=[{"path": "tests/", "exists": True, "kind": "dir"}])


def make_result(**overrides):
    kwargs = dict(
        repo=".",
        config=DEFAULT_CONFIG,
        diff_report=diff_report(),
        test_summary=passed_tests(),
        isolation=clean_isolation(),
        done=done_ok(),
        source="test",
    )
    kwargs.update(overrides)
    return evaluate(**kwargs)


class ParseTestOutputTests(unittest.TestCase):
    def test_unittest_ok(self):
        summary = parse_test_output(0, "", "Ran 71 tests in 2.7s\n\nOK\n")
        self.assertTrue(summary.passed)
        self.assertEqual(summary.ran, 71)
        self.assertEqual(summary.failed, 0)

    def test_unittest_failed(self):
        summary = parse_test_output(1, "", "Ran 10 tests in 0.1s\n\nFAILED (failures=2, errors=1)\n")
        self.assertFalse(summary.passed)
        self.assertEqual(summary.ran, 10)
        self.assertEqual(summary.failed, 2)
        self.assertEqual(summary.errors, 1)

    def test_pytest_style(self):
        summary = parse_test_output(0, "5 passed, 1 skipped in 0.4s\n", "")
        self.assertTrue(summary.passed)
        self.assertEqual(summary.ran, 5)

    def test_no_output_nonzero(self):
        summary = parse_test_output(2, "", "")
        self.assertFalse(summary.passed)
        self.assertEqual(summary.failed, 1)

    def test_summary_from_report(self):
        summary = summary_from_report({"returncode": 0, "ran": 12, "failed": 0, "passed": True, "isolated": True})
        self.assertEqual(summary.ran, 12)
        self.assertTrue(summary.passed)

    def test_summary_from_report_requires_object(self):
        with self.assertRaises(ConfigError):
            summary_from_report([])  # type: ignore[arg-type]

    def test_summary_from_isolation(self):
        result = IsolationResult(executed=True, ok=True, returncode=0, stdout_tail="Ran 3 tests in 0.1s\nOK\n")
        summary = summary_from_isolation(result)
        self.assertEqual(summary.ran, 3)
        self.assertTrue(summary.isolated)

    def test_load_test_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.json"
            path.write_text(json.dumps({"passed": True, "ran": 4}), encoding="utf-8")
            self.assertTrue(load_test_report(path).passed)


class DoneTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_file(self):
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertFalse(report.declared)
        self.assertEqual(report.findings[0].code, "DONE_LINE_MISSING")
        self.assertEqual(report.status, "warn")

    def test_missing_line(self):
        (self.root / "DONE.md").write_text("nothing here\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_LINE_MISSING", [f.code for f in report.findings])

    def test_empty_line(self):
        (self.root / "DONE.md").write_text("DONE:   \n", encoding="utf-8")
        self.assertFalse(check_done(self.root, DEFAULT_CONFIG).declared)

    def test_evidence_missing(self):
        (self.root / "DONE.md").write_text("DONE: done\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_EVIDENCE_MISSING", [f.code for f in report.findings])
        self.assertFalse(report.evidence_verified)

    def test_evidence_file_and_dir(self):
        (self.root / "DONE.md").write_text(
            "DONE: shipped\nEVIDENCE: tests/\nEVIDENCE: notes.md\n", encoding="utf-8"
        )
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_a.py").write_text("x\n", encoding="utf-8")
        (self.root / "notes.md").write_text("notes\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertTrue(report.declared)
        self.assertTrue(report.evidence_verified)
        self.assertEqual(report.status, "pass")

    def test_evidence_not_found(self):
        (self.root / "DONE.md").write_text("DONE: shipped\nEVIDENCE: nope.log\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_EVIDENCE_NOT_FOUND", [f.code for f in report.findings])

    def test_evidence_empty_file(self):
        (self.root / "DONE.md").write_text("DONE: shipped\nEVIDENCE: empty.txt\n", encoding="utf-8")
        (self.root / "empty.txt").write_text("", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_EVIDENCE_EMPTY", [f.code for f in report.findings])

    def test_evidence_glob(self):
        (self.root / "DONE.md").write_text("DONE: shipped\nEVIDENCE: reports/*.json\n", encoding="utf-8")
        (self.root / "reports").mkdir()
        (self.root / "reports" / "a.json").write_text("{}\n", encoding="utf-8")
        self.assertTrue(check_done(self.root, DEFAULT_CONFIG).evidence_verified)

    def test_evidence_outside_root_rejected(self):
        (self.root / "DONE.md").write_text("DONE: shipped\nEVIDENCE: ../outside.txt\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_EVIDENCE_NOT_FOUND", [f.code for f in report.findings])

    def test_absolute_evidence_rejected(self):
        (self.root / "DONE.md").write_text("DONE: shipped\nEVIDENCE: /etc/hosts\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG)
        self.assertIn("DONE_EVIDENCE_NOT_FOUND", [f.code for f in report.findings])

    def test_custom_done_file(self):
        (self.root / "COMPLETE.md").write_text("DONE: custom\nEVIDENCE: x\n", encoding="utf-8")
        (self.root / "x").write_text("x\n", encoding="utf-8")
        report = check_done(self.root, DEFAULT_CONFIG, done_file="COMPLETE.md")
        self.assertTrue(report.declared)


class EvaluateTests(unittest.TestCase):
    def test_clean_pass(self):
        result = make_result()
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual(result.score, 100)
        self.assertTrue(result.merge_ready)
        self.assertTrue(result.trustworthy)
        self.assertEqual(result.reasons, [])
        for gate in result.gates.values():
            self.assertEqual(gate.status, "pass")

    def test_minor_warn_but_merge_ready(self):
        finding = Finding("ENCODING_BOM", "BOM", "minor", "encoding", "src/app.py", 1)
        result = make_result(diff_report=diff_report([finding]))
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(result.score, 95)
        self.assertTrue(result.merge_ready)
        self.assertTrue(result.trustworthy)

    def test_major_blocks_merge_ready(self):
        finding = Finding("DONE_EVIDENCE_MISSING", "no evidence", "major", "done")
        done = DoneReport(declared=True, status="warn", evidence_verified=False, findings=[finding])
        result = make_result(done=done)
        self.assertEqual(result.verdict, "WARN")
        self.assertFalse(result.merge_ready)
        self.assertFalse(result.trustworthy)

    def test_critical_is_block(self):
        finding = Finding("SECRET_OPENAI", "key", "critical", "secrets", "src/config.py", 3)
        result = make_result(diff_report=diff_report([finding]))
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(result.score, 60)
        self.assertFalse(result.merge_ready)

    def test_tests_failed_is_block(self):
        tests = TestSummary(executed=True, passed=False, returncode=1, ran=10, failed=2, errors=0)
        result = make_result(test_summary=tests)
        self.assertEqual(result.verdict, "BLOCK")
        self.assertFalse(result.merge_ready)

    def test_tests_not_run_is_warn(self):
        result = make_result(test_summary=TestSummary(executed=False))
        self.assertEqual(result.verdict, "WARN")
        self.assertFalse(result.tests_passed)
        self.assertFalse(result.merge_ready)

    def test_isolation_missing_blocks_merge_ready(self):
        # A merge-ready release must have run the 4-layer isolation: an exit
        # code is not evidence that the verification was uncontaminated.
        result = make_result(isolation=None)
        self.assertEqual(result.verdict, "WARN")
        self.assertFalse(result.merge_ready)
        self.assertFalse(result.trustworthy)
        self.assertTrue(any("isolation" in r for r in result.reasons))

    def test_isolation_in_place_blocks_merge_ready(self):
        isolation = IsolationResult(executed=True, ok=True, in_place=True, layers={})
        result = make_result(isolation=isolation)
        self.assertEqual(result.verdict, "WARN")
        self.assertFalse(result.merge_ready)
        self.assertFalse(result.trustworthy)

    def test_contaminated_isolation_blocks(self):
        isolation = IsolationResult(
            executed=True,
            ok=False,
            layers={"workdir": True, "env": True, "readonly": False, "state": True},
            findings=[Finding("ISO_ORIGINAL_MODIFIED", "changed", "critical", "isolation")],
        )
        result = make_result(isolation=isolation)
        self.assertEqual(result.verdict, "BLOCK")
        self.assertFalse(result.merge_ready)

    def test_layers_unverified_drops_trustworthy(self):
        isolation = IsolationResult(
            executed=True,
            ok=True,
            layers={"workdir": True, "env": True, "readonly": True, "state": False},
            findings=[Finding("ISO_GUARD_UNVERIFIED", "no guard", "major", "isolation")],
        )
        result = make_result(isolation=isolation)
        self.assertFalse(result.merge_ready)
        self.assertFalse(result.trustworthy)

    def test_score_floor(self):
        findings = [Finding(f"X{i}", "x", "critical", "scope") for i in range(5)]
        result = make_result(diff_report=diff_report(findings))
        self.assertEqual(result.score, 0)

    def test_reasons_include_path(self):
        finding = Finding("PATH_DENIED", "denied", "critical", "scope", "secrets/a.txt")
        result = make_result(diff_report=diff_report([finding]))
        self.assertTrue(any("secrets/a.txt" in reason for reason in result.reasons))

    def test_to_dict_schema(self):
        data = make_result().to_dict()
        self.assertEqual(data["schema"], "merge-gate/report/v1")
        self.assertEqual(data["verdict"], "PASS")
        self.assertIn("gates", data)
        self.assertIn("diff", data)


class IsolationRecordTests(unittest.TestCase):
    def test_not_run(self):
        self.assertIsNone(isolation_from_record(None))
        self.assertIsNone(isolation_from_record({"status": "not_run"}))

    def test_ok_record(self):
        result = isolation_from_record(
            {"status": "ok", "layers": {"workdir": True, "env": True, "readonly": True, "state": True}, "violations": []}
        )
        self.assertTrue(result.ok)
        self.assertTrue(result.all_layers_ok)

    def test_contaminated_record(self):
        result = isolation_from_record(
            {
                "status": "contaminated",
                "layers": {"workdir": True, "env": True, "readonly": False, "state": True},
                "violations": [{"code": "ISO_ORIGINAL_MODIFIED", "path": "README.md"}],
            }
        )
        self.assertFalse(result.ok)
        self.assertIn("ISO_ORIGINAL_MODIFIED", [f.code for f in result.findings])

    def test_forbidden_read_is_major(self):
        result = isolation_from_record(
            {
                "status": "ok",
                "layers": {"workdir": True, "env": True, "readonly": True, "state": True},
                "violations": [{"code": "ISO_FORBIDDEN_READ", "path": "memory/x"}],
            }
        )
        self.assertEqual(result.findings[0].severity, "major")

    def test_missing_layer_flagged(self):
        result = isolation_from_record(
            {"status": "ok", "layers": {"workdir": True, "env": True, "readonly": True, "state": False}}
        )
        self.assertIn("ISO_LAYER_UNVERIFIED", [f.code for f in result.findings])


class ScorecardTests(unittest.TestCase):
    def _result(self) -> CheckResult:
        finding = Finding("SECRET_OPENAI", "OpenAI key", "critical", "secrets", "src/config.py", 3, "sk-p…(48자)")
        return make_result(diff_report=diff_report([finding]))

    def test_json_roundtrip(self):
        payload = json.loads(to_json(self._result()))
        self.assertEqual(payload["verdict"], "BLOCK")
        self.assertEqual(payload["findings"][0]["code"], "SECRET_OPENAI")

    def test_markdown_sections(self):
        text = to_markdown(self._result())
        for heading in ("# merge-gate report", "## 게이트", "## 발견", "## 4겹 격리", "## 완료 기준"):
            self.assertIn(heading, text)
        self.assertIn("SECRET_OPENAI", text)

    def test_console_output(self):
        import io

        buffer = io.StringIO()
        render_console(self._result(), buffer)
        output = buffer.getvalue()
        self.assertIn("merge-gate v1.0.0", output)
        self.assertIn("BLOCK", output)
        self.assertIn("merge_ready=false", output)


if __name__ == "__main__":
    unittest.main()
