import unittest

from exec_critic import judge

import helpers

FROZEN = ["tests/test_orders.py"]
EDITABLE = ["src/shop/orders.py"]


def qualify(execution, required=None):
    tests = (execution.report or {}).get("tests") or []
    execution.required_ids = required or [test["id"] for test in tests]
    execution.contract = helpers.CONTRACT
    return judge.evaluate("qualify", execution,
                          (execution.report or {}).get("framework", "unittest"),
                          frozen=FROZEN, editable=EDITABLE)


class JudgeQualifyTest(unittest.TestCase):
    def test_rc_zero_without_report_is_not_pass(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("test_orders.TestOrders.test_sum")]), nonce="other")
        result = qualify(execution)
        self.assertEqual(result["code"], "Q_REPORT_INVALID")

    def test_missing_report(self):
        execution = helpers.execution_from(helpers.report())
        execution.report = None
        result = qualify(execution)
        self.assertEqual(result["code"], "Q_NO_REPORT")

    def test_deselect_is_rejected(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b")],
            summary={"deselected": 1}))
        self.assertEqual(qualify(execution)["code"], "Q_NO_TESTS")

    def test_required_skip(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b", outcome="skipped", message="not ready")]))
        self.assertEqual(qualify(execution)["code"], "Q_ALL_SKIPPED")

    def test_nameerror_in_test_body(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="errored", exc_type="NameError",
                               frames=[helpers.frame("tests/test_orders.py")])]))
        self.assertEqual(qualify(execution)["code"], "Q_TEST_CODE_ERROR")

    def test_source_typeerror_is_a_clean_failure(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="TypeError",
                               frames=[helpers.frame("tests/test_orders.py"),
                                       helpers.frame("src/shop/orders.py")])]))
        result = qualify(execution)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(result["tier"], "source_exception")

    def test_assertion_in_test_is_a_clean_failure(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="AssertionError",
                               frames=[helpers.frame("tests/test_orders.py")])]))
        result = qualify(execution)
        self.assertEqual(result["tier"], "assertion")

    def test_unknown_frame_is_unclassified(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="KeyError",
                               frames=[helpers.frame("vendor/library.py")])]))
        self.assertEqual(qualify(execution)["code"], "Q_UNCLASSIFIED_FAILURE")

    def test_fixture_error_is_rejected(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="errored", exc_type="RuntimeError",
                               phase="fixture", frames=[
                                   helpers.frame("tests/test_orders.py", "setUp")])]))
        self.assertEqual(qualify(execution)["code"], "Q_FIXTURE_ERROR")

    def test_timeout_is_inconclusive(self):
        execution = helpers.execution_from(helpers.report(), timed_out=True)
        self.assertEqual(qualify(execution)["code"], "Q_TIMEOUT")

    def test_pytest_rc_three_is_inconclusive(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b", outcome="passed")], rc=3,
            framework="pytest"), rc=3)
        execution.report["framework"] = "pytest"
        self.assertEqual(qualify(execution)["code"], "Q_INCONCLUSIVE")

    def test_pytest_failed_prefix_is_assertion_tier(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b", outcome="failed",
                                      message="Failed: no raise",
                                      frames=[helpers.frame("tests/test_pytest.py")])],
            framework="pytest"))
        execution.nonce = "n"
        execution.report["framework"] = "pytest"
        result = judge.evaluate("qualify", execution, "pytest", frozen=FROZEN,
                                editable=EDITABLE)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(result["tier"], "assertion")


class JudgeVerifyTest(unittest.TestCase):
    EXPECTED = [{"id": "a.b", "expected": "fail_on_base"}]

    def evaluate(self, execution):
        return judge.evaluate("verify", execution, "unittest", expected=self.EXPECTED,
                              p2p=[], frozen=FROZEN, editable=EDITABLE,
                              expected_shape="assertion")

    def test_pass(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b")]))
        self.assertEqual(self.evaluate(execution)["status"], "pass")

    def test_failed(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="AssertionError",
                               frames=[helpers.frame("tests/test_orders.py")])]))
        self.assertEqual(self.evaluate(execution)["code"], "V_TEST_FAILED")

    def test_missing(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("other")]))
        self.assertEqual(self.evaluate(execution)["code"], "V_TEST_MISSING")

    def test_skipped(self):
        execution = helpers.execution_from(helpers.report(
            tests=[helpers.test_entry("a.b", outcome="skipped")]))
        self.assertEqual(self.evaluate(execution)["code"], "V_TEST_SKIPPED")

    def test_p2p_regression_wins(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="AssertionError",
                               frames=[helpers.frame("tests/test_orders.py")])]))
        result = judge.evaluate("verify", execution, "unittest",
                                expected=self.EXPECTED + [{"id": "a.b",
                                                           "expected": "pass_on_base"}],
                                p2p=["a.b"], frozen=FROZEN, editable=EDITABLE,
                                expected_shape="assertion")
        self.assertEqual(result["code"], "V_P2P_REGRESSION")

    def test_shape_change_detected(self):
        execution = helpers.execution_from(helpers.report(tests=[
            helpers.test_entry("a.b", outcome="failed", exc_type="NameError",
                               frames=[helpers.frame("tests/test_orders.py")])]))
        result = judge.evaluate("verify", execution, "unittest", expected=self.EXPECTED,
                                p2p=[], frozen=FROZEN, editable=EDITABLE,
                                expected_shape="source_exception")
        self.assertEqual(result["code"], "V_FAILURE_SHAPE_CHANGED")


if __name__ == "__main__":
    unittest.main()
