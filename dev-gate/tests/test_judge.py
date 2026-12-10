"""판정 결합: §5.2 결합 행렬 19행 + 전수 5,400 조합 + 속성(J1~J5, AC03)."""

from __future__ import annotations

import random
import unittest

from dev_gate.errors import BLOCK, ERROR, NEEDS_HUMAN, PASS, WARN
from dev_gate.judge import Check, judge, judge_tool

EXPECTED_COMBOS = 5400

PLAIN = {PASS: 0, WARN: 10, BLOCK: 20, NEEDS_HUMAN: 40, ERROR: 2}
PRIORITY = [BLOCK, NEEDS_HUMAN, ERROR, WARN, PASS]


def make_checks(bundle="ok", exec_="pass", mg="pass_trusted", pcg="pass", own="none"):
    """축 이름 → 체크 목록(테스트가 직접 적은 사상표)."""
    checks = []
    if bundle == "none":
        checks.append(Check("DG-C20", "dev-gate", "warn", "NO_BUNDLE", cap="warn"))
    elif bundle == "ok":
        checks.append(Check("DG-C20", "dev-gate", "pass", None))
        checks.append(Check("DG-C21", "dev-gate", "pass", None))
    else:
        checks.append(Check("DG-C20", "dev-gate", "pass", None))
        checks.append(Check("DG-C21", "dev-gate", "human", "BUNDLE_CHANGED_WITH_FIX"))

    if exec_ == "pass":
        checks += [Check("DG-C22", "exec-critic", "pass", None),
                   Check("DG-C23", "exec-critic", "pass", None),
                   Check("DG-C24", "exec-critic", "pass", None)]
    elif exec_ == "warn":
        checks += [Check("DG-C22", "exec-critic", "warn", "Q_INCONCLUSIVE", cap="warn"),
                   Check("DG-C23", "exec-critic", "pass", None),
                   Check("DG-C24", "exec-critic", "skip", None)]
    elif exec_ == "block":
        checks += [Check("DG-C22", "exec-critic", "pass", None),
                   Check("DG-C23", "exec-critic", "block", "V_FROZEN_MODIFIED"),
                   Check("DG-C24", "exec-critic", "skip", None)]
    elif exec_ == "human":
        checks += [Check("DG-C22", "exec-critic", "pass", None),
                   Check("DG-C23", "exec-critic", "pass", None),
                   Check("DG-C24", "exec-critic", "human", "EXHAUSTED")]
    elif exec_ == "error":
        checks += [Check("DG-C22", "exec-critic", "error", "DG-T001"),
                   Check("DG-C23", "exec-critic", "skip", None),
                   Check("DG-C24", "exec-critic", "skip", None)]
    else:
        checks += [Check("DG-C22", "exec-critic", "skip", None),
                   Check("DG-C23", "exec-critic", "skip", None),
                   Check("DG-C24", "exec-critic", "skip", None)]

    if mg == "pass_trusted":
        checks += [Check("DG-C30", "merge-gate", "pass", None),
                   Check("DG-C31", "merge-gate", "pass", None)]
    elif mg == "pass_untrusted":
        checks += [Check("DG-C30", "merge-gate", "pass", None),
                   Check("DG-C31", "merge-gate", "warn", "NOT_TRUSTWORTHY", cap="warn")]
    elif mg == "warn":
        checks += [Check("DG-C30", "merge-gate", "warn", "MG_WARN"),
                   Check("DG-C31", "merge-gate", "warn", "NOT_MERGE_READY", cap="warn")]
    elif mg == "block":
        checks += [Check("DG-C30", "merge-gate", "block", "MG_BLOCK"),
                   Check("DG-C31", "merge-gate", "warn", "NOT_TRUSTWORTHY", cap="warn")]
    else:
        checks += [Check("DG-C30", "merge-gate", "error", "MG_CONFIG"),
                   Check("DG-C31", "merge-gate", "skip", None)]

    if pcg == "pass":
        checks += [Check("DG-C10", "py-codegraph", "pass", None),
                   Check("DG-C11", "py-codegraph", "pass", None)]
    elif pcg == "warn":
        checks += [Check("DG-C10", "py-codegraph", "pass", None),
                   Check("DG-C13", "py-codegraph", "warn", "PREEXISTING_CYCLE")]
    elif pcg == "block":
        checks += [Check("DG-C10", "py-codegraph", "pass", None),
                   Check("DG-C11", "py-codegraph", "block", "NEW_CYCLE")]
    elif pcg == "uncovered":
        checks += [Check("DG-C10", "py-codegraph", "pass", None),
                   Check("DG-C15", "py-codegraph", "warn", "UNCOVERED_TESTS")]
    elif pcg == "error":
        checks += [Check("DG-C10", "py-codegraph", "error", "DG-T001"),
                   Check("DG-C11", "py-codegraph", "skip", None)]
    else:
        checks += [Check("DG-C10", "py-codegraph", "skip", None),
                   Check("DG-C11", "py-codegraph", "skip", None)]

    if own == "c40warn":
        checks.append(Check("DG-C40", "dev-gate", "warn", "REVIEW_SIZE"))
    elif own == "c41block":
        checks.append(Check("DG-C41", "dev-gate", "block", "INDEX_COMMITTED"))
    elif own == "c00empty":
        checks.append(Check("DG-C00", "dev-gate", "info", "EMPTY_DIFF", cap="warn"))
    return checks


def expected_verdict(checks) -> str:
    """`judge.py`와 코드를 공유하지 않는 독립 구현(정렬 기반)."""
    levels = []
    for check in checks:
        if check.status == "block":
            levels.append(BLOCK)
        elif check.status == "human":
            levels.append(NEEDS_HUMAN)
        elif check.status == "error":
            levels.append(ERROR)
        elif check.status == "warn":
            levels.append(WARN)
    worst = sorted(levels, key=PRIORITY.index)[0] if levels else PASS
    if worst == PASS:
        if any(check.cap == "warn" for check in checks):
            worst = WARN
        elif not [check for check in checks if check.id == "DG-C20" and check.status == "pass"]:
            worst = WARN
    return worst


def expected_exit(verdict, style) -> int:
    if style == "plain":
        return PLAIN[verdict]
    if style == "ci":
        return 0 if verdict in (PASS, WARN) else PLAIN[verdict]
    return 20 if verdict == BLOCK else 0


class Matrix(unittest.TestCase):
    """§5.2 결합 행렬 19행."""

    CASES = [
        # (bundle, exec, mg, pcg, own, verdict, caught_by tools)
        ("ok", "pass", "pass_trusted", "pass", "none", PASS, []),
        ("ok", "block", "pass_trusted", "pass", "none", BLOCK, ["exec-critic"]),
        ("ok", "pass", "block", "pass", "none", BLOCK, ["merge-gate"]),
        ("ok", "block", "block", "pass", "none", BLOCK, ["exec-critic", "merge-gate"]),
        ("none", "skip", "pass_trusted", "pass", "none", WARN, []),
        ("none", "skip", "block", "pass", "none", BLOCK, ["merge-gate"]),
        ("ok", "warn", "pass_trusted", "pass", "none", WARN, []),
        ("ok", "pass", "warn", "pass", "none", WARN, []),
        ("ok", "pass", "pass_untrusted", "pass", "none", WARN, []),
        ("ok", "pass", "pass_trusted", "block", "none", BLOCK, ["py-codegraph"]),
        ("ok", "pass", "pass_trusted", "warn", "none", WARN, []),
        ("ok", "pass", "pass_trusted", "uncovered", "none", WARN, []),
        ("ok", "pass", "pass_trusted", "block", "none", BLOCK, ["py-codegraph"]),
        ("human", "skip", "pass_trusted", "pass", "none", NEEDS_HUMAN, ["dev-gate"]),
        ("ok", "human", "pass_trusted", "pass", "none", NEEDS_HUMAN, ["exec-critic"]),
        ("ok", "error", "pass_trusted", "pass", "none", ERROR, []),
        ("ok", "error", "block", "pass", "none", BLOCK, ["merge-gate"]),
        ("ok", "pass", "pass_trusted", "pass", "c41block", BLOCK, ["dev-gate"]),
        ("ok", "pass", "pass_trusted", "pass", "c40warn", WARN, []),
    ]

    def test_matrix(self):
        for index, (bundle, exec_, mg, pcg, own, verdict, caught) in enumerate(self.CASES, start=1):
            checks = make_checks(bundle, exec_, mg, pcg, own)
            result = judge(checks)
            self.assertEqual(result.verdict, verdict, "row %d" % index)
            tools = sorted({item["tool"] for item in result.caught_by})
            self.assertEqual(tools, sorted(caught), "row %d caught_by" % index)
            self.assertEqual(result.exit, PLAIN[verdict], "row %d exit" % index)

    def test_row18_divergence(self):
        checks = make_checks()
        checks.append(Check("DG-C33", "dev-gate", "block", "RESULT_DIVERGENCE"))
        result = judge(checks)
        self.assertEqual(result.verdict, BLOCK)
        self.assertEqual(sorted({c["tool"] for c in result.caught_by}), ["dev-gate"])

    def test_e01_no_bundle_caps_warn(self):
        result = judge(make_checks(bundle="none", exec_="skip"))
        self.assertEqual(result.verdict, WARN)
        self.assertEqual(result.exit, 10)
        self.assertIn("DG-C20", result.capped_by)

    def test_e21_mg_warn_ec_fail_blocks(self):
        # merge-gate WARN(10) + exec-critic FAIL(1) → BLOCK, caught_by=[exec-critic] (R5)
        checks = [Check("DG-C20", "dev-gate", "pass", None),
                  Check("DG-C30", "merge-gate", "warn", "MG_WARN"),
                  Check("DG-C23", "exec-critic", "block", "V_TEST_FAILED")]
        result = judge(checks)
        self.assertEqual(result.verdict, BLOCK)
        self.assertEqual([c["tool"] for c in result.caught_by], ["exec-critic"])


class Precedence(unittest.TestCase):
    def test_all_pairs(self):
        order = [BLOCK, NEEDS_HUMAN, ERROR, WARN, PASS]
        for higher in order:
            for lower in order:
                if order.index(higher) >= order.index(lower):
                    continue
                checks = [Check("DG-C20", "dev-gate", "pass", None), Check("DG-C30", "merge-gate", "pass", None)]
                status_of = {BLOCK: "block", NEEDS_HUMAN: "human", ERROR: "error", WARN: "warn", PASS: "pass"}
                checks.append(Check("DG-X1", "exec-critic", status_of[higher]))
                checks.append(Check("DG-X2", "merge-gate", status_of[lower]))
                self.assertEqual(judge(checks).verdict, higher)

    def test_skip_is_neutral(self):
        checks = [Check("DG-C20", "dev-gate", "pass", None),
                  Check("DG-C22", "exec-critic", "skip", None)]
        self.assertEqual(judge(checks).verdict, PASS)

    def test_info_is_neutral(self):
        checks = [Check("DG-C20", "dev-gate", "pass", None),
                  Check("DG-C10", "py-codegraph", "info", None)]
        self.assertEqual(judge(checks).verdict, PASS)


class Caps(unittest.TestCase):
    def test_cap_downgrades_pass(self):
        checks = [Check("DG-C20", "dev-gate", "pass", None),
                  Check("DG-C31", "merge-gate", "pass", None, cap="warn")]
        result = judge(checks)
        self.assertEqual(result.verdict, WARN)
        self.assertEqual(result.capped_by, ["DG-C31"])

    def test_missing_bundle_blocks_pass_without_cap(self):
        # J1: cap이 실수로 빠져도 번들 없음은 PASS가 아니다(R3).
        checks = [Check("DG-C30", "merge-gate", "pass", None),
                  Check("DG-C22", "exec-critic", "skip", None)]
        self.assertEqual(judge(checks).verdict, WARN)

    def test_cap_does_not_override_block(self):
        checks = [Check("DG-C20", "dev-gate", "pass", None),
                  Check("DG-C30", "merge-gate", "block", "MG_BLOCK", cap="warn")]
        self.assertEqual(judge(checks).verdict, BLOCK)


class ExitStyles(unittest.TestCase):
    def test_all(self):
        expected = {
            "plain": {PASS: 0, WARN: 10, BLOCK: 20, NEEDS_HUMAN: 40, ERROR: 2},
            "ci": {PASS: 0, WARN: 0, BLOCK: 20, NEEDS_HUMAN: 40, ERROR: 2},
            "hook": {PASS: 0, WARN: 0, BLOCK: 20, NEEDS_HUMAN: 0, ERROR: 0},
        }
        statuses = {PASS: "pass", WARN: "warn", BLOCK: "block", NEEDS_HUMAN: "human", ERROR: "error"}
        for style, table in expected.items():
            for verdict, code in table.items():
                checks = [Check("DG-C20", "dev-gate", "pass", None),
                          Check("DG-C99", "dev-gate", statuses[verdict])]
                self.assertEqual(judge(checks, exit_style=style).exit, code, (style, verdict))


class JudgeExhaustive(unittest.TestCase):
    """3 × 6 × 5 × 5 × 4 × 3 = 5,400 조합."""

    BUNDLE = ["none", "ok", "human"]
    EXEC = ["pass", "warn", "block", "human", "error", "skip"]
    MG = ["pass_trusted", "pass_untrusted", "warn", "block", "error"]
    PCG = ["pass", "warn", "block", "error", "skip"]
    OWN = ["none", "c40warn", "c41block", "c00empty"]
    STYLE = ["plain", "ci", "hook"]

    def test_combos(self):
        combos = 0
        invariant_checks = 0
        for bundle in self.BUNDLE:
            for exec_ in self.EXEC:
                for mg in self.MG:
                    for pcg in self.PCG:
                        for own in self.OWN:
                            checks = make_checks(bundle, exec_, mg, pcg, own)
                            for style in self.STYLE:
                                combos += 1
                                result = judge(checks, exit_style=style)
                                self.assertEqual(result.verdict, expected_verdict(checks),
                                                 (bundle, exec_, mg, pcg, own))
                                self.assertEqual(result.exit, expected_exit(result.verdict, style))
                                self._invariants(checks, result)
                                invariant_checks += 1
        self.assertEqual(combos, EXPECTED_COMBOS)
        print("combos=%d" % combos)
        print("invariants J1-J5 ok")

    def _invariants(self, checks, result):
        # J1: 번들 없음이면 PASS 아님
        if not any(c.id == "DG-C20" and c.status == "pass" for c in checks):
            self.assertNotEqual(result.verdict, PASS)
        # J2: 판정 불가(6·9)·신뢰 불가는 PASS 아님
        if any(c.id == "DG-C31" and c.code == "NOT_TRUSTWORTHY" for c in checks):
            self.assertNotEqual(result.verdict, PASS)
        if any(c.id == "DG-C22" and c.code == "Q_INCONCLUSIVE" for c in checks):
            self.assertNotEqual(result.verdict, PASS)
        # J3: block 체크가 있으면 BLOCK
        if any(c.status == "block" for c in checks):
            self.assertEqual(result.verdict, BLOCK)
        # J4: error만으로 PASS·WARN이 되지 않는다
        if any(c.status == "error" for c in checks) and not any(
                c.status in ("block", "human") for c in checks):
            self.assertIn(result.verdict, (ERROR,))
        # J5: caught_by는 block·human 체크의 도구 집합과 같다
        tools = {c.tool for c in checks if c.status in ("block", "human")}
        self.assertEqual({item["tool"] for item in result.caught_by}, tools)
        if result.verdict == BLOCK:
            self.assertTrue(result.caught_by)


class JudgeRandom(unittest.TestCase):
    """무작위 체크 목록 2,000개(시드 고정)로 J1~J5 확인."""

    def test_random(self):
        rng = random.Random(20261211)
        statuses = ["pass", "warn", "block", "human", "error", "skip", "info"]
        tools_list = ["dev-gate", "py-codegraph", "exec-critic", "merge-gate"]
        for _ in range(2000):
            checks = []
            for _ in range(rng.randint(0, 8)):
                status = rng.choice(statuses)
                cap = "warn" if rng.random() < 0.3 else None
                checks.append(Check("DG-X%d" % rng.randint(0, 99), rng.choice(tools_list),
                                    status, None, cap=cap))
            if rng.random() < 0.7:
                checks.append(Check("DG-C20", "dev-gate", "pass", None))
            result = judge(checks)
            self.assertEqual(result.verdict, expected_verdict(checks))
            tools = {c.tool for c in checks if c.status in ("block", "human")}
            self.assertEqual({item["tool"] for item in result.caught_by}, tools)
            if any(c.status == "block" for c in checks):
                self.assertEqual(result.verdict, BLOCK)


class Standalone(unittest.TestCase):
    def test_tool_subset(self):
        checks = make_checks(bundle="ok", exec_="pass", mg="block")
        self.assertEqual(judge_tool(checks, "exec-critic").verdict, PASS)
        self.assertEqual(judge_tool(checks, "merge-gate").verdict, BLOCK)

    def test_missing_tool_is_pass(self):
        self.assertEqual(judge_tool(make_checks(), "agent-hooks").verdict, PASS)


if __name__ == "__main__":
    unittest.main()
