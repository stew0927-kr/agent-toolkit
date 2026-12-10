"""번역표: §5.3 모든 행 + 표에 없는 (도구, 호출, 0~255) 전수(J4, AC02)."""

from __future__ import annotations

import unittest

from dev_gate import translate
from dev_gate.translate import CALLS, TABLE, DETAIL, EXPECTED_ROWS, classify_status, translate as tr


class Rows(unittest.TestCase):
    def test_row_count_is_52(self):
        self.assertEqual(translate.rows(), 52)
        self.assertEqual(EXPECTED_ROWS, 52)
        print("rows=%d" % translate.rows())

    def test_py_codegraph_rows(self):
        tool = "py-codegraph"
        expected = {
            ("init", 0): ("DG-C10", "info"),
            ("update", 0): ("DG-C10", "info"),
            ("update", 4): ("DG-C10", "error"),
            ("update", 2): ("DG-C10", "error"),
            ("update", 3): ("DG-C10", "error"),
            ("status", 0): ("DG-C10", "pass"),
            ("status", 1): ("DG-C10", "block"),
            ("cycles", 0): ("DG-C11", "pass"),
            ("cycles", 1): ("DG-C11", "info"),
            ("affected", 0): ("DG-C14", "pass"),
            ("affected", 1): ("DG-C14", "warn"),
        }
        for (call, code), (check_id, status) in expected.items():
            checks = tr(tool, call, code, None)
            self.assertEqual(checks[0].id, check_id, (call, code))
            self.assertEqual(checks[0].status, status, (call, code))

    def test_exec_critic_rows(self):
        table = {
            "verify": {0: "pass", 1: "block", 2: "error", 3: "error", 4: "human",
                       5: "human", 6: "warn", 7: "block", 8: "block", 9: "warn"},
            "qualify": {0: "pass", 2: "error", 3: "error", 5: "block", 6: "warn",
                        8: "block", 9: "warn"},
            "audit": {0: "pass", 1: "block", 2: "error", 3: "error", 5: "human",
                      6: "warn", 7: "block", 8: "block", 9: "warn"},
        }
        for call, codes in table.items():
            for code, status in codes.items():
                checks = tr("exec-critic", call, code, None)
                self.assertEqual(checks[0].status, status, (call, code))

    def test_merge_gate_rows(self):
        table = {0: "pass", 10: "warn", 20: "block", 2: "error", 3: "error", 124: "error"}
        for code, status in table.items():
            checks = tr("merge-gate", "check", code, None)
            self.assertEqual(checks[0].status, status, code)

    def test_detail_codes(self):
        checks = tr("exec-critic", "qualify", 5, {"code": "Q_BASE_PASS"})
        self.assertEqual(checks[0].status, "block")
        self.assertEqual(checks[0].code, "Q_BASE_PASS")
        checks = tr("exec-critic", "audit", 7, {"code": "V_FROZEN_MODIFIED"})
        self.assertEqual(checks[0].status, "block")
        checks = tr("exec-critic", "verify", 2, {"code": "E_NOT_FROZEN"})
        self.assertEqual((checks[0].status, checks[0].cap), ("warn", "warn"))
        self.assertEqual(checks[0].id, "DG-C20")
        checks = tr("exec-critic", "verify", 5, {"code": "V_BASE_MISMATCH"})
        self.assertEqual(checks[0].status, "human")
        checks = tr("exec-critic", "audit", 8, {"code": "E_BUNDLE_TAMPERED"})
        self.assertEqual(checks[0].status, "block")


class Unlisted(unittest.TestCase):
    """4도구 × 8호출 × 256 = 8,192 조합에서 표에 없는 것은 모두 error(J4)."""

    def test_every_unlisted_combination_is_error(self):
        checked = 0
        for tool, calls in CALLS.items():
            self.assertEqual(len(calls), 8, tool)
            for call in calls:
                for code in range(256):
                    checked += 1
                    if not translate.unlisted(tool, call, code, None):
                        # 표에 있는 행은 error일 수도 있다(예: update 2 = E_USAGE).
                        checks = tr(tool, call, code, None)
                        self.assertEqual(len(checks), 1, (tool, call, code))
                        continue
                    checks = tr(tool, call, code, None)
                    self.assertEqual(checks[0].status, "error", (tool, call, code))
                    self.assertTrue(checks[0].code.startswith("DG-X"), (tool, call, code))
        self.assertEqual(checked, 8192)
        print("unlisted=%d all error" % checked)

    def test_unlisted_never_looks_like_pass(self):
        checks = tr("merge-gate", "check", 99, None)
        self.assertEqual(checks[0].status, "error")
        checks = tr("agent-hooks", "run", 0, None)
        self.assertEqual(checks[0].status, "error")


class StatusClassification(unittest.TestCase):
    def test_stale_is_block(self):
        state, detail = classify_status([{"code": "S_STALE_FILES", "severity": "error"}])
        self.assertEqual(state, "block")
        self.assertIn("S_STALE_FILES", detail)

    def test_cycle_only_is_pass(self):
        state, _ = classify_status([{"code": "S_CYCLE_HARD", "severity": "error"}])
        self.assertEqual(state, "pass")

    def test_warning_only_is_pass(self):
        state, _ = classify_status([{"code": "W_UNINDEXED_RATIO", "severity": "warning"}])
        self.assertEqual(state, "pass")

    def test_no_problems_is_pass(self):
        self.assertEqual(classify_status([])[0], "pass")
        self.assertEqual(classify_status(None)[0], "pass")


class TableShape(unittest.TestCase):
    def test_keys_are_tool_call_exit(self):
        for key in TABLE:
            self.assertEqual(len(key), 3)
            self.assertIsInstance(key[2], int)
        for key in DETAIL:
            self.assertEqual(len(key), 4)
            self.assertIsInstance(key[3], str)


if __name__ == "__main__":
    unittest.main()
