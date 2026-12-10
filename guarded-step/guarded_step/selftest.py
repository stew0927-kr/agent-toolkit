"""``guarded-step selftest`` — S01..S12 with the packaged fake tool.

No network, no real ledger, no sibling folders: a user who installed only this
folder can still verify the contract, and CI can run it even when a sub-tool is
broken.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from .api import run_with_config
from .config import load_config
from .invariants import check_invariants

CHILD = r'''
import json, os, sys, uuid
markers, effect, code = sys.argv[1], sys.argv[2], int(sys.argv[3])
usage = sys.argv[4] if len(sys.argv) > 4 else ""
open(os.path.join(markers, uuid.uuid4().hex), "w").close()
if usage:
    with open(os.environ["GS_USAGE_OUT"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"actual_usd": usage}) + "\n")
if effect:
    with open(os.environ["GS_RESULT_OUT"], "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"effect": effect, "ref": "ref-1"}))
sys.exit(code)
'''


def _base_plan() -> dict:
    ok_status = {"exit": 0, "json": {"kill_switches": [], "active_cooldowns": []}}
    return {
        "circuit-guard": {
            "run": [{"exit": 0, "json": {"state": "closed", "outcome": "dry_run"}},
                    {"exit": 0, "json": {"called": True, "state": "closed"},
                     "spawn": True}],
            "status": [{"exit": 0, "json": {"breakers": []}}],
            "doctor": [{"exit": 0, "json": {"ok": True, "checks": []}}],
        },
        "budgetctl": {
            "status": [ok_status],
            "gate": [{"exit": 0, "json": {"reservation_id": "res-1",
                                          "idempotent_hit": False, "code": "OK"}}],
            "ok": [{"exit": 0, "json": {"ok": True}}],
            "settle": [{"exit": 0, "json": {"state": "settled"}}],
            "void": [{"exit": 0, "json": {"state": "void"}}],
            "fail": [{"exit": 0, "json": {"failures": 1}}],
        },
        "run-journal": {
            "step": [{"exit": 0, "json": {"generation": 1, "lease_token": "t" * 32,
                                          "attempt": 1, "outcome": "claimed"}}],
            "intent": [{"exit": 0, "json": {"intent_state": "INTENT"}}],
            "complete": [{"exit": 0, "json": {"state": "COMPLETED"}}],
            "fail": [{"exit": 0, "json": {"state": "FAILED"}}],
        },
    }


class Harness:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="gs-selftest-"))
        self.home = self.root / "home"
        self.home.mkdir()
        self.fake = Path(__file__).resolve().parent / "_fakes" / "fake_tool.py"
        self.tools_dir = self.root / "tools"
        self.tools_dir.mkdir()
        self.tool_paths = {}
        for tool in ("run-journal", "budgetctl", "circuit-guard", "stream-guard"):
            path = self.tools_dir / f"{tool}.py"
            from ._fakes.fake_tool import wrapper_source
            path.write_text(wrapper_source(str(self.fake), tool), encoding="utf-8")
            self.tool_paths[tool] = str(path)
        self.child = self.root / "child.py"
        self.child.write_text(CHILD, encoding="utf-8")
        self.markers = self.root / "markers"
        self.markers.mkdir()
        self.plan_path = self.root / "plan.json"
        self.log_path = self.root / "calls.jsonl"
        self.state_path = self.root / "state.json"
        self.cfg_path = self.root / "guarded-step.json"

    def reset(self, plan: dict) -> None:
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        self.log_path.write_text("", encoding="utf-8")
        self.state_path.write_text("{}", encoding="utf-8")
        for item in self.markers.iterdir():
            item.unlink()
        for sub in ("ctx", "logs", "tokens"):
            shutil.rmtree(self.home / sub, ignore_errors=True)

    def write_config(self, step: dict) -> None:
        payload = {
            "version": 1,
            "home": str(self.home),
            "defaults": {"subprocess_timeout_s": 10.0, "cooldown": {"threshold": 2,
                                                                    "cooldown_sec": 60}},
            "steps": {"s1": {"breaker": "b1", **step}},
        }
        self.cfg_path.write_text(json.dumps(payload), encoding="utf-8")
        for tool, path in self.tool_paths.items():
            os.environ[{
                "run-journal": "GS_TOOL_RUN_JOURNAL",
                "budgetctl": "GS_TOOL_BUDGETCTL",
                "circuit-guard": "GS_TOOL_CIRCUIT_GUARD",
                "stream-guard": "GS_TOOL_STREAM_GUARD",
            }[tool]] = path
        os.environ["GS_FAKE_PLAN"] = str(self.plan_path)
        os.environ["GS_FAKE_LOG"] = str(self.log_path)
        os.environ["GS_FAKE_STATE"] = str(self.state_path)
        os.environ["GS_NO_SIBLING"] = "1"

    def markers_count(self) -> int:
        return len(list(self.markers.iterdir()))

    def calls(self) -> list:
        entries = []
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    pass
        return entries

    def run(self, step: dict, *, argv=None, plan=None, key_input=None) -> dict:
        self.reset(plan or _base_plan())
        self.write_config(step)
        cfg = replace(load_config(str(self.cfg_path)), home=str(self.home))
        before = self.markers_count()
        child_argv = argv if argv is not None else [
            sys.executable, str(self.child), str(self.markers), "applied", "0", "0.0100"]
        result = run_with_config(cfg, "self-run", "s1", child_argv,
                                 key_input=key_input)
        after = self.markers_count()
        calls = self.calls()
        started = any(p.name.endswith(".started")
                      for p in (self.home / "ctx").rglob("*")) if (self.home / "ctx").exists() else False
        violations = check_invariants(result.exit_code, calls, started=started,
                                      markers_before=before, markers_after=after,
                                      got_reservation=bool(result.payload.get("reservation_id")))
        return {"exit": result.exit_code, "payload": result.payload, "calls": calls,
                "markers": after, "started": started, "violations": violations}

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        for name in ("GS_TOOL_RUN_JOURNAL", "GS_TOOL_BUDGETCTL", "GS_TOOL_CIRCUIT_GUARD",
                     "GS_TOOL_STREAM_GUARD", "GS_FAKE_PLAN", "GS_FAKE_LOG",
                     "GS_FAKE_STATE", "GS_NO_SIBLING"):
            os.environ.pop(name, None)


def _find(calls, tool, sub):
    return [c for c in calls if c.get("tool") == tool and c.get("sub") == sub]


def _scenario_s01(h, out):
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}})
    ok = res["exit"] == 0
    completes = _find(res["calls"], "run-journal", "complete")
    ok = ok and len(completes) == 1 and completes[0]["exit"] == 0
    ok = ok and any("--effect" in c["argv"] and "applied" in c["argv"] for c in completes)
    ok = ok and bool(_find(res["calls"], "budgetctl", "settle"))
    out.append(("S01", ok, res, "성공 경로"))


def _scenario_s02(h, out):
    plan = _base_plan()
    plan["circuit-guard"]["run"] = [{"exit": 3, "json": {"state": "open", "retry_after_s": 41}}]
    res = h.run({}, plan=plan)
    calls = res["calls"]
    ok = res["exit"] == 20 and res["markers"] == 0 and res["started"] is False
    ok = ok and len(calls) == 1 and calls[0]["tool"] == "circuit-guard"
    out.append(("S02", ok, res, "서킷 열림 → HELD, 자식 미실행"))


def _scenario_s03(h, out):
    plan = _base_plan()
    plan["budgetctl"]["status"] = [{"exit": 0, "json": {
        "kill_switches": [{"scope_key": "job:J"}], "active_cooldowns": []}}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    ok = res["exit"] == 20 and not _find(res["calls"], "run-journal", "step")
    out.append(("S03", ok, res, "킬 스위치 → HELD, journal 미접촉"))


def _scenario_s04(h, out):
    plan = _base_plan()
    plan["run-journal"]["step"] = [{"exit": 10, "json": {"outcome": "skip"}}]
    res = h.run({}, plan=plan)
    ok = res["exit"] == 10 and not _find(res["calls"], "budgetctl", "gate")
    out.append(("S04", ok, res, "이미 완료 → SKIPPED"))


def _scenario_s05(h, out):
    plan = _base_plan()
    plan["circuit-guard"]["run"] = [{"exit": 0, "json": {"state": "closed"}},
                                            {"exit": 2, "spawn": True}]
    res = h.run({}, argv=[sys.executable, str(h.child), str(h.markers), "", "1"],
                plan=plan)
    fails = _find(res["calls"], "run-journal", "fail")
    ok = res["exit"] == 30
    ok = ok and bool(fails) and "unknown" in fails[0]["argv"] and "--retryable" not in fails[0]["argv"]
    out.append(("S05", ok, res, "intent 뒤 자식 실패 → FAILED(unknown)"))


def _scenario_s06(h, out):
    plan = _base_plan()
    plan["run-journal"]["step"] = [{"exit": 14, "json": {"outcome": "needs_resolution"}}]
    res = h.run({}, plan=plan)
    ok = res["exit"] == 40 and res["payload"].get("verdict") == "NEEDS_HUMAN"
    out.append(("S06", ok, res, "결과 모름 → NEEDS_HUMAN"))


def _scenario_s07(h, out):
    plan = _base_plan()
    plan["budgetctl"]["gate"] = [{"exit": 3, "json": {"code": "BC-D005",
                                                      "idempotent_hit": True,
                                                      "reservation_id": "res-x"}}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    fails = _find(res["calls"], "run-journal", "fail")
    ok = res["exit"] == 40 and res["markers"] == 0
    ok = ok and bool(fails) and "unknown" in fails[0]["argv"]
    out.append(("S07", ok, res, "이미 정산된 예약 → NEEDS_HUMAN"))


def _scenario_s08(h, out):
    plan = _base_plan()
    plan["budgetctl"]["gate"] = [{"exit": 0, "json": {"reservation_id": "res-x",
                                                      "idempotent_hit": True,
                                                      "code": "OK"}}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    fails = _find(res["calls"], "run-journal", "fail")
    ok = res["exit"] == 40 and res["markers"] == 0 and bool(fails)
    out.append(("S08", ok, res, "멱등 적중 → NEEDS_HUMAN"))


def _scenario_s09(h, out):
    plan = _base_plan()
    plan["circuit-guard"]["run"] = [{"exit": 0, "json": {"state": "closed"}},
                                            {"exit": 6}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    fails = _find(res["calls"], "run-journal", "fail")
    ok = res["exit"] == 2 and bool(_find(res["calls"], "budgetctl", "void"))
    ok = ok and bool(fails) and "--retryable" in fails[0]["argv"]
    out.append(("S09", ok, res, "circuit 판정 불가·shim 미시작 → ERROR"))


def _scenario_s10(h, out):
    plan = _base_plan()
    plan["circuit-guard"]["run"] = [{"exit": 0, "json": {"state": "closed"}},
                                            {"exit": 6, "spawn": True}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    fails = _find(res["calls"], "run-journal", "fail")
    ok = res["exit"] == 40 and not _find(res["calls"], "budgetctl", "void")
    ok = ok and bool(fails) and "unknown" in fails[0]["argv"]
    out.append(("S10", ok, res, "circuit 판정 불가·shim 시작 → NEEDS_HUMAN"))


def _scenario_s11(h, out):
    plan = _base_plan()
    plan["run-journal"]["complete"] = [{"exit": 3, "json": {"code": "RJ-E201"}}]
    res = h.run({"budget": {"job": "J", "model": "m", "est_usd": "0.05"}}, plan=plan)
    ok = res["exit"] == 40 and "complete" in (res["payload"].get("reason") or "")
    out.append(("S11", ok, res, "기록 실패 → NEEDS_HUMAN"))


def _scenario_s12(h, out):
    plan = _base_plan()
    plan["run-journal"]["step"] = [{"exit": 99, "json": {"code": "FAKE_EXHAUSTED"}}]
    first = h.run({}, plan=plan)
    plan = _base_plan()
    plan["circuit-guard"]["run"] = [{"exit": 0, "json": {"state": "closed"}},
                                            {"exit": 99, "spawn": True}]
    second = h.run({}, plan=plan)
    ok = first["exit"] == 2 and second["exit"] == 40
    ok = ok and first["exit"] not in (0, 10, 20) and second["exit"] not in (0, 10, 20)
    out.append(("S12", ok, second, "예상 밖 코드 → ERROR/NEEDS_HUMAN"))


SCENARIOS = [
    ("S01", _scenario_s01, "성공 경로"),
    ("S02", _scenario_s02, "서킷 열림"),
    ("S03", _scenario_s03, "킬 스위치"),
    ("S04", _scenario_s04, "이미 완료"),
    ("S05", _scenario_s05, "intent 뒤 자식 실패"),
    ("S06", _scenario_s06, "결과 모름"),
    ("S07", _scenario_s07, "이미 정산된 예약"),
    ("S08", _scenario_s08, "멱등 적중"),
    ("S09", _scenario_s09, "circuit 판정 불가 · shim 미시작"),
    ("S10", _scenario_s10, "circuit 판정 불가 · shim 시작"),
    ("S11", _scenario_s11, "기록 실패"),
    ("S12", _scenario_s12, "예상 밖 코드"),
]


def run_selftest(*, keep: bool = False, only: str | None = None,
                 as_json: bool = False) -> int:
    harness = Harness()
    passed = 0
    failed = []
    rows = []
    try:
        for sid, func, title in SCENARIOS:
            if only and only.upper() != sid:
                continue
            out: list = []
            try:
                func(harness, out)
            except Exception as exc:  # noqa: BLE001 - selftest reports, never raises
                out = [(sid, False, {"exit": None, "calls": [], "payload": {},
                                     "violations": []}, f"{title} ({exc})")]
            sid, ok, res, label = out[0]
            problems = list(res.get("violations") or [])
            if not ok:
                detail = f"expected? got exit {res.get('exit')}"
                calls = res.get("calls") or []
                if calls:
                    detail += " (calls: " + ", ".join(
                        f"{c['tool']}:{c['sub']}={c.get('exit')}" for c in calls) + ")"
                problems.append(detail)
            if ok and not problems:
                passed += 1
                rows.append({"id": sid, "ok": True, "title": title})
                if not as_json:
                    sys.stdout.write(f"PASS {sid} {label}\n")
            else:
                failed.append({"id": sid, "title": label, "problems": problems})
                rows.append({"id": sid, "ok": False, "title": title,
                             "problems": problems})
                if not as_json:
                    sys.stdout.write(f"FAIL {sid} {label}: " + "; ".join(problems) + "\n")
    finally:
        if keep:
            sys.stderr.write(f"selftest home kept: {harness.root}\n")
        else:
            harness.cleanup()
    total = passed + len(failed)
    if as_json:
        sys.stdout.write(json.dumps({"schema": "guarded-step.selftest/1",
                                     "passed": passed, "failed": failed,
                                     "total": total, "cases": rows},
                                    ensure_ascii=False, sort_keys=True) + "\n")
    else:
        sys.stdout.write(f"selftest: {passed}/{total}\n")
    return 0 if not failed else 7
