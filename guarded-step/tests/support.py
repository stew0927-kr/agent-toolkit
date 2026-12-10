"""Shared test support: an in-process FakeTools and small builders.

The exhaustive matrix runs hundreds of leaves; spawning real subprocesses for
each would take tens of minutes on Windows, so ``FakeTools`` returns scripted
``ProcResult`` values and *simulates* the shim boundary: when a ``circuit-guard
run`` script says ``spawn``, it writes the started marker and ``child.json``
exactly where the shim would. Shim behaviour itself is covered by
``test_shim`` and by ``selftest``/integration, which do spawn real processes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from guarded_step.config import load_config
from guarded_step.procs import ProcResult
from guarded_step.runner import run_step

DEFAULT_PLAN = {
    "circuit-guard": {
        "run": [
            {"code": 0, "json": {"state": "closed", "outcome": "dry_run"},
             "dry": True},
            {"code": 0, "json": {"state": "closed", "called": True}, "spawn": True},
        ],
    },
    "budgetctl": {
        "status": [{"code": 0, "json": {"kill_switches": [], "active_cooldowns": []}}],
        "gate": [{"code": 0, "json": {"reservation_id": "res-1",
                                      "idempotent_hit": False, "code": "OK"}}],
        "ok": [{"code": 0, "json": {"ok": True}}],
        "settle": [{"code": 0, "json": {"state": "settled"}}],
        "void": [{"code": 0, "json": {"state": "void"}}],
        "fail": [{"code": 0, "json": {"failures": 1}}],
        "price": [{"code": 0, "json": {"prices": []}}],
    },
    "run-journal": {
        "step": [{"code": 0, "json": {"generation": 1, "lease_token": "t" * 32,
                                      "attempt": 1, "outcome": "claimed"}}],
        "start": [{"code": 0, "json": {"resumed": False}}],
        "intent": [{"code": 0, "json": {"intent_state": "INTENT"}}],
        "complete": [{"code": 0, "json": {"state": "COMPLETED"}}],
        "fail": [{"code": 0, "json": {"state": "FAILED"}}],
    },
    "stream-guard": {
        "fetch": [{"code": 0, "json": {"complete": True}}],
    },
}


def clone(plan):
    return json.loads(json.dumps(plan))


@dataclass
class FakeSpec:
    name: str
    argv_prefix: list
    source: str = "env"
    root: str | None = None


SUBS = {
    "run-journal": {"step", "start", "intent", "complete", "fail", "inspect",
                    "doctor", "recover"},
    "budgetctl": {"status", "gate", "ok", "settle", "void", "fail", "price",
                  "version", "doctor"},
    "circuit-guard": {"run", "status", "doctor"},
    "stream-guard": {"fetch"},
}


class FakeTools:
    def __init__(self, home: Path, plan: dict | None = None) -> None:
        self.home = Path(home)
        self.plan = clone(plan or DEFAULT_PLAN)
        self.calls: list = []
        self.index: dict = {}
        self.journal_db = self.home / "journal.db"
        self.anchor = self.home / "journal.anchor"
        self.budget_db = self.home / "budget.db"
        self.circuit_db = self.home / "circuit.db"
        self.specs = {
            "run-journal": FakeSpec("run-journal", ["python", "-m", "run_journal"]),
            "budgetctl": FakeSpec("budgetctl", ["python", "-m", "budgetctl"]),
            "circuit-guard": FakeSpec("circuit-guard", ["python", "-m", "circuit_guard"]),
            "stream-guard": FakeSpec("stream-guard", ["python", "-m", "stream_guard"]),
        }
        self.started = False
        self.child_ran = False
        self._current = None

    def _sub(self, tool, args):
        for token in args:
            if token in SUBS.get(tool, set()):
                return token
        return "?"

    def _take(self, tool, sub):
        queue = (self.plan.get(tool) or {}).get(sub)
        if queue is None:
            return {"code": 99}
        idx = self.index.get((tool, sub), 0)
        self.index[(tool, sub)] = idx + 1
        if idx >= len(queue):
            return {"code": 99}
        return queue[idx]

    def _respond(self, tool, sub, args):
        entry = self._take(tool, sub)
        code = int(entry.get("code", 0))
        self.calls.append({"tool": tool, "sub": sub, "argv": list(args), "exit": code})
        if entry.get("spawn"):
            for _ in range(int(entry.get("spawn_times", 1))):
                self._simulate_shim(args, entry)
            self.started = True
        return ProcResult(code=code, signal=None, stdout="", stderr="",
                          json=entry.get("json"), duration_ms=0)

    def _simulate_shim(self, args, entry):
        if "--ctx" not in args:
            return
        ctx_path = Path(args[args.index("--ctx") + 1])
        ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
        paths = ctx["paths"]
        Path(paths["started"]).parent.mkdir(parents=True, exist_ok=True)
        Path(paths["started"]).write_text("", encoding="utf-8")
        if not ctx.get("pure"):
            intent_code = int(entry.get("intent_code", 0))
            self.calls.append({"tool": "run-journal", "sub": "intent",
                               "argv": ["intent"], "exit": intent_code})
            if intent_code != 0:
                Path(paths["child"]).write_text(json.dumps(
                    {"phase": "intent_failed", "rj_code": intent_code}), encoding="utf-8")
                return
        if entry.get("exec_not_found"):
            Path(paths["child"]).write_text(json.dumps({"phase": "exec_not_found"}),
                                            encoding="utf-8")
            return
        if entry.get("usage_lines"):
            with open(paths["usage"], "a", encoding="utf-8") as handle:
                for line in entry["usage_lines"]:
                    handle.write((line if isinstance(line, str) else json.dumps(line)) + "\n")
        result = entry.get("result")
        if result is not None:
            text = result if isinstance(result, str) else json.dumps(result)
            Path(paths["result"]).write_text(text, encoding="utf-8")
        self.child_ran = True
        payload = {"phase": "done", "child_exit": int(entry.get("child_exit", 0)),
                   "signal": None, "result": result if isinstance(result, dict) else None}
        Path(paths["child"]).write_text(json.dumps(payload), encoding="utf-8")

    # -- Tools interface -------------------------------------------------
    def journal(self, args, timeout=None, expect_json=True):
        return self._respond("run-journal", self._sub("run-journal", args), args)

    def budget(self, args, timeout=None, expect_json=True):
        return self._respond("budgetctl", self._sub("budgetctl", args), args)

    def circuit(self, args, timeout=None, expect_json=True, pythonpath_extra=None):
        return self._respond("circuit-guard", self._sub("circuit-guard", args), args)

    def has(self, name):
        return name in self.specs

    def version(self, name, timeout=None):
        return "0.1.0"

    def stream_prefix(self):
        return ["python", "-m", "stream_guard"]

    def stream_argv(self, sse, ids, step, *, resume, base_dir, state_dir=None):
        return (["fetch", "--json", "--run-id", ids.stream_run_id, sse.url],
                ["GS-W040"] if resume else [])


def write_config(tmp: Path, step: dict, *, defaults: dict | None = None) -> Path:
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "home": str(home),
        "defaults": {"subprocess_timeout_s": 5.0, **(defaults or {})},
        "steps": {"s1": {"breaker": "b1", **step}},
    }
    path = tmp / "guarded-step.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def load(tmp: Path):
    return load_config(str(tmp / "guarded-step.json"))


def run_case(tmp: Path, step: dict, plan: dict | None = None, *, argv=None,
             key_input=None, no_precheck=False, run_id="matrix-run"):
    """Run one step with FakeTools; returns (payload, tools)."""
    cfg = replace(load(tmp), home=str(tmp / "home"))
    tools = FakeTools(tmp / "home", plan)
    payload = run_step(cfg, "s1", run_id,
                       key_input=key_input,
                       argv=argv if argv is not None else ["python", "-c", "pass"],
                       tools=tools, no_precheck=no_precheck)
    return payload, tools


def marker_count(tmp: Path) -> int:
    ctx = tmp / "home" / "ctx"
    if not ctx.exists():
        return 0
    return sum(1 for _ in ctx.rglob("*.started"))
