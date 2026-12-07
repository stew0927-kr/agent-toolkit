"""멀티프로세스 동시 쓰기 워커(모듈 최상위 함수 — spawn 픽클 제약)."""

from __future__ import annotations

import os
import sys


def writer(db_path: str, count: int, worker_id: int) -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from bridge_mem.memory import Memory
    from bridge_mem.models import NoteInput

    written = 0
    with Memory(db_path) as mem:
        for index in range(count):
            mem.add(NoteInput(summary=f"w{worker_id}-{index}", session_id=f"w{worker_id}"))
            written += 1
    return written


def crashing_writer(db_path: str) -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    from bridge_mem.memory import Memory
    from bridge_mem.models import NoteInput

    mem = Memory(db_path)
    mem.add(NoteInput(summary="committed before crash"))
    os._exit(9)
