"""Measure the journal on this machine (PLAN §18.2).

    python scripts/bench.py [--steps 200]

Prints one line per measurement.  Nothing here asserts: the numbers are for the
report, and a slow disk is not a test failure.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from run_journal.clock import RealClock
from run_journal.journal import Journal


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=200)
    args = parser.parse_args()
    directory = tempfile.mkdtemp(prefix="rj-bench-")
    journal = Journal(os.path.join(directory, "journal.db"), clock=RealClock())
    journal.init()
    try:
        started = time.monotonic()
        journal.start_run("bench", planned_steps=[f"s{i}" for i in range(args.steps)])
        for i in range(args.steps):
            token = journal.claim_step("bench", f"s{i}", key=f"k{i}", pure=True).lease.token
            journal.complete("bench", f"s{i}", token=token, result={"i": i})
        elapsed = time.monotonic() - started
        per_step = elapsed / max(1, args.steps) * 1000
        print(f"claim+complete   {args.steps} steps   {elapsed:.2f}s   {per_step:.2f} ms/step")
        journal.start_run("bench-hb", planned_steps=["beat"])
        started = time.monotonic()
        token = journal.claim_step("bench-hb", "beat", key="hb", pure=True,
                                   ttl_s=3600).lease.token
        for _ in range(100):
            journal.heartbeat("bench-hb", "beat", token=token, extend_s=3600)
        beat = (time.monotonic() - started) / 100 * 1000
        print(f"heartbeat        100 beats   {beat:.2f} ms/beat")
        started = time.monotonic()
        report = journal.inspect_chain()
        verify = (time.monotonic() - started) * 1000
        print(f"verify chain     {report['events']} events   {verify:.1f} ms   ok={report['ok']}")
    finally:
        journal.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
