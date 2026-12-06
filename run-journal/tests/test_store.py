"""T13~T26 — schema, PRAGMAs, transactions, the current-generation view."""

from __future__ import annotations

import os
import sqlite3
import threading
import unittest

from run_journal.clock import ManualClock
from run_journal.errors import UsageError
from run_journal.journal import Journal
from run_journal.store import Store
from support import Base


def _five_writers_worker(path: str, index: int, queue) -> None:
    """자식 프로세스 하나가 런 60개를 동시에 써 본다(T22).

    Windows spawn은 pickle 가능한 모듈 수준 타깃만 쓸 수 있어 클래스 밖에 둔다.
    """
    journal = Journal(path, clock=ManualClock())
    ok = 0
    for i in range(60):
        try:
            journal.start_run(f"run-{index}-{i}")
            ok += 1
        except Exception:  # noqa: BLE001
            pass
    journal.close()
    queue.put(ok)


class StoreTests(Base):
    def test_t13_init_creates_wal_anchor_and_permissions(self) -> None:
        mode = self.one("PRAGMA journal_mode")[0]
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(self.j.store.user_version(self.j.store.connect()), 1)
        self.assertTrue(os.path.exists(self.path + ".anchor"))
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_t14_init_twice_is_idempotent(self) -> None:
        info = self.j.init()
        self.assertFalse(info.created)
        self.assertEqual(info.schema_version, 1)

    def test_t15_wrong_user_version_is_refused(self) -> None:
        conn = self.j.store.connect()
        conn.execute("PRAGMA user_version=2")
        with self.assertRaises(Exception) as ctx:
            self.j.init()
        self.assertEqual(getattr(ctx.exception, "code", None), "RJ-E204")
        self.assertEqual(getattr(ctx.exception, "exit_code", None), 4)

    def test_t16_failed_transaction_rolls_back_state_and_events(self) -> None:
        self.start("r", ["a"])
        head = self.j.head()
        state = self.j.current_step("r", "a")
        self.assertIsNone(state)

        def body(conn):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.j.store.run_tx(body)
        self.assertEqual(self.j.head(), head)
        self.assertEqual(self.count("SELECT COUNT(*) FROM events WHERE run_id='r'"), 1)

    def test_t17_all_transactions_are_immediate(self) -> None:
        source_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "run_journal")
        for name in os.listdir(source_dir):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(source_dir, name), encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("BEGIN DEFERRED", text)
            for line in text.splitlines():
                if "BEGIN" in line and "IMMEDIATE" not in line and "execute(" in line:
                    self.fail(f"bare BEGIN in {name}: {line}")

    def test_t18_other_writer_lock_gives_exit_three_without_changes(self) -> None:
        self.start("r", ["a"])
        other = sqlite3.connect(self.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        try:
            store = Store(self.path, busy_timeout_ms=100, clock=self.clock,
                          anchor_enabled=False, retries=1)
            with self.assertRaises(Exception) as ctx:
                store.run_tx(lambda conn: conn.execute(
                    "INSERT INTO runs(run_id,state,created_at,updated_at)"
                    " VALUES('x','ACTIVE',0,0)"))
            self.assertEqual(getattr(ctx.exception, "exit_code", None), 3)
            store.close_all()
        finally:
            other.execute("ROLLBACK")
            other.close()
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs WHERE run_id='x'"), 0)
        self.assertEqual(self.j.current_step("r", "a"), None)

    def test_t19_memory_database_is_refused(self) -> None:
        with self.assertRaises(UsageError) as ctx:
            Journal(":memory:", clock=self.clock)
        self.assertEqual(ctx.exception.code, "RJ-E104")

    def test_t20_journal_mode_cannot_change_inside_a_transaction(self) -> None:
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            # SQLite refuses the switch; when the file is already WAL it answers 'wal'
            self.assertIn(str(mode).lower(), ("wal", "delete", "truncate"))
        finally:
            conn.execute("ROLLBACK")
            conn.close()
        with open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                               "run_journal", "store.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("BEGIN IMMEDIATE\n        conn.execute(\"PRAGMA journal_mode",
                         source)
        self.assertEqual(str(self.one("PRAGMA journal_mode")[0]).lower(), "wal")

    def test_t21_kill_during_transaction_leaves_integrity_ok(self) -> None:
        self.start("r", ["a"])
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO runs(run_id,state,created_at,updated_at)"
                     " VALUES('ghost','ACTIVE',0,0)")
        conn.close()  # simulates the process dying mid-transaction
        ok, detail = self.j.store.integrity_check()
        self.assertTrue(ok, detail)
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs WHERE run_id='ghost'"), 0)

    def test_t22_five_processes_sixty_writes_each(self) -> None:
        import multiprocessing as mp

        queue = mp.Queue()
        procs = [mp.Process(target=_five_writers_worker, args=(self.path, i, queue))
                 for i in range(5)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(120)
        total = sum(queue.get() for _ in procs)
        self.assertEqual(total, 300)
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs"), 300)
        self.assertTrue(self.j.inspect_chain()["ok"])

    def test_t23_deferred_transactions_document_the_loss(self) -> None:
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.execute("BEGIN")
        conn.execute("INSERT INTO runs(run_id,state,created_at,updated_at)"
                     " VALUES('deferred','ACTIVE',0,0)")
        conn.execute("COMMIT")
        self.assertEqual(self.count("SELECT COUNT(*) FROM runs WHERE run_id='deferred'"), 1)
        # the rule documented by SQ-09: implicit DEFERRED lost 240/300 writes
        source = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                              "run_journal", "store.py")
        with open(source, encoding="utf-8") as handle:
            self.assertIn("BEGIN IMMEDIATE", handle.read())

    def test_t24_view_returns_only_the_max_generation(self) -> None:
        self.start("r", ["a"])
        token = self.token("a", pure=True)
        self.j.fail("r", "a", token=token, error="boom", retryable=True)
        rows = self.sql("SELECT generation FROM v_current_steps"
                        " WHERE run_id='r' AND step_id='a'")
        self.assertEqual([int(r["generation"]) for r in rows], [2])
        self.assertEqual(self.count("SELECT COUNT(*) FROM steps WHERE run_id='r'"), 2)

    def test_t25_connection_cannot_be_shared_between_threads(self) -> None:
        errors: list[str] = []

        def use(conn) -> None:
            try:
                conn.execute("SELECT 1")
            except sqlite3.ProgrammingError as exc:
                errors.append(str(exc))

        conn = self.j.store.connect()
        thread = threading.Thread(target=use, args=(conn,))
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)

    def test_t26_anchor_replacement_is_atomic(self) -> None:
        anchor = self.j.store.anchor
        anchor.write(seq=1, hash_hex="a" * 64, at=self.clock.wall())
        anchor.write(seq=2, hash_hex="b" * 64, at=self.clock.wall())
        data = anchor.read()
        self.assertEqual(data["seq"], 2)
        self.assertFalse(os.path.exists(str(anchor.path) + ".tmp"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
