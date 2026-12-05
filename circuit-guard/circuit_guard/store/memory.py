"""메모리 저장소 — 같은 SQL·같은 코드 경로를 `RLock` 하나로 직렬화한다(P-3)."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from ..clock import Clock
from .sqlite import SqliteStore


class MemoryStore(SqliteStore):
    """프로세스 안에서만 쓰는 저장소. 테스트·`bench --store memory`·`--dry-run`."""

    is_memory = True

    def __init__(self, *, busy_timeout_ms: int = 5000, clock: Clock | None = None,
                 seed: int = 1234) -> None:
        self._shared = None
        super().__init__(":memory:", busy_timeout_ms=busy_timeout_ms, clock=clock, seed=seed)

    def _conn(self):  # type: ignore[override]
        if getattr(self, "_shared", None) is None:
            with self._lock:
                if self._shared is None:
                    self._shared = self._new_connection()
                    self._connections.append((threading.current_thread(), self._shared))
        return self._shared

    @contextmanager
    def transaction(self, busy_timeout_ms: int | None = None, deadline: Any = None
                    ) -> Iterator[None]:
        with self._lock:
            with super().transaction(busy_timeout_ms, deadline=deadline):
                yield

    def close(self) -> None:
        with self._lock:
            shared = self._shared
            self._shared = None
            if shared is not None:
                self._connections = [(owner, conn) for owner, conn in self._connections
                                     if conn is not shared]
                try:
                    shared.close()
                except sqlite3.Error:
                    pass
            super().close()

    def size_bytes(self) -> int:
        return 0
