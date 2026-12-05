"""bench — 오버헤드 측정(정보 제공용, CI에서 단정하지 않는다)."""

from __future__ import annotations

import os
import random
import statistics
import tempfile
import time
from typing import Any

from .clock import RealClock, Session
from .guard import Guard
from .outcome import Outcome
from .policy import BreakerPolicy, GuardConfig
from .store.memory import MemoryStore
from .store.sqlite import SqliteStore


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[index]


def run_bench(*, store: str = "sqlite", mode: str = "permit", calls: int = 2000,
              workers: int = 1, db_path: str | None = None) -> dict[str, Any]:
    calls = max(1, int(calls))
    clock = RealClock()
    if store == "memory":
        backend: Any = MemoryStore(clock=clock)
    else:
        if db_path is None:
            handle = tempfile.NamedTemporaryFile(prefix="cg-bench-", suffix=".db", delete=False)
            handle.close()
            db_path = handle.name
        backend = SqliteStore(db_path, clock=clock)
    name = "bench.example"
    # 벤치 동안 서킷이 열리지 않게 임계를 사실상 infinit로 둔다.
    policy = BreakerPolicy(minimum_calls=10 ** 9, failure_rate=1.0, slow_rate=1.0,
                           timeout=10.0, max_elapsed=30.0, slow_after=5.0)
    config = GuardConfig(breakers={name: policy})
    guard = Guard(config, backend, clock, random.Random(7), Session.new(clock))
    samples: list[float] = []
    start = time.perf_counter()
    for _ in range(calls):
        t0 = time.perf_counter_ns()
        if mode == "invoke":
            guard.invoke(lambda: None, name=name)
        elif mode == "record":
            decision = guard.before_call(name)
            if decision.permit is not None:
                guard.record(name, decision.permit, Outcome.SUCCESS, 0.001)
        else:
            guard.before_call(name)
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
    elapsed = time.perf_counter() - start
    guard.close(wait=False)
    if store != "memory" and db_path and os.path.exists(db_path):
        try:
            os.unlink(db_path)
        except OSError:
            pass
    return {
        "schema": "circuit-guard.bench/1",
        "store": store,
        "mode": mode,
        "calls": calls,
        "workers": workers,
        "p50_us": _percentile(samples, 50),
        "p95_us": _percentile(samples, 95),
        "p99_us": _percentile(samples, 99),
        "mean_us": statistics.fmean(samples) if samples else 0.0,
        "ops_per_s": calls / elapsed if elapsed > 0 else 0.0,
    }
