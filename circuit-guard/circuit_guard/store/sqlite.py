"""SQLite 저장소 — WAL, BEGIN IMMEDIATE, 원자 claim, CAS, lease, 토큰 버킷."""

from __future__ import annotations

import os
import random
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..clock import Clock, RealClock
from ..errors import StoreBusy, StoreError
from ..window import SampleRetention, WindowSnapshot
from .base import BreakerRow, Event, Sample, Store

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS breaker (
  name                 TEXT PRIMARY KEY,
  state                TEXT NOT NULL DEFAULT 'closed'
                       CHECK (state IN ('closed','open','half_open','forced_open','disabled','metrics_only')),
  generation           INTEGER NOT NULL DEFAULT 0,
  trip_count           INTEGER NOT NULL DEFAULT 0,
  opened_at            REAL,
  open_until           REAL,
  probe_owner          TEXT,
  probe_expires_at     REAL,
  half_open_success    INTEGER NOT NULL DEFAULT 0,
  closed_at            REAL,
  reason               TEXT,
  last_outcome         TEXT,
  last_duration        REAL,
  last_wall            REAL NOT NULL,
  created_at           REAL NOT NULL,
  updated_at           REAL NOT NULL,
  total_calls          INTEGER NOT NULL DEFAULT 0,
  total_failures       INTEGER NOT NULL DEFAULT 0,
  total_slow           INTEGER NOT NULL DEFAULT 0,
  total_timeouts       INTEGER NOT NULL DEFAULT 0,
  total_rejected       INTEGER NOT NULL DEFAULT 0,
  total_ignored        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS window_sample (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  name     TEXT NOT NULL REFERENCES breaker(name) ON DELETE CASCADE,
  ts       REAL NOT NULL,
  duration REAL NOT NULL,
  outcome  TEXT NOT NULL CHECK (outcome IN ('success','failure','timeout')),
  slow     INTEGER NOT NULL DEFAULT 0 CHECK (slow IN (0,1)),
  attempt  INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ix_sample_name_id ON window_sample(name, id DESC);
CREATE INDEX IF NOT EXISTS ix_sample_name_ts ON window_sample(name, ts);

CREATE TABLE IF NOT EXISTS bulkhead_lease (
  name        TEXT NOT NULL,
  slot        INTEGER NOT NULL,
  owner       TEXT NOT NULL,
  acquired_at REAL NOT NULL,
  expires_at  REAL NOT NULL,
  PRIMARY KEY (name, slot)
);
CREATE INDEX IF NOT EXISTS ix_lease_expires ON bulkhead_lease(name, expires_at);

CREATE TABLE IF NOT EXISTS retry_budget (
  name       TEXT PRIMARY KEY,
  tokens     REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS event_log (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         REAL NOT NULL,
  name       TEXT,
  kind       TEXT NOT NULL,
  from_state TEXT,
  to_state   TEXT,
  detail     TEXT,
  code       TEXT
);
CREATE INDEX IF NOT EXISTS ix_event_name_id ON event_log(name, id DESC);
CREATE INDEX IF NOT EXISTS ix_event_ts ON event_log(ts);
"""

_BREAKER_COLUMNS = (
    "name", "state", "generation", "trip_count", "opened_at", "open_until",
    "probe_owner", "probe_expires_at", "half_open_success", "closed_at", "reason",
    "last_outcome", "last_duration", "last_wall", "created_at", "updated_at",
    "total_calls", "total_failures", "total_slow", "total_timeouts", "total_rejected",
    "total_ignored",
)


def _is_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _as_store_error(exc: sqlite3.Error) -> StoreError:
    """sqlite 예외를 호출자가 구분할 수 있는 하나의 타입으로 바꾼다.

    잠김은 `StoreBusy`(재시도 가치 있음), 그 밖의 손상(`disk image is
    malformed`, `no such table`)은 `StoreError`다. 어느 쪽이든 원 타입이
    `invoke` 밖으로 새면 호출은 이미 끝났는데 결과를 못 받는 상태가 된다.
    """
    if _is_busy(exc):
        return StoreBusy(str(exc))
    name = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
    return StoreError(str(exc), sqlite_code=str(name))


def _row_to_breaker(row: sqlite3.Row | None) -> BreakerRow | None:
    if row is None:
        return None
    data = {key: row[key] for key in row.keys()}
    for key in ("opened_at", "open_until", "probe_expires_at", "closed_at",
                "last_duration", "probe_owner", "reason", "last_outcome"):
        data.setdefault(key, None)
    return BreakerRow(**{k: data.get(k) for k in _BREAKER_COLUMNS})


class SqliteStore(Store):
    """파일 SQLite 저장소. 스레드당 연결 1개(`threading.local`)."""

    SCHEMA_VERSION = SCHEMA_VERSION
    is_memory = False

    def __init__(self, path: str | os.PathLike[str], *, busy_timeout_ms: int = 5000,
                 clock: Clock | None = None, seed: int = 1234) -> None:
        self.path = str(path)
        self.busy_ms = int(busy_timeout_ms)
        self._clock = clock or RealClock()
        self._rng = random.Random(seed)
        self._local = threading.local()
        self._lock = threading.RLock()
        self._opened = False
        self._connections: list[tuple[threading.Thread, sqlite3.Connection]] = []
        if not self.is_memory:
            parent = Path(self.path).expanduser().parent
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StoreError(f"DB 디렉터리 생성 실패: {exc}", code="CG-E107") from exc
        self.open()

    # ------------------------------------------------------------------ 연결
    def _new_connection(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self.path, timeout=self.busy_ms / 1000.0,
                                   isolation_level=None, check_same_thread=False)
        except sqlite3.Error as exc:
            raise StoreError(f"DB 연결 실패: {exc}", code="CG-E107", sqlite_code=str(exc)) from exc
        conn.row_factory = sqlite3.Row
        if not self.is_memory:
            # 여러 프로세스가 동시에 열면 journal_mode 전환이 SQLITE_BUSY/LOCKED로
            # 실패할 수 있다. 설정은 DB에 영속되므로 이미 WAL이면 그대로 쓰고,
            # 아직이면 busy_timeout 안에서 재시도한다.
            conn.execute(f"PRAGMA busy_timeout={self.busy_ms}")
            self._enable_wal(conn)
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA busy_timeout={self.busy_ms}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA wal_autocheckpoint=1000")
        return conn

    def _current_journal_mode(self, conn: sqlite3.Connection) -> str:
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
        except sqlite3.Error:
            return ""
        return str(row[0]).lower() if row else ""

    def _enable_wal(self, conn: sqlite3.Connection) -> None:
        """WAL 전환을 잠금 경합에 견디게 한다(다른 프로세스가 이미 WAL이면 통과)."""
        deadline = self._clock.monotonic() + max(1.0, self.busy_ms / 1000.0)
        delay = 0.01
        last: sqlite3.Error | None = None
        while True:
            try:
                conn.execute("PRAGMA journal_mode=WAL").fetchone()
                return
            except sqlite3.OperationalError as exc:  # database is locked / busy
                last = exc
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    break
            except sqlite3.DatabaseError as exc:
                conn.close()
                raise StoreError(f"DB 파일을 열 수 없습니다: {exc}", code="CG-E203",
                                 sqlite_code=str(exc)) from exc
            if self._clock.monotonic() > deadline:
                break
            self._clock.sleep(delay)
            delay = min(delay * 2, 0.2)
        if self._current_journal_mode(conn) == "wal":
            return  # 다른 프로세스가 이미 바꿔 두었다
        conn.close()
        raise StoreError(
            "DB 파일을 WAL로 열지 못했습니다(다른 프로세스가 잠금 중)"
            + (f": {last}" if last else ""),
            code="CG-E203", sqlite_code=str(last) if last else "",
        )

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            new_conn = self._new_connection()
            with self._lock:
                conn = getattr(self._local, "conn", None)
                if conn is None:
                    self._local.conn = new_conn
                    self._connections.append((threading.current_thread(), new_conn))
                    conn = new_conn
                else:
                    try:
                        new_conn.close()
                    except sqlite3.Error:
                        pass
        return conn

    # ------------------------------------------------------------------ 스키마
    def open(self) -> None:
        with self._lock:
            if self._opened:
                return
            conn = self._conn()
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                raise StoreError(f"DB를 열 수 없습니다(손상 의심): {exc}", code="CG-E203",
                                 sqlite_code=str(exc)) from exc
            if version not in (0, self.SCHEMA_VERSION):
                raise StoreError(f"스키마 버전 불일치: {version} (기대 {self.SCHEMA_VERSION}). "
                                 "`doctor --fix` 안내를 확인하세요", code="CG-E202")
            if version == 0:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    version_again = conn.execute("PRAGMA user_version").fetchone()[0]
                    if version_again == 0:
                        for statement in _statements(DDL):
                            conn.execute(statement)
                        conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES ('created_at', ?)",
                                     (repr(self._clock.wall()),))
                        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('schema_version', ?)",
                                     (str(self.SCHEMA_VERSION),))
                        conn.execute(f"PRAGMA user_version={self.SCHEMA_VERSION}")
                    conn.execute("COMMIT")
                except sqlite3.DatabaseError as exc:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise StoreError(f"스키마 생성 실패: {exc}", code="CG-E203",
                                     sqlite_code=str(exc)) from exc
            self._opened = True

    def close(self) -> None:
        """연결을 닫는다. **다른 스레드가 아직 쓰는 연결은 닫지 않는다**(F-1 SIGSEGV 방지).

        워커·heartbeat 스레드는 `Guard.close()`가 먼저 정지시키지만, 시간 초과로
        살아 있는 스레드가 있으면 그 연결은 남겨 두고 나중에(스레드 종료 후) 정리한다.
        """
        with self._lock:
            current_thread = threading.current_thread()
            current = getattr(self._local, "conn", None)
            if current is not None:
                try:
                    current.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
            remaining: list[tuple[threading.Thread, sqlite3.Connection]] = []
            for owner, conn in self._connections:
                if owner is current_thread or not owner.is_alive():
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                else:
                    remaining.append((owner, conn))
            self._connections = remaining
            self._local = threading.local()
            self._opened = False

    # -------------------------------------------------------------- 트랜잭션
    def _effective_busy_ms(self, busy_timeout_ms: int | None, deadline: Any) -> int:
        """남은 데드라인 안에서만 대기한다(D-11/T109). 예산이 없으면 즉시 시도한다."""
        configured = self.busy_ms if busy_timeout_ms is None else max(
            0, min(self.busy_ms, int(busy_timeout_ms)))
        if deadline is None:
            return configured
        remaining_ms = int(max(0.0, deadline.remaining()) * 1000.0)
        if remaining_ms <= 50:
            return 0
        return max(0, min(configured, remaining_ms - 50))

    @contextmanager
    def transaction(self, busy_timeout_ms: int | None = None,
                    deadline: Any = None) -> Iterator[None]:
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            try:
                yield
            finally:
                self._local.depth -= 1
            return
        self.open()
        conn = self._conn()
        attempts = 0
        try:
            while True:
                # 재시도 루프마다 남은 예산으로 다시 계산한다 — 같은 값을 재무장하지 않는다(M-2).
                effective = self._effective_busy_ms(busy_timeout_ms, deadline)
                try:
                    conn.execute(f"PRAGMA busy_timeout={effective}")
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if not _is_busy(exc):
                        # 잠김이 아닌 실패(`unable to open database file` 등)를
                        # StoreBusy로 보고하면 호출자는 재시도할 일로 오해한다.
                        raise _as_store_error(exc) from exc
                    if attempts >= 5:
                        raise StoreBusy(str(exc)) from exc
                    attempts += 1
                    pause = min(0.05, 0.005 * (2 ** attempts))
                    if deadline is not None:
                        remaining = deadline.remaining()
                        if remaining <= 0.05:
                            raise StoreBusy(str(exc)) from exc
                        pause = min(pause, max(0.0, remaining - 0.01))
                    self._clock.sleep(pause * (0.5 + self._rng.random()))
        finally:
            # 실패 경로에서도 다음 연산이 짧은 타임아웃을 물려받지 않게 복구한다.
            try:
                conn.execute(f"PRAGMA busy_timeout={self.busy_ms}")
            except sqlite3.Error:
                pass
        self._local.depth = 1
        try:
            yield
            try:
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                raise _as_store_error(exc) from exc
        except sqlite3.Error as exc:
            # `disk image is malformed`, `no such table` 같은 저장소 손상도
            # 호출자에게 StoreError로 전달한다. 날 sqlite 예외가 그대로 새면
            # 호출 결과를 받지 못한 채 부작용만 남는다(audit G1).
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise _as_store_error(exc) from exc
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            self._local.depth = 0
            try:
                conn.execute(f"PRAGMA busy_timeout={self.busy_ms}")
            except sqlite3.Error:
                pass

    # ---------------------------------------------------------------- breaker
    def read_breaker(self, name: str) -> BreakerRow | None:
        row = self._conn().execute("SELECT * FROM breaker WHERE name = ?", (name,)).fetchone()
        return _row_to_breaker(row)

    def insert_breaker(self, name: str, now: float) -> BreakerRow:
        conn = self._conn()
        conn.execute(
            "INSERT OR IGNORE INTO breaker(name, state, last_wall, created_at, updated_at) "
            "VALUES (?, 'closed', ?, ?, ?)",
            (name, now, now, now),
        )
        row = self.read_breaker(name)
        if row is None:
            raise StoreError(f"breaker 행 생성 실패: {name}", code="CG-E204")
        return row

    def apply(self, name: str, sets: dict[str, Any], incs: dict[str, Any] | None = None) -> int:
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in sets.items():
            if key not in _BREAKER_COLUMNS:
                raise StoreError(f"알 수 없는 컬럼: {key}", code="CG-E204")
            assignments.append(f"{key} = ?")
            params.append(value)
        for key, value in (incs or {}).items():
            if key not in _BREAKER_COLUMNS:
                raise StoreError(f"알 수 없는 컬럼: {key}", code="CG-E204")
            assignments.append(f"{key} = {key} + ?")
            params.append(value)
        if not assignments:
            return 0
        params.append(name)
        cursor = self._conn().execute(
            f"UPDATE breaker SET {', '.join(assignments)} WHERE name = ?", params)
        return cursor.rowcount

    def update_breaker(self, name: str, expect_state: str, expect_generation: int,
                       sets: dict[str, Any], incs: dict[str, Any] | None = None) -> bool:
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in sets.items():
            if key not in _BREAKER_COLUMNS:
                raise StoreError(f"알 수 없는 컬럼: {key}", code="CG-E204")
            assignments.append(f"{key} = ?")
            params.append(value)
        for key, value in (incs or {}).items():
            if key not in _BREAKER_COLUMNS:
                raise StoreError(f"알 수 없는 컬럼: {key}", code="CG-E204")
            assignments.append(f"{key} = {key} + ?")
            params.append(value)
        if not assignments:
            return False
        params.extend([name, expect_state, expect_generation])
        cursor = self._conn().execute(
            f"UPDATE breaker SET {', '.join(assignments)} "
            "WHERE name = ? AND state = ? AND generation = ?", params)
        return cursor.rowcount == 1

    def claim_probe(self, name: str, owner: str, expires: float, now: float) -> bool:
        cursor = self._conn().execute(
            "UPDATE breaker SET state = 'half_open', generation = generation + 1, "
            "probe_owner = ?, probe_expires_at = ?, half_open_success = 0, "
            "last_wall = ?, updated_at = ? "
            "WHERE name = ? AND state = 'open' AND (open_until IS NULL OR open_until <= ?)",
            (owner, expires, now, now, name, now))
        return cursor.rowcount == 1

    def claim_probe_half_open(self, name: str, owner: str, expires: float, now: float) -> bool:
        cursor = self._conn().execute(
            "UPDATE breaker SET generation = generation + 1, probe_owner = ?, probe_expires_at = ?, "
            "last_wall = ?, updated_at = ? "
            "WHERE name = ? AND state = 'half_open' AND probe_owner IS NULL",
            (owner, expires, now, now, name))
        return cursor.rowcount == 1

    def sweep_probe(self, name: str, now: float, backoff: float) -> bool:
        cursor = self._conn().execute(
            "UPDATE breaker SET state = 'open', trip_count = trip_count + 1, opened_at = ?, "
            "open_until = ? + ?, probe_owner = NULL, probe_expires_at = NULL, "
            "reason = 'probe_abandoned', last_wall = ?, updated_at = ? "
            "WHERE name = ? AND state = 'half_open' "
            "AND probe_expires_at IS NOT NULL AND probe_expires_at <= ?",
            (now, now, backoff, now, now, name, now))
        return cursor.rowcount == 1

    def list_breakers(self) -> list[BreakerRow]:
        rows = self._conn().execute("SELECT * FROM breaker ORDER BY name").fetchall()
        return [r for r in (_row_to_breaker(row) for row in rows) if r is not None]

    # ----------------------------------------------------------------- window
    def append_sample(self, name: str, sample: Sample, retention: SampleRetention,
                      now: float) -> bool:
        conn = self._conn()
        conn.execute(
            "INSERT INTO window_sample(name, ts, duration, outcome, slow, attempt) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, sample.ts, sample.duration, sample.outcome, 1 if sample.slow else 0,
             sample.attempt),
        )
        truncated = False
        if retention.kind == "time":
            conn.execute("DELETE FROM window_sample WHERE name = ? AND ts < ?",
                         (name, now - retention.seconds - retention.guard))
            count = conn.execute("SELECT COUNT(*) FROM window_sample WHERE name = ?",
                                 (name,)).fetchone()[0]
            if count > retention.max_rows:
                extra = count - retention.max_rows
                conn.execute(
                    "DELETE FROM window_sample WHERE id IN ("
                    "SELECT id FROM window_sample WHERE name = ? ORDER BY id ASC LIMIT ?)",
                    (name, extra))
                truncated = True
        else:
            conn.execute(
                "DELETE FROM window_sample WHERE name = ? AND id NOT IN ("
                "SELECT id FROM window_sample WHERE name = ? ORDER BY id DESC LIMIT ?)",
                (name, name, retention.rows))
            count = conn.execute("SELECT COUNT(*) FROM window_sample WHERE name = ?",
                                 (name,)).fetchone()[0]
            truncated = count >= retention.rows
        return truncated

    def window(self, name: str, spec: Any, now: float) -> WindowSnapshot:
        conn = self._conn()
        if getattr(spec, "kind", "count") == "time":
            rows = conn.execute(
                "SELECT outcome, slow FROM window_sample WHERE name = ? AND ts >= ? "
                "ORDER BY id DESC LIMIT 100000",
                (name, now - float(spec.size))).fetchall()
        else:
            rows = conn.execute(
                "SELECT outcome, slow FROM window_sample WHERE name = ? "
                "ORDER BY id DESC LIMIT ?", (name, int(spec.size))).fetchall()
        return WindowSnapshot.of(rows)

    def clear_window(self, name: str) -> None:
        self._conn().execute("DELETE FROM window_sample WHERE name = ?", (name,))

    def sample_count(self, name: str) -> int:
        return self._conn().execute("SELECT COUNT(*) FROM window_sample WHERE name = ?",
                                    (name,)).fetchone()[0]

    # ------------------------------------------------------------------ event
    def append_event(self, event: Event) -> None:
        self._conn().execute(
            "INSERT INTO event_log(ts, name, kind, from_state, to_state, detail, code) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event.ts, event.name, event.kind, event.from_state, event.to_state,
             event.detail, event.code))

    def events(self, name: str | None = None, limit: int = 50,
               kind: str | None = None) -> list[Event]:
        sql = "SELECT * FROM event_log WHERE 1=1"
        params: list[Any] = []
        if name is not None:
            sql += " AND name = ?"
            params.append(name)
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC"
        if int(limit) > 0:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self._conn().execute(sql, params).fetchall()
        return [Event(ts=r["ts"], kind=r["kind"], name=r["name"], from_state=r["from_state"],
                      to_state=r["to_state"], detail=r["detail"], code=r["code"]) for r in rows]

    # ------------------------------------------------------------------ lease
    def lease_acquire(self, name: str, limit: int, owner: str, ttl: float,
                      now: float) -> int | None:
        conn = self._conn()
        conn.execute("DELETE FROM bulkhead_lease WHERE name = ? AND expires_at <= ?",
                     (name, now))
        used = {r[0] for r in conn.execute(
            "SELECT slot FROM bulkhead_lease WHERE name = ?", (name,)).fetchall()}
        for slot in range(int(limit)):
            if slot in used:
                continue
            conn.execute(
                "INSERT INTO bulkhead_lease(name, slot, owner, acquired_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?)", (name, slot, owner, now, now + ttl))
            return slot
        return None

    def lease_heartbeat(self, name: str, slot: int, owner: str, ttl: float,
                        now: float) -> bool:
        cursor = self._conn().execute(
            "UPDATE bulkhead_lease SET expires_at = ?, acquired_at = ? "
            "WHERE name = ? AND slot = ? AND owner = ?",
            (now + ttl, now, name, slot, owner))
        return cursor.rowcount == 1

    def lease_release(self, name: str, slot: int, owner: str | None = None) -> None:
        if owner is None:
            self._conn().execute("DELETE FROM bulkhead_lease WHERE name = ? AND slot = ?",
                                 (name, slot))
        else:
            self._conn().execute(
                "DELETE FROM bulkhead_lease WHERE name = ? AND slot = ? AND owner = ?",
                (name, slot, owner))

    def lease_count(self, name: str, now: float) -> int:
        return self._conn().execute(
            "SELECT COUNT(*) FROM bulkhead_lease WHERE name = ? AND expires_at > ?",
            (name, now)).fetchone()[0]

    # ----------------------------------------------------------------- budget
    def budget_take(self, name: str, ratio: float, burst: int, now: float) -> bool:
        conn = self._conn()
        expression = ("min(?, tokens + ? + (CASE WHEN ? - updated_at >= 3600.0 "
                      "THEN 1.0 ELSE 0.0 END))")
        sql = (f"UPDATE retry_budget SET tokens = {expression} - 1, updated_at = ? "
               f"WHERE name = ? AND {expression} >= 1")
        params = [burst, ratio, now, now, name, burst, ratio, now]
        cursor = conn.execute(sql, params)
        if cursor.rowcount == 1:
            return True
        exists = conn.execute("SELECT 1 FROM retry_budget WHERE name = ?", (name,)).fetchone()
        if exists:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO retry_budget(name, tokens, updated_at) VALUES (?, ?, ?)",
            (name, float(burst), now))
        cursor = conn.execute(sql, params)
        return cursor.rowcount == 1

    # ------------------------------------------------------------------ meta
    def meta_get(self, key: str) -> str | None:
        row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def meta_set(self, key: str, value: str) -> None:
        self._conn().execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    # ----------------------------------------------------------------- prune
    def prune(self, older_than_days: float, now: float) -> int:
        cutoff = now - float(older_than_days) * 86400.0
        cursor = self._conn().execute("DELETE FROM event_log WHERE ts < ?", (cutoff,))
        return cursor.rowcount

    def vacuum(self) -> None:
        self._conn().execute("VACUUM")

    # ------------------------------------------------------------- diagnostics
    def integrity_check(self) -> str:
        return str(self._conn().execute("PRAGMA integrity_check").fetchone()[0])

    def foreign_key_check(self) -> list[Any]:
        return list(self._conn().execute("PRAGMA foreign_key_check").fetchall())

    def journal_mode(self) -> str:
        return str(self._conn().execute("PRAGMA journal_mode").fetchone()[0])

    def user_version(self) -> int:
        return int(self._conn().execute("PRAGMA user_version").fetchone()[0])

    def size_bytes(self) -> int:
        if self.is_memory:
            return 0
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += os.path.getsize(self.path + suffix)
            except OSError:
                continue
        return total


def _statements(script: str) -> list[str]:
    return [chunk.strip() for chunk in script.split(";") if chunk.strip()]
