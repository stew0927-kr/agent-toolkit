"""Measure per-step adapter overhead (run --timing) for reports/timing.md."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def pct(values, p):
    values = sorted(values)
    if not values:
        return 0
    idx = min(len(values) - 1, int(round((p / 100) * (len(values) - 1))))
    return values[idx]


def one(home, step, argv, run_id, extra=()):
    cfg = home.parent / "cfg.json"
    cfg.write_text(json.dumps({"version": 1, "home": str(home),
                               "steps": {"s1": {"breaker": "b1", **step}}}),
                   encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "guarded_step", "--config", str(cfg), "--json",
         "run", "--run", run_id, "--step", "s1", *extra, "--", *argv],
        capture_output=True, text=True, cwd=str(HERE),
        env=dict(os.environ, PYTHONPATH=str(HERE), PYTHONUTF8="1"))
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return payload, proc.returncode


def trip(home):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "circuit-guard"),
               CIRCUIT_GUARD_DB=str(home / "circuit.db"))
    subprocess.run([sys.executable, "-m", "circuit_guard", "trip", "b1",
                    "--duration", "600", "--reason", "timing"], env=env,
                   capture_output=True)


def measure(label, step, argv_factory, iterations=50, before=None):
    root = Path(tempfile.mkdtemp(prefix="gs-timing-"))
    overheads = []
    totals = []
    try:
        for i in range(iterations):
            home = root / f"h{i}"
            home.mkdir()
            if before:
                before(home)
            payload, code = one(home, step, argv_factory(home), f"t{i}-20261211")
            if payload is None:
                continue
            timings = payload.get("timings_ms") or {}
            overheads.append(timings.get("overhead_total", 0))
            totals.append(sum(v for k, v in timings.items() if k != "child"))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return {"label": label, "n": len(overheads),
            "overhead_p50": pct(overheads, 50), "overhead_p95": pct(overheads, 95),
            "total_p50": pct(totals, 50), "total_p95": pct(totals, 95)}


def main():
    ok = measure("OK", {}, lambda home: [sys.executable, "-c",
                                         "import os,json;open(os.environ['GS_RESULT_OUT'],"
                                         "'w').write(json.dumps({'effect':'applied'}))"])
    held = measure("HELD", {}, lambda home: [sys.executable, "-c", "pass"],
                   before=trip)
    failed = measure("FAILED", {}, lambda home: [sys.executable, "-c",
                                                 "import sys;sys.exit(1)"])
    print(json.dumps([ok, held, failed], indent=1))


if __name__ == "__main__":
    main()
