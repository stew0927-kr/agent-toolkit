"""테스트 공용 도우미 — 결정론 시계, 임시 DB, CLI 실행."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from circuit_guard.clock import ManualClock, Session
from circuit_guard.guard import Guard
from circuit_guard.policy import BreakerPolicy, GuardConfig, RetryPolicy
from circuit_guard.store.memory import MemoryStore
from circuit_guard.store.sqlite import SqliteStore


class TempDirMixin(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def db_path(self, name: str = "guard.db") -> str:
        return os.path.join(self.tmpdir, name)


def make_guard(policy: BreakerPolicy | None = None, *, clock: ManualClock | None = None,
               store=None, retry: RetryPolicy | None = None,
               max_total_threads: int | None = None, **config_kwargs) -> Guard:
    clock = clock or ManualClock()
    store = store if store is not None else MemoryStore(clock=clock)
    breakers = {"s": policy or BreakerPolicy()} if policy is not None else {}
    config = GuardConfig(breakers=breakers, **config_kwargs)
    if policy is not None and retry is not None:
        config = GuardConfig(breakers=breakers, retry_overrides={"s": retry}, **config_kwargs)
    guard = Guard(config, store, clock, random.Random(7), Session.new(clock),
                  max_total_threads=max_total_threads)
    return guard


def real_guard(policy: BreakerPolicy | None = None) -> Guard:
    """실제 시계를 쓰는 Guard — soft 타임아웃·데드라인 경로 검사용."""
    from circuit_guard.clock import RealClock
    clock = RealClock()
    store = MemoryStore(clock=clock)
    breakers = {"s": policy or BreakerPolicy()}
    return Guard(GuardConfig(breakers=breakers), store, clock, random.Random(7), Session.new(clock))


def file_guard(path: str, policy: BreakerPolicy | None = None, *,
               clock: ManualClock | None = None) -> Guard:
    clock = clock or ManualClock()
    store = SqliteStore(path, clock=clock)
    breakers = {"s": policy or BreakerPolicy()}
    return Guard(GuardConfig(breakers=breakers), store, clock, random.Random(7), Session.new(clock))


def failing(*_args, **_kwargs):
    raise RuntimeError("downstream failed")


def net_failing(*_args, **_kwargs):
    import urllib.error
    raise urllib.error.URLError(ConnectionResetError("reset"))


def http_error(code: int):
    import io
    import urllib.error
    return urllib.error.HTTPError("http://example.invalid/x", code, "err", {}, io.BytesIO(b"body"))


def run_cli(args, *, env_extra=None, input_bytes=None, timeout=60):
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if env_extra:
        env.update(env_extra)
    return subprocess.run([sys.executable, "-m", "circuit_guard", *args], cwd=ROOT, env=env,
                          capture_output=True, input=input_bytes, timeout=timeout)


def parse_json(completed) -> dict:
    text = completed.stdout.decode("utf-8", "replace").strip()
    return json.loads(text) if text else {}


def worker_python(code: str) -> str:
    return f"import sys; sys.path.insert(0, {ROOT!r}); {code}"
