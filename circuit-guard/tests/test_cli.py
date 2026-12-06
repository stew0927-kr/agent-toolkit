"""T84~T93, T114, T115, T124, T129, T130 — CLI."""

from __future__ import annotations

import json
import os
import sys
import unittest

from tests.helpers import ROOT, TempDirMixin, parse_json, run_cli

PY = sys.executable


class CliRunTests(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.db_path()

    def test_t84_run_success_json(self) -> None:
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "s", "--",
                             PY, "-c", "print('hi')"])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["schema"], "circuit-guard.run/1")
        self.assertEqual(payload["outcome"], "success")
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["called"])
        self.assertEqual(payload["attempts"], 1)
        self.assertEqual(payload["exit_code"], 0)

    def test_t85_open_skip_exit3_not_called(self) -> None:
        self.assertEqual(run_cli(["--db", self.db, "trip", "s", "--force"]).returncode, 0)
        marker = os.path.join(self.tmpdir, "ran")
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "s", "--",
                             PY, "-c", f"open({marker!r}, 'w').write('x')"])
        self.assertEqual(completed.returncode, 3, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["outcome"], "rejected_open")
        self.assertFalse(payload["called"])
        self.assertEqual(payload["attempts"], 0)
        self.assertFalse(os.path.exists(marker))

    def test_t86_open_fail_exit2(self) -> None:
        run_cli(["--db", self.db, "trip", "s", "--force"])
        completed = run_cli(["run", "--db", self.db, "--name", "s", "--if-open", "fail", "--",
                             PY, "-c", "print(1)"])
        self.assertEqual(completed.returncode, 2)

    def test_t87_bulkhead_full_exit4(self) -> None:
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "s",
                             "--bulkhead", "0", "--queue", "0", "--", PY, "-c", "print(1)"])
        self.assertEqual(completed.returncode, 4, completed.stderr.decode())
        self.assertEqual(parse_json(completed)["outcome"], "rejected_bulkhead")

    def test_t88_timeout_exit5(self) -> None:
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "s",
                             "--timeout", "0.2", "--max-elapsed", "0.6", "--slow-after", "0.1",
                             "--", PY, "-c", "import time; time.sleep(2)"])
        self.assertEqual(completed.returncode, 5, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["outcome"], "timeout")
        self.assertTrue(payload["child"]["timed_out"])

    def test_t89_status_json_fields(self) -> None:
        run_cli(["--db", self.db, "run", "--name", "s", "--", PY, "-c", "print(1)"])
        completed = run_cli(["--json", "status", "--db", self.db])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["schema"], "circuit-guard.status/1")
        breaker = payload["breakers"][0]
        for key in ("name", "state", "generation", "trip_count", "window", "totals", "last",
                    "bulkhead", "reason"):
            self.assertIn(key, breaker)
        for key in ("calls", "failures", "slows", "fail_rate", "slow_rate"):
            self.assertIn(key, breaker["window"])

    def test_t90_trip_status_reset_roundtrip(self) -> None:
        self.assertEqual(run_cli(["--db", self.db, "trip", "s"]).returncode, 0)
        status = parse_json(run_cli(["--json", "status", "--db", self.db]))
        self.assertEqual(status["breakers"][0]["state"], "open")
        self.assertEqual(run_cli(["--db", self.db, "reset", "s"]).returncode, 0)
        status = parse_json(run_cli(["--json", "status", "--db", self.db]))
        self.assertEqual(status["breakers"][0]["state"], "closed")

    def test_t91_dry_run_no_side_effects(self) -> None:
        marker = os.path.join(self.tmpdir, "dry")
        completed = run_cli(["--json", "run", "--db", self.db, "--name", "s", "--dry-run", "--",
                             PY, "-c", f"open({marker!r}, 'w').write('x')"])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        self.assertFalse(os.path.exists(marker))
        status = parse_json(run_cli(["--json", "status", "--db", self.db]))
        breakers = status["breakers"]
        if breakers:
            self.assertEqual(breakers[0]["totals"]["calls"], 0)
            self.assertEqual(breakers[0]["generation"], 0)

    def test_t92_flag_beats_config(self) -> None:
        config = os.path.join(self.tmpdir, "guard.json")
        with open(config, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "breakers": {"s": {"timeout": 3.0, "max_elapsed": 5.0,
                                                        "slow_after": 1.0}}}, handle)
        slow = [PY, "-c", "import time; time.sleep(1.2)"]
        ok = run_cli(["run", "--config", config, "--db", self.db, "--name", "s", "--", *slow])
        self.assertEqual(ok.returncode, 0, ok.stderr.decode())
        timed = run_cli(["--json", "run", "--config", config, "--db", self.db, "--name", "s",
                         "--timeout", "0.3", "--max-elapsed", "0.8", "--slow-after", "0.1",
                         "--", *slow])
        self.assertEqual(timed.returncode, 5, timed.stderr.decode())

    def test_t93_export_and_prune(self) -> None:
        run_cli(["--db", self.db, "trip", "s"])
        run_cli(["--db", self.db, "reset", "s"])
        out = os.path.join(self.tmpdir, "events.jsonl")
        completed = run_cli(["--db", self.db, "export", "--format", "jsonl", "--out", out])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        with open(out, encoding="utf-8") as handle:
            lines = [line for line in handle.read().splitlines() if line]
        self.assertTrue(lines)
        for line in lines:
            json.loads(line)
        pruned = run_cli(["--json", "prune", "--db", self.db, "--older-than", "0",
                          "--yes"])
        self.assertEqual(pruned.returncode, 0)
        self.assertGreater(parse_json(pruned)["removed"], 0)


class CliEnvironmentTests(TempDirMixin, unittest.TestCase):
    def test_t114_cp949_console_survives(self) -> None:
        completed = run_cli(["selftest", "--scenario", "S01"],
                            env_extra={"PYTHONIOENCODING": "cp949"})
        self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", "replace"))

    def test_t115_db_busy_is_unknown_and_not_called(self) -> None:
        db = self.db_path("busy.db")
        config = self.db_path("busy.json")
        with open(config, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "storage": {"busy_timeout_ms": 0}}, handle)
        marker = self.db_path("ran.txt")
        import sqlite3
        # 스키마를 먼저 만든다(쓰기 가능 상태에서).
        run_cli(["--db", db, "trip", "s"])
        run_cli(["--db", db, "reset", "s"])
        blocker = sqlite3.connect(db, isolation_level=None)
        blocker.execute("PRAGMA journal_mode=WAL")
        blocker.execute("BEGIN IMMEDIATE")          # 읽기는 허용, 쓰기는 차단
        blocker.execute("INSERT INTO breaker(name, state, last_wall, created_at, updated_at) "
                        "VALUES ('hold', 'closed', 1.0, 1.0, 1.0)")
        try:
            completed = run_cli(["--json", "run", "--config", config, "--db", db, "--name", "s",
                                 "--", PY, "-c", f"open({marker!r}, 'w').write('x')"])
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()
        self.assertEqual(completed.returncode, 6, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertEqual(payload["outcome"], "unknown")
        self.assertFalse(payload["called"])
        self.assertFalse(os.path.exists(marker))

    def test_t124_close_checkpoints_wal(self) -> None:
        db = self.db_path("wal.db")
        from circuit_guard.store.sqlite import SqliteStore
        store = SqliteStore(db)
        with store.transaction():
            store.insert_breaker("s", 1.0)
        self.assertTrue(os.path.exists(db + "-wal"))
        store.close()
        self.assertFalse(os.path.exists(db + "-wal") and os.path.getsize(db + "-wal") > 0)

    def test_t129_timestamps_are_real_epoch(self) -> None:
        import sqlite3
        db = self.db_path("types.db")
        run_cli(["--db", db, "trip", "s", "--duration", "30"])
        conn = sqlite3.connect(db)
        try:
            row = conn.execute("SELECT typeof(open_until), typeof(opened_at), typeof(last_wall),"
                               " typeof(created_at) FROM breaker WHERE name='s'").fetchone()
        finally:
            conn.close()
        self.assertEqual(row, ("real", "real", "real", "real"))

    def test_t130_run_argv_contract(self) -> None:
        db = self.db_path("argv.db")
        code = ("import json,sys,os;"
                "print(json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}))")
        completed = run_cli(["--json", "run", "--db", db, "--name", "s", "--capture", "--",
                             PY, "-c", code, "a b", "-x"])
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())
        payload = parse_json(completed)
        self.assertTrue(payload["child"]["argv"][-2:] == ["a b", "-x"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
