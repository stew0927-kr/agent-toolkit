"""연결·PRAGMA·트랜잭션·해시 체인·무결성 조회 (`docs/PLAN.md` §4.7).

`store`는 `schema`·`errors`만 안다(정책을 모른다). 모든 쓰기는 `transaction()`을 지난다.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import schema
from .errors import IntegrityError, StoreError
from .jsonio import sha256_hex

T = TypeVar("T")

SCHEMA_VERSION = schema.SCHEMA_VERSION
APPLICATION_ID = schema.APPLICATION_ID

_LOCK_MESSAGES = ("database is locked", "database table is locked", "locked")
_READONLY_MESSAGES = ("readonly database", "attempt to write a readonly database", "unable to open",
                      "permission denied", "access is denied")
_DISK_MESSAGES = ("disk i/o error", "disk full", "database or disk is full", "i/o error")
_CORRUPT_MESSAGES = ("file is not a database", "malformed", "database disk image is malformed")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    attempts: int = 3
    base_delay_s: float = 0.05

    def delay(self, attempt: int) -> float:
        return float(self.base_delay_s) * (2 ** max(0, attempt))


@dataclass(frozen=True, slots=True)
class ChainStatus:
    verified: bool
    seqs_checked: int
    first_bad_seq: int | None
    tip_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "seqs_checked": self.seqs_checked,
            "first_bad_seq": self.first_bad_seq,
            "tip_seq": self.tip_seq,
        }


def chain_hash(seq: int, at: int, kind: str, entity_id: str, payload_sha256: str,
               prev_hash: str) -> str:
    """`sha256('qpg-chain/1'|seq|at|kind|entity_id|payload|prev)`."""
    material = "|".join(
        ("qpg-chain/1", str(int(seq)), str(int(at)), kind, entity_id,
         payload_sha256, prev_hash)
    )
    return sha256_hex(material)


def _as_store_error(exc: BaseException, *, default_code: str = "QPG-E500") -> StoreError:
    """sqlite3 예외를 도구 코드로 옮긴다(§4.7 매핑 표)."""
    if isinstance(exc, IntegrityError):
        return exc
    if isinstance(exc, sqlite3.IntegrityError):
        return IntegrityError(code="QPG-E603", detail=str(exc))
    message = str(exc).lower()
    if isinstance(exc, sqlite3.OperationalError):
        if "within a transaction" in message or "cannot start a transaction" in message:
            return StoreError(code="QPG-E702", detail=str(exc))
        if "integer overflow" in message:
            return IntegrityError(code="QPG-E603", detail=str(exc))
        for needle in _CORRUPT_MESSAGES:
            if needle in message:
                return StoreError(code="QPG-E506", detail=str(exc))
        for needle in _READONLY_MESSAGES:
            if needle in message:
                return StoreError(code="QPG-E508", detail=str(exc))
        for needle in _DISK_MESSAGES:
            if needle in message:
                return StoreError(code="QPG-E509", detail=str(exc))
        for needle in _LOCK_MESSAGES:
            if needle in message:
                return StoreError(code="QPG-E502", detail=str(exc))
        if "no such table" in message or "no such column" in message:
            return StoreError(code=default_code, detail=str(exc))
    if isinstance(exc, sqlite3.DatabaseError):
        return StoreError(code="QPG-E506", detail=str(exc))
    if isinstance(exc, sqlite3.Error):
        return StoreError(code=default_code, detail=str(exc))
    if isinstance(exc, PermissionError):
        return StoreError(code="QPG-E508", detail=str(exc))
    if isinstance(exc, OSError):
        return StoreError(code="QPG-E509", detail=str(exc))
    return StoreError(code=default_code, detail=str(exc))


class Store:
    """SQLite 연결 하나를 감싼다. 스레드 안전하지 않다."""

    def __init__(self, con: sqlite3.Connection, path: Path, *,
                 read_only: bool = False, retry: RetryPolicy | None = None,
                 state: str = "ok") -> None:
        self._con = con
        self.path = Path(path)
        self.read_only = bool(read_only)
        self.retry = retry or RetryPolicy()
        self.state = state
        self._depth = 0

    # --- 열기 ---------------------------------------------------------
    @classmethod
    def connect(
        cls,
        path: str | Path,
        *,
        create: bool = False,
        busy_timeout_ms: int = 5_000,
        read_only: bool = False,
        allow_outside_root: bool = False,
        retry: RetryPolicy | None = None,
    ) -> "Store":
        target = Path(str(path)).expanduser()
        try:
            target = Path(target.resolve())
        except OSError:
            target = Path(str(path))
        if target.exists() and target.is_dir():
            raise StoreError(code="QPG-E507", detail=str(target))
        if not target.exists() and not create:
            raise StoreError(code="QPG-E501", detail=str(target))
        if read_only and not target.exists():
            raise StoreError(code="QPG-E501", detail=str(target))
        try:
            if read_only:
                con = sqlite3.connect(
                    f"file:{target}?mode=ro", uri=True,
                    timeout=busy_timeout_ms / 1000.0, isolation_level=None,
                )
            else:
                con = sqlite3.connect(str(target), timeout=busy_timeout_ms / 1000.0, isolation_level=None)
        except sqlite3.Error as exc:
            raise _as_store_error(exc) from None
        con.row_factory = sqlite3.Row
        try:
            con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("PRAGMA recursive_triggers=ON")
            if read_only:
                con.execute("PRAGMA query_only=ON")
            else:
                con.execute("PRAGMA synchronous=NORMAL")
                mode = con.execute("PRAGMA journal_mode=WAL").fetchone()
                if mode is not None and str(mode[0]).lower() != "wal" and not create:
                    # WAL을 못 켜는 파일 시스템이면 계속한다(doctor가 확인).
                    pass
        except sqlite3.Error as exc:
            con.close()
            raise _as_store_error(exc) from None
        store = cls(con, target, read_only=read_only, retry=retry)
        try:
            store.state = store._identity_state(create=create)
        except BaseException:
            store.close()
            raise
        return store

    def _identity_state(self, *, create: bool) -> str:
        try:
            app_id = self.application_id()
            version = self.user_version()
        except sqlite3.Error as exc:
            raise _as_store_error(exc) from None
        if version > SCHEMA_VERSION:
            raise StoreError(code="QPG-E504", detail=f"user_version={version}")
        if app_id not in (0, APPLICATION_ID):
            raise StoreError(code="QPG-E503", detail="0x%08X" % app_id)
        if version == 0:
            if create:
                return "uninitialized"
            raise StoreError(code="QPG-E505", detail=str(self.path))
        if app_id != APPLICATION_ID:
            raise StoreError(code="QPG-E503", detail="0x%08X" % app_id)
        return "ok"

    @classmethod
    def open_raw(cls, path: str | Path, *, busy_timeout_ms: int = 5_000,
                 read_only: bool = False) -> "Store":
        """`doctor` 전용 — 신원 검사를 하지 않고 연다(프로브는 savepoint로 되돌린다)."""
        target = Path(str(path)).expanduser()
        try:
            target = Path(target.resolve())
        except OSError:
            target = Path(str(path))
        if target.exists() and target.is_dir():
            raise StoreError(code="QPG-E507", detail=str(target))
        try:
            if read_only:
                con = sqlite3.connect(
                    f"file:{target}?mode=ro", uri=True,
                    timeout=busy_timeout_ms / 1000.0, isolation_level=None,
                )
            else:
                con = sqlite3.connect(
                    str(target), timeout=busy_timeout_ms / 1000.0, isolation_level=None
                )
        except sqlite3.Error as exc:
            raise _as_store_error(exc) from None
        con.row_factory = sqlite3.Row
        try:
            con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            if read_only:
                con.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
        store = cls(con, target, read_only=read_only, state="unknown")
        return store

    def require_ready(self) -> None:
        if self.state != "ok":
            raise StoreError(code="QPG-E505", detail=str(self.path))

    # --- 수명 ---------------------------------------------------------
    @property
    def raw(self) -> sqlite3.Connection:
        return self._con

    @property
    def con(self) -> sqlite3.Connection:
        return self._con

    def close(self) -> None:
        try:
            self._con.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- 트랜잭션 -----------------------------------------------------
    def transaction(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        if self.read_only:
            raise StoreError(code="QPG-E508", detail="read-only connection")
        if self._depth:
            raise StoreError(code="QPG-E702", detail="nested transaction")
        attempts = max(1, int(self.retry.attempts))
        last: BaseException | None = None
        for attempt in range(attempts):
            try:
                self._con.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                last = exc
                error = _as_store_error(exc)
                if error.code == "QPG-E502" and attempt + 1 < attempts:
                    time.sleep(self.retry.delay(attempt))
                    continue
                raise error from None
            self._depth += 1
            try:
                result = fn(self._con)
            except BaseException as exc:  # 원 예외를 그대로 올린다
                self._depth -= 1
                try:
                    self._con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.Error):
                    raise _as_store_error(exc) from None
                raise
            self._depth -= 1
            try:
                self._con.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    self._con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise _as_store_error(exc) from None
            return result
        raise _as_store_error(last or sqlite3.OperationalError("locked"))

    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        attempts = max(1, int(self.retry.attempts))
        last: BaseException | None = None
        for attempt in range(attempts):
            try:
                self._con.execute("BEGIN")
            except sqlite3.Error as exc:
                last = exc
                error = _as_store_error(exc)
                if error.code == "QPG-E502" and attempt + 1 < attempts:
                    time.sleep(self.retry.delay(attempt))
                    continue
                raise error from None
            try:
                result = fn(self._con)
            except BaseException as exc:
                try:
                    self._con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.Error):
                    raise _as_store_error(exc) from None
                raise
            try:
                self._con.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    self._con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise _as_store_error(exc) from None
            return result
        raise _as_store_error(last or sqlite3.OperationalError("locked"))

    # --- 체인 ---------------------------------------------------------
    def append_chain(self, kind: str, entity_id: str, payload_sha256: str, at: int) -> tuple[int, str]:
        def _work(con: sqlite3.Connection) -> tuple[int, str]:
            row = con.execute("SELECT COALESCE(MAX(seq), 0) AS seq FROM chain").fetchone()
            seq = int(row["seq"]) + 1
            tip = con.execute("SELECT hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = "" if tip is None else str(tip["hash"])
            digest = chain_hash(seq, int(at), kind, entity_id, payload_sha256, prev_hash)
            con.execute(
                "INSERT INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash, hash)"
                " VALUES (?,?,?,?,?,?,?)",
                (seq, int(at), kind, entity_id, payload_sha256, prev_hash, digest),
            )
            return seq, digest

        return self.transaction(_work)

    def append_chain_in(self, con: sqlite3.Connection, kind: str, entity_id: str,
                        payload_sha256: str, at: int) -> tuple[int, str]:
        """이미 열린 트랜잭션 안에서 체인 1행."""
        row = con.execute("SELECT COALESCE(MAX(seq), 0) AS seq FROM chain").fetchone()
        seq = int(row["seq"]) + 1
        tip = con.execute("SELECT hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = "" if tip is None else str(tip["hash"])
        digest = chain_hash(seq, int(at), kind, entity_id, payload_sha256, prev_hash)
        con.execute(
            "INSERT INTO chain (seq, at, kind, entity_id, payload_sha256, prev_hash, hash)"
            " VALUES (?,?,?,?,?,?,?)",
            (seq, int(at), kind, entity_id, payload_sha256, prev_hash, digest),
        )
        return seq, digest

    def verify_chain(self, *, limit: int | None = None) -> ChainStatus:
        rows = self._con.execute(
            "SELECT seq, at, kind, entity_id, payload_sha256, prev_hash, hash"
            " FROM chain ORDER BY seq"
        ).fetchall()
        tip_seq = int(rows[-1]["seq"]) if rows else 0
        if limit is not None and len(rows) > limit:
            rows = rows[-limit:]
        expected_seq = int(rows[0]["seq"]) if rows else 1
        prev_hash = ""
        if rows:
            # limit으로 잘랐다면 그 앞 행의 hash를 prev로 삼는다.
            first_seq = int(rows[0]["seq"])
            if first_seq > 1:
                before = self._con.execute(
                    "SELECT hash FROM chain WHERE seq = ?", (first_seq - 1,)
                ).fetchone()
                prev_hash = "" if before is None else str(before["hash"])
            expected_seq = first_seq
        checked = 0
        for row in rows:
            seq = int(row["seq"])
            checked += 1
            if seq != expected_seq:
                return ChainStatus(False, checked, expected_seq, tip_seq)
            recomputed = chain_hash(
                seq, int(row["at"]), str(row["kind"]), str(row["entity_id"]),
                str(row["payload_sha256"]), str(row["prev_hash"]),
            )
            if recomputed != str(row["hash"]) or str(row["prev_hash"]) != prev_hash:
                return ChainStatus(False, checked, seq, tip_seq)
            prev_hash = str(row["hash"])
            expected_seq = seq + 1
        return ChainStatus(True, checked, None, tip_seq)

    def chain_tip(self) -> tuple[int, str]:
        row = self._con.execute("SELECT seq, hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
        if row is None:
            return 0, ""
        return int(row["seq"]), str(row["hash"])

    # --- 조회 ---------------------------------------------------------
    def integrity_check(self) -> str:
        row = self._con.execute("PRAGMA integrity_check").fetchone()
        return "ok" if row is None else str(row[0])

    def foreign_key_check(self) -> list[tuple]:
        return [tuple(row) for row in self._con.execute("PRAGMA foreign_key_check").fetchall()]

    def user_version(self) -> int:
        return int(self._con.execute("PRAGMA user_version").fetchone()[0])

    def application_id(self) -> int:
        return int(self._con.execute("PRAGMA application_id").fetchone()[0])

    def journal_mode(self) -> str:
        return str(self._con.execute("PRAGMA journal_mode").fetchone()[0]).lower()

    def _master(self, kind: str) -> list[str]:
        rows = self._con.execute(
            "SELECT name FROM sqlite_master WHERE type = ? ORDER BY name", (kind,)
        ).fetchall()
        return [str(row[0]) for row in rows]

    def table_names(self) -> set[str]:
        return set(self._master("table"))

    def view_names(self) -> set[str]:
        return set(self._master("view"))

    def trigger_names(self) -> set[str]:
        return set(self._master("trigger"))

    def index_names(self, table: str | None = None) -> set[str]:
        if table is None:
            return set(self._master("index"))
        rows = self._con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ? ORDER BY name",
            (table,),
        ).fetchall()
        return {str(row[0]) for row in rows}

    def count(self, table: str) -> int:
        row = self._con.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
        return int(row["n"])

    def meta_get(self, key: str) -> str | None:
        row = self._con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def meta_set(self, key: str, value: str, *, now: int) -> None:
        def _work(con: sqlite3.Connection) -> None:
            exists = con.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone()
            if exists is None:
                con.execute("INSERT INTO meta (key, value, updated_at) VALUES (?,?,?)",
                            (key, value, int(now)))
            else:
                con.execute("UPDATE meta SET value = ?, updated_at = ? WHERE key = ?",
                            (value, int(now), key))

        self.transaction(_work)

    def savepoint_probe(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """`doctor` D11용 — savepoint 안에서 실행하고 항상 되돌린다."""
        con = self._con
        con.execute("SAVEPOINT qpg_probe")
        try:
            return fn(con)
        finally:
            try:
                con.execute("ROLLBACK TO qpg_probe")
                con.execute("RELEASE qpg_probe")
            except sqlite3.Error:
                pass
