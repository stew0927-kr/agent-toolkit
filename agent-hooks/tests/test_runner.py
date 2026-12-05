"""runner.py 테스트 — 이벤트별 JSON·exit code 계약, 감사 로그, fail-closed."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent_hooks import runner
from agent_hooks.config import Config
from agent_hooks.errors import ConfigError
from agent_hooks.runner import (
    EXIT_ALLOW,
    EXIT_BLOCK,
    EXIT_WARN,
    HOOKS,
    build_output,
    main_run,
    run_hook,
)
from agent_hooks.state import SessionState


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.cfg = Config.from_dict(
            {"profile": "strict-dev", "state_dir": ".claude/agent-hooks/state", "audit_log": ".claude/agent-hooks/audit.jsonl"},
            project_root=self.root,
        )

    def write(self, name: str, text: str) -> str:
        p = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_text(text, encoding="utf-8")
        return p

    def payload(self, **extra):
        base = {"session_id": "s1", "cwd": self.root}
        base.update(extra)
        return base

    def read_payload(self, path: str) -> dict:
        return self.payload(hook_event_name="PostToolUse", tool_name="Read", tool_input={"file_path": path})

    def edit_payload(self, path: str, content: str, tool: str = "Write") -> dict:
        return self.payload(
            hook_event_name="PreToolUse", tool_name=tool, tool_input={"file_path": path, "content": content}
        )

    def bash_payload(self, command: str) -> dict:
        return self.payload(hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": command})


class ContractCase(ProjectCase):
    def test_specs_registered(self):
        self.assertEqual(set(HOOKS), {"session-start", "read-track", "pre-edit", "pre-bash", "post-edit", "stop-gate"})
        for spec in HOOKS.values():
            self.assertIn(spec.event, ("SessionStart", "PreToolUse", "PostToolUse", "Stop"))
            self.assertIn(spec.timeout > 0, (True,))

    def test_session_start_context(self):
        result = run_hook("session-start", config=self.cfg, payload=self.payload(hook_event_name="SessionStart", source="startup"))
        self.assertEqual(result.exit_code, EXIT_ALLOW)
        self.assertEqual(result.action, "allow")
        ctx = result.stdout["hookSpecificOutput"]["additionalContext"]
        self.assertIn("strict-dev", ctx)
        self.assertEqual(result.stdout["hookSpecificOutput"]["hookEventName"], "SessionStart")

    def test_read_track_records(self):
        f = self.write("a.py", "x = 1\n")
        result = run_hook("read-track", config=self.cfg, payload=self.read_payload(f))
        self.assertEqual(result.exit_code, EXIT_ALLOW)
        self.assertIsNone(result.stdout)
        state_file = Path(self.cfg.resolve("state_dir")) / "s1.json"
        self.assertTrue(state_file.exists())
        data = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(len(data["reads"]), 1)

    def test_read_then_edit_allowed(self):
        f = self.write("a.py", "x = 1\n")
        run_hook("read-track", config=self.cfg, payload=self.read_payload(f))
        result = run_hook("pre-edit", config=self.cfg, payload=self.edit_payload(f, "x = 2\n"))
        self.assertEqual(result.exit_code, EXIT_ALLOW, result.decision.message())
        self.assertIsNone(result.stdout)

    def test_edit_without_read_denied(self):
        f = self.write("a.py", "x = 1\n")
        result = run_hook("pre-edit", config=self.cfg, payload=self.edit_payload(f, "x = 2\n"))
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertEqual(result.stdout["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(result.stdout["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("읽기 선행", result.stdout["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn("agent-hooks[pre-edit]", result.stderr)

    def test_pre_bash_deny(self):
        result = run_hook("pre-bash", config=self.cfg, payload=self.bash_payload("rm -rf /"))
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertEqual(result.stdout["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("rm", result.decision.message())

    def test_pre_bash_allow_silent(self):
        result = run_hook("pre-bash", config=self.cfg, payload=self.bash_payload("npm test"))
        self.assertEqual(result.exit_code, EXIT_ALLOW)
        self.assertIsNone(result.stdout)
        self.assertEqual(result.stderr, "")

    def test_pre_bash_warn(self):
        result = run_hook("pre-bash", config=self.cfg, payload=self.bash_payload("sudo apt-get install jq"))
        self.assertEqual(result.exit_code, EXIT_WARN)
        self.assertIn("systemMessage", result.stdout)

    def test_post_edit_block(self):
        f = self.write("bad.py", "def f(:\n")
        payload = self.payload(
            hook_event_name="PostToolUse", tool_name="Write", tool_input={"file_path": f, "content": "def f(:\n"}
        )
        result = run_hook("post-edit", config=self.cfg, payload=payload)
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertEqual(result.stdout["decision"], "block")
        self.assertIn("Python 문법", result.stdout["reason"])

    def test_post_edit_allow(self):
        f = self.write("ok.py", "x = 1\n")
        payload = self.payload(hook_event_name="PostToolUse", tool_name="Write", tool_input={"file_path": f})
        result = run_hook("post-edit", config=self.cfg, payload=payload)
        self.assertEqual(result.exit_code, EXIT_ALLOW)
        self.assertIsNone(result.stdout)

    def test_stop_block(self):
        payload = self.payload(hook_event_name="Stop", last_assistant_message="다 했습니다")
        result = run_hook("stop-gate", config=self.cfg, payload=payload)
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertEqual(result.stdout["decision"], "block")

    def test_stop_allow(self):
        payload = self.payload(
            hook_event_name="Stop",
            last_assistant_message="DONE: 고침\nEVIDENCE: python -m unittest 153 tests OK",
        )
        result = run_hook("stop-gate", config=self.cfg, payload=payload)
        self.assertEqual(result.exit_code, EXIT_ALLOW)
        self.assertIsNone(result.stdout)

    def test_unknown_hook(self):
        with self.assertRaises(ConfigError):
            run_hook("nope", config=self.cfg, payload={})

    def test_event_mismatch_warns(self):
        payload = self.bash_payload("echo hi")
        payload["hook_event_name"] = "PostToolUse"
        result = run_hook("pre-bash", config=self.cfg, payload=payload)
        self.assertEqual(result.exit_code, EXIT_WARN)
        self.assertEqual(result.action, "warn")
        self.assertIn("PostToolUse", result.stdout["systemMessage"])

    def test_null_payload_denied(self):
        result = run_hook("pre-edit", config=self.cfg, stdin_text="null")
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertIn("null", result.decision.message())

    def test_empty_stdin_denied_for_gate(self):
        result = run_hook("pre-edit", config=self.cfg, stdin_text="")
        self.assertEqual(result.exit_code, EXIT_BLOCK)

    def test_empty_stdin_warn_for_record(self):
        result = run_hook("read-track", config=self.cfg, stdin_text="")
        self.assertEqual(result.exit_code, EXIT_WARN)

    def test_bad_json_denied(self):
        result = run_hook("pre-bash", config=self.cfg, stdin_text="{oops")
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertIn("JSON", result.decision.message())

    def test_fail_open_when_configured(self):
        config = Config.from_dict({"fail_closed": False}, project_root=self.root)
        result = run_hook("pre-edit", config=config, stdin_text="{oops")
        self.assertEqual(result.exit_code, EXIT_WARN)


class AuditCase(ProjectCase):
    def test_audit_line(self):
        f = self.write("a.py", "x = 1\n")
        run_hook("pre-edit", config=self.cfg, payload=self.edit_payload(f, "y\n"))
        audit = Path(self.cfg.resolve("audit_log"))
        self.assertTrue(audit.exists())
        lines = audit.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        for key in ("ts", "hook", "event", "tool", "action", "rule", "session_id", "ms"):
            self.assertIn(key, record)
        self.assertEqual(record["action"], "deny")
        self.assertEqual(record["tool"], "Write")

    def test_audit_appends(self):
        for cmd in ("npm test", "git status"):
            run_hook("pre-bash", config=self.cfg, payload=self.bash_payload(cmd))
        lines = Path(self.cfg.resolve("audit_log")).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)

    def test_audit_failure_does_not_change_decision(self):
        config = Config.from_dict({"audit_log": "/proc/definitely/not/writable.jsonl"}, project_root=self.root)
        result = run_hook("pre-bash", config=config, payload=self.bash_payload("npm test"))
        self.assertEqual(result.exit_code, EXIT_ALLOW)

    def test_audit_disabled(self):
        run_hook("pre-bash", config=self.cfg, payload=self.bash_payload("npm test"), audit=False)
        self.assertFalse(Path(self.cfg.resolve("audit_log")).exists())


class FailClosedCase(ProjectCase):
    def test_gate_internal_error_denies(self):
        with mock.patch.dict(runner.HANDLERS, {"pre-bash": mock.Mock(side_effect=RuntimeError("boom"))}):
            result = run_hook("pre-bash", config=self.cfg, payload=self.bash_payload("npm test"))
        self.assertEqual(result.exit_code, EXIT_BLOCK)
        self.assertIn("내부 오류", result.decision.message())

    def test_record_internal_error_warns(self):
        with mock.patch.dict(runner.HANDLERS, {"read-track": mock.Mock(side_effect=RuntimeError("boom"))}):
            result = run_hook("read-track", config=self.cfg, payload=self.read_payload("/tmp/x"))
        self.assertEqual(result.exit_code, EXIT_WARN)

    def test_fail_open_gate(self):
        config = Config.from_dict({"fail_closed": False}, project_root=self.root)
        with mock.patch.dict(runner.HANDLERS, {"pre-bash": mock.Mock(side_effect=RuntimeError("boom"))}):
            result = run_hook("pre-bash", config=config, payload=self.bash_payload("npm test"))
        self.assertEqual(result.exit_code, EXIT_WARN)

    def test_state_unwritable_denies_edit(self):
        # 상태 디렉터리를 파일로 만들어 쓰기를 실패시킨다.
        blocker = Path(self.root) / ".claude" / "agent-hooks" / "state"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("not a dir", encoding="utf-8")
        f = self.write("a.py", "x = 1\n")
        result = run_hook("pre-edit", config=self.cfg, payload=self.edit_payload(f, "y\n"))
        self.assertEqual(result.exit_code, EXIT_BLOCK)


class OutputCase(unittest.TestCase):
    def test_warn_output(self):
        spec = HOOKS["pre-bash"]
        out = build_output(spec, runner.Decision.warn("careful"))
        self.assertIn("systemMessage", out)
        self.assertNotIn("hookSpecificOutput", out)

    def test_deny_unknown_event_falls_back(self):
        spec = HOOKS["session-start"]
        out = build_output(spec, runner.Decision.deny("no"))
        self.assertIn("systemMessage", out)

    def test_allow_context_on_posttooluse(self):
        spec = HOOKS["read-track"]
        decision = runner.Decision.allow(rule="x", details={"context": "hello"})
        out = build_output(spec, decision)
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], "hello")

    def test_reason_capped(self):
        spec = HOOKS["pre-bash"]
        out = build_output(spec, runner.Decision.deny("x" * 9000))
        self.assertLessEqual(len(out["hookSpecificOutput"]["permissionDecisionReason"]), runner.MAX_REASON)


class MainRunCase(ProjectCase):
    def call(self, stdin: str, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            code = main_run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_stdout_is_pure_json(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}, "cwd": self.root})
        # --config가 없으면 cwd에서 설정을 못 찾아 기본 프로필로 동작한다.
        code, out, err = self.call(payload, ["pre-bash"])
        self.assertEqual(code, EXIT_BLOCK)
        self.assertEqual(len(out.strip().splitlines()), 1)
        parsed = json.loads(out)
        self.assertEqual(parsed["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(err)

    def test_allow_prints_nothing(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ok"}, "cwd": self.root})
        code, out, err = self.call(payload, ["pre-bash"])
        self.assertEqual(code, EXIT_ALLOW)
        # 설정을 못 찾은 경우에만 한 줄 경고가 JSON으로 나간다.
        self.assertEqual(json.loads(out)["systemMessage"].count("설정을 찾지 못해"), 1)
        self.assertIn("설정을 찾지 못해", err)

    def test_unknown_hook_exit2(self):
        code, out, err = self.call("{}", ["nope"])
        self.assertEqual(code, EXIT_BLOCK)
        self.assertIn("알 수 없는 훅", err)

    def test_missing_name(self):
        code, _, err = self.call("{}", [])
        self.assertEqual(code, EXIT_BLOCK)
        self.assertIn("훅 이름", err)


if __name__ == "__main__":
    unittest.main()
