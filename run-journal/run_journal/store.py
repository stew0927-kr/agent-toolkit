"""SQLite storage: connections, PRAGMAs, schema, atomic transactions, events.

Rules this module owns (PLAN §4, §5, §6.6, §10):

* every write is one ``BEGIN IMMEDIATE`` transaction;
* the current generation of a step is only ever read through
  ``v_current_steps`` (never a bare ``SELECT ... FROM steps``);
* a state change and its hash-chained event commit together;
* CAS conditions (state, generation, lease, intent, deadline, digest) are
  passed to :meth:`Store.cas_step` and land in a *single* UPDATE, so a caller
  cannot forget one (audit §6 recommendation 6).
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from .anchor import Anchor
from .canonical import canonical_json
from .clock import Clock, RealClock
from .errors import (EXIT_INTEGRITY, IntegrityFailure, StoreBusy, StoreError,
                     UsageError, fail)
from .hashchain import GENESIS, ChainReport, event_hash, verify_events
from .models import TERMINAL_STEP_STATES

SCHEMA_VERSION = 1

META_KEYS = ("schema_version", "db_id", "created_at", "chain_head", "chain_len",
             "clock_last_wall")

DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS runs (
  run_id        TEXT PRIMARY KEY,
  title         TEXT,
  state         TEXT NOT NULL
                CHECK (state IN ('ACTIVE','PAUSED_FOR_APPROVAL','COMPLETED',
                                 'PARTIAL','FAILED','CANCELED','INCOMPLETE')),
  plan_steps    TEXT,
  meta_json     TEXT,
  created_by    TEXT,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL,
  closed_at     REAL
)""",
    """CREATE INDEX IF NOT EXISTS ix_runs_state_updated ON runs(state, updated_at)""",
    """CREATE TABLE IF NOT EXISTS steps (
  run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
  step_id              TEXT NOT NULL,
  generation           INTEGER NOT NULL CHECK (generation >= 1),
  state                TEXT NOT NULL
                       CHECK (state IN ('PENDING','RUNNING','WAITING_APPROVAL','COMPLETED',
                                        'FAILED','TIMED_OUT','CANCELED','DEAD_LETTER')),
  idempotency_key      TEXT NOT NULL,
  key_changed_at       REAL,
  attempt              INTEGER NOT NULL CHECK (attempt >= 1),
  max_attempts         INTEGER NOT NULL DEFAULT 2,
  pure                 INTEGER NOT NULL DEFAULT 0 CHECK (pure IN (0,1)),
  intent_free          INTEGER NOT NULL DEFAULT 0 CHECK (intent_free IN (0,1)),
  owner                TEXT,
  lease_token          TEXT,
  lease_ttl            REAL,
  lease_expires_at     REAL,
  max_step             REAL,
  hard_deadline        REAL,
  last_heartbeat_at    REAL,
  heartbeat_count      INTEGER NOT NULL DEFAULT 0,
  may_have_run         INTEGER NOT NULL DEFAULT 0 CHECK (may_have_run IN (0,1)),
  approval_state       TEXT NOT NULL DEFAULT 'NONE'
                       CHECK (approval_state IN ('NONE','PENDING','APPROVED','DENIED','EXPIRED')),
  approval_on_expire   TEXT NOT NULL DEFAULT 'escalate'
                       CHECK (approval_on_expire IN ('escalate','deny')),
  approval_reason      TEXT,
  approval_digest      TEXT,
  approval_requested_at REAL,
  approval_deadline    REAL,
  approval_decided_at  REAL,
  approval_actor       TEXT,
  approval_note        TEXT,
  planned              INTEGER NOT NULL DEFAULT 0 CHECK (planned IN (0,1)),
  started_at           REAL,
  finished_at          REAL,
  result_json          TEXT,
  result_hash          TEXT,
  result_ref           TEXT,
  error_code           TEXT,
  error_kind           TEXT CHECK (error_kind IS NULL OR error_kind IN
                       ('work','timeout','approval','orphan','policy','retry_exhausted')),
  error_text           TEXT,
  last_event_seq       INTEGER,
  last_event_hash      TEXT,
  created_at           REAL NOT NULL,
  updated_at           REAL NOT NULL,
  PRIMARY KEY (run_id, step_id, generation)
)""",
    """CREATE INDEX IF NOT EXISTS ix_steps_state_lease ON steps(state, lease_expires_at)""",
    """CREATE INDEX IF NOT EXISTS ix_steps_state_approval ON steps(state, approval_deadline)""",
    """CREATE INDEX IF NOT EXISTS ix_steps_run ON steps(run_id, step_id, generation DESC)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_steps_completed_key
  ON steps(run_id, step_id, idempotency_key) WHERE state='COMPLETED'""",
    """CREATE VIEW IF NOT EXISTS v_current_steps AS
SELECT s.* FROM steps s
WHERE s.generation = (SELECT MAX(s2.generation) FROM steps s2
                      WHERE s2.run_id = s.run_id AND s2.step_id = s.step_id)""",
    """CREATE TABLE IF NOT EXISTS intents (
  idempotency_key TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL,
  step_id         TEXT NOT NULL,
  generation      INTEGER NOT NULL,
  external_key    TEXT NOT NULL,
  payload_digest  TEXT,
  state           TEXT NOT NULL CHECK (state IN ('INTENT','CONFIRMED','VOID')),
  revision        INTEGER NOT NULL DEFAULT 1,
  created_at      REAL NOT NULL,
  updated_at      REAL NOT NULL,
  confirmed_at    REAL,
  result_ref      TEXT,
  resolved_at     REAL,
  resolved_by     TEXT,
  note            TEXT
)""",
    """CREATE INDEX IF NOT EXISTS ix_intents_state ON intents(state)""",
    """CREATE INDEX IF NOT EXISTS ix_intents_step ON intents(run_id, step_id, generation)""",
    """CREATE TABLE IF NOT EXISTS events (
  seq         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          REAL NOT NULL,
  run_id      TEXT,
  step_id     TEXT,
  generation  INTEGER,
  kind        TEXT NOT NULL,
  from_state  TEXT,
  to_state    TEXT,
  actor       TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}',
  prev_hash   TEXT NOT NULL,
  hash        TEXT NOT NULL
)""",
    """CREATE INDEX IF NOT EXISTS ix_events_run_seq  ON events(run_id, seq)""",
    """CREATE INDEX IF NOT EXISTS ix_events_step_seq ON events(run_id, step_id, seq)""",
)

_BUSY_MARKERS = ("database is locked", "database table is locked", "locked",
                 "busy", "cannot start a transaction within a transaction")


def default_db_path() -> Path:
    """XDG on POSIX, %LOCALAPPDATA% on Windows, Application Support on macOS."""
    import sys

    override = os.environ.get("RUN_JOURNAL_DB")
    if override:
        return Path(override)
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "run-journal" / "journal.db"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "run-journal" / "journal.db"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "run-journal" / "journal.db"


def _is_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and any(m in text for m in _BUSY_MARKERS)


class Store:
    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 5000,
                 synchronous: str = "FULL", clock: Clock | None = None,
                 anchor_path: str | Path | None = None,
                 anchor_enabled: bool = True,
                 anchor_every_write: bool = False,
                 retries: int = 5) -> None:
        text = str(path)
        if text == ":memory:" or text.startswith("file::memory:"):
            raise UsageError(":memory: DB는 지원하지 않는다 — WAL이 조용히 무시된다",
                             code="RJ-E104")
        self.path = Path(path)
        self.busy_timeout_ms = max(100, min(60000, int(busy_timeout_ms)))
        self.synchronous = synchronous.upper()
        if self.synchronous not in ("FULL", "NORMAL"):
            raise UsageError("--synchronous 는 full 또는 normal", code="RJ-E106")
        self.clock = clock or RealClock()
        self.anchor_enabled = bool(anchor_enabled)
        self.anchor_every_write = bool(anchor_every_write)
        self.retries = max(1, int(retries))
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self.anchor: Anchor | None = None
        if self.anchor_enabled:
            anchor_file = Path(anchor_path) if anchor_path else Path(str(self.path) + ".anchor")
            self.anchor = Anchor(anchor_file)
        self.anchor_errors: list[str] = []

    # ------------------------------------------------------------------
    # connections
    # ------------------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.path), timeout=self.busy_timeout_ms / 1000.0,
                                   isolation_level=None)
        except sqlite3.Error as exc:  # pragma: no cover - hard to trigger
            raise fail("RJ-E202", f"DB를 열 수 없다: {exc}") from None
        conn.row_factory = sqlite3.Row
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if mode is not None and str(mode[0]).lower() != "wal":
                # not fatal for a read-only FS, but worth knowing
                pass
            conn.execute("PRAGMA synchronous=%s" % ("FULL" if self.synchronous == "FULL"
                                                    else "NORMAL"))
            conn.execute("PRAGMA busy_timeout=%d" % self.busy_timeout_ms)
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA wal_autocheckpoint=1000")
        except sqlite3.Error as exc:
            raise fail("RJ-E202", f"PRAGMA 설정 실패: {exc}") from None
        with self._lock:
            self._connections.append(conn)
        return conn

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open()
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
            self._local.conn = None

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._connections)
            self._connections.clear()
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local.conn = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close_all()

    # ------------------------------------------------------------------
    # transactions
    # ------------------------------------------------------------------
    def run_tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run ``fn`` inside one ``BEGIN IMMEDIATE``; retry only on lock errors."""
        last: BaseException | None = None
        for attempt in range(self.retries):
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                last = exc
                if _is_busy(exc) and attempt < self.retries - 1:
                    self._backoff(attempt)
                    continue
                raise fail("RJ-E201", f"DB 잠김: {exc}") from None
            except sqlite3.Error as exc:
                raise fail("RJ-E202", f"BEGIN 실패: {exc}") from None
            try:
                result = fn(conn)
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            try:
                conn.execute("COMMIT")
                return result
            except sqlite3.OperationalError as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                last = exc
                if _is_busy(exc) and attempt < self.retries - 1:
                    self._backoff(attempt)
                    continue
                raise fail("RJ-E201", f"COMMIT 잠김: {exc}") from None
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise fail("RJ-E202", f"COMMIT 실패: {exc}") from None
        raise fail("RJ-E201", f"DB 잠김 재시도 소진: {last}")

    def _backoff(self, attempt: int) -> None:
        jitter = random.Random(attempt).random() * 0.2
        self.clock.sleep(0.05 + 0.05 * attempt + jitter)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Simple read/write context; prefer :meth:`run_tx` for retries."""
        conn = self.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    # ------------------------------------------------------------------
    # schema
    # ------------------------------------------------------------------
    def ensure_parent(self) -> None:
        parent = self.path.parent
        if not parent.exists():
            try:
                parent.mkdir(parents=True, exist_ok=True)
                if os.name == "posix":
                    os.chmod(parent, 0o700)
            except OSError as exc:
                raise fail("RJ-E105", f"디렉터리 생성 실패: {exc}") from None

    def _secure_file(self) -> None:
        if os.name == "posix" and self.path.exists():
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def user_version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row else 0

    def init_schema(self) -> tuple[bool, int, int]:
        """Create schema if needed.  Returns (created, schema_version, chain_len)."""
        self.ensure_parent()
        if not self.path.exists():
            try:
                self.path.touch(mode=0o600, exist_ok=True)
            except OSError as exc:
                raise fail("RJ-E105", f"DB 파일 생성 실패: {exc}") from None
        conn = self.connect()
        self._secure_file()
        version = self.user_version(conn)
        if version not in (0, SCHEMA_VERSION):
            raise fail("RJ-E204", f"user_version={version} 는 지원하지 않는다(기대 1)")
        created = version == 0

        def body(c: sqlite3.Connection) -> int:
            v = self.user_version(c)
            if v == SCHEMA_VERSION:
                return 0
            if v != 0:
                raise fail("RJ-E204", f"user_version={v}")
            for statement in DDL_STATEMENTS:
                c.execute(statement)
            c.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
            now = self.clock.wall()
            db_id = uuid.uuid4().hex
            initial = {
                "schema_version": str(SCHEMA_VERSION),
                "db_id": db_id,
                "created_at": repr(now),
                "chain_head": GENESIS,
                "chain_len": "0",
                "clock_last_wall": repr(now),
            }
            for key, value in initial.items():
                c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, value))
            return 1

        made = self.run_tx(body)
        info = self.meta()
        if self.anchor is not None:
            self.anchor.db_id = info.get("db_id")
            if self.anchor.read() is None:
                try:
                    self.anchor.write(seq=0, hash_hex=GENESIS, at=self.clock.wall())
                except OSError:
                    self.anchor_errors.append("W014")
        return bool(made or created), SCHEMA_VERSION, int(info.get("chain_len", 0))

    # ------------------------------------------------------------------
    # meta
    # ------------------------------------------------------------------
    def meta(self, conn: sqlite3.Connection | None = None) -> dict[str, str]:
        conn = conn or self.connect()
        try:
            rows = conn.execute("SELECT key, value FROM meta").fetchall()
        except sqlite3.Error:
            return {}
        return {row["key"]: row["value"] for row in rows}

    def meta_get(self, conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))

    def db_id(self) -> str:
        info = self.meta()
        if self.anchor is not None and not self.anchor.db_id:
            self.anchor.db_id = info.get("db_id")
        return info.get("db_id", "")

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def current_step(self, conn: sqlite3.Connection, run_id: str,
                     step_id: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM v_current_steps WHERE run_id=? AND step_id=?",
            (run_id, step_id)).fetchone()

    def current_steps(self, conn: sqlite3.Connection, run_id: str) -> list[sqlite3.Row]:
        return conn.execute(
            "SELECT * FROM v_current_steps WHERE run_id=? ORDER BY step_id",
            (run_id,)).fetchall()

    def all_generations(self, conn: sqlite3.Connection, run_id: str,
                        step_id: str) -> list[sqlite3.Row]:
        return conn.execute(
            "SELECT * FROM steps WHERE run_id=? AND step_id=? ORDER BY generation ASC",
            (run_id, step_id)).fetchall()

    def all_generations_for_run(self, conn: sqlite3.Connection, run_id: str) -> list[sqlite3.Row]:
        return conn.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY step_id, generation",
            (run_id,)).fetchall()

    def get_run(self, conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()

    def get_intent(self, conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM intents WHERE idempotency_key=?", (key,)).fetchone()

    def get_generation(self, conn: sqlite3.Connection, run_id: str, step_id: str,
                       generation: int) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM steps WHERE run_id=? AND step_id=? AND generation=?",
            (run_id, step_id, int(generation))).fetchone()

    def chain_head(self, conn: sqlite3.Connection) -> tuple[str, int]:
        head = self.meta_get(conn, "chain_head", GENESIS) or GENESIS
        try:
            length = int(self.meta_get(conn, "chain_len", "0") or "0")
        except ValueError:
            length = 0
        return head, length

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------
    def append_event(self, conn: sqlite3.Connection, *, ts: float,
                     run_id: str | None = None, step_id: str | None = None,
                     generation: int | None = None, kind: str = "note",
                     from_state: str | None = None, to_state: str | None = None,
                     actor: str | None = None, detail: Mapping[str, Any] | None = None,
                     ) -> tuple[int, str]:
        detail_json = canonical_json(dict(detail or {}))
        head, length = self.chain_head(conn)
        seq = length + 1
        row = conn.execute("SELECT COALESCE(MAX(seq),0) AS m FROM events").fetchone()
        if row is not None and int(row["m"]) + 1 > seq:
            seq = int(row["m"]) + 1
        digest = event_hash(seq=seq, ts=ts, run_id=run_id, step_id=step_id,
                            generation=generation, kind=kind, from_state=from_state,
                            to_state=to_state, actor=actor, detail_json=detail_json,
                            prev_hash=head)
        conn.execute(
            "INSERT INTO events(seq, ts, run_id, step_id, generation, kind, from_state,"
            " to_state, actor, detail_json, prev_hash, hash)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (seq, float(ts), run_id, step_id, generation, kind, from_state, to_state,
             actor, detail_json, head, digest))
        self.meta_set(conn, "chain_head", digest)
        self.meta_set(conn, "chain_len", str(seq))
        if step_id is not None and generation is not None and run_id is not None:
            conn.execute(
                "UPDATE steps SET last_event_seq=?, last_event_hash=?"
                " WHERE run_id=? AND step_id=? AND generation=?",
                (seq, digest, run_id, step_id, generation))
        return seq, digest

    def cas_step(self, conn: sqlite3.Connection, *, run_id: str, step_id: str,
                 generation: int, expect_state: str, expect_token: str | None = None,
                 require_lease_expired: bool = False,
                 require_lease_alive: bool = False,
                 require_intent_state: str | None = None,
                 forbid_intent_states: Sequence[str] | None = None,
                 require_deadline_after: float | None = None,
                 require_deadline_before: float | None = None,
                 require_digest: str | None = None,
                 now: float | None = None,
                 sets: Mapping[str, Any] | None = None) -> int:
        if not sets:
            raise ValueError("cas_step requires a non-empty 'sets'")  # pragma: no cover
        params: dict[str, Any] = {}
        assignments = []
        for key, value in sets.items():
            params[key] = value
            assignments.append(f"{key}=:{key}")
        where = ["run_id=:ws_run_id", "step_id=:ws_step_id",
                 "generation=:ws_generation", "state=:ws_state"]
        params.update({"ws_run_id": run_id, "ws_step_id": step_id,
                       "ws_generation": generation, "ws_state": expect_state})
        if expect_token is not None:
            where.append("lease_token=:ws_token")
            params["ws_token"] = expect_token
        if require_lease_expired:
            where.append("lease_expires_at <= :ws_now")
            params["ws_now"] = float(now if now is not None else self.clock.wall())
        if require_lease_alive:
            where.append("lease_expires_at > :ws_now")
            params["ws_now"] = float(now if now is not None else self.clock.wall())
        if require_intent_state is not None:
            where.append(
                "EXISTS (SELECT 1 FROM intents i WHERE i.idempotency_key=steps.idempotency_key"
                " AND i.state=:ws_intent_state)")
            params["ws_intent_state"] = require_intent_state
        if forbid_intent_states:
            quoted = ",".join("'%s'" % s.replace("'", "") for s in forbid_intent_states)
            where.append(
                "NOT EXISTS (SELECT 1 FROM intents i WHERE"
                " i.idempotency_key=steps.idempotency_key AND i.state IN (%s))" % quoted)
        if require_deadline_after is not None:
            where.append("approval_deadline > :ws_deadline_after")
            params["ws_deadline_after"] = float(require_deadline_after)
        if require_deadline_before is not None:
            where.append("approval_deadline <= :ws_deadline_before")
            params["ws_deadline_before"] = float(require_deadline_before)
        if require_digest is not None:
            where.append("approval_digest IS :ws_digest")
            params["ws_digest"] = require_digest
        sql = ("UPDATE steps SET " + ", ".join(assignments) + " WHERE " + " AND ".join(where))
        cursor = conn.execute(sql, params)
        return int(cursor.rowcount or 0)

    def insert_generation(self, conn: sqlite3.Connection, *, prev: Mapping[str, Any],
                          key: str | None = None, state: str = "PENDING",
                          attempt_delta: int = 1, max_attempts: int | None = None,
                          now: float, reset_approval: bool = False,
                          result_ref: str | None = None,
                          result_json: str | None = None,
                          result_hash: str | None = None,
                          error_code: str | None = None,
                          error_kind: str | None = None,
                          started: bool = False) -> bool:
        """Create generation n+1 — only if ``prev`` is still the current, terminal row.

        PLAN §5.4/§8.3: an approval is bound to the body (digest) the human saw,
        so a generation whose ``idempotency_key`` changes starts unapproved
        (``approval_state='NONE'``) and records ``key_changed_at``.  Passing
        ``reset_approval`` clears the approval even for the same key.  The
        ``WHERE`` clause also refuses a non-terminal predecessor, which keeps
        invariant I3 (at most one live generation) at the storage boundary.
        """
        run_id = prev["run_id"]
        step_id = prev["step_id"]
        generation = int(prev["generation"]) + 1
        new_key = key if key is not None else prev["idempotency_key"]
        key_changed = new_key != prev["idempotency_key"]
        approval_state = ("NONE" if (reset_approval or key_changed)
                          else prev["approval_state"])
        approval_on_expire = prev["approval_on_expire"]
        terminal_list = ",".join("'%s'" % s for s in TERMINAL_STEP_STATES)
        sql = """
INSERT INTO steps (run_id, step_id, generation, state, idempotency_key, key_changed_at,
                   attempt, max_attempts, pure, intent_free, planned, approval_state,
                   approval_on_expire, created_at, updated_at, started_at, finished_at,
                   result_ref, result_json, result_hash, may_have_run,
                   error_code, error_kind, error_text)
SELECT :run_id, :step_id, s.generation + 1, :state, :key, :key_changed_at,
       s.attempt + :delta, COALESCE(:max_attempts, s.max_attempts), s.pure,
       s.intent_free, s.planned, :approval_state, :approval_on_expire,
       :now, :now, :started_at, :finished_at, :result_ref, :result_json,
       :result_hash, 0, :error_code, :error_kind, NULL
  FROM steps s
 WHERE s.run_id = :run_id AND s.step_id = :step_id AND s.generation = :prev_generation
   AND s.generation = (SELECT MAX(s2.generation) FROM steps s2
                       WHERE s2.run_id = :run_id AND s2.step_id = :step_id)
   AND s.state IN (""" + terminal_list + """)"""
        params = {
            "run_id": run_id, "step_id": step_id, "state": state, "key": new_key,
            "key_changed_at": float(now) if key_changed else None,
            "delta": int(attempt_delta),
            "max_attempts": int(max_attempts) if max_attempts is not None else None,
            "approval_state": approval_state, "approval_on_expire": approval_on_expire,
            "now": float(now),
            "started_at": float(now) if (started or state == "COMPLETED") else None,
            "finished_at": float(now) if state == "COMPLETED" else None,
            "result_ref": result_ref, "result_json": result_json,
            "result_hash": result_hash, "error_code": error_code,
            "error_kind": error_kind, "prev_generation": int(prev["generation"]),
        }
        try:
            cursor = conn.execute(sql, params)
        except sqlite3.IntegrityError:
            return False
        return bool(cursor.rowcount)

    def touch_clock(self, conn: sqlite3.Connection, now: float) -> list[str]:
        """Warn on clock jumps; always records the last wall clock (write path only)."""
        warnings: list[str] = []
        raw = self.meta_get(conn, "clock_last_wall")
        try:
            last = float(raw) if raw is not None else now
        except ValueError:
            last = now
        delta = now - last
        if delta < -5.0:
            warnings.append("W001")
        elif delta > 3600.0 * 24:
            warnings.append("W001")
        self.meta_set(conn, "clock_last_wall", repr(float(now)))
        return warnings

    def update_anchor(self, seq: int, hash_hex: str) -> bool:
        """Post-commit anchor write.  Never moves backwards (N-2)."""
        if self.anchor is None:
            return False
        if not self.anchor.db_id:
            self.anchor.db_id = self.db_id()
        try:
            written = self.anchor.write(seq=seq, hash_hex=hash_hex, at=self.clock.wall())
        except OSError:
            self.anchor_errors.append("W014")
            return False
        if not written:
            # 뒤로 가거나(백업 복원) 같은 길이에서 해시가 바뀐(체인 재작성) 거절이다.
            # 앵커는 유일한 외부 증거이므로, 조용히 지나가지 않고 경고로 드러낸다(W014).
            self.anchor_errors.append("W014")
            return False
        return True

    def anchor_update_applies(self, *, heartbeat: bool = False) -> bool:
        if self.anchor is None:
            return False
        if heartbeat and not self.anchor_every_write:
            return False   # N-2: do not fsync the anchor on every heartbeat
        return True

    def anchor_data(self) -> dict[str, Any] | None:
        return self.anchor.read() if self.anchor else None

    # ------------------------------------------------------------------
    # integrity
    # ------------------------------------------------------------------
    def verify_chain(self, conn: sqlite3.Connection | None = None) -> ChainReport:
        conn = conn or self.connect()
        head, length = self.chain_head(conn)
        anchor = self.anchor_data()
        sql = ("SELECT seq, ts, run_id, step_id, generation, kind, from_state, to_state,"
               " actor, detail_json, prev_hash, hash FROM events ORDER BY seq ASC")
        cursor = conn.execute(sql)
        report = verify_events(cursor, chain_head=head, chain_len=length, anchor=anchor)
        if self.anchor is None or (anchor is None and length > 0):
            report.warnings.append("W015")
        return report

    def step_chain_mismatch(self, conn: sqlite3.Connection) -> list[tuple[str, str]]:
        """Current generations whose last_event_hash is not their newest event."""
        problems: list[tuple[str, str]] = []
        rows = conn.execute("SELECT * FROM v_current_steps").fetchall()
        for row in rows:
            last = conn.execute(
                "SELECT seq, hash FROM events WHERE run_id=? AND step_id=? AND generation=?"
                " ORDER BY seq DESC LIMIT 1",
                (row["run_id"], row["step_id"], row["generation"])).fetchone()
            if last is None:
                continue
            if row["last_event_seq"] != last["seq"] or row["last_event_hash"] != last["hash"]:
                problems.append((f"{row['run_id']}/{row['step_id']}",
                                 f"last_event {row['last_event_seq']} != {last['seq']}"))
        return problems

    def integrity_check(self, conn: sqlite3.Connection | None = None) -> tuple[bool, str]:
        conn = conn or self.connect()
        row = conn.execute("PRAGMA integrity_check").fetchone()
        text = str(row[0]) if row else "unknown"
        return text.lower() == "ok", text

    def foreign_key_check(self, conn: sqlite3.Connection | None = None) -> tuple[bool, str]:
        conn = conn or self.connect()
        rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        if not rows:
            return True, "ok"
        return False, json.dumps([dict(r) for r in rows], ensure_ascii=False)

    def event_rows(self, conn: sqlite3.Connection, *, run_id: str | None = None,
                   step_id: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
        clauses = []
        params: list[Any] = []
        if run_id:
            clauses.append("run_id=?")
            params.append(run_id)
        if step_id:
            clauses.append("step_id=?")
            params.append(step_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = ("SELECT * FROM events" + where + " ORDER BY seq DESC LIMIT ?")
        params.append(int(limit))
        return conn.execute(sql, params).fetchall()
