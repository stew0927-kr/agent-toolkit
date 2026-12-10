"""Integration against the real sibling ledgers (PLAN §9.2)."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from guarded_step import api, runner
from guarded_step._fakes.fake_tool import wrapper_source
from guarded_step.config import load_config

REPO = Path(__file__).resolve().parents[2]
PKGS = {"run-journal": "run_journal", "budgetctl": "budgetctl",
        "circuit-guard": "circuit_guard", "stream-guard": "stream_guard"}
HAVE = all((REPO / name / pkg / "__init__.py").exists() for name, pkg in PKGS.items())
REQUIRE = os.environ.get("GUARDED_STEP_REQUIRE_TOOLS") == "1"
STUB = Path(__file__).resolve().parent / "fixtures" / "child_stub.py"
FAKE = Path(__file__).resolve().parents[1] / "guarded_step" / "_fakes" / "fake_tool.py"


def tool_py(name: str) -> str:
    return str(REPO / name)


class RealCase(unittest.TestCase):
    def setUp(self):
        if not HAVE:
            message = f"형제 도구 폴더가 없다: {REPO}"
            if REQUIRE:
                self.fail(message)
            self.skipTest(message)
        self.tmp = Path(tempfile.mkdtemp(prefix="gs-real-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.markers = self.tmp / "markers"
        self.markers.mkdir()
        self.cfg_path = self.tmp / "guarded-step.json"

    def tearDown(self):
        if getattr(self, "tmp", None) and os.environ.get("GS_KEEP_HOME") == "1":
            sys.stderr.write(f"GS_KEEP_HOME={self.tmp}\n")
        else:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self, step: dict, *, circuit_config: str | None = None) -> None:
        payload = {
            "version": 1,
            "home": str(self.home),
            "defaults": {"subprocess_timeout_s": 30.0,
                         "cooldown": {"threshold": 3, "cooldown_sec": 60}},
            "steps": {"s1": {"breaker": "b1", "timeout": 10, "max_elapsed": 20,
                             **step}},
        }
        if circuit_config:
            payload["circuit_config"] = circuit_config
        self.cfg_path.write_text(json.dumps(payload), encoding="utf-8")

    def cfg(self):
        return replace(load_config(str(self.cfg_path)), home=str(self.home))

    def child(self, *args) -> list:
        return [sys.executable, str(STUB), "--markers", str(self.markers), *args]

    def run_step(self, argv, *, run_id="it-run", key_input=None,
                 no_precheck=False, tools=None):
        return api.run_with_config(self.cfg(), run_id, "s1", argv,
                                   key_input=key_input, tools=tools,
                                   no_precheck=no_precheck).payload

    def markers_count(self) -> int:
        return len(list(self.markers.iterdir()))

    def journal(self, *args) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=tool_py("run-journal"), PYTHONUTF8="1")
        return subprocess.run(
            [sys.executable, "-m", "run_journal", "--db", str(self.home / "journal.db"),
             "--anchor", str(self.home / "journal.anchor"), "--json", *args],
            capture_output=True, text=True, env=env)

    def inspect(self, run_id: str) -> dict:
        result = self.journal("inspect", run_id, "--generations")
        if result.returncode != 0:
            return {"steps": [], "rc": result.returncode}
        return json.loads(result.stdout)

    def generations(self, run_id: str) -> list:
        return [(s["generation"], s["state"], s["effect"])
                for s in self.inspect(run_id).get("steps", [])]

    def budget(self, *args) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=tool_py("budgetctl"), PYTHONUTF8="1")
        return subprocess.run(
            [sys.executable, "-m", "budgetctl", "--db", str(self.home / "budget.db"),
             "--json", *args], capture_output=True, text=True, env=env)

    def budget_init(self, model: str = "stub-model") -> None:
        self.budget("init")
        self.budget("price", "set", model, "--in", "1", "--out", "1")

    def circuit(self, *args) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=tool_py("circuit-guard"),
                   CIRCUIT_GUARD_DB=str(self.home / "circuit.db"), PYTHONUTF8="1")
        return subprocess.run(
            [sys.executable, "-m", "circuit_guard", "--json", *args],
            capture_output=True, text=True, env=env)

    def trip(self, name: str = "b1") -> None:
        self.circuit("trip", name, "--duration", "120", "--reason", "test")


class ScenarioA(RealCase):
    def test_s1_success(self):
        self.write_cfg({"budget": {"job": "it-job", "model": "stub-model",
                                   "est_usd": "0.05"}})
        self.budget_init()
        payload = self.run_step(self.child("--usage", "0.0100",
                                           "--result-effect", "applied"),
                                run_id="it-a-20261211")
        self.assertEqual(payload["exit"], 0, payload.get("reason"))
        gens = self.generations("it-a-20261211")
        self.assertEqual(gens, [(1, "COMPLETED", "APPLIED")])
        step = self.inspect("it-a-20261211")["steps"][0]
        self.assertTrue(step["result_ref"])
        drift = json.loads(self.budget("drift", "--job", "it-job").stdout)
        self.assertEqual(drift["total_actual_nano"], 10000000)
        self.assertEqual(self.markers_count(), 1)

    def test_s2_repeated_failure_opens_circuit(self):
        (self.tmp / "cg.json").write_text(json.dumps({
            "version": 1,
            "breakers": {"b1": {"failure_rate": 0.5, "minimum_calls": 2,
                                "window": {"kind": "count", "size": 6, "min_calls": 2}}},
        }), encoding="utf-8")
        self.write_cfg({}, circuit_config="cg.json")
        for run in ("it-b1-20261211", "it-b2-20261211"):
            payload = self.run_step(self.child("--mode", "fail"), run_id=run)
            self.assertEqual(payload["exit"], 30, payload.get("reason"))
        before = self.markers_count()
        self.assertEqual(before, 2)
        payload = self.run_step(self.child("--mode", "fail"), run_id="it-b3-20261211")
        self.assertEqual(payload["exit"], 20, payload.get("reason"))
        self.assertEqual(self.markers_count(), before)
        self.assertEqual(self.inspect("it-b3-20261211").get("rc"), 5)
        payload = self.run_step(self.child("--mode", "fail"), run_id="it-b4-20261211",
                                no_precheck=True)
        self.assertEqual(payload["exit"], 20)
        self.assertEqual(self.generations("it-b4-20261211")[-1][1], "PENDING")

    def test_s3_sigkill_after_intent_blocks_rerun(self):
        self.write_cfg({})
        pid_file = self.tmp / "child.pid"
        argv = self.child("--mode", "wait-kill", "--pid-file", str(pid_file))
        holder = {}

        def target():
            holder["payload"] = self.run_step(argv, run_id="it-c-20261211")

        thread = threading.Thread(target=target)
        thread.start()
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.05)
        pid = int(pid_file.read_text().strip())
        os.kill(pid, signal.SIGKILL)
        thread.join(timeout=30)
        payload = holder["payload"]
        self.assertEqual(payload["exit"], 30, payload.get("reason"))
        self.assertEqual(self.generations("it-c-20261211")[0][2], "UNCERTAIN")
        before = self.markers_count()
        payload = self.run_step(argv, run_id="it-c-20261211")
        self.assertEqual(payload["exit"], 40, payload.get("reason"))
        self.assertEqual(self.markers_count(), before)

    def test_s4_budget_limit(self):
        self.write_cfg({"budget": {"job": "it-job", "model": "stub-model",
                                   "est_usd": "0.05"}})
        self.budget_init()
        self.budget("limit", "--scope", "job", "--key", "it-job",
                    "--window", "day", "--max-usd", "0.10")
        for run in ("it-d1-20261211", "it-d2-20261211"):
            payload = self.run_step(self.child(), run_id=run)
            self.assertEqual(payload["exit"], 0, payload.get("reason"))
        before = self.markers_count()
        payload = self.run_step(self.child(), run_id="it-d3-20261211")
        self.assertEqual(payload["exit"], 20, payload.get("reason"))
        self.assertEqual(self.markers_count(), before)
        self.assertEqual(self.generations("it-d3-20261211")[-1], (2, "PENDING", "NONE"))

    def test_s5a_journal_lost_budget_blocks(self):
        self.write_cfg({"budget": {"job": "it-job", "model": "stub-model",
                                   "est_usd": "0.05"}})
        self.budget_init()
        argv = self.child("--usage", "0.0100", "--result-effect", "applied")
        self.assertEqual(self.run_step(argv, run_id="it-e-20261211")["exit"], 0)
        for path in list(self.home.glob("journal.db*")) + [self.home / "journal.anchor"]:
            path.unlink(missing_ok=True)
        before = self.markers_count()
        payload = self.run_step(argv, run_id="it-e-20261211")
        self.assertEqual(payload["exit"], 40, payload.get("reason"))
        self.assertEqual(self.markers_count(), before)

    def test_s5b_journal_db_only_lost(self):
        self.write_cfg({"budget": {"job": "it-job", "model": "stub-model",
                                   "est_usd": "0.05"}})
        self.budget_init()
        argv = self.child("--usage", "0.0100", "--result-effect", "applied")
        self.assertEqual(self.run_step(argv, run_id="it-f-20261211")["exit"], 0)
        for path in self.home.glob("journal.db*"):
            path.unlink(missing_ok=True)
        before = self.markers_count()
        payload = self.run_step(argv, run_id="it-f-20261211")
        self.assertIn(payload["exit"], (2, 40), payload.get("reason"))
        self.assertEqual(self.markers_count(), before)


class EdgeReal(RealCase):
    def test_e01_circuit_opened_between_precheck_and_run(self):
        wrapper = self.tmp / "circuit-guard.py"
        wrapper.write_text(wrapper_source(str(FAKE), "circuit-guard"), encoding="utf-8")
        (self.tmp / "cg-plan.json").write_text(json.dumps({"circuit-guard": {"run": [
            {"code": 0, "json": {"state": "closed"}},
            {"code": 3, "json": {"state": "open"}}]}}), encoding="utf-8")
        os.environ["GS_FAKE_PLAN"] = str(self.tmp / "cg-plan.json")
        os.environ["GS_FAKE_LOG"] = str(self.tmp / "cg-log.jsonl")
        os.environ["GS_FAKE_STATE"] = str(self.tmp / "cg-state.json")
        try:
            self.write_cfg({})
            payload = self.run_step(self.child(), run_id="it-g-20261211",
                                    tools={"circuit-guard": str(wrapper)})
        finally:
            for key in ("GS_FAKE_PLAN", "GS_FAKE_LOG", "GS_FAKE_STATE"):
                os.environ.pop(key, None)
        self.assertEqual(payload["exit"], 20, payload.get("reason"))
        self.assertEqual(self.markers_count(), 0)
        self.assertEqual(self.generations("it-g-20261211")[-1], (2, "PENDING", "NONE"))

    def test_e02_parallel_first_start(self):
        self.write_cfg({})
        env = dict(os.environ, PYTHONPATH=tool_py("run-journal"), PYTHONUTF8="1")
        cmd = [sys.executable, "-m", "run_journal", "--db", str(self.home / "journal.db"),
               "--anchor", str(self.home / "journal.anchor"), "--json",
               "start", "--run", "it-h-20261211", "--steps", "s1"]
        procs = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=env) for _ in range(2)]
        codes = [proc.wait(timeout=30) for proc in procs]
        self.assertIn(0, codes)
        self.assertTrue(set(codes) <= {0, 3}, codes)
        payload = self.run_step(self.child(), run_id="it-h-20261211")
        self.assertEqual(payload["exit"], 0, payload.get("reason"))

    def test_e03_two_processes_same_step(self):
        self.write_cfg({})
        env = dict(os.environ, PYTHONPATH=tool_py("run-journal"), PYTHONUTF8="1")
        token = self.tmp / "tok"
        pre = subprocess.run(
            [sys.executable, "-m", "run_journal", "--db", str(self.home / "journal.db"),
             "--anchor", str(self.home / "journal.anchor"), "--json",
             "start", "--run", "it-i-20261211", "--steps", "s1"],
            capture_output=True, text=True, env=env)
        self.assertEqual(pre.returncode, 0, pre.stderr)
        claim = subprocess.run(
            [sys.executable, "-m", "run_journal", "--db", str(self.home / "journal.db"),
             "--anchor", str(self.home / "journal.anchor"), "--json",
             "step", "--run", "it-i-20261211", "--step", "s1",
             "--key", "gs:it-i-20261211/s1", "--ttl", "60", "--token-out", str(token)],
            capture_output=True, text=True, env=env)
        self.assertEqual(claim.returncode, 0, claim.stderr)
        payload = self.run_step(self.child(), run_id="it-i-20261211")
        self.assertEqual(payload["exit"], 20, payload.get("reason"))
        self.assertEqual(self.markers_count(), 0)

    def test_e06_budget_restored_completed_steps_skip(self):
        self.write_cfg({"budget": {"job": "it-job", "model": "stub-model",
                                   "est_usd": "0.05"}})
        self.budget_init()
        argv = self.child("--usage", "0.0100", "--result-effect", "applied")
        self.assertEqual(self.run_step(argv, run_id="it-j-20261211")["exit"], 0)
        for path in self.home.glob("budget.db*"):
            path.unlink(missing_ok=True)
        before = self.markers_count()
        payload = self.run_step(argv, run_id="it-j-20261211", no_precheck=True)
        self.assertEqual(payload["exit"], 10, payload.get("reason"))
        self.assertEqual(self.markers_count(), before)

    def _kill_adapter(self, step: dict, run_id: str) -> None:
        self.write_cfg(step)
        pid_file = self.tmp / f"{run_id}.pid"
        argv = self.child("--mode", "wait-kill", "--pid-file", str(pid_file))
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   PYTHONUTF8="1")
        proc = subprocess.Popen(
            [sys.executable, "-m", "guarded_step", "--config", str(self.cfg_path),
             "--json", "run", "--run", run_id, "--step", "s1", "--", *argv],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.05)
        child_pid = int(pid_file.read_text().strip())
        proc.kill()
        try:
            proc.communicate(timeout=30)
        except Exception:
            proc.wait(timeout=30)
        try:
            os.kill(child_pid, signal.SIGKILL)
        except OSError:
            pass

    def test_e10_adapter_killed_nonpure_needs_human(self):
        self._kill_adapter({"timeout": 1, "max_elapsed": 2, "lease_margin_s": 10},
                           "it-k-20261211")
        time.sleep(12)
        payload = self.run_step(self.child("--mode", "sleep 1"), run_id="it-k-20261211")
        self.assertEqual(payload["exit"], 40, payload.get("reason"))

    def test_e10_adapter_killed_pure_retries(self):
        self._kill_adapter({"pure": True, "timeout": 1, "max_elapsed": 2,
                            "lease_margin_s": 10}, "it-l-20261211")
        time.sleep(12)
        payload = self.run_step(self.child(), run_id="it-l-20261211")
        self.assertEqual(payload["exit"], 0, payload.get("reason"))

    def test_e21_input_changed_after_failed(self):
        self.write_cfg({})
        key_file = self.tmp / "key.json"
        key_file.write_text("a", encoding="utf-8")
        failed = self.run_step(self.child("--mode", "fail", "--result-effect", "none"),
                               run_id="it-m-20261211", key_input=str(key_file))
        self.assertEqual(failed["exit"], 30, failed.get("reason"))
        key_file.write_text("b", encoding="utf-8")
        payload = self.run_step(self.child("--result-effect", "applied"),
                                run_id="it-m-20261211", key_input=str(key_file))
        self.assertEqual(payload["exit"], 0, payload.get("reason"))

    def test_e21_input_changed_after_completed(self):
        self.write_cfg({})
        key_file = self.tmp / "key.json"
        key_file.write_text("a", encoding="utf-8")
        first = self.run_step(self.child("--result-effect", "applied"),
                              run_id="it-n-20261211", key_input=str(key_file))
        self.assertEqual(first["exit"], 0)
        key_file.write_text("b", encoding="utf-8")
        payload = self.run_step(self.child("--result-effect", "applied"),
                                run_id="it-n-20261211", key_input=str(key_file))
        self.assertEqual(payload["exit"], 40, payload.get("reason"))

    def test_f12_journal_anchor_tampered(self):
        self.write_cfg({})
        self.assertEqual(self.run_step(self.child(), run_id="it-p-20261211")["exit"], 0)
        anchor = self.home / "journal.anchor"
        data = json.loads(anchor.read_text(encoding="utf-8"))
        data["hash"] = "0" * 64          # valid JSON, wrong hash: a real mismatch
        anchor.write_text(json.dumps(data), encoding="utf-8")
        # run-journal surfaces anchor damage in `doctor` (D05/D06), not on `step`.
        doctor = self.journal("doctor")
        report = json.loads(doctor.stdout)
        self.assertFalse(report["ok"])
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   PYTHONUTF8="1")
        config = subprocess.run(
            [sys.executable, "-m", "guarded_step", "--config", str(self.cfg_path),
             "--json", "doctor"], capture_output=True, text=True, env=env)
        checks = {c["id"]: c for c in json.loads(config.stdout)["checks"]}
        self.assertEqual(checks["D08"]["status"], "FAIL")
        self.assertEqual(config.returncode, 20)


class _StreamHandler(BaseHTTPRequestHandler):
    events = [{"delta": {"text": "first "}}, {"delta": {"text": "second "}}]
    tail = [{"delta": {"text": "third."}}]

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        resumed = bool(self.headers.get("Last-Event-ID"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for index, item in enumerate(self.tail if resumed else self.events):
            self.wfile.write(f"id: {index}\n".encode())
            self.wfile.write(b"data: " + json.dumps(item).encode() + b"\n\n")
            self.wfile.flush()
        if resumed:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()


class SseReal(RealCase):
    def test_e24_sse_eof_then_resume(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _StreamHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            self.write_cfg({"kind": "sse", "pure": True, "max_elapsed": 20,
                            "sse": {"url": f"http://127.0.0.1:{port}/stream",
                                    "method": "POST",
                                    "text_path": "delta.text",
                                    "require_done": True}})
            first = self.run_step([], run_id="it-o-20261211")
            self.assertEqual(first["exit"], 30, first.get("reason"))
            gens = self.generations("it-o-20261211")
            self.assertTrue(any(g[1] == "PENDING" for g in gens), gens)
            self.assertTrue(any(g[2] == "NONE" for g in gens), gens)
            second = self.run_step([], run_id="it-o-20261211")
            self.assertEqual(second["exit"], 0, second.get("reason"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
