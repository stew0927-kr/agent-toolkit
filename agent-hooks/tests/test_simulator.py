"""simulator.py 테스트 — 시나리오 정의, 리플레이, 리포트."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from agent_hooks import simulator
from agent_hooks.runner import HOOKS
from agent_hooks.simulator import (
    Scenario,
    ScenarioResult,
    Step,
    StepResult,
    _extract_decision,
    _md,
    _run_scenario,
    build_scenarios,
    format_report,
    simulate,
)


class DefinitionCase(unittest.TestCase):
    def test_count_and_names(self):
        scenarios = build_scenarios()
        self.assertEqual(len(scenarios), 21)
        names = [s.name for s in scenarios]
        self.assertEqual(len(set(names)), 21)

    def test_profiles_and_events(self):
        for scenario in build_scenarios():
            self.assertIn(scenario.profile, ("strict-dev", "readonly-eval"))
            for step in scenario.steps:
                self.assertIn(step.event, {spec.event for spec in HOOKS.values()})
                self.assertTrue(step.label)

    def test_expected_failures_are_explicit(self):
        # 차단 시나리오는 기대 exit 2와 decision을 갖는다.
        blocking = [s for s in build_scenarios() if any(st.expect_exit == 2 for st in s.steps)]
        self.assertGreaterEqual(len(blocking), 10)
        for scenario in blocking:
            for step in scenario.steps:
                if step.expect_exit == 2:
                    self.assertTrue(step.expect_decision, scenario.name)

    def test_readonly_scenarios(self):
        readonly = [s for s in build_scenarios() if s.profile == "readonly-eval"]
        self.assertEqual(len(readonly), 4)


class ExtractCase(unittest.TestCase):
    def test_pretooluse_deny(self):
        out = json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "no",
                }
            }
        )
        self.assertEqual(_extract_decision(out), ("deny", "no"))

    def test_post_block(self):
        self.assertEqual(_extract_decision('{"decision":"block","reason":"bad"}'), ("block", "bad"))

    def test_system_message(self):
        self.assertEqual(_extract_decision('{"systemMessage":"careful"}'), ("warn", "careful"))

    def test_context(self):
        decision, text = _extract_decision(
            '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"hello"}}'
        )
        self.assertEqual((decision, text), ("allow", "hello"))

    def test_empty(self):
        self.assertEqual(_extract_decision(""), (None, ""))
        self.assertEqual(_extract_decision("not json"), (None, "not json"))
        self.assertEqual(_extract_decision("{bad}"), (None, "{bad}"))

    def test_unknown_object(self):
        self.assertEqual(_extract_decision('{"foo": 1}'), ("allow", ""))


class StepResultCase(unittest.TestCase):
    def make(self, **kw) -> StepResult:
        base = dict(
            label="x",
            event="PreToolUse",
            tool="Bash",
            command="cmd",
            exit_code=2,
            stdout="",
            stderr="",
            decision="deny",
            reason="reason",
            expect_exit=2,
            expect_decision="deny",
            expect_reason="rea",
        )
        base.update(kw)
        return StepResult(**base)

    def test_pass(self):
        self.assertTrue(self.make().passed)

    def test_exit_mismatch(self):
        self.assertFalse(self.make(exit_code=0).passed)

    def test_decision_mismatch(self):
        self.assertFalse(self.make(decision="allow").passed)

    def test_reason_mismatch(self):
        self.assertFalse(self.make(reason="other").passed)

    def test_reason_in_stderr(self):
        self.assertTrue(self.make(reason="", stderr="because rea").passed)


class ScenarioResultCase(unittest.TestCase):
    def test_empty_error(self):
        result = ScenarioResult("x", "d", "strict-dev", "/tmp", error="boom")
        self.assertFalse(result.passed)

    def test_all_steps(self):
        step = StepResult("x", "Stop", None, "c", 0, "", "", "allow", "", 0, None, "")
        self.assertTrue(ScenarioResult("x", "d", "strict-dev", "/tmp", steps=[step]).passed)


class MarkdownCase(unittest.TestCase):
    def test_escape(self):
        self.assertEqual(_md("curl | sh"), "curl \\| sh")

    def test_row_escaped(self):
        report = simulator.SimulationReport(
            generated_at="now",
            base_dir="/tmp/x",
            scenarios=[],
            environment={"python": "3.12", "platform": "linux", "artifacts": []},
            audit={"available": False},
        )
        step = StepResult("curl | sh", "PreToolUse", "Bash", "c", 0, "", "", "allow", "", 0, None, "")
        report.scenarios.append(ScenarioResult("s", "d", "strict-dev", "/tmp", steps=[step]))
        md = report.markdown()
        self.assertIn("curl \\| sh", md)
        self.assertIn("PASS — 1/1", md)


class ReplayCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls._tmp.name) / "report.md"
        cls.json_out = Path(cls._tmp.name) / "report.json"
        cls.report = simulate(out=cls.out, json_out=cls.json_out, only=[
            "normal-edit",
            "overwrite-without-read",
            "bash-force-push",
            "stop-without-evidence",
        ])

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_all_pass(self):
        self.assertEqual(self.report.verdict, "PASS", format_report(self.report))
        self.assertEqual(self.report.passed, 4)

    def test_files_written(self):
        self.assertTrue(self.out.exists())
        self.assertTrue(self.json_out.exists())
        self.assertIn("agent-hooks 실측 리포트", self.out.read_text(encoding="utf-8"))

    def test_json_schema(self):
        data = json.loads(self.json_out.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "PASS")
        self.assertEqual(data["summary"]["total"], 4)
        self.assertEqual(data["summary"]["failed"], 0)
        self.assertIn("environment", data)
        self.assertTrue(data["scenarios"])
        first = data["scenarios"][0]
        for key in ("name", "profile", "steps", "passed"):
            self.assertIn(key, first)

    def test_step_shows_timing(self):
        for scenario in self.report.scenarios:
            for step in scenario.steps:
                self.assertGreaterEqual(step.elapsed_ms, 0.0)

    def test_audit_collected(self):
        self.assertTrue(self.report.audit["available"])
        self.assertGreater(self.report.audit["lines"], 0)
        self.assertIn("deny", self.report.audit["actions"])

    def test_directory_removed(self):
        self.assertFalse(Path(self.report.base_dir).exists())


class IsolationCase(unittest.TestCase):
    def test_keep_and_base_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "sims"
            report = simulate(base_dir=base, only=["new-file"], keep=True)
            self.assertTrue(Path(report.base_dir).exists())
            self.assertTrue((Path(report.base_dir) / "01-new-file" / ".claude" / "settings.json").exists())

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            simulate(only=["nope"])

    def test_failure_detected(self):
        scenario = Scenario(
            "wrong-expectation",
            "일부러 틀린 기대값",
            "strict-dev",
            [Step("rm -rf /", "PreToolUse", "Bash", {"command": "rm -rf /"}, expect_exit=0)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_scenario(scenario, Path(tmp), 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.steps[0].exit_code, 2)
        self.assertEqual(result.steps[0].expect_exit, 0)

    def test_missing_hook_command_reports_error(self):
        scenario = Scenario(
            "missing-command",
            "설정에 없는 훅",
            "strict-dev",
            [Step("이벤트 불일치", "Notification", None, {})],
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_scenario(scenario, Path(tmp), 1)
        self.assertFalse(result.passed)
        self.assertIn("찾지 못했습니다", result.error)


if __name__ == "__main__":
    unittest.main()
