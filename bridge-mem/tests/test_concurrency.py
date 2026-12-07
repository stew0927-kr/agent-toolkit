"""tests.test_concurrency — 동시성 8건."""

from __future__ import annotations

import os
import subprocess
import sys
import sqlite3
import threading
import time
import unittest

from bridge_mem import chain as chainmod
from bridge_mem.memory import Memory
from bridge_mem.models import NoteInput
from bridge_mem.store import init_db, open_db
from tests.helpers import TempDirTest, add_note, make_db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _spawn_writer(db_path: str, count: int, worker_id: int) -> subprocess.Popen:
    code = (
        "import sys; sys.path.insert(0, %r); "
        "from tests.support_writers import writer; "
        "sys.exit(0 if writer(%r, %d, %d) == %d else 1)"
        % (ROOT, db_path, count, worker_id, count)
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.Popen([sys.executable, "-c", code], env=env)


class TestConcurrency(TempDirTest):
    def test_two_writers_sequential(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
        with Memory(self.db_path) as mem:
            add_note(mem, "two")
            self.assertEqual(mem.stats().notes, 2)
            self.assertEqual(mem.chain(mem.tail(count=1)[-1].id, before=1).before[0].summary, "one")

    def test_four_writers_parallel(self):
        init_db(self.db_path)
        processes = [_spawn_writer(self.db_path, 25, worker) for worker in range(4)]
        self.assertEqual([process.wait(timeout=120) for process in processes],
                         [0, 0, 0, 0])
        with Memory(self.db_path) as mem:
            self.assertEqual(mem.stats().notes, 100)

    def test_no_fork(self):
        init_db(self.db_path)
        processes = [_spawn_writer(self.db_path, 10, worker) for worker in range(3)]
        for process in processes:
            self.assertEqual(process.wait(timeout=120), 0)
        with Memory(self.db_path) as mem:
            report = chainmod.audit(mem._ro)
            self.assertEqual(report.heads, 1)
            self.assertEqual(report.forks, 0)

    def test_chain_contiguous(self):
        init_db(self.db_path)
        processes = [_spawn_writer(self.db_path, 10, worker) for worker in range(2)]
        for process in processes:
            self.assertEqual(process.wait(timeout=120), 0)
        with Memory(self.db_path) as mem:
            report = chainmod.audit(mem._ro)
            self.assertEqual(report.breaks, 0)
            self.assertEqual(report.backwards, 0)
            self.assertTrue(report.ok)

    def test_busy_retry_succeeds(self):
        init_db(self.db_path)
        blocker = open_db(self.db_path, mode="rw")
        blocker.execute("BEGIN IMMEDIATE")
        outcome = {}

        def do_add():
            try:
                with Memory(self.db_path) as mem:
                    outcome["result"] = mem.add(NoteInput(summary="after lock"))
            except Exception as exc:  # 스레드 예외를 테스트로 돌린다
                outcome["error"] = exc

        thread = threading.Thread(target=do_add)
        thread.start()
        time.sleep(0.4)
        blocker.execute("ROLLBACK")
        blocker.close()
        thread.join(timeout=30)
        self.assertNotIn("error", outcome, outcome.get("error"))
        self.assertTrue(outcome["result"].created)

    def test_read_during_write(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "visible")
        rw = open_db(self.db_path, mode="rw")
        ro = open_db(self.db_path, mode="ro")
        try:
            rw.execute("BEGIN IMMEDIATE")
            rw.execute("INSERT INTO meta(key, value, updated_at) VALUES ('x','1',0)")
            self.assertEqual(ro.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 1)
        finally:
            rw.execute("ROLLBACK")
            rw.close()
            ro.close()

    def test_wal_checkpoint(self):
        with make_db(self.tmp) as mem:
            add_note(mem, "one")
        con = sqlite3.connect(self.db_path, isolation_level=None)
        try:
            result = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            self.assertEqual(result[0], 0)
        finally:
            con.close()

    def test_writer_crash_leaves_consistent(self):
        init_db(self.db_path)
        with Memory(self.db_path) as mem:
            add_note(mem, "before crash")
        rw = open_db(self.db_path, mode="rw")
        rw.execute("BEGIN IMMEDIATE")
        rw.execute("INSERT INTO meta(key, value, updated_at) VALUES ('half','1',0)")
        rw.close()          # 커밋 없이 닫으면 롤백된다
        with Memory(self.db_path) as mem:
            self.assertEqual(mem.stats().notes, 1)
            self.assertTrue(chainmod.audit(mem._ro).ok)


if __name__ == "__main__":
    unittest.main()
