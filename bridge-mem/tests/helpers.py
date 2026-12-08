"""테스트 픽스처: 임시 DB·ManualClock·노트 빌더·골든 비교기."""

from __future__ import annotations

import gc
import json
import os
import random
import sqlite3
import tempfile
import unittest

from bridge_mem.jsonio import dumps
from bridge_mem.memory import Memory
from bridge_mem.models import ChainEntry, Note, NoteInput, RenderItem
from bridge_mem.store import init_db, open_db
from bridge_mem.timeutil import ManualClock

BASE_MS = 1796000000000          # 2026-11-30 부근
DEFAULT_TOKENIZER = "unicode61 remove_diacritics 2"


def make_db(tmp: str, *, tokenizer: str = DEFAULT_TOKENIZER, no_fts: bool = False,
            clock: ManualClock | None = None, seed: int = 7,
            name: str = "memory.db") -> Memory:
    path = os.path.join(tmp, name)
    clock = clock or ManualClock(BASE_MS)
    init_db(path, tokenizer=tokenizer, allow_no_fts=no_fts, clock=clock)
    return Memory(path, clock=clock, rng=random.Random(seed))


def add_note(mem: Memory, summary: str, **kwargs) -> str:
    return mem.add(NoteInput(summary=summary, **kwargs)).id


def fill_chain(mem: Memory, n: int, *, kind: str = "observation",
               session: str | None = "s1", step_ms: int = 60_000,
               detail: str | None = None) -> list[str]:
    ids = []
    for index in range(n):
        note_id = mem.add(NoteInput(summary=f"note {index}", kind=kind,
                                    session_id=session, detail=detail)).id
        ids.append(note_id)
        clock = mem.clock
        if isinstance(clock, ManualClock):
            clock.advance(step_ms)
    return ids


def make_note(note_id: str, *, ts: int = BASE_MS, kind: str = "observation",
              summary: str = "summary", detail: str | None = None,
              session_id: str | None = None, source_ref: str | None = None,
              rule_source: str = "user", rule_topic: str | None = None,
              prev_id: str | None = None) -> Note:
    return Note(id=note_id, prev_id=prev_id, session_id=session_id, ts=ts,
                kind=kind, summary=summary, detail=detail, source_ref=source_ref,
                rule_source=rule_source, rule_topic=rule_topic,
                vector_dim=None, vector_norm=None,
                content_hash="sha256:" + "0" * 64, created_at=ts)


def make_item(note: Note, *, role: str = "selected", distance: int = 0,
              raw: bool = False) -> RenderItem:
    return RenderItem(note=note, role=role, distance=distance, raw=raw,
                      detail_chars=0)


def golden(obj) -> str:
    return dumps(obj)


def raw_connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    return con


def corrupt(con: sqlite3.Connection, sql: str, params=()) -> None:
    """제약을 우회해 손상 상태를 만든다(테스트 전용)."""
    con.execute("PRAGMA ignore_check_constraints=ON")
    con.execute(sql, params)


class TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.db_path = os.path.join(self.tmp, "memory.db")

    def tearDown(self) -> None:
        # Windows는 아직 열려 있는 SQLite 핸들이 있으면 임시 폴더 삭제를
        # PermissionError(WinError 32)로 막는다. 테스트는 연결을 직접 닫는
        # 것이 원칙이지만, 참조 순환에 묶인 연결이 남더라도 정리를 막지 않도록
        # 정리 전에 GC로 확실히 회수한다.
        gc.collect()
