import re
import unittest
from pathlib import Path

from guarded_step.config import StepCfg
from guarded_step.translate import (NEXT, SSE_RETRYABLE, TABLE, Rule,
                                     effect_for_failure, resolve_effect_rule,
                                     translate)

EXPECTED_BLOCKS = {
    "rj_step": {0: NEXT, 1: 1, 2: 30, 3: 2, 4: 2, 5: NEXT, 6: 2, 10: 10,
                11: 40, 12: 40, 13: 20, 14: 40, 15: 2, 16: 40, 17: 2},
    "rj_start": {0: NEXT, 1: 1},
    "bc_status": {0: NEXT, 1: 2, 2: 2, 5: 20, 6: 2},
    "bc_gate": {0: NEXT, 1: 1, 2: 2, 3: 2, 4: 2, 5: 20, 6: 2},
    "cg_dry": {0: NEXT, 1: 1, 3: 20, 4: 20},
    "cg_run": {0: 0, 1: 2, 2: 30, 3: 20, 4: 20, 5: 30},
}
EXPECTED_DETAIL = {
    ("bc_gate", 0, "idempotent_hit"): 40,
    ("bc_gate", 0, "no_reservation"): 2,
    ("bc_gate", 3, "BC-D001"): 20,
    ("bc_gate", 3, "BC-D002"): 20,
    ("bc_gate", 3, "BC-D003"): 20,
    ("bc_gate", 3, "BC-D004"): 20,
    ("bc_gate", 3, "BC-D005"): 40,
}
ALLOWED = {0, 10, 20, 30, 40, 1, 2, NEXT}
CALLS = tuple(EXPECTED_BLOCKS)


class MatrixTest(unittest.TestCase):
    def test_every_documented_row_exists(self):
        for call, table in EXPECTED_BLOCKS.items():
            for code, block in table.items():
                rule = translate(call, code, child_may_have_started=False)
                self.assertEqual(rule.block, block, f"{call} {code}")
        for (call, code, detail), block in EXPECTED_DETAIL.items():
            rule = translate(call, code, detail=detail)
            self.assertEqual(rule.block, block, f"{call} {code} {detail}")

    def test_held_rows_are_effectless(self):
        for key, rule in TABLE.items():
            if rule.block == 20:
                self.assertIn(rule.budget, (None, "void"), key)
                self.assertIn(rule.journal, (None, "fail_none_retry"), key)
            if rule.block == 40:
                self.assertNotEqual(rule.journal, "fail_none_retry", key)

    def test_every_table_row_is_reachable(self):
        for key in TABLE:
            call, code = key[0], key[1]
            if isinstance(code, tuple):
                rule = translate(call, code[0], detail=code[1])
            else:
                rule = translate(call, code)
            self.assertIsInstance(rule, Rule)


class TranslateProperty(unittest.TestCase):
    def test_all_codes_all_calls(self):
        for call in CALLS:
            for code in range(256):
                for started in (False, True):
                    rule = translate(call, code, child_may_have_started=started)
                    self.assertIn(rule.block, ALLOWED, (call, code, started))
                    known = code in EXPECTED_BLOCKS[call]
                    if not known:
                        self.assertIn(rule.block, (2, 40), (call, code, started))
                        if started:
                            self.assertEqual(rule.block, 40, (call, code))
                    if rule.block == 20:
                        self.assertIn(rule.budget, (None, "void"))
                        self.assertIn(rule.journal, (None, "fail_none_retry"))
                    if rule.block == 40:
                        self.assertNotEqual(rule.journal, "fail_none_retry")

    def test_negative_and_huge_codes(self):
        for call in CALLS:
            for code in (-1, 255, 130, 9999):
                rule = translate(call, code, child_may_have_started=True)
                self.assertIn(rule.block, (2, 40))
                self.assertNotIn(rule.block, (0, 10, 20))


class EffectTest(unittest.TestCase):
    def step(self, **over):
        return StepCfg(step_id="s1", breaker="b1", **over)

    def child(self, result):
        class C:
            child_exit = 1
        C.result = result
        return C()

    def test_pure_is_none(self):
        self.assertEqual(effect_for_failure(self.step(pure=True), None), "none")

    def test_declared_none(self):
        self.assertEqual(effect_for_failure(self.step(), self.child({"effect": "none"})), "none")

    def test_declared_applied(self):
        self.assertEqual(effect_for_failure(self.step(), self.child({"effect": "applied"})), "applied")

    def test_never_guesses_none(self):
        self.assertEqual(effect_for_failure(self.step(), None), "unknown")
        self.assertEqual(effect_for_failure(self.step(), self.child(None)), "unknown")
        self.assertEqual(effect_for_failure(self.step(), self.child({"effect": "x"})), "unknown")

    def test_failed_rule_gets_effect(self):
        rule = Rule(30, journal="__effect__", budget="fail_settle")
        resolved = resolve_effect_rule(rule, self.step(), self.child(None))
        self.assertEqual(resolved.journal, "fail_unknown")

    def test_sse_non_retryable_becomes_fail_none(self):
        step = self.step(kind="sse", pure=True)
        from dataclasses import replace
        sse_step = replace(step, sse=None)
        child = self.child(None)
        child.child_exit = 6
        rule = Rule(30, journal="__effect__")
        resolved = resolve_effect_rule(rule, sse_step, child)
        self.assertEqual(resolved.journal, "fail_none")
        self.assertFalse(SSE_RETRYABLE[6])


class DocSyncTest(unittest.TestCase):
    """ARCHITECTURE.md carries the same matrix as code (single source check)."""

    def test_doc_table_in_sync(self):
        doc = Path(__file__).resolve().parents[1] / "docs" / "ARCHITECTURE.md"
        self.assertTrue(doc.exists(), "docs/ARCHITECTURE.md 가 없다")
        text = doc.read_text(encoding="utf-8")
        block = re.search(r"<!-- matrix:start -->(.*?)<!-- matrix:end -->",
                          text, re.S)
        self.assertIsNotNone(block, "matrix 블록이 없다")
        rows = {}
        for line in block.group(1).splitlines():
            line = line.strip()
            if not line.startswith("|") or line.startswith("| call"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 5 or set(cells[0]) <= {"-"}:
                continue
            call, code, detail, block_val = cells[0], cells[1], cells[2], cells[3]
            journal = None if cells[4] in ("-", "None") else cells[4]
            budget = None if len(cells) < 6 or cells[5] in ("-", "None") else cells[5]
            key = (call, int(code)) if detail in ("-", "") else (call, (int(code), detail))
            rows[key] = (int(block_val), journal, budget)
        self.assertEqual(set(rows), set(TABLE), "문서와 코드의 행 집합이 다르다")
        for key, (block_val, journal, budget) in rows.items():
            rule = TABLE[key]
            self.assertEqual((rule.block, rule.journal, rule.budget),
                             (block_val, journal, budget), key)


if __name__ == "__main__":
    unittest.main()
