"""T129~T143 — CLI surface, exit codes and JSON schemas."""

from __future__ import annotations

import contextlib
import io
import json
import os
import unittest

from run_journal import cli
from support import Base


class CliTests(Base):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.path, *argv])
        return code, out.getvalue(), err.getvalue()

    def step_ready(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a")

    # -- T129: the eight step outcomes -------------------------------------
    def test_t129_step_exit_codes(self) -> None:
        self.run_cli("start", "--run", "ok", "--steps", "a")
        self.assertEqual(self.run_cli("step", "--run", "ok", "--step", "a",
                                      "--key", "ka")[0], 0)
        self.assertEqual(self.run_cli("step", "--run", "ok", "--step", "a",
                                      "--key", "ka")[0], 13)          # lease held
        self.run_cli("start", "--run", "done", "--steps", "a")
        code, out, _ = self.run_cli("--json", "step", "--run", "done", "--step", "a",
                                    "--key", "kd", "--pure")
        token = json.loads(out)["lease_token"]
        self.run_cli("complete", "--run", "done", "--step", "a", "--token", token)
        self.assertEqual(self.run_cli("step", "--run", "done", "--step", "a",
                                      "--key", "kd")[0], 10)          # already done
        self.assertEqual(self.run_cli("step", "--run", "done", "--step", "a",
                                      "--key", "other")[0], 16)       # key mismatch
        self.run_cli("start", "--run", "wait", "--steps", "a")
        self.assertEqual(self.run_cli("step", "--run", "wait", "--step", "a",
                                      "--key", "kw", "--unattended")[0], 11)
        self.assertEqual(self.run_cli("step", "--run", "wait", "--step", "a",
                                      "--key", "kw")[0], 11)          # waiting
        self.run_cli("start", "--run", "can", "--steps", "a")
        code, out, _ = self.run_cli("--json", "step", "--run", "can", "--step", "a",
                                    "--key", "kc")
        token = json.loads(out)["lease_token"]
        self.run_cli("await-approval", "--run", "can", "--step", "a", "--token",
                     token, "--reason", "send")
        self.run_cli("deny", "--run", "can", "--step", "a", "--by", "jun",
                     "--reason", "no")
        self.assertEqual(self.run_cli("step", "--run", "can", "--step", "a",
                                      "--key", "kc")[0], 12)          # not approved
        self.run_cli("start", "--run", "failed", "--steps", "a")
        code, out, _ = self.run_cli("--json", "step", "--run", "failed", "--step",
                                    "a", "--key", "kf", "--pure")
        token = json.loads(out)["lease_token"]
        self.run_cli("fail", "--run", "failed", "--step", "a", "--token", token,
                     "--error", "boom")
        self.assertEqual(self.run_cli("step", "--run", "failed", "--step", "a",
                                      "--key", "kf")[0], 2)           # step failed
        self.run_cli("start", "--run", "unc", "--steps", "a")
        token = self.j.claim_step("unc", "a", key="ku").lease.token
        self.j.reserve_intent("unc", "a", token=token, external_key="e1")
        self.clock.advance(600)
        self.assertEqual(self.run_cli("step", "--run", "unc", "--step", "a",
                                      "--key", "ku")[0], 14)          # uncertain
    # -- T130 --------------------------------------------------------------
    def test_t130_start_new_and_finished(self) -> None:
        self.assertEqual(self.run_cli("start", "--run", "r", "--steps", "a")[0], 0)
        self.assertEqual(self.run_cli("start", "--run", "r", "--steps", "a")[0], 0)
        self.run_cli("step", "--run", "r", "--step", "a", "--key", "k", "--pure")
        token = self.j.current_step("r", "a").lease_token
        self.assertEqual(self.run_cli("complete", "--run", "r", "--step", "a",
                                      "--token", token)[0], 0)
        self.assertEqual(self.run_cli("start", "--run", "r", "--steps", "a")[0], 10)

    # -- T131 --------------------------------------------------------------
    def test_t131_complete_fail_heartbeat(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a,b")
        self.run_cli("step", "--run", "r", "--step", "a", "--key", "ka", "--pure")
        token = self.j.current_step("r", "a").lease_token
        self.assertEqual(self.run_cli("heartbeat", "--run", "r", "--step", "a",
                                      "--token", token)[0], 0)
        self.assertEqual(self.run_cli("complete", "--run", "r", "--step", "a",
                                      "--token", "bad")[0], 13)
        self.assertEqual(self.run_cli("complete", "--run", "r", "--step", "a",
                                      "--token", token)[0], 0)
        self.assertEqual(self.run_cli("complete", "--run", "r", "--step", "a",
                                      "--token", token)[0], 10)
        self.assertEqual(self.run_cli("fail", "--run", "r", "--step", "a",
                                      "--token", token, "--error", "x")[0], 13)

    # -- T132 --------------------------------------------------------------
    def test_t132_intent(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a,b,c")
        self.run_cli("step", "--run", "r", "--step", "a", "--key", "ka")
        token = self.j.current_step("r", "a").lease_token
        self.assertEqual(self.run_cli("intent", "--run", "r", "--step", "a",
                                      "--token", token)[0], 0)
        self.assertEqual(self.run_cli("intent", "--run", "r", "--step", "a",
                                      "--token", token)[0], 0)
        self.run_cli("step", "--run", "r", "--step", "b", "--key", "kb", "--pure")
        token_b = self.j.current_step("r", "b").lease_token
        self.assertEqual(self.run_cli("intent", "--run", "r", "--step", "b",
                                      "--token", token)[0], 13)
        self.assertEqual(self.run_cli("intent", "--run", "r", "--step", "b",
                                      "--token", token_b)[0], 1)

    # -- T133 --------------------------------------------------------------
    def test_t133_approve_and_deny(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a,b")
        self.run_cli("step", "--run", "r", "--step", "a", "--key", "ka")
        token = self.j.current_step("r", "a").lease_token
        code, out, _ = self.run_cli("await-approval", "--run", "r", "--step", "a",
                                    "--token", token, "--reason", "send",
                                    "--request", '{"n":1}', "--json")
        self.assertEqual(code, 11)
        digest = json.loads(out)["digest"]
        self.assertEqual(self.run_cli("approve", "--run", "r", "--step", "a",
                                      "--by", "jun", "--digest", "sha256:bad")[0], 17)
        self.assertEqual(self.run_cli("approve", "--run", "r", "--step", "a",
                                      "--by", "jun", "--digest", digest)[0], 0)
        self.assertEqual(self.run_cli("approve", "--run", "r", "--step", "a",
                                      "--by", "jun", "--digest", digest)[0], 15)
        self.run_cli("step", "--run", "r", "--step", "b", "--key", "kb")
        token = self.j.current_step("r", "b").lease_token
        self.run_cli("await-approval", "--run", "r", "--step", "b", "--token", token,
                     "--reason", "send", "--ttl", "1")
        import time as _time
        _time.sleep(1.2)
        self.assertEqual(self.run_cli("deny", "--run", "r", "--step", "b",
                                      "--by", "jun", "--reason", "no")[0], 12)

    # -- T134 --------------------------------------------------------------
    def test_t134_json_error_goes_to_stdout_once(self) -> None:
        code, out, err = self.run_cli("--json", "complete", "--run", "x", "--step",
                                      "y", "--token", "z")
        self.assertEqual(code, 5)
        payload = json.loads(out.strip())
        self.assertEqual(payload["code"], "RJ-E309")
        self.assertIn("RJ-E309", err)

    # -- T135 --------------------------------------------------------------
    def test_t135_json_schemas(self) -> None:
        code, out, _ = self.run_cli("--json", "init")
        self.assertEqual(json.loads(out)["schema"], "run-journal.init/1")
        code, out, _ = self.run_cli("--json", "start", "--run", "r", "--steps", "a")
        self.assertEqual(json.loads(out)["schema"], "run-journal.start/1")
        code, out, _ = self.run_cli("--json", "step", "--run", "r", "--step", "a",
                                    "--key", "ka", "--pure")
        payload = json.loads(out)
        self.assertEqual(payload["schema"], "run-journal.step/1")
        token = payload["lease_token"]
        for key in ("run_id", "step_id", "generation", "state", "attempt",
                    "effect", "warnings"):
            self.assertIn(key, payload)
        code, out, _ = self.run_cli("--json", "heartbeat", "--run", "r", "--step",
                                    "a", "--token", token)
        self.assertEqual(json.loads(out)["schema"], "run-journal.heartbeat/1")
        code, out, _ = self.run_cli("--json", "complete", "--run", "r", "--step",
                                    "a", "--token", token)
        self.assertEqual(json.loads(out)["schema"], "run-journal.complete/1")
        code, out, _ = self.run_cli("--json", "inspect", "r")
        self.assertEqual(json.loads(out)["schema"], "run-journal.inspect/1")
        code, out, _ = self.run_cli("--json", "doctor")
        self.assertEqual(json.loads(out)["schema"], "run-journal.doctor/1")
        code, out, _ = self.run_cli("--json", "watchdog")
        self.assertEqual(json.loads(out)["schema"], "run-journal.watchdog/1")
        code, out, _ = self.run_cli("--json", "selftest", "--scenario", "S02")
        self.assertEqual(json.loads(out)["schema"], "run-journal.selftest/1")

    # -- T136 --------------------------------------------------------------
    def test_t136_token_out_file(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a")
        target = os.path.join(self.dir, "token.txt")
        code, out, _ = self.run_cli("--json", "step", "--run", "r", "--step", "a",
                                    "--key", "ka", "--pure", "--token-out", target)
        token = json.loads(out)["lease_token"]
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), token)
        if os.name == "posix":
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)

    # -- T137 --------------------------------------------------------------
    def test_t137_key_input_is_deterministic(self) -> None:
        payload = os.path.join(self.dir, "payload.json")
        with open(payload, "w", encoding="utf-8") as handle:
            handle.write('{"items":[1,2,3]}')
        self.run_cli("start", "--run", "r", "--steps", "a")
        code, out, _ = self.run_cli("--json", "step", "--run", "r", "--step", "a",
                                    "--key-input", payload, "--pure")
        self.assertEqual(code, 0)
        key = json.loads(out).get("lease_token")
        self.assertIsNotNone(key)
        import hashlib
        with open(payload, "rb") as handle:
            expected = "sha256:" + hashlib.sha256(handle.read()).hexdigest()
        self.assertEqual(self.j.current_step("r", "a").idempotency_key, expected)
        self.assertEqual(self.run_cli("step", "--run", "r", "--step", "a",
                                      "--key", "k", "--key-input", payload)[0], 1)

    # -- T138 --------------------------------------------------------------
    def test_t138_inspect_filters(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a,b")
        code, out, _ = self.run_cli("inspect")
        self.assertIn("r", out)
        self.run_cli("step", "--run", "r", "--step", "a", "--key", "ka")
        token = self.j.current_step("r", "a").lease_token
        self.run_cli("await-approval", "--run", "r", "--step", "a", "--token", token,
                     "--reason", "x")
        code, out, _ = self.run_cli("--json", "inspect", "r", "--held")
        payload = json.loads(out)
        self.assertEqual(len(payload["steps"]), 1)
        self.assertEqual(payload["steps"][0]["state"], "WAITING_APPROVAL")
        self.assertIn("last_event_hash", payload["steps"][0])

    # -- T139 --------------------------------------------------------------
    def test_t139_inspect_verify(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a")
        self.assertEqual(self.run_cli("inspect", "--verify")[0], 0)
        conn = self.j.store.connect()
        conn.execute("UPDATE events SET actor='x' WHERE seq=1")
        self.assertEqual(self.run_cli("inspect", "--verify")[0], 4)

    # -- T140 --------------------------------------------------------------
    def test_t140_doctor_ok_tamper_fix(self) -> None:
        self.assertEqual(self.run_cli("doctor")[0], 0)
        self.run_cli("start", "--run", "r", "--steps", "a")
        conn = self.j.store.connect()
        conn.execute("UPDATE events SET actor='x' WHERE seq=1")
        self.assertEqual(self.run_cli("doctor")[0], 4)

    # -- T141 --------------------------------------------------------------
    def test_t141_selftest(self) -> None:
        code, out, _ = self.run_cli("selftest")
        self.assertEqual(code, 0)
        self.assertIn("30/30", out)
        self.assertEqual(self.run_cli("selftest", "--scenario", "NOPE")[0], 1)

    # -- T142 --------------------------------------------------------------
    def test_t142_version_help_and_unknown(self) -> None:
        code, out, _ = self.run_cli("--version")
        self.assertEqual(code, 0)
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            self.assertEqual(cli.main(["--help"]), 0)
        self.assertIn("run-journal", out_buf.getvalue())
        self.assertEqual(self.run_cli("nonsense")[0], 1)

    # -- T143 --------------------------------------------------------------
    def test_t143_unattended_routes_effects_to_approval(self) -> None:
        self.run_cli("start", "--run", "r", "--steps", "a")
        code, out, _ = self.run_cli("--json", "step", "--run", "r", "--step", "a",
                                    "--key", "ka", "--unattended", "--reason", "night")
        self.assertEqual(code, 11)
        payload = json.loads(out)
        self.assertEqual(payload["state"], "WAITING_APPROVAL")
        self.assertEqual(payload["effect"], "NONE")
        self.assertIn("approval_requested", self.kinds("r"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
