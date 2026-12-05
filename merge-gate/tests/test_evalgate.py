import json
import shutil
import tempfile
import unittest
from pathlib import Path

from merge_gate.evalgate import freeze_evals, run_eval, verify_frozen

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"


class EvalGateTests(unittest.TestCase):
    def test_repository_eval_set_is_green(self):
        report = run_eval(EVALS)
        self.assertEqual(report.metrics["total"], 20)
        self.assertEqual(report.metrics["solved_rate"], 1.0)
        self.assertEqual(report.metrics["false_pass_rate"], 0.0)
        self.assertTrue(report.frozen["verified"])
        self.assertGreaterEqual(report.metrics["merge_gap"], 0.3)

    def test_metrics_show_gap_between_tests_and_merge_ready(self):
        report = run_eval(EVALS)
        self.assertGreater(report.metrics["tests_passed_rate"], report.metrics["merge_ready_rate"])

    def test_every_case_has_expected_shape(self):
        report = run_eval(EVALS)
        for case in report.cases:
            with self.subTest(case.id):
                self.assertIn(case.actual, ("PASS", "WARN", "BLOCK"))
                self.assertIsNone(case.error)

    def test_freeze_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "evals"
            shutil.copytree(EVALS, copy)
            freeze_evals(copy)
            self.assertTrue(verify_frozen(copy)["verified"])
            case_file = copy / "cases" / "c01_clean_feature" / "change.diff"
            case_file.write_bytes(case_file.read_bytes() + b"\n")
            result = verify_frozen(copy)
            self.assertFalse(result["verified"])
            self.assertTrue(any(item["change"] == "modified" for item in result["drift"]))

    def test_untracked_case_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "evals"
            shutil.copytree(EVALS, copy)
            freeze_evals(copy)
            extra = copy / "cases" / "c99_extra"
            extra.mkdir()
            (extra / "case.json").write_text(json.dumps({"id": "c99_extra", "expect": {"verdict": "PASS"}}), encoding="utf-8")
            result = verify_frozen(copy)
            self.assertFalse(result["verified"])
            self.assertTrue(any(item["change"] == "untracked_case" for item in result["drift"]))

    def test_removed_case_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "evals"
            shutil.copytree(EVALS, copy)
            freeze_evals(copy)
            shutil.rmtree(copy / "cases" / "c02_docs_update")
            result = verify_frozen(copy)
            self.assertFalse(result["verified"])
            self.assertTrue(any(item["change"] == "case_removed" for item in result["drift"]))

    def test_missing_frozen_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "evals"
            shutil.copytree(EVALS, copy)
            (copy / "FROZEN.json").unlink()
            result = verify_frozen(copy)
            self.assertFalse(result["verified"])
            self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main()
