"""SQLite WAL 실행 원장.

설계 원칙
- 쓰기는 전부 ``BEGIN IMMEDIATE`` + 짧은 트랜잭션. SQLite의 단일 writer 제약을 그대로 둔다.
- 연결은 호출마다 새로 연다(스레드 안전). WAL이라 읽기는 쓰기를 막지 않는다.
- 작업 통계(jobs)와 실행 기록(runs), 아웃박스 적재는 같은 트랜잭션에서 갱신한다.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sqlite3
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence, TypeVar

from .errors import (
    ConfigError,
    JobExistsError,
    NotFoundError,
    StateError,
)
from .timeutil import iso, parse_ts, sha256_bytes, tail_text, utcnow

def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows 전용
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
        if not handle:
            return ctypes.GetLastError() == 5  # ERROR_ACCESS_DENIED -> alive
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


T = TypeVar("T")

SCHEMA_VERSION = "1"

TRIGGERS = ("manual", "scheduled", "migration-check", "test")
RUN_STATUSES = ("running", "success", "failed", "error")
OUTBOX_STATUSES = ("pending", "sending", "sent", "failed", "dead")
PLAN_STATUSES = ("draft", "applied", "verified", "superseded")

JOB_UPDATE_FIELDS = (
    "name",
    "command",
    "schedule",
    "expected_interval_sec",
    "grace_sec",
    "owner",
    "done_line",
    "migrated_from",
)

ITEM_UPDATE_FIELDS = (
    "new_job_id",
    "expected_first_run_at",
    "verified_by",
    "verified_at",
    "retired",
    "note",
)


_STATEMENTS: list[str] = [
    """CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS jobs (
  job_id                TEXT PRIMARY KEY,
  name                  TEXT NOT NULL,
  command               TEXT NOT NULL DEFAULT '',
  schedule              TEXT,
  expected_interval_sec INTEGER NOT NULL CHECK (expected_interval_sec > 0),
  grace_sec             INTEGER NOT NULL DEFAULT 300 CHECK (grace_sec >= 0),
  enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  owner                 TEXT,
  done_line             TEXT,
  migrated_from         TEXT,
  first_run_at          TEXT,
  last_run_at           TEXT,
  last_success_at       TEXT,
  last_exit_code        INTEGER,
  consecutive_failures  INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
  created_at            TEXT NOT NULL,
  updated_at            TEXT NOT NULL,
  disabled_at           TEXT,
  disabled_reason       TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_jobs_enabled ON jobs(enabled, job_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_migrated_from "
    "ON jobs(migrated_from) WHERE migrated_from IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS runs (
  run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id        TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
  attempt       INTEGER NOT NULL DEFAULT 1,
  trigger       TEXT NOT NULL DEFAULT 'manual'
                CHECK (trigger IN ('manual','scheduled','migration-check','test')),
  status        TEXT NOT NULL CHECK (status IN ('running','success','failed','error')),
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  duration_ms   INTEGER,
  exit_code     INTEGER,
  stdout_bytes  INTEGER NOT NULL DEFAULT 0,
  stdout_sha256 TEXT,
  stdout_tail   TEXT,
  stderr_bytes  INTEGER NOT NULL DEFAULT 0,
  stderr_sha256 TEXT,
  stderr_tail   TEXT,
  summary       TEXT,
  done_line     TEXT,
  artifacts     TEXT NOT NULL DEFAULT '[]',
  error         TEXT,
  host          TEXT,
  pid           INTEGER
)""",
    "CREATE INDEX IF NOT EXISTS idx_runs_job_started ON runs(job_id, started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)",
    """CREATE TABLE IF NOT EXISTS migration_plans (
  plan_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL UNIQUE,
  source_label  TEXT,
  before_json   TEXT NOT NULL,
  before_sha256 TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','applied','verified','superseded')),
  cutover_at    TEXT,
  created_at    TEXT NOT NULL,
  applied_at    TEXT,
  notes         TEXT
)""",
    """CREATE TABLE IF NOT EXISTS migration_items (
  plan_id                INTEGER NOT NULL
                         REFERENCES migration_plans(plan_id) ON DELETE CASCADE,
  legacy_id              TEXT NOT NULL,
  legacy_name            TEXT,
  legacy_enabled         INTEGER,
  legacy_last_success_at TEXT,
  new_job_id             TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
  expected_first_run_at  TEXT,
  verified_by            TEXT,
  verified_at            TEXT,
  retired                INTEGER NOT NULL DEFAULT 0 CHECK (retired IN (0,1)),
  note                   TEXT,
  updated_at             TEXT NOT NULL,
  PRIMARY KEY (plan_id, legacy_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_migration_items_new "
    "ON migration_items(new_job_id)",
    """CREATE TABLE IF NOT EXISTS outbox (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at      TEXT NOT NULL,
  topic           TEXT NOT NULL,
  dedupe_key      TEXT,
  payload         TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','sending','sent','failed','dead')),
  attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_attempt_at TEXT NOT NULL,
  last_attempt_at TEXT,
  last_error      TEXT,
  sent_at         TEXT,
  claimed_at      TEXT,
  http_status     INTEGER
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_outbox_dedupe "
    "ON outbox(dedupe_key) WHERE dedupe_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_outbox_ready ON outbox(status, next_attempt_at)",
]

SCHEMA_SQL = ";\n\n".join(_STATEMENTS) + ";\n"

PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA synchronous = NORMAL",
)


def hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:  # pragma: no cover - 호스트 이름이 없는 극단 환경
        return "unknown"


class Ledger:
    """cron-guard SQLite 원장."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        busy_timeout_ms: int = 5000,
        create: bool = True,
    ) -> None:
        self.path = str(path)
        self.busy_timeout_ms = int(busy_timeout_ms)
        if self.busy_timeout_ms <= 0:
            raise ConfigError("busy_timeout_ms는 1 이상이어야 합니다")
        self._memory = self.path == ":memory:"
        if not self._memory:
            parent = Path(self.path).expanduser().resolve().parent
            if create:
                parent.mkdir(parents=True, exist_ok=True)
            elif not parent.exists():
                raise ConfigError(f"DB 디렉터리가 없습니다: {parent}")
            if Path(self.path).expanduser().is_dir():
                raise ConfigError(f"DB 경로가 디렉터리입니다: {self.path}")
        self.initialize()

    # ------------------------------------------------------------------ 연결
    @property
    def _sqlite_path(self) -> str:
        if self._memory:
            # :memory:는 연결마다 새 DB이므로 원장으로 쓸 수 없다.
            raise ConfigError(":memory: DB는 지원하지 않습니다. 파일 경로를 주세요")
        return str(Path(self.path).expanduser().resolve())

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._sqlite_path,
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms:d}")
        conn.execute("PRAGMA foreign_keys = ON")
        # journal_mode 전환은 다른 연결의 트랜잭션과 겹치면 busy_timeout을 기다리지 않고
        # SQLITE_BUSY를 바로 돌려주는 경우가 있다. 짧게 재시도한다.
        deadline = time.monotonic() + self.busy_timeout_ms / 1000.0
        while True:
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if ("locked" in message or "busy" in message) and time.monotonic() < deadline:
                    time.sleep(0.01)
                    continue
                conn.close()
                raise
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _write(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """BEGIN IMMEDIATE 트랜잭션. 잠금 경합은 busy_timeout까지 백오프 재시도."""
        deadline = time.monotonic() + self.busy_timeout_ms / 1000.0
        delay = 0.01
        while True:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                result = work(conn)
                conn.execute("COMMIT")
                return result
            except sqlite3.IntegrityError:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            except sqlite3.OperationalError as exc:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                message = str(exc).lower()
                if ("locked" in message or "busy" in message) and time.monotonic() < deadline:
                    time.sleep(delay)
                    delay = min(delay * 2, 0.25)
                    continue
                raise
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        conn = self.connect()
        try:
            return work(conn)
        finally:
            conn.close()

    def _peek_schema_version(self) -> Optional[str]:
        """표식만 읽는다 — 스키마를 만들거나 덮어쓰지 않는다."""
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            return str(row["value"]) if row else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()

    def initialize(self) -> None:
        """스키마 생성(멱등). 여러 프로세스가 동시에 불러도 안전하다.

        A database written by another schema version is refused instead of
        silently stamped as current: overwriting the marker made a future or
        incompatible ledger look readable and then misread.
        """
        if self._memory:
            raise ConfigError(":memory: DB는 지원하지 않습니다. 파일 경로를 주세요")

        existing = self._peek_schema_version()
        if existing is not None and existing != SCHEMA_VERSION:
            raise StateError(
                f"스키마 버전이 다릅니다: DB={existing!r}, 지원={SCHEMA_VERSION!r} "
                f"({self.path}). 이 버전의 cron-guard로는 열지 않습니다 — "
                "해당 DB를 만든 버전으로 백업·마이그레이션하세요"
            )

        def work(conn: sqlite3.Connection) -> None:
            for statement in _STATEMENTS:
                conn.execute(statement)
            # 표식은 "없을 때만" 만든다. 같은 값을 덮어쓰는 upsert는 다른
            # 버전이 남긴 표식을 조용히 지워 버렸다.
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO NOTHING",
                (SCHEMA_VERSION,),
            )

        self._write(work)

    def schema_version(self) -> Optional[str]:
        row = self._read(
            lambda conn: conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
        )
        return row["value"] if row else None

    def journal_mode(self) -> str:
        row = self._read(lambda conn: conn.execute("PRAGMA journal_mode").fetchone())
        return str(row[0]) if row else ""

    # -------------------------------------------------------------------- jobs
    @staticmethod
    def _row(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
        return dict(row) if row is not None else None

    def register_job(
        self,
        job_id: str,
        *,
        name: Optional[str] = None,
        command: str = "",
        schedule: Optional[str] = None,
        expected_interval_sec: int,
        grace_sec: int = 300,
        enabled: bool = True,
        owner: Optional[str] = None,
        done_line: Optional[str] = None,
        migrated_from: Optional[str] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        job_id = (job_id or "").strip()
        if not job_id:
            raise ConfigError("job_id가 비었습니다")
        if any(ch.isspace() for ch in job_id):
            raise ConfigError(f"job_id에 공백을 쓸 수 없습니다: {job_id!r}")
        try:
            interval = int(expected_interval_sec)
        except (TypeError, ValueError) as exc:
            raise ConfigError("expected_interval_sec는 정수 초여야 합니다") from exc
        if interval <= 0:
            raise ConfigError("expected_interval_sec는 1 이상이어야 합니다")
        grace = int(grace_sec)
        if grace < 0:
            raise ConfigError("grace_sec는 0 이상이어야 합니다")
        if migrated_from is not None:
            migrated_from = migrated_from.strip() or None

        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                """INSERT INTO jobs (
                     job_id, name, command, schedule, expected_interval_sec, grace_sec,
                     enabled, owner, done_line, migrated_from, created_at, updated_at,
                     disabled_at, disabled_reason
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job_id,
                    (name or job_id).strip(),
                    command or "",
                    schedule,
                    interval,
                    grace,
                    1 if enabled else 0,
                    owner,
                    done_line,
                    migrated_from,
                    stamp,
                    stamp,
                    None if enabled else stamp,
                    None if enabled else "registered disabled",
                ),
            )

        try:
            self._write(work)
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "migrated_from" in message:
                raise JobExistsError(
                    f"migrated_from {migrated_from!r}가 이미 다른 작업에 연결돼 있습니다"
                ) from exc
            raise JobExistsError(f"job이 이미 있습니다: {job_id}") from exc
        return self.get_job(job_id)  # type: ignore[return-value]

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            )
        )

    def require_job(self, job_id: str) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job is None:
            raise NotFoundError(f"등록되지 않은 job입니다: {job_id}")
        return job

    def list_jobs(self, *, enabled: Optional[bool] = None) -> list[dict[str, Any]]:
        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            sql = "SELECT * FROM jobs"
            params: tuple[Any, ...] = ()
            if enabled is not None:
                sql += " WHERE enabled = ?"
                params = (1 if enabled else 0,)
            sql += " ORDER BY job_id"
            return [dict(row) for row in conn.execute(sql, params)]

        return self._read(work)

    def count_jobs(self, *, enabled: Optional[bool] = None) -> int:
        def work(conn: sqlite3.Connection) -> int:
            if enabled is None:
                return int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE enabled = ?", (1 if enabled else 0,)
                ).fetchone()[0]
            )

        return self._read(work)

    def update_job(
        self, job_id: str, /, *, now: Optional[str] = None, **fields: Any
    ) -> dict[str, Any]:
        unknown = set(fields) - set(JOB_UPDATE_FIELDS)
        if unknown:
            raise ConfigError(f"수정할 수 없는 job 필드: {', '.join(sorted(unknown))}")
        if not fields:
            return self.require_job(job_id)
        if "expected_interval_sec" in fields:
            interval = int(fields["expected_interval_sec"])
            if interval <= 0:
                raise ConfigError("expected_interval_sec는 1 이상이어야 합니다")
            fields["expected_interval_sec"] = interval
        if "grace_sec" in fields:
            grace = int(fields["grace_sec"])
            if grace < 0:
                raise ConfigError("grace_sec는 0 이상이어야 합니다")
            fields["grace_sec"] = grace
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            assignments = ", ".join(f"{name} = ?" for name in fields)
            params = list(fields.values()) + [stamp, job_id]
            cursor = conn.execute(
                f"UPDATE jobs SET {assignments}, updated_at = ? WHERE job_id = ?", params
            )
            return cursor.rowcount

        try:
            changed = self._write(work)
        except sqlite3.IntegrityError as exc:
            raise JobExistsError(f"migrated_from 중복: {fields.get('migrated_from')}") from exc
        if not changed:
            raise NotFoundError(f"등록되지 않은 job입니다: {job_id}")
        return self.require_job(job_id)

    def enable_job(self, job_id: str, *, now: Optional[str] = None) -> dict[str, Any]:
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE jobs SET enabled = 1, disabled_at = NULL, disabled_reason = NULL, "
                "updated_at = ? WHERE job_id = ?",
                (stamp, job_id),
            ).rowcount

        if not self._write(work):
            raise NotFoundError(f"등록되지 않은 job입니다: {job_id}")
        return self.require_job(job_id)

    def disable_job(
        self, job_id: str, *, reason: Optional[str] = None, now: Optional[str] = None
    ) -> dict[str, Any]:
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE jobs SET enabled = 0, disabled_at = ?, disabled_reason = ?, "
                "updated_at = ? WHERE job_id = ?",
                (stamp, reason, stamp, job_id),
            ).rowcount

        if not self._write(work):
            raise NotFoundError(f"등록되지 않은 job입니다: {job_id}")
        return self.require_job(job_id)

    def delete_job(self, job_id: str) -> bool:
        """작업과 실행 이력을 함께 삭제한다(ON DELETE CASCADE). 되돌릴 수 없다."""

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,)).rowcount

        return bool(self._write(work))

    # -------------------------------------------------------------------- runs
    def start_run(
        self,
        job_id: str,
        *,
        trigger: str = "manual",
        now: Optional[str] = None,
        allow_disabled: bool = False,
        pid: Optional[int] = None,
        host: Optional[str] = None,
        allow_overlap: bool = False,
        reclaim_after_sec: Optional[int] = None,
    ) -> int:
        if trigger not in TRIGGERS:
            raise ConfigError(f"trigger는 {TRIGGERS} 중 하나여야 합니다: {trigger!r}")
        job = self.require_job(job_id)
        if not job["enabled"] and not allow_disabled:
            raise StateError(f"비활성 job은 실행을 기록할 수 없습니다: {job_id} (enable 먼저)")
        stamp = now or iso(utcnow())
        if reclaim_after_sec:
            # An orphaned `running` row must not block the next scheduled run
            # forever; close it (as an error, with an alert) first.
            self.reclaim_orphan_runs(
                now=stamp, max_age_sec=int(reclaim_after_sec), job_id=job_id
            )

        def work(conn: sqlite3.Connection) -> int:
            if not allow_overlap:
                # A scheduler that overlaps with itself (cron + manual wrap, or
                # a slow run and the next tick) would run the job's side effect
                # twice. One running row per job is the lock.
                running = conn.execute(
                    "SELECT run_id, started_at, host, pid FROM runs "
                    "WHERE job_id = ? AND status = 'running' ORDER BY run_id LIMIT 1",
                    (job_id,),
                ).fetchone()
                if running is not None:
                    raise StateError(
                        f"이미 실행 중인 run이 있습니다: {job_id} run#{running['run_id']} "
                        f"(시작 {running['started_at']}, host {running['host']}). "
                        "겹쳐 실행하려면 --allow-overlap을 쓰세요"
                    )
            attempt = int(
                conn.execute(
                    "SELECT COALESCE(MAX(attempt), 0) + 1 FROM runs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()[0]
            )
            cursor = conn.execute(
                """INSERT INTO runs (job_id, attempt, trigger, status, started_at, host, pid)
                   VALUES (?,?,?, 'running', ?,?,?)""",
                (job_id, attempt, trigger, stamp, host or hostname(), pid or os.getpid()),
            )
            conn.execute(
                "UPDATE jobs SET first_run_at = COALESCE(first_run_at, ?), "
                "last_run_at = ?, updated_at = ? WHERE job_id = ?",
                (stamp, stamp, stamp, job_id),
            )
            return int(cursor.lastrowid)

        return self._write(work)

    def finish_run(
        self,
        run_id: int,
        *,
        exit_code: Optional[int],
        stdout: bytes = b"",
        stderr: bytes = b"",
        artifacts: Optional[Sequence[dict[str, Any]]] = None,
        done_line: Optional[str] = None,
        summary: Optional[str] = None,
        error: Optional[str] = None,
        finished_at: Optional[str] = None,
        duration_ms: Optional[int] = None,
        stdout_tail_bytes: int = 4096,
        stderr_tail_bytes: int = 4096,
        status: Optional[str] = None,
    ) -> dict[str, Any]:
        if status is None:
            if error:
                status = "error"
            elif exit_code is None:
                status = "error"
                error = error or "exit code 없음"
            elif exit_code == 0:
                status = "success"
            else:
                status = "failed"
        if status not in ("success", "failed", "error"):
            raise ConfigError(f"finish_run status가 올바르지 않습니다: {status!r}")

        stamp = finished_at or iso(utcnow())
        artifact_list = list(artifacts or [])
        stdout = stdout or b""
        stderr = stderr or b""

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"실행 기록이 없습니다: run_id={run_id}")
            if row["status"] != "running":
                raise StateError(
                    f"이미 끝난 실행입니다: run_id={run_id} status={row['status']}"
                )
            started = parse_ts(row["started_at"])
            finished = parse_ts(stamp)
            measured = duration_ms
            if measured is None and started and finished:
                measured = max(0, int((finished - started).total_seconds() * 1000))
            conn.execute(
                """UPDATE runs SET status = ?, finished_at = ?, duration_ms = ?, exit_code = ?,
                     stdout_bytes = ?, stdout_sha256 = ?, stdout_tail = ?,
                     stderr_bytes = ?, stderr_sha256 = ?, stderr_tail = ?,
                     summary = ?, done_line = ?, artifacts = ?, error = ?
                   WHERE run_id = ?""",
                (
                    status,
                    stamp,
                    measured,
                    exit_code,
                    len(stdout),
                    sha256_bytes(stdout),
                    tail_text(stdout, stdout_tail_bytes),
                    len(stderr),
                    sha256_bytes(stderr),
                    tail_text(stderr, stderr_tail_bytes),
                    summary,
                    done_line,
                    json.dumps(artifact_list, ensure_ascii=False, sort_keys=True),
                    error,
                    run_id,
                ),
            )
            job_id = row["job_id"]
            if status == "success":
                conn.execute(
                    "UPDATE jobs SET last_success_at = ?, last_exit_code = ?, "
                    "consecutive_failures = 0, last_run_at = ?, updated_at = ? "
                    "WHERE job_id = ?",
                    (stamp, exit_code, stamp, stamp, job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET consecutive_failures = consecutive_failures + 1, "
                    "last_exit_code = ?, last_run_at = ?, updated_at = ? WHERE job_id = ?",
                    (exit_code, stamp, stamp, job_id),
                )
            finished_row = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(finished_row)

        return self._write(work)

    def record_run(
        self, job_id: str, *, exit_code: int, allow_overlap: bool = False, **kwargs: Any
    ) -> dict[str, Any]:
        """시작·종료를 한 번에(테스트·짧은 명령용). 실제 실행은 wrap을 쓴다."""
        trigger = kwargs.pop("trigger", "test")
        allowed = {
            "stdout",
            "stderr",
            "artifacts",
            "done_line",
            "summary",
            "error",
            "started_at",
            "finished_at",
        }
        unknown = set(kwargs) - allowed
        if unknown:
            raise ConfigError(f"record_run에 쓸 수 없는 인자: {', '.join(sorted(unknown))}")
        started_at = kwargs.pop("started_at", None)
        run_id = self.start_run(
            job_id, trigger=trigger, now=started_at, allow_overlap=allow_overlap
        )
        return self.finish_run(run_id, exit_code=exit_code, **kwargs)

    def get_run(self, run_id: int) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            )
        )

    def list_runs(
        self,
        *,
        job_id: Optional[str] = None,
        limit: int = 20,
        status: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ConfigError("limit은 1 이상이어야 합니다")
        if status is not None and status not in RUN_STATUSES:
            raise ConfigError(f"status는 {RUN_STATUSES} 중 하나여야 합니다")

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            clauses: list[str] = []
            params: list[Any] = []
            if job_id is not None:
                clauses.append("job_id = ?")
                params.append(job_id)
            if status is not None:
                clauses.append("status = ?")
                params.append(status)
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(int(limit))
            rows = conn.execute(
                f"SELECT * FROM runs{where} ORDER BY started_at DESC, run_id DESC LIMIT ?",
                params,
            )
            return [dict(row) for row in rows]

        return self._read(work)

    def count_runs(self, job_id: str, *, status: Optional[str] = None) -> int:
        def work(conn: sqlite3.Connection) -> int:
            if status is None:
                return int(
                    conn.execute(
                        "SELECT COUNT(*) FROM runs WHERE job_id = ?", (job_id,)
                    ).fetchone()[0]
                )
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM runs WHERE job_id = ? AND status = ?",
                    (job_id, status),
                ).fetchone()[0]
            )

        return self._read(work)

    def last_run(self, job_id: str) -> Optional[dict[str, Any]]:
        runs = self.list_runs(job_id=job_id, limit=1)
        return runs[0] if runs else None

    def running_since(self, job_id: str) -> Optional[str]:
        row = self._read(
            lambda conn: conn.execute(
                "SELECT started_at FROM runs WHERE job_id = ? AND status = 'running' "
                "ORDER BY started_at LIMIT 1",
                (job_id,),
            ).fetchone()
        )
        return row["started_at"] if row else None

    def running_runs(self, *, older_than_sec: Optional[int] = None, now: Optional[str] = None) -> list[dict[str, Any]]:
        """현재 running인 실행들. older_than_sec을 주면 그보다 오래된 것만."""
        stamp = parse_ts(now) if now else utcnow()
        threshold = None
        if older_than_sec is not None:
            threshold = iso(stamp - timedelta(seconds=older_than_sec))

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            if threshold is None:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = 'running' ORDER BY started_at"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = 'running' AND started_at <= ? "
                    "ORDER BY started_at",
                    (threshold,),
                ).fetchall()
            return [dict(row) for row in rows]

        return self._read(work)

    def reclaim_orphan_runs(
        self,
        *,
        now: Optional[str] = None,
        max_age_sec: int = 6 * 3600,
        job_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Close `running` rows whose process is gone (`error`, orphaned).

        A SIGKILL, power loss or reboot left a run `running` forever: the
        failure count never rose and no outbox alert was written. These rows
        are now closed as errors, count as consecutive failures, and enqueue a
        ``run.failed`` event so the usual alert path sees them.
        """
        if max_age_sec <= 0:
            raise ConfigError("max_age_sec는 0보다 커야 합니다")
        stamp = now or iso(utcnow())
        cutoff_dt = parse_ts(stamp)
        assert cutoff_dt is not None
        cutoff = iso(cutoff_dt - timedelta(seconds=max_age_sec))

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            if job_id is None:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = 'running' AND started_at <= ? "
                    "ORDER BY run_id",
                    (cutoff,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = 'running' AND started_at <= ? "
                    "AND job_id = ? ORDER BY run_id",
                    (cutoff, job_id),
                ).fetchall()
            reclaimed: list[dict[str, Any]] = []
            local_host = socket.gethostname()
            for row in rows:
                row_host = row["host"] if "host" in row.keys() else None
                row_pid = row["pid"] if "pid" in row.keys() else None
                if (
                    row_pid is not None
                    and int(row_pid) > 0
                    and (not row_host or row_host == local_host)
                    and _is_pid_alive(int(row_pid))
                ):
                    continue
                message = (
                    f"orphaned: running 상태로 {max_age_sec}초 이상 남아 있어 회수함 "
                    "(프로세스 중단으로 추정)"
                )
                conn.execute(
                    "UPDATE runs SET status = 'error', finished_at = ?, error = ?, "
                    "summary = COALESCE(summary, '') || ' · orphaned' WHERE run_id = ?",
                    (stamp, message, row["run_id"]),
                )
                conn.execute(
                    "UPDATE jobs SET consecutive_failures = consecutive_failures + 1, "
                    "updated_at = ? WHERE job_id = ?",
                    (stamp, row["job_id"]),
                )
                reclaimed.append(dict(row))
            return reclaimed

        reclaimed = self._write(work)
        for row in reclaimed:
            bucket = str(row["started_at"])[:13]
            self.enqueue_outbox(
                "run.failed",
                {
                    "event": "run.failed",
                    "job_id": row["job_id"],
                    "run_id": row["run_id"],
                    "status": "error",
                    "orphaned": True,
                    "error": "orphaned: process died while running",
                    "started_at": row["started_at"],
                    "host": row.get("host"),
                },
                dedupe_key=f"run.failed:{row['job_id']}:{bucket}",
                now=stamp,
            )
        return reclaimed

    # --------------------------------------------------------- migration plans
    def upsert_plan(
        self,
        name: str,
        *,
        before_json: str,
        before_sha256: str,
        source_label: Optional[str] = None,
        status: str = "applied",
        cutover_at: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[str] = None,
    ) -> int:
        name = (name or "").strip()
        if not name:
            raise ConfigError("plan 이름이 비었습니다")
        if status not in PLAN_STATUSES:
            raise ConfigError(f"plan status는 {PLAN_STATUSES} 중 하나여야 합니다")
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            conn.execute(
                """INSERT INTO migration_plans (
                     name, source_label, before_json, before_sha256, status,
                     cutover_at, created_at, applied_at, notes
                   ) VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET
                     source_label = excluded.source_label,
                     before_json  = excluded.before_json,
                     before_sha256 = excluded.before_sha256,
                     status = CASE
                       WHEN migration_plans.status = 'verified' AND excluded.status = 'applied'
                       THEN 'verified' ELSE excluded.status END,
                     cutover_at = COALESCE(excluded.cutover_at, migration_plans.cutover_at),
                     applied_at = COALESCE(migration_plans.applied_at, excluded.applied_at),
                     notes = COALESCE(excluded.notes, migration_plans.notes)""",
                (
                    name,
                    source_label,
                    before_json,
                    before_sha256,
                    status,
                    cutover_at,
                    stamp,
                    stamp if status in ("applied", "verified") else None,
                    notes,
                ),
            )
            row = conn.execute(
                "SELECT plan_id FROM migration_plans WHERE name = ?", (name,)
            ).fetchone()
            return int(row["plan_id"])

        return self._write(work)

    def get_plan(self, name: str) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute(
                    "SELECT * FROM migration_plans WHERE name = ?", (name,)
                ).fetchone()
            )
        )

    def latest_plan(self) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute(
                    "SELECT * FROM migration_plans ORDER BY created_at DESC, plan_id DESC LIMIT 1"
                ).fetchone()
            )
        )

    def list_plans(self, *, limit: int = 20) -> list[dict[str, Any]]:
        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM migration_plans ORDER BY created_at DESC, plan_id DESC LIMIT ?",
                (int(limit),),
            )
            return [dict(row) for row in rows]

        return self._read(work)

    def set_plan_status(
        self,
        name: str,
        status: str,
        *,
        cutover_at: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        if status not in PLAN_STATUSES:
            raise ConfigError(f"plan status는 {PLAN_STATUSES} 중 하나여야 합니다")
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE migration_plans SET status = ?, "
                "cutover_at = COALESCE(?, cutover_at), "
                "notes = COALESCE(?, notes), "
                "applied_at = COALESCE(applied_at, ?) WHERE name = ?",
                (status, cutover_at, notes, stamp, name),
            ).rowcount

        if not self._write(work):
            raise NotFoundError(f"이관 플랜이 없습니다: {name}")
        plan = self.get_plan(name)
        assert plan is not None
        return plan

    def sync_items(self, plan_id: int, legacy_jobs: Iterable[dict[str, Any]], *,
                   now: Optional[str] = None) -> int:
        """before.json의 job 목록을 플랜 항목으로 반영(기존 매핑·확인은 보존)."""
        stamp = now or iso(utcnow())
        items = list(legacy_jobs)

        def work(conn: sqlite3.Connection) -> int:
            for legacy in items:
                enabled = legacy.get("enabled", True)
                conn.execute(
                    """INSERT INTO migration_items (
                         plan_id, legacy_id, legacy_name, legacy_enabled,
                         legacy_last_success_at, updated_at
                       ) VALUES (?,?,?,?,?,?)
                       ON CONFLICT(plan_id, legacy_id) DO UPDATE SET
                         legacy_name = excluded.legacy_name,
                         legacy_enabled = excluded.legacy_enabled,
                         legacy_last_success_at = excluded.legacy_last_success_at,
                         updated_at = excluded.updated_at""",
                    (
                        plan_id,
                        legacy["id"],
                        legacy.get("name"),
                        1 if enabled else 0,
                        legacy.get("last_success_at"),
                        stamp,
                    ),
                )
            return len(items)

        return self._write(work)

    def get_items(self, plan_id: int) -> list[dict[str, Any]]:
        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM migration_items WHERE plan_id = ? ORDER BY legacy_id",
                (plan_id,),
            )
            return [dict(row) for row in rows]

        return self._read(work)

    def get_item(self, plan_id: int, legacy_id: str) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute(
                    "SELECT * FROM migration_items WHERE plan_id = ? AND legacy_id = ?",
                    (plan_id, legacy_id),
                ).fetchone()
            )
        )

    def set_item(
        self, plan_id: int, legacy_id: str, *, now: Optional[str] = None, **fields: Any
    ) -> dict[str, Any]:
        unknown = set(fields) - set(ITEM_UPDATE_FIELDS)
        if unknown:
            raise ConfigError(f"수정할 수 없는 item 필드: {', '.join(sorted(unknown))}")
        if "new_job_id" in fields and fields["new_job_id"]:
            if self.get_job(str(fields["new_job_id"])) is None:
                raise NotFoundError(f"등록되지 않은 job입니다: {fields['new_job_id']}")
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> None:
            exists = conn.execute(
                "SELECT 1 FROM migration_items WHERE plan_id = ? AND legacy_id = ?",
                (plan_id, legacy_id),
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO migration_items (plan_id, legacy_id, updated_at) VALUES (?,?,?)",
                    (plan_id, legacy_id, stamp),
                )
            if fields:
                assignments = ", ".join(f"{name} = ?" for name in fields)
                params = list(fields.values()) + [stamp, plan_id, legacy_id]
                conn.execute(
                    f"UPDATE migration_items SET {assignments}, updated_at = ? "
                    "WHERE plan_id = ? AND legacy_id = ?",
                    params,
                )

        self._write(work)
        item = self.get_item(plan_id, legacy_id)
        assert item is not None
        return item

    # ------------------------------------------------------------------ outbox
    def enqueue_outbox(
        self,
        topic: str,
        payload: dict[str, Any] | str,
        *,
        dedupe_key: Optional[str] = None,
        now: Optional[str] = None,
        next_attempt_at: Optional[str] = None,
    ) -> Optional[int]:
        """아웃박스 적재. dedupe_key가 이미 있으면 None(중복 무시)."""
        stamp = now or iso(utcnow())
        body = payload if isinstance(payload, str) else json.dumps(
            payload, ensure_ascii=False, sort_keys=True
        )

        def work(conn: sqlite3.Connection) -> int:
            cursor = conn.execute(
                "INSERT INTO outbox (created_at, topic, dedupe_key, payload, next_attempt_at) "
                "VALUES (?,?,?,?,?)",
                (stamp, topic, dedupe_key, body, next_attempt_at or stamp),
            )
            return int(cursor.lastrowid)

        try:
            return self._write(work)
        except sqlite3.IntegrityError as exc:
            if "dedupe_key" in str(exc):
                return None
            raise

    def reclaim_stuck(self, *, now: str, claim_ttl_sec: int) -> int:
        """발송 중(sending)에 죽은 항목을 failed로 회수한다."""
        cutoff = parse_ts(now)
        assert cutoff is not None
        threshold = iso(cutoff - timedelta(seconds=claim_ttl_sec))

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE outbox SET status = 'failed', last_error = "
                "'claim expired (프로세스 중단으로 추정)' "
                "WHERE status = 'sending' AND (claimed_at IS NULL OR claimed_at <= ?)",
                (threshold,),
            ).rowcount

        return self._write(work)

    def claim_outbox(
        self, *, limit: int = 20, now: Optional[str] = None, claim_ttl_sec: int = 300
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ConfigError("limit은 1 이상이어야 합니다")
        stamp = now or iso(utcnow())
        self.reclaim_stuck(now=stamp, claim_ttl_sec=claim_ttl_sec)

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id FROM outbox WHERE status IN ('pending','failed') "
                "AND next_attempt_at <= ? ORDER BY next_attempt_at, id LIMIT ?",
                (stamp, int(limit)),
            ).fetchall()
            ids = [int(row["id"]) for row in rows]
            claimed: list[dict[str, Any]] = []
            for outbox_id in ids:
                conn.execute(
                    "UPDATE outbox SET status = 'sending', attempts = attempts + 1, "
                    "claimed_at = ?, last_attempt_at = ? WHERE id = ?",
                    (stamp, stamp, outbox_id),
                )
                row = conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
                claimed.append(dict(row))
            return claimed

        return self._write(work)

    def complete_outbox(
        self, outbox_id: int, *, http_status: Optional[int] = None, now: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Mark a claimed item sent. Returns the row, or a pass-through row when
        the claim was already reclaimed by another worker (late result)."""
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> int:
            # Compare-and-set on the claimed state: a worker that lost its claim
            # (claim TTL expiry, another worker re-sent) must not overwrite the
            # newer state with `sent`. `claimed_at` is the token claim_outbox
            # writes; a row without it was never handed to a sender.
            return conn.execute(
                "UPDATE outbox SET status = 'sent', sent_at = ?, http_status = ?, "
                "last_error = NULL, claimed_at = NULL "
                "WHERE id = ? AND status = 'sending' AND claimed_at IS NOT NULL",
                (stamp, http_status, outbox_id),
            ).rowcount

        changed = self._write(work)
        row = self.get_outbox(outbox_id)
        if row is None:
            raise NotFoundError(f"아웃박스 항목이 없습니다: id={outbox_id}")
        if not changed:
            row = dict(row)
            row["late_result"] = True
        return row

    def fail_outbox(
        self,
        outbox_id: int,
        *,
        error: str,
        now: Optional[str] = None,
        max_attempts: int = 8,
        base_backoff_sec: int = 30,
        max_backoff_sec: int = 3600,
        http_status: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        stamp_dt = parse_ts(now)
        assert stamp_dt is not None
        stamp = iso(stamp_dt)

        def work(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"아웃박스 항목이 없습니다: id={outbox_id}")
            if row["status"] == "sent":
                # A late failure for an already-sent item must not put it back
                # in the retry queue (and send it twice).
                return
            attempts = int(row["attempts"])
            if attempts >= max_attempts:
                conn.execute(
                    "UPDATE outbox SET status = 'dead', last_error = ?, claimed_at = NULL, "
                    "http_status = ? WHERE id = ?",
                    (error, http_status, outbox_id),
                )
                return
            delay = min(base_backoff_sec * (2 ** max(0, attempts - 1)), max_backoff_sec)
            next_at = iso(stamp_dt + timedelta(seconds=delay))
            conn.execute(
                "UPDATE outbox SET status = 'failed', last_error = ?, next_attempt_at = ?, "
                "claimed_at = NULL, http_status = ? WHERE id = ?",
                (error, next_at, http_status, outbox_id),
            )

        self._write(work)
        return self.get_outbox(outbox_id)

    def get_outbox(self, outbox_id: int) -> Optional[dict[str, Any]]:
        return self._read(
            lambda conn: self._row(
                conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()
            )
        )

    def list_outbox(
        self, *, status: Optional[str] = None, limit: int = 50, topic: Optional[str] = None
    ) -> list[dict[str, Any]]:
        if status is not None and status not in OUTBOX_STATUSES:
            raise ConfigError(f"outbox status는 {OUTBOX_STATUSES} 중 하나여야 합니다")

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            clauses: list[str] = []
            params: list[Any] = []
            if status:
                clauses.append("status = ?")
                params.append(status)
            if topic:
                clauses.append("topic = ?")
                params.append(topic)
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(int(limit))
            rows = conn.execute(
                f"SELECT * FROM outbox{where} ORDER BY id DESC LIMIT ?", params
            )
            return [dict(row) for row in rows]

        return self._read(work)

    def list_due_outbox(
        self, *, now: Optional[str] = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Due pending/failed items in send order, filtered in SQL.

        `list_outbox` returns newest-first with a hard limit, so a queue over
        that limit hid its oldest (most urgent) items from dry-run.
        """
        if limit <= 0:
            raise ConfigError("limit은 1 이상이어야 합니다")
        stamp = now or iso(utcnow())

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT * FROM outbox WHERE status IN ('pending','failed') "
                "AND next_attempt_at <= ? ORDER BY next_attempt_at, id LIMIT ?",
                (stamp, int(limit)),
            ).fetchall()
            return [dict(row) for row in rows]

        return self._read(work)

    def count_outbox(self) -> dict[str, int]:
        counts = {status: 0 for status in OUTBOX_STATUSES}
        pending_row = self._read(
            lambda conn: conn.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"
            ).fetchall()
        )
        for row in pending_row:
            counts[str(row["status"])] = int(row["n"])
        counts["total"] = sum(counts[s] for s in OUTBOX_STATUSES)
        return counts

    def pending_outbox_age(self, *, now: Optional[str] = None) -> Optional[float]:
        """가장 오래된 pending/failed 항목의 나이(초)."""
        stamp = parse_ts(now) or utcnow()
        row = self._read(
            lambda conn: conn.execute(
                "SELECT MIN(created_at) AS oldest FROM outbox "
                "WHERE status IN ('pending','failed')"
            ).fetchone()
        )
        if not row or not row["oldest"]:
            return None
        oldest = parse_ts(row["oldest"])
        if oldest is None:
            return None
        return max(0.0, (stamp - oldest).total_seconds())
