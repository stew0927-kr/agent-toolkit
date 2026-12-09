"""test_eval_cmp.py — E01~E16: verdict·tolerance·스키마·동일 입력."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from hobble_audit import eval_cmp
from hobble_audit.errors import ValidationError
from hobble_audit.models import EvalVerdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "evals"


def report(obj, sha="a" * 64):
    return eval_cmp.load_eval_dict(obj, sha256=sha, path=Path("x.json"))


class EvalTest(support.TempCase):
    def test_e01_load_fixture(self):
        before = eval_cmp.load_eval(FIXTURES / "before.json")
        self.assertEqual(before.schema, "hobble-eval/1")
        self.assertEqual(before.suite, "support-desk-44")
        self.assertEqual(before.cases, 44)
        self.assertEqual(set(before.metrics), {"accuracy", "cost_usd"})
        self.assertEqual(len(before.sha256), 64)

    def test_e02_missing_schema(self):
        obj = support.eval_obj()
        del obj["schema"]
        with self.assertRaises(ValidationError) as ctx:
            report(obj)
        self.assertEqual(ctx.exception.code, "HA-V010")

    def test_e03_bad_direction(self):
        obj = support.eval_obj()
        obj["metrics"]["accuracy"]["direction"] = "sideways"
        with self.assertRaises(ValidationError):
            report(obj)

    def test_e04_numbers_only_rejected(self):
        obj = {"schema": "hobble-eval/1", "suite": "s",
               "metrics": {"accuracy": 0.8}}
        with self.assertRaises(ValidationError):
            report(obj)

    def test_e05_suite_mismatch_incomparable(self):
        before = report(support.eval_obj(suite="a"), "a" * 64)
        after = report(support.eval_obj(suite="b"), "b" * 64)
        result = eval_cmp.compare_evals(before, after)
        self.assertIs(result.verdict, EvalVerdict.INCOMPARABLE)
        self.assertTrue(any("suite" in r for r in result.reasons))

    def test_e06_improved(self):
        before = report(support.eval_obj(accuracy=0.80, cost=1.20), "a" * 64)
        after = report(support.eval_obj(accuracy=0.90, cost=1.20), "b" * 64)
        result = eval_cmp.compare_evals(before, after)
        self.assertIs(result.verdict, EvalVerdict.IMPROVED)
        self.assertTrue(any("accuracy" in r and "improved" in r
                            for r in result.reasons))

    def test_e07_regressed(self):
        before = report(support.eval_obj(accuracy=0.80, cost=1.20), "a" * 64)
        after = report(support.eval_obj(accuracy=0.70, cost=1.20), "b" * 64)
        self.assertIs(eval_cmp.compare_evals(before, after).verdict,
                      EvalVerdict.REGRESSED)

    def test_e08_equivalent(self):
        before = report(support.eval_obj(accuracy=0.80, cost=1.20), "a" * 64)
        after = report(support.eval_obj(accuracy=0.801, cost=1.21), "b" * 64)
        result = eval_cmp.compare_evals(before, after)
        self.assertIs(result.verdict, EvalVerdict.EQUIVALENT)

    def test_e09_abs_tolerance_boundary(self):
        for after_value, expected in ((0.805, EvalVerdict.EQUIVALENT),
                                      (0.806, EvalVerdict.IMPROVED),
                                      (0.795, EvalVerdict.EQUIVALENT),
                                      (0.794, EvalVerdict.REGRESSED)):
            with self.subTest(after=after_value):
                before = report(support.eval_obj(accuracy=0.8, cost=1.0), "a" * 64)
                after = report(support.eval_obj(accuracy=after_value, cost=1.0),
                               "b" * 64)
                self.assertIs(eval_cmp.compare_evals(before, after).verdict,
                              expected)

    def test_e10_rel_tolerance_boundary(self):
        for cost, expected in ((1.05, EvalVerdict.EQUIVALENT),
                               (1.06, EvalVerdict.REGRESSED),
                               (0.95, EvalVerdict.EQUIVALENT),
                               (0.94, EvalVerdict.IMPROVED)):
            with self.subTest(cost=cost):
                before = report(support.eval_obj(accuracy=0.8, cost=1.0), "a" * 64)
                after = report(support.eval_obj(accuracy=0.8, cost=cost), "b" * 64)
                self.assertIs(eval_cmp.compare_evals(before, after).verdict,
                              expected)

    def test_e11_missing_metric_uses_rest(self):
        before = report(support.eval_obj(accuracy=0.8, cost=1.0), "a" * 64)
        obj = support.eval_obj(accuracy=0.9, cost=1.0)
        del obj["metrics"]["cost_usd"]
        after = report(obj, "b" * 64)
        result = eval_cmp.compare_evals(before, after)
        self.assertIn("missing:cost_usd", result.reasons)
        self.assertIs(result.verdict, EvalVerdict.IMPROVED)

    def test_e12_no_overlap_incomparable(self):
        before = report({"schema": "hobble-eval/1", "suite": "s",
                         "metrics": {"accuracy": {"value": 0.8, "direction": "higher"}}},
                        "a" * 64)
        after = report({"schema": "hobble-eval/1", "suite": "s",
                        "metrics": {"p95_ms": {"value": 100, "direction": "lower",
                                               "unit": "ms"}}}, "b" * 64)
        self.assertIs(eval_cmp.compare_evals(before, after).verdict,
                      EvalVerdict.INCOMPARABLE)

    def test_e13_too_many_metrics(self):
        metrics = {f"m{i}": {"value": 1, "direction": "higher"} for i in range(21)}
        with self.assertRaises(ValidationError):
            report({"schema": "hobble-eval/1", "suite": "s", "metrics": metrics})

    def test_e14_nan_rejected(self):
        obj = {"schema": "hobble-eval/1", "suite": "s",
               "metrics": {"accuracy": {"value": float("nan"),
                                        "direction": "higher"}}}
        with self.assertRaises(ValidationError):
            report(obj)
        obj["metrics"]["accuracy"]["value"] = True
        with self.assertRaises(ValidationError):
            report(obj)

    def test_e15_identical_input_rejected(self):
        obj = support.eval_obj()
        before = report(obj, "same" * 16)
        after = report(json.loads(json.dumps(obj)), "same" * 16)
        result = eval_cmp.compare_evals(before, after)
        self.assertIs(result.verdict, EvalVerdict.INCOMPARABLE)
        self.assertTrue(any("sha256" in r for r in result.reasons))

    def test_e16_identical_metrics_rejected(self):
        # 수치까지 완전히 같은 두 파일은 같은 측정이다(A C-2) — “equivalent”로
        # 통과시키면 측정 없는 제거가 다시 가능해진다.
        before = report(support.eval_obj(accuracy=0.8, cost=1.0), "a" * 64)
        after = report(support.eval_obj(accuracy=0.8, cost=1.0), "b" * 64)
        result = eval_cmp.compare_evals(before, after)
        self.assertIs(result.verdict, EvalVerdict.INCOMPARABLE)
        self.assertTrue(any("지표" in r or "identical" in r for r in result.reasons),
                        result.reasons)
        # tolerance 안의 미세한 변화는 여전히 equivalent다(e08과 독립된 재확인).
        near = report(support.eval_obj(accuracy=0.8005, cost=1.004), "b" * 64)
        self.assertIs(eval_cmp.compare_evals(before, near).verdict,
                      EvalVerdict.EQUIVALENT)
        before = report(support.eval_obj(accuracy=0.8, cost=1.0), "a" * 64)
        after = report(support.eval_obj(accuracy=0.82, cost=0.9), "b" * 64)
        first = eval_cmp.comparison_json(eval_cmp.compare_evals(before, after))
        reloaded = eval_cmp.compare_evals(
            eval_cmp.load_eval_dict(json.loads(eval_cmp.report_json(before))),
            eval_cmp.load_eval_dict(json.loads(eval_cmp.report_json(after))))
        self.assertEqual(first, eval_cmp.comparison_json(reloaded))


if __name__ == "__main__":
    unittest.main()
