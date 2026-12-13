"""테스트 공용 지원 (`docs/PLAN.md` §14.1)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from quota_pool_guard.clock import ManualClock  # noqa: E402
from quota_pool_guard.config import Config, load_config  # noqa: E402
from quota_pool_guard.ledger import QpgLedger  # noqa: E402
from quota_pool_guard.models import SnapshotInput  # noqa: E402

NOW = 1_797_217_842          # 2026-12-14T03:10:42Z
DAY = 86_400

BUDGETCTL_APP_ID = 0x42554354


def load_from(folder: Path, **overrides: Any) -> Config:
    cfg = load_config(None, environ={"HOME": str(folder)}, cwd=folder)
    changes: dict[str, Any] = {"db_path": Path(folder) / "qpg.db", "config_path": None}
    changes.update(overrides)
    return replace(cfg, **changes)


def base_config(folder: Path, **overrides: Any) -> Config:
    return load_from(folder, **overrides)


def make_config(folder: Path, data: Mapping[str, Any] | None = None) -> Path:
    """`qpg.json`을 만든다(version 누락 시 1)."""
    payload: dict[str, Any] = {"version": 1}
    if data:
        payload.update(data)
    path = Path(folder) / "qpg.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    return path


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any] | str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for row in rows:
        lines.append(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def make_budgetctl_db(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS reservations ("
            " id TEXT PRIMARY KEY, job TEXT, model TEXT, session TEXT, idem_key TEXT,"
            " state TEXT, est_nano INTEGER, actual_nano INTEGER, input_tokens INTEGER,"
            " output_tokens INTEGER, started_at REAL, expires_at REAL, settled_at REAL,"
            " meta_json TEXT)"
        )
        for row in rows:
            con.execute(
                "INSERT OR REPLACE INTO reservations (id, job, model, session, idem_key, state,"
                " est_nano, actual_nano, input_tokens, output_tokens, started_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row.get("id"),
                    row.get("job"),
                    row.get("model"),
                    row.get("session"),
                    row.get("idem_key"),
                    row.get("state", "settled"),
                    row.get("est_nano"),
                    row.get("actual_nano"),
                    row.get("input_tokens"),
                    row.get("output_tokens"),
                    row.get("started_at", NOW),
                ),
            )
        con.execute("PRAGMA application_id = %d" % BUDGETCTL_APP_ID)
        con.commit()
    finally:
        con.close()
    return path


def make_headless_jsonl(path: Path, rows: Iterable[Mapping[str, Any] | str]) -> Path:
    return write_jsonl(path, rows)


def make_prefix_audit(path: Path, records: Iterable[Mapping[str, Any] | str]) -> Path:
    return write_jsonl(path, records)


def make_cron_guard_db(path: Path, jobs: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, name TEXT, command TEXT,"
            " schedule TEXT, expected_interval_sec INTEGER, grace_sec INTEGER, enabled INTEGER,"
            " owner TEXT, done_line TEXT, last_run_at TEXT, last_success_at TEXT,"
            " consecutive_failures INTEGER, disabled_at TEXT, disabled_reason TEXT,"
            " last_exit_code INTEGER, migrated_from TEXT, first_run_at TEXT, created_at TEXT,"
            " updated_at TEXT)"
        )
        for job in jobs:
            con.execute(
                "INSERT OR REPLACE INTO jobs (job_id, name, enabled, expected_interval_sec,"
                " last_success_at, disabled_reason) VALUES (?,?,?,?,?,?)",
                (
                    job["job_id"],
                    job.get("name", job["job_id"]),
                    1 if job.get("enabled", True) else 0,
                    job.get("expected_interval_sec", 3600),
                    job.get("last_success_at"),
                    job.get("disabled_reason"),
                ),
            )
        con.commit()
    finally:
        con.close()
    return path


def drop_triggers(con: sqlite3.Connection, table: str) -> list[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
    ).fetchall()
    names = [str(row[0]) for row in rows]
    for name in names:
        con.execute(f"DROP TRIGGER IF EXISTS {name}")
    return names


def chain_rows(con: sqlite3.Connection) -> list[tuple]:
    return [tuple(row) for row in con.execute(
        "SELECT seq, at, kind, entity_id, payload_sha256, prev_hash, hash FROM chain ORDER BY seq"
    ).fetchall()]


def row_count(con: sqlite3.Connection, table: str) -> int:
    return int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def snapshot_input(*, weekly: int | None = None, session: int | None = None,
                   at: int = NOW, **kwargs: Any) -> SnapshotInput:
    return SnapshotInput(captured_at=at, weekly_used_ppm=weekly, session_used_ppm=session, **kwargs)


def copy_database(source: Path, target: Path) -> Path:
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def cli(*args: str, cwd: Path | None = None, env: Mapping[str, str] | None = None,
        deadline: float | None = None) -> tuple[int, str, str]:
    """`python -X utf8 -m quota_pool_guard ...` 서브프로세스."""
    run_cwd = Path(cwd) if cwd is not None else PROJECT_ROOT
    environ = dict(os.environ)
    environ.update(
        {
            "PYTHONPATH": str(PROJECT_ROOT),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "NO_COLOR": "1",
        }
    )
    environ.pop("QPG_JSON", None)
    environ.pop("QPG_DB", None)
    environ.pop("QPG_CONFIG", None)
    environ.pop("QPG_ACTOR", None)
    if env:
        environ.update(env)
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "quota_pool_guard", *args],
        cwd=str(run_cwd),
        env=environ,
        capture_output=True,
        text=True,
        timeout=120 if deadline is None else int(deadline) + 60,
        encoding="utf-8",
        errors="replace",
    )
    return completed.returncode, completed.stdout, completed.stderr


def envelope(stdout: str) -> dict:
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise AssertionError("stdout이 비었습니다")
    return json.loads(lines[-1])


class LedgerTest(unittest.TestCase):
    """임시 디렉터리 하나 + `ManualClock`. 테스트는 환경변수 우회를 쓰지 않는다."""

    now = NOW

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.clock = ManualClock(self.now)
        self.config = base_config(self.tmp)
        self._ledgers: list[QpgLedger] = []

    def tearDown(self) -> None:
        for ledger in reversed(self._ledgers):
            try:
                ledger.close()
            except Exception:
                pass
        self._tmpdir.cleanup()

    def open_ledger(self, *, create: bool = True, init: bool = True,
                    config: Config | None = None, now: int | None = None,
                    clock: ManualClock | None = None) -> QpgLedger:
        cfg = config or self.config
        use_clock = clock or (self.clock if now is None else ManualClock(now))
        ledger = QpgLedger.open(cfg.db_path, config=cfg, clock=use_clock, create=create)
        if init:
            ledger.init()
        self._ledgers.append(ledger)
        return ledger

    def snapshot(self, ledger: QpgLedger, *, weekly: int | None = None,
                 session: int | None = None, at: int | None = None) -> Any:
        return ledger.record_snapshot(
            snapshot_input(weekly=weekly, session=session, at=self.now if at is None else at)
        )
