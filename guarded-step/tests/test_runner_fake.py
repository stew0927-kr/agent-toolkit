"""Verdict matrix: every reachable path, plus result-file and finish variants.

The exhaustive part uses :class:`tests.support.FakeTools` (in-process) and
branches only at stages that were actually reached, so the leaf count is the sum
of axis sizes along the path, not their product. ``EXPECTED_LEAVES`` is pinned:
if an axis silently disappears the test fails instead of passing quietly.
"""

import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from guarded_step.config import load_config
from guarded_step.invariants import check_invariants
from guarded_step.runner import run_step
from tests import support
from tests.support import DEFAULT_PLAN, FakeTools, clone

B = {"job": "J", "model": "m", "est_usd": "0.05"}
EXPECTED_LEAVES = 496  # pinned: shrinking means a lost axis, growing a changed table

CG_DRY = [
    ("0", {"code": 0, "json": {"state": "closed"}}),
    ("1", {"code": 1}),
    ("3", {"code": 3, "json": {"state": "open", "retry_after_s": 30}}),
    ("4", {"code": 4}),
    ("6", {"code": 6}),
    ("7", {"code": 7}),
    ("99", {"code": 99}),
]

BC_STATUS = [
    ("clean", {"code": 0, "json": {"kill_switches": [], "active_cooldowns": []}}),
    ("kill_global", {"code": 0, "json": {"kill_switches": [{"scope_key": "global"}]}}),
    ("kill_job", {"code": 0, "json": {"kill_switches": [{"scope_key": "job:J"}]}}),
    ("kill_model", {"code": 0, "json": {"kill_switches": [{"scope_key": "model:m"}]}}),
    ("kill_session", {"code": 0, "json": {"kill_switches": [{"scope_key": "session:matrix-run"}]}}),
    ("cooldown", {"code": 0, "json": {"active_cooldowns": [{"scope_key": "job\x1fJ"}]}}),
    ("5", {"code": 5}),
    ("6", {"code": 6}),
    ("1", {"code": 1}),
    ("99", {"code": 99}),
    ("broken", {"code": 0, "json": None, "stdout_raw": "not json"}),
]

RJ_STEP = [
    ("0", [{"code": 0, "json": {"generation": 1, "lease_token": "t" * 32, "attempt": 1}}]),
    ("0_no_token", [{"code": 0, "json": {"generation": 1, "attempt": 1}}]),
    ("1", [{"code": 1}]),
    ("2", [{"code": 2}]),
    ("3", [{"code": 3}]),
    ("4", [{"code": 4}]),
    ("5-0", [{"code": 5}, {"code": 0, "json": {"generation": 1, "lease_token": "t" * 32}}]),
    ("5-5", [{"code": 5}, {"code": 5}]),
    ("6", [{"code": 6}]),
    ("10", [{"code": 10, "json": {"outcome": "skip"}}]),
    ("11", [{"code": 11}]),
    ("12", [{"code": 12}]),
    ("13", [{"code": 13}]),
    ("14", [{"code": 14}]),
    ("15", [{"code": 15}]),
    ("16", [{"code": 16}]),
    ("17", [{"code": 17}]),
    ("99", [{"code": 99}]),
]

BC_GATE = [
    ("0", {"code": 0, "json": {"reservation_id": "res-1", "idempotent_hit": False}}),
    ("idem", {"code": 0, "json": {"reservation_id": "res-1", "idempotent_hit": True}}),
    ("no_rid", {"code": 0, "json": {"idempotent_hit": False}}),
    ("broken", {"code": 0, "json": None, "stdout_raw": "not json"}),
    ("D001", {"code": 3, "json": {"code": "BC-D001"}}),
    ("D002", {"code": 3, "json": {"code": "BC-D002"}}),
    ("D003", {"code": 3, "json": {"code": "BC-D003"}}),
    ("D004", {"code": 3, "json": {"code": "BC-D004"}}),
    ("D005", {"code": 3, "json": {"code": "BC-D005", "idempotent_hit": True}}),
    ("1", {"code": 1, "json": {"error": {"code": "BC-E201"}}}),
    ("2", {"code": 2}),
    ("4", {"code": 4}),
    ("5", {"code": 5}),
    ("6", {"code": 6}),
    ("99", {"code": 99}),
]

CG_RUN = [
    ("ok", {"code": 0, "spawn": True, "result": {"effect": "applied", "ref": "r1"}}),
    ("ok_no_child", {"code": 0, "spawn": False}),
    ("ok_broken_json", {"code": 0, "spawn": True, "json": None,
                        "result": {"effect": "applied"}}),
    ("2", {"code": 2, "spawn": True, "child_exit": 1}),
    ("5", {"code": 5, "spawn": True, "child_exit": -15}),
    ("3", {"code": 3, "spawn": False}),
    ("4", {"code": 4, "spawn": False}),
    ("1", {"code": 1, "spawn": False}),
    ("6_no_marker", {"code": 6, "spawn": False}),
    ("6_marker", {"code": 6, "spawn": True}),
    ("7_no_marker", {"code": 7, "spawn": False}),
    ("7_marker", {"code": 7, "spawn": True}),
    ("130_no_marker", {"code": 130, "spawn": False}),
    ("130_marker", {"code": 130, "spawn": True}),
    ("99_no_marker", {"code": 99, "spawn": False}),
    ("99_marker", {"code": 99, "spawn": True}),
    ("intent3", {"code": 2, "spawn": True, "intent_code": 3}),
    ("intent14", {"code": 2, "spawn": True, "intent_code": 14}),
    ("exec_missing", {"code": 2, "spawn": True, "exec_not_found": True}),
]

FINISH = [
    ("complete13", {"run-journal": {"complete": [{"code": 13}]}}),
    ("complete3", {"run-journal": {"complete": [{"code": 3}]}}),
    ("complete_broken", {"run-journal": {"complete": [{"code": 0, "json": None,
                                                      "stdout_raw": "x"}]}}),
    ("ok_fail", {"budgetctl": {"ok": [{"code": 1}]}}),
    ("settle_fail", {"budgetctl": {"settle": [{"code": 1}]}}),
]

PROFILES = {
    "nonpure_nobudget": dict(step={"pure": False}, precheck=True, budget=False),
    "nonpure_budget": dict(step={"pure": False, "budget": B}, precheck=True, budget=True),
    "pure_budget": dict(step={"pure": True, "budget": B}, precheck=True, budget=True),
    "pure_nobudget": dict(step={"pure": True}, precheck=True, budget=False),
    "sse_budget": dict(step={"kind": "sse", "pure": True, "budget": B,
                             "sse": {"url": "https://example.invalid/stream"}},
                       precheck=True, budget=True),
    "noprecheck": dict(step={"pure": False, "budget": B}, precheck=False,
                       budget=True, no_precheck=True),
}


def _merge(base, extra):
    out = clone(base)
    for tool, subs in extra.items():
        out.setdefault(tool, {})
        for sub, queue in subs.items():
            out[tool][sub] = queue
    return out


class MatrixExhaustive(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gs-matrix-"))
        self.leaves = []
        self._n = 0

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(self, profile, plan):
        self._n += 1
        tmp = self.root / f"c{self._n}"
        tmp.mkdir()
        support.write_config(tmp, dict(PROFILES[profile]["step"]))
        cfg = replace(load_config(str(tmp / "guarded-step.json")),
                      home=str(tmp / "home"))
        tools = FakeTools(tmp / "home", plan)
        argv = [] if PROFILES[profile]["step"].get("kind") == "sse" else ["python", "-c", "pass"]
        payload = run_step(cfg, "s1", "matrix-run", key_input=None,
                           argv=argv, tools=tools,
                           no_precheck=PROFILES[profile].get("no_precheck", False))
        violations = check_invariants(
            payload["exit"], tools.calls, started=tools.started,
            got_reservation=bool(payload.get("reservation_id")),
            child_ran=tools.child_ran,
            lease_unknown=(payload.get("generation") is None
                           and (payload.get("sub", {}).get("journal_step") or {}).get("exit") == 0))
        for violation in violations:
            self.fail(f"{profile}/{plan.get('_tag')}: {violation} calls="
                      + str([(c["tool"], c["sub"], c["exit"]) for c in tools.calls]))
        self.assertIn(payload["exit"], {0, 10, 20, 30, 40, 1, 2})
        return payload, tools

    def walk(self, profile):
        info = PROFILES[profile]
        stages = []
        if info["precheck"]:
            stages.append(("dry", CG_DRY))
            if info["budget"]:
                stages.append(("status", BC_STATUS))
        stages.append(("step", RJ_STEP))
        if info["budget"]:
            stages.append(("gate", BC_GATE))
        stages.append(("run", CG_RUN))
        self._walk(profile, clone(DEFAULT_PLAN), stages, 0, "", info)

    def _walk(self, profile, plan, stages, idx, path, info):
        name, values = stages[idx]
        last = idx == len(stages) - 1
        for label, value in values:
            trial = self._apply(plan, name, value, info)
            trial["_tag"] = f"{path}{name}:{label}"
            payload, tools = self._run(profile, trial)
            tag = f"{path}{name}:{label}"
            if last:
                self.leaves.append((profile, tag, payload["exit"]))
                if payload["exit"] == 0:
                    for flabel, extra in FINISH:
                        fplan = _merge(trial, extra)
                        fplan["_tag"] = f"{tag},finish:{flabel}"
                        fpayload, _tools = self._run(profile, fplan)
                        self.leaves.append((profile, f"{tag},finish:{flabel}",
                                            fpayload["exit"]))
                continue
            if self._descended(name, tools):
                self._walk(profile, trial, stages, idx + 1, tag + ",", info)
            else:
                self.leaves.append((profile, tag, payload["exit"]))

    def _apply(self, plan, kind, value, info):
        out = clone(plan)
        if kind == "dry":
            queue = list(out["circuit-guard"]["run"])
            out["circuit-guard"]["run"] = [value] + queue[1:]
        elif kind == "status":
            out["budgetctl"]["status"] = [value]
        elif kind == "step":
            out["run-journal"]["step"] = value
        elif kind == "gate":
            out["budgetctl"]["gate"] = [value]
        elif kind == "run":
            queue = list(out["circuit-guard"]["run"])
            if info["precheck"]:
                out["circuit-guard"]["run"] = [queue[0], value]
            else:
                out["circuit-guard"]["run"] = [value]
        return out

    def _descended(self, kind, tools):
        subs = {(c["tool"], c["sub"]) for c in tools.calls}
        executed = any(c["tool"] == "circuit-guard" and c["sub"] == "run"
                       and "--dry-run" not in c["argv"] for c in tools.calls)
        if kind in ("dry", "status"):
            return ("run-journal", "step") in subs
        if kind == "step":
            return ("budgetctl", "gate") in subs or executed
        if kind == "gate":
            return executed
        return False

    def test_every_profile_and_leaf(self):
        for profile in PROFILES:
            self.walk(profile)
        self.assertGreater(len(self.leaves), 300, len(self.leaves))
        sys.stdout.write(f"leaves={len(self.leaves)} invariants I1-I6 ok\n")

    def test_expected_leaves(self):
        for profile in PROFILES:
            self.walk(profile)
        self.assertEqual(len(self.leaves), EXPECTED_LEAVES)


class ChildResultsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gs-child-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_with(self, result, usage):
        support.write_config(self.tmp, {"pure": False})
        cfg = replace(support.load(self.tmp), home=str(self.tmp / "home"))
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"] = [plan["circuit-guard"]["run"][0],
                                        {"code": 0, "spawn": True,
                                         "json": {"called": True},
                                         "result": result, "usage_lines": usage}]
        tools = FakeTools(self.tmp / "home", plan)
        return run_step(cfg, "s1", "r1", key_input=None,
                        argv=["python", "-c", "pass"], tools=tools)

    def test_applied_with_ref(self):
        payload = self.run_with({"effect": "applied", "ref": "ref-9"}, None)
        self.assertEqual(payload["exit"], 0)
        self.assertEqual(payload["ref"], "ref-9")
        self.assertEqual(payload["effect"], "applied")

    def test_declared_none_on_success(self):
        payload = self.run_with({"effect": "none"}, None)
        self.assertEqual(payload["exit"], 0)
        self.assertEqual(payload["effect"], "none")

    def test_missing_result_warns_and_defaults_applied(self):
        payload = self.run_with(None, None)
        self.assertEqual(payload["exit"], 0)
        self.assertEqual(payload["effect"], "applied")
        self.assertIn("GS-W021", payload["warnings"])

    def test_bad_effect_warns(self):
        payload = self.run_with({"effect": "None"}, None)
        self.assertIn("GS-W022", payload["warnings"])

    def test_usage_summed(self):
        payload = self.run_with({"effect": "applied"},
                                ["{\"actual_usd\":\"0.0100\"}", "{\"actual_usd\":\"0.02\"}"])
        self.assertEqual(payload["sub"]["child"]["usage_usd"], "0.0300")

    def test_usage_malformed_lines(self):
        payload = self.run_with({"effect": "applied"},
                                ["{\"actual_usd\":0.01}", "oops", "{\"actual_usd\":\"1e-3\"}",
                                 "{\"actual_usd\":\"-1\"}"])
        self.assertIn("GS-W020", payload["warnings"])
        self.assertIsNone(payload["sub"]["child"]["usage_usd"])


class FinishFailureTest(unittest.TestCase):
    def test_journal_fail_failure_raises_to_40(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-fail-"))
        try:
            support.write_config(tmp, {"pure": False})
            cfg = replace(support.load(tmp), home=str(tmp / "home"))
            plan = clone(DEFAULT_PLAN)
            plan["circuit-guard"]["run"] = [plan["circuit-guard"]["run"][0],
                                            {"code": 2, "spawn": True}]
            plan["run-journal"]["fail"] = [{"code": 13}]
            tools = FakeTools(tmp / "home", plan)
            payload = run_step(cfg, "s1", "r1", key_input=None,
                               argv=["python", "-c", "pass"], tools=tools)
            self.assertEqual(payload["exit"], 40)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class EdgeCases(unittest.TestCase):
    """E01..E29 named tests (unit layer); (R) twins live in test_integration_real."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gs-edge-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def case(self, step, plan, argv=None):
        support.write_config(self.tmp, step)
        return support.run_case(self.tmp, step, plan, argv=argv)

    def test_e01_circuit_race_held_no_child(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"] = [{"code": 0, "json": {"state": "closed"}},
                                        {"code": 3, "json": {"state": "open"}}]
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 20)
        self.assertFalse(tools.started)
        self.assertEqual(tools.calls[-1]["sub"], "fail")
        self.assertIn("--retryable", [a for c in tools.calls if c["sub"] == "fail"
                                      for a in c["argv"]])

    def test_e02_start_race_second_worker_fenced(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 5}, {"code": 13}]
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 20)
        self.assertEqual([c["sub"] for c in tools.calls].count("start"), 1)

    def test_e03_overlapping_cron_fenced(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 13}]
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 20)
        self.assertEqual([c["sub"] for c in tools.calls], ["run", "step"])
        self.assertEqual(tools.calls[0]["argv"][:2], ["run", "--name"])

    def test_e04_repeated_holds_exhaust_attempts(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 14}]
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 40)

    def test_e05_gate_d005_needs_human(self):
        plan = clone(DEFAULT_PLAN)
        plan["budgetctl"]["gate"] = [{"code": 3, "json": {"code": "BC-D005"}}]
        payload, tools = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 40)
        self.assertFalse(tools.started)
        fails = [c for c in tools.calls if c["sub"] == "fail"]
        self.assertIn("unknown", fails[0]["argv"])

    def test_e05_gate_idempotent_hit_needs_human(self):
        plan = clone(DEFAULT_PLAN)
        plan["budgetctl"]["gate"] = [{"code": 0, "json": {"reservation_id": "x",
                                                         "idempotent_hit": True}}]
        payload, tools = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 40)
        self.assertFalse(tools.started)

    def test_e07_usage_file_malformed_lines(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1].update(
            {"usage_lines": ["{\"actual_usd\":0.01}", "x", "{\"actual_usd\":\"-2\"}",
                             "{\"actual_usd\":\"1e-3\"}"]})
        payload, _ = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 0)
        self.assertIn("GS-W020", payload["warnings"])

    def test_e08_result_file_malformed_never_none(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1].update({"code": 2, "spawn": True,
                                                "result": {"effect": "None"}})
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 30)
        fails = [c for c in tools.calls if c["sub"] == "fail"]
        self.assertIn("unknown", fails[0]["argv"])
        self.assertIn("GS-W022", payload["warnings"])

    def test_e09_lease_expired_complete_fenced(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["complete"] = [{"code": 13}]
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 40)

    def test_e11_child_killed_after_intent(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1].update({"code": 2, "spawn": True,
                                                "child_exit": -9})
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 30)
        fails = [c for c in tools.calls if c["sub"] == "fail"]
        self.assertIn("unknown", fails[0]["argv"])

    def test_e12_usage_summed_across_attempts(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1].update(
            {"spawn_times": 2, "usage_lines": ["{\"actual_usd\":\"0.0100\"}"],
             "result": {"effect": "applied"}})
        payload, tools = self.case({"budget": B, "retry": 2, "idempotent": True}, plan)
        self.assertEqual(payload["exit"], 0)
        self.assertEqual(payload["sub"]["child"]["usage_usd"], "0.0200")

    def test_e13_circuit_ok_without_child_json(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1] = {"code": 0, "spawn": False,
                                           "json": {"called": True}}
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 40)
        self.assertIn("no shim trace", payload["reason"])

    def test_e17_step_ok_without_token(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 0, "json": {"generation": 1}}]
        payload, tools = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 40)
        self.assertEqual([c["sub"] for c in tools.calls], ["run", "step"])

    def test_e17_gate_ok_without_reservation(self):
        plan = clone(DEFAULT_PLAN)
        plan["budgetctl"]["gate"] = [{"code": 0, "json": {}}]
        payload, _ = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 2)

    def test_e18_budget_locked_held(self):
        plan = clone(DEFAULT_PLAN)
        plan["budgetctl"]["gate"] = [{"code": 5}]
        payload, tools = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 20)
        fails = [c for c in tools.calls if c["sub"] == "fail"]
        self.assertIn("--retryable", fails[0]["argv"])

    def test_e18_journal_store_unknown_error(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 3}]
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 2)

    def test_e19_step_hang_unexpected(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": -1}]
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 2)

    def test_e21_input_changed_after_completed(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["step"] = [{"code": 16}]
        key = self.tmp / "k.json"
        key.write_text("a")
        payload, _ = self.case({"pure": False}, plan, argv=["python", "-c", "pass"])
        self.assertEqual(payload["exit"], 40)

    def test_e25_sse_fingerprint_mismatch_no_retry(self):
        plan = clone(DEFAULT_PLAN)
        plan["circuit-guard"]["run"][1].update({"code": 2, "spawn": True,
                                                "child_exit": 7})
        payload, tools = self.case({"kind": "sse", "pure": True,
                                    "sse": {"url": "https://x.invalid/s"}}, plan,
                                   argv=[])
        self.assertEqual(payload["exit"], 2)
        fails = [c for c in tools.calls if c["sub"] == "fail"]
        self.assertNotIn("--retryable", fails[0]["argv"])

    def test_e26_ctx_write_fails_before_exec(self):
        from unittest import mock
        plan = clone(DEFAULT_PLAN)
        with mock.patch("guarded_step.runner.atomic_write_json",
                        side_effect=OSError("disk full")):
            payload, tools = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 2)
        self.assertFalse(tools.started)
        self.assertTrue([c for c in tools.calls if c["sub"] == "void"])

    def test_e27_complete_fails_needs_human(self):
        plan = clone(DEFAULT_PLAN)
        plan["run-journal"]["complete"] = [{"code": 3}]
        payload, _ = self.case({"pure": False}, plan)
        self.assertEqual(payload["exit"], 40)
        self.assertIn("complete", payload["reason"])

    def test_e28_budget_finish_failure_keeps_ok(self):
        plan = clone(DEFAULT_PLAN)
        plan["budgetctl"]["ok"] = [{"code": 1}]
        plan["budgetctl"]["settle"] = [{"code": 1}]
        payload, _ = self.case({"budget": B}, plan)
        self.assertEqual(payload["exit"], 0)
        self.assertIn("GS-W031", payload["warnings"])
