"""SQLite WAL 기반 AI 예산 원장: BEGIN IMMEDIATE 게이팅, 멱등성, 쿨다운, 킬 스위치, drift.

DB 신원 판정은 `application_id` + `user_version` + 필수 표/열을 **함께** 본다.
읽기 경로는 파일을 만들지 않으며(`mode=ro`), 미초기화·남의 DB는 `BC-S404`로 거절한다.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator
import uuid
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import (
    BudgetError,
    ConfigError,
    IntegrityError,
    MoneyError,
    PricingError,
    ReservationError,
    SchemaMismatch,
    StoreBusy,
    StoreError,
    UsageError,
)
from .money import MAX_AMOUNT_NANO, format_usd
from .pricing import DEFAULT_PRICING, PricingTable, normalize_model

APPLICATION_ID = 0x42554354  # 'BUCT'
SCHEMA_VERSION = 1
DEFAULT_TIMEZONE = "Asia/Seoul"
MAX_TTL_SEC = 86400.0
MAX_TOKENS = 1_000_000_000
# 창 합산에서 '미래' 행을 제외할 때 허용하는 시계 오차. 0으로 두면 동시에 들어온 다른 프로세스의
# 예약(started_at이 내 시각보다 수 ms 뒤)도 미래 행으로 빠져 동시 호출 상한이 뚫린다.
CLOCK_SKEW_TOLERANCE_SEC = 60.0

# 실제 구현 스키마의 필수 표. 다른 도구 DB에 표를 심지 않기 위한 신원 판정에 쓴다.
REQUIRED_TABLES = frozenset({"limits", "reservations", "cooldowns", "kill_switches", "pricing"})
REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "limits": frozenset(
        {"scope_type", "scope_key", "window_type", "window_sec", "max_nano", "max_calls", "updated_at"}
    ),
    "reservations": frozenset(
        {
            "id",
            "job",
            "model",
            "session",
            "idem_key",
            "state",
            "est_nano",
            "actual_nano",
            "input_tokens",
            "output_tokens",
            "started_at",
            "expires_at",
            "settled_at",
            "meta_json",
        }
    ),
    "cooldowns": frozenset({"scope_key", "failures", "cooldown_until", "last_error", "updated_at"}),
    "kill_switches": frozenset({"scope_key", "reason", "activated_at"}),
    "pricing": frozenset({"model", "input_nano_per_1m", "output_nano_per_1m", "updated_at"}),
}

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS limits (
        scope_type TEXT NOT NULL,
        scope_key TEXT NOT NULL,
        window_type TEXT NOT NULL,
        window_sec INTEGER NOT NULL DEFAULT 0,
        max_nano INTEGER,
        max_calls INTEGER,
        updated_at REAL NOT NULL,
        PRIMARY KEY (scope_type, scope_key, window_type, window_sec)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reservations (
        id TEXT PRIMARY KEY,
        job TEXT NOT NULL,
        model TEXT NOT NULL,
        session TEXT NOT NULL DEFAULT '',
        idem_key TEXT,
        state TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'void')),
        est_nano INTEGER NOT NULL,
        actual_nano INTEGER,
        input_tokens INTEGER,
        output_tokens INTEGER,
        started_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        settled_at REAL,
        meta_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_reservations_idem
        ON reservations (job, idem_key)
        WHERE idem_key IS NOT NULL AND state != 'void'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reservations_window
        ON reservations (state, started_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS cooldowns (
        scope_key TEXT PRIMARY KEY,
        failures INTEGER NOT NULL DEFAULT 0,
        cooldown_until REAL NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kill_switches (
        scope_key TEXT PRIMARY KEY,
        reason TEXT NOT NULL DEFAULT '',
        activated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pricing (
        model TEXT PRIMARY KEY,
        input_nano_per_1m INTEGER NOT NULL,
        output_nano_per_1m INTEGER NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
)

SCHEMA_SQL = ";\n".join(stmt.strip() for stmt in SCHEMA_STATEMENTS) + ";"

# meta_json 에서 만료 추정 정산(reap settle_est) 표시에 쓰는 키.
_REAP_META_KEY = "reaped_estimated"

_NON_DB_MARKERS = ("file is not a database", "malformed", "disk i/o error", "database disk image is malformed")


def _as_store_error(exc: sqlite3.Error) -> BudgetError:
    """sqlite3 예외를 원인별 구조화 오류로 매핑한다(락 → busy, 손상 → integrity)."""
    low = str(exc).lower()
    if "locked" in low or "busy" in low:
        return StoreBusy(f"DB 잠금 경합: {exc}", code="BC-S501")
    if "readonly" in low or "read-only" in low or "unable to open" in low or "permission" in low:
        return IntegrityError(f"DB 파일을 열 수 없습니다: {exc}", code="BC-S502")
    if isinstance(exc, sqlite3.DatabaseError) and any(marker in low for marker in _NON_DB_MARKERS):
        return IntegrityError(f"DB 파일이 손상되었습니다: {exc}", code="BC-S504")
    return StoreError(f"DB 작업 실패: {exc}", code="BC-S500")


def _clean_name(value: str, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise UsageError(f"{field_name}는 문자열이어야 합니다", code="BC-U010")
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise UsageError(f"{field_name}은 비어 있을 수 없습니다", code="BC-U010")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise UsageError(f"{field_name}에 제어문자를 쓸 수 없습니다", code="BC-U010")
    return cleaned


def _safe(value: str) -> str:
    """거부 사유·에러 메시지에 들어가는 사용자 입력에서 터미널 제어문자를 지운다."""
    return "".join(ch if ord(ch) >= 0x20 and ord(ch) != 0x7F else "?" for ch in str(value))


def _window_start(window_type: str, window_sec: int, now: float, tz: Any = None) -> float:
    """설정 시간대의 벽시계 자정(day/month)과 rolling/total 창 시작을 계산한다."""
    if window_type == "rolling":
        seconds = int(window_sec)
        if seconds < 1:
            raise ConfigError(["rolling 창은 window_sec >= 1 이 필요합니다"], code="BC-E104")
        return now - seconds
    if window_type == "total":
        return 0.0
    if tz is None:
        tz = timezone.utc
    dt = datetime.fromtimestamp(now, tz=tz)
    if window_type == "day":
        return datetime(dt.year, dt.month, dt.day, tzinfo=tz).timestamp()
    if window_type == "month":
        return datetime(dt.year, dt.month, 1, tzinfo=tz).timestamp()
    raise ConfigError([f"지원하지 않는 window_type: {window_type}"], code="BC-E104")


def _cooldown_keys(job: str, model: str) -> list[str]:
    """신규 키(\x1f 구분)와 구버전 키(콜론 구분)를 함께 본다 — 업그레이드 중 활성 쿨다운을 잃지 않는다."""
    keys = [f"job\x1f{job}", f"job:{job}"]
    if model:
        keys.extend([f"job:model\x1f{job}\x1f{model}", f"job_model:{job}:{model}"])
    return keys


def _estimated(meta_json: str | None) -> bool:
    try:
        meta = json.loads(meta_json or "{}")
    except (TypeError, ValueError):
        return False
    return bool(isinstance(meta, dict) and meta.get(_REAP_META_KEY))


@dataclass
class GateDecision:
    allowed: bool
    reservation_id: str | None = None
    reason: str = "ok"
    code: str = "OK"
    est_nano: int = 0
    scope_usage: list[dict[str, Any]] = field(default_factory=list)
    reaped: int = 0
    idempotent_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reservation_id": self.reservation_id,
            "reason": self.reason,
            "code": self.code,
            "est_nano": self.est_nano,
            "est_usd": format_usd(self.est_nano),
            "scope_usage": self.scope_usage,
            "reaped": self.reaped,
            "idempotent_hit": self.idempotent_hit,
        }


class BudgetLedger:
    """SQLite WAL 기반 원자적 예산 원장."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        busy_timeout_ms: int = 5000,
        default_ttl_sec: float = 300.0,
        max_ttl_sec: float = MAX_TTL_SEC,
        reap_policy: str = "settle_est",
        timezone_name: str | None = DEFAULT_TIMEZONE,
        utc_offset_minutes: int | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if self.db_path.is_dir():
            # sqlite는 디렉터리를 'unable to open'으로만 알려 준다 — 원인을 바로잡아 알려 준다.
            raise UsageError(
                f"--db 경로가 디렉터리입니다: {self.db_path} (SQLite 파일 경로를 지정하세요)",
                code="BC-U012",
            )
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.default_ttl_sec = float(default_ttl_sec)
        self.max_ttl_sec = float(max_ttl_sec)
        if reap_policy not in ("settle_est", "void"):
            raise ConfigError([f"잘못된 reap_policy: {reap_policy}"], code="BC-E101")
        self.reap_policy = reap_policy
        self.timezone_name = timezone_name
        self.utc_offset_minutes = utc_offset_minutes
        self._tz_cache: Any = None

    # ------------------------------------------------------------------ 연결/신원
    def _tz(self) -> Any:
        if self._tz_cache is not None:
            return self._tz_cache
        if self.utc_offset_minutes is not None:
            offset = int(self.utc_offset_minutes)
            if not -840 <= offset <= 840:
                raise ConfigError(["utc_offset_minutes는 -840..840 범위여야 합니다"], code="BC-E130")
        tz: Any = None
        if self.timezone_name:
            try:
                tz = ZoneInfo(str(self.timezone_name))
            except (ZoneInfoNotFoundError, ValueError, TypeError):
                tz = None
        if tz is None and self.utc_offset_minutes is not None:
            tz = timezone(timedelta(minutes=int(self.utc_offset_minutes)))
        if tz is None:
            tz = datetime.now().astimezone().tzinfo or timezone.utc
        self._tz_cache = tz
        return tz

    def _open_connection(self, *, write: bool, allow_uninitialized: bool = False) -> sqlite3.Connection:
        if not self.db_path.exists():
            if not allow_uninitialized:
                raise IntegrityError(
                    f"DB 파일이 없습니다: {self.db_path} (`budgetctl init`을 먼저 실행하세요)",
                    code="BC-S404",
                )
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if write:
            target = str(self.db_path)
            uri = False
        else:
            target = f"file:{quote(self.db_path.resolve().as_posix(), safe='/:')}?mode=ro"
            uri = True
        try:
            conn = sqlite3.connect(
                target,
                uri=uri,
                timeout=max(0.05, self.busy_timeout_ms / 1000.0),
                isolation_level=None,
                check_same_thread=False,
            )
        except sqlite3.Error as exc:
            raise _as_store_error(exc) from exc
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
            if not allow_uninitialized:
                self._verify_identity(conn)
        except sqlite3.Error as exc:
            conn.close()
            raise _as_store_error(exc) from exc
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _read_identity(conn: sqlite3.Connection) -> tuple[int, int]:
        app_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
        uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
        return app_id, uv

    @staticmethod
    def _user_tables(conn: sqlite3.Connection) -> set[str]:
        return {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }

    def _verify_schema(self, conn: sqlite3.Connection) -> None:
        tables = self._user_tables(conn)
        missing_tables = REQUIRED_TABLES - tables
        if missing_tables:
            raise IntegrityError(
                "budgetctl 스키마가 손상되었습니다 — 필수 표 누락: " + ", ".join(sorted(missing_tables)),
                code="BC-S404",
            )
        for table, required in REQUIRED_COLUMNS.items():
            have = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
            missing = required - have
            if missing:
                raise IntegrityError(
                    f"budgetctl 스키마가 손상되었습니다 — {table} 열 누락: " + ", ".join(sorted(missing)),
                    code="BC-S404",
                )

    def _verify_identity(self, conn: sqlite3.Connection) -> None:
        app_id, uv = self._read_identity(conn)
        if uv == 0 and app_id in (0, APPLICATION_ID):
            raise IntegrityError(
                "초기화되지 않은 DB입니다 (`budgetctl init`을 먼저 실행하세요)", code="BC-S404"
            )
        if app_id != APPLICATION_ID:
            raise IntegrityError(
                f"다른 도구의 SQLite DB입니다 (application_id={hex(app_id)}) — 예산 원장이 아닙니다",
                code="BC-S404",
            )
        if uv > SCHEMA_VERSION:
            raise SchemaMismatch(
                f"DB 스키마 버전이 도구보다 높습니다 (DB={uv}, 도구={SCHEMA_VERSION})", code="BC-S503"
            )
        if uv < SCHEMA_VERSION:
            raise IntegrityError(
                f"DB 스키마 버전이 낮습니다 (DB={uv}, 도구={SCHEMA_VERSION}) — 새 DB로 초기화하세요",
                code="BC-S404",
            )
        self._verify_schema(conn)

    # ------------------------------------------------------------------ 트랜잭션
    @staticmethod
    def _rollback(conn: sqlite3.Connection) -> None:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._open_connection(write=True)
        try:
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                raise _as_store_error(exc) from exc
            try:
                yield conn
            except BudgetError:
                self._rollback(conn)
                raise
            except sqlite3.Error as exc:
                self._rollback(conn)
                raise _as_store_error(exc) from exc
            except BaseException:
                self._rollback(conn)
                raise
            if conn.in_transaction:
                try:
                    conn.execute("COMMIT")
                except sqlite3.Error as exc:
                    self._rollback(conn)
                    raise _as_store_error(exc) from exc
        finally:
            conn.close()

    # ------------------------------------------------------------------ 초기화
    def _init_state(self, conn: sqlite3.Connection) -> str:
        app_id, uv = self._read_identity(conn)
        tables = self._user_tables(conn)
        if app_id not in (0, APPLICATION_ID):
            raise IntegrityError(
                f"다른 도구의 SQLite DB입니다 (application_id={hex(app_id)}) — 표를 심지 않습니다",
                code="BC-S404",
            )
        if uv > SCHEMA_VERSION:
            raise SchemaMismatch(
                f"DB 스키마 버전이 도구보다 높습니다 (DB={uv}, 도구={SCHEMA_VERSION})", code="BC-S503"
            )
        if uv == SCHEMA_VERSION and app_id == APPLICATION_ID:
            self._verify_schema(conn)
            return "already_initialized"
        if uv != 0:
            raise IntegrityError(
                f"이미 다른 스키마로 초기화된 DB입니다 (user_version={uv}, application_id={hex(app_id)})",
                code="BC-S404",
            )
        if tables:
            raise IntegrityError(
                "사용자 표가 이미 있는 DB입니다 — 미초기화된 budgetctl DB가 아닙니다: "
                + ", ".join(sorted(tables)[:8]),
                code="BC-S404",
            )
        return "new"

    def init_db(self) -> str:
        """빈/신규 DB에만 스키마를 원자적으로 적용한다. 이미 초기화되어 있으면 그대로 둔다."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._open_connection(write=True, allow_uninitialized=True)
        try:
            try:
                state = self._init_state(conn)
            except sqlite3.Error as exc:
                raise _as_store_error(exc) from exc
            if state == "already_initialized":
                return state
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.Error as exc:
                raise _as_store_error(exc) from exc
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                raise _as_store_error(exc) from exc
            try:
                for statement in SCHEMA_STATEMENTS:
                    conn.execute(statement)
                # DDL이 모두 성공한 뒤에만 신원/버전을 남긴다(반쪽 스키마 방지).
                conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                self._rollback(conn)
                raise _as_store_error(exc) from exc
            except BaseException:
                self._rollback(conn)
                raise
            return "initialized"
        finally:
            conn.close()

    # ------------------------------------------------------------------ 단가표
    def _pricing_from_conn(self, conn: sqlite3.Connection) -> PricingTable:
        table = PricingTable()
        for row in conn.execute("SELECT model, input_nano_per_1m, output_nano_per_1m FROM pricing"):
            table.set_price(str(row["model"]), int(row["input_nano_per_1m"]), int(row["output_nano_per_1m"]))
        return table

    def set_price(self, model: str, input_nano_per_1m: int, output_nano_per_1m: int) -> None:
        name = normalize_model(model)
        for label, value in (("input_nano_per_1m", input_nano_per_1m), ("output_nano_per_1m", output_nano_per_1m)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PricingError(f"{label}는 0 이상의 정수여야 합니다", code="BC-E202")
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO pricing (model, input_nano_per_1m, output_nano_per_1m, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(model) DO UPDATE SET
                    input_nano_per_1m=excluded.input_nano_per_1m,
                    output_nano_per_1m=excluded.output_nano_per_1m,
                    updated_at=excluded.updated_at
                """,
                (name, int(input_nano_per_1m), int(output_nano_per_1m), time.time()),
            )

    def load_pricing(self) -> PricingTable:
        table = PricingTable()
        if not self.db_path.exists():
            return table
        conn = self._open_connection(write=False)
        try:
            return self._pricing_from_conn(conn)
        finally:
            conn.close()

    def list_prices(self) -> list[dict[str, Any]]:
        """내장 기본 시드와 DB 단가표를 병합해 출처와 함께 돌려준다."""
        merged: dict[str, dict[str, Any]] = {
            name: {
                "model": name,
                "input_nano_per_1m": int(row["input_nano_per_1m"]),
                "output_nano_per_1m": int(row["output_nano_per_1m"]),
                "source": "default",
            }
            for name, row in DEFAULT_PRICING.items()
        }
        if not self.db_path.exists():
            return [merged[name] for name in sorted(merged)]
        conn = self._open_connection(write=False)
        try:
            for row in conn.execute("SELECT model, input_nano_per_1m, output_nano_per_1m FROM pricing"):
                name = str(row["model"])
                merged[name] = {
                    "model": name,
                    "input_nano_per_1m": int(row["input_nano_per_1m"]),
                    "output_nano_per_1m": int(row["output_nano_per_1m"]),
                    "source": "db",
                }
        finally:
            conn.close()
        return [merged[name] for name in sorted(merged)]

    # ------------------------------------------------------------------ 한도
    @staticmethod
    def _validate_window(window_type: str, window_sec: int) -> None:
        if window_type not in ("day", "month", "rolling", "total"):
            raise ConfigError([f"지원하지 않는 window_type: {window_type}"], code="BC-E104")
        if window_type == "rolling":
            if window_sec < 1:
                raise ConfigError(["rolling 창은 --window-sec >= 1 이 필요합니다"], code="BC-E104")
        elif window_sec != 0:
            raise ConfigError([f"{window_type} 창에는 --window-sec를 쓸 수 없습니다(rolling 전용)"], code="BC-E104")

    def set_limit(
        self,
        *,
        scope_type: str,
        scope_key: str,
        window_type: str = "day",
        window_sec: int = 0,
        max_nano: int | None | object = ...,
        max_calls: int | None | object = ...,
    ) -> None:
        """한도를 upsert한다. 인자를 생략하면 기존 값을 보존하고, None이면 해제한다."""
        if scope_type not in ("global", "job", "model", "session"):
            raise ConfigError([f"잘못된 scope_type: {scope_type}"], code="BC-E104")
        key = _clean_name(scope_key, "scope_key")
        if scope_type == "global":
            if key != "global":
                raise ConfigError(["global 스코프의 key는 'global'이어야 합니다"], code="BC-E104")
        elif key == "global":
            raise ConfigError([f"{scope_type} 스코프에 key 'global'은 쓸 수 없습니다"], code="BC-E104")
        try:
            window_sec = int(window_sec)
        except (TypeError, ValueError) as exc:
            raise ConfigError(["window_sec는 정수여야 합니다"], code="BC-E104") from exc
        self._validate_window(window_type, window_sec)
        if max_nano is not ... and max_nano is not None:
            if isinstance(max_nano, bool) or not isinstance(max_nano, int) or max_nano < 0:
                raise UsageError("max_nano는 0 이상의 정수여야 합니다", code="BC-U003")
            if max_nano > MAX_AMOUNT_NANO * 1000:
                raise UsageError("max_nano가 너무 큽니다", code="BC-E123")
        if max_calls is not ... and max_calls is not None:
            if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
                raise UsageError("max_calls는 1 이상의 정수여야 합니다", code="BC-U005")
        with self._tx() as conn:
            row = conn.execute(
                "SELECT max_nano, max_calls FROM limits WHERE scope_type=? AND scope_key=? AND window_type=? AND window_sec=?",
                (scope_type, key, window_type, window_sec),
            ).fetchone()
            new_nano = (row["max_nano"] if row is not None else None) if max_nano is ... else max_nano
            new_calls = (row["max_calls"] if row is not None else None) if max_calls is ... else max_calls
            conn.execute(
                """
                INSERT INTO limits (scope_type, scope_key, window_type, window_sec, max_nano, max_calls, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_type, scope_key, window_type, window_sec)
                DO UPDATE SET max_nano=excluded.max_nano, max_calls=excluded.max_calls, updated_at=excluded.updated_at
                """,
                (scope_type, key, window_type, window_sec, new_nano, new_calls, time.time()),
            )

    # ------------------------------------------------------------------ 회수/킬
    def _reap_locked(self, conn: sqlite3.Connection, now: float) -> int:
        if self.reap_policy == "void":
            cur = conn.execute(
                "UPDATE reservations SET state='void', settled_at=? WHERE state='reserved' AND expires_at <= ?",
                (now, now),
            )
        else:
            meta = json.dumps({_REAP_META_KEY: True}, sort_keys=True)
            cur = conn.execute(
                "UPDATE reservations SET state='settled', actual_nano=est_nano, settled_at=?, meta_json=? "
                "WHERE state='reserved' AND expires_at <= ?",
                (now, meta, now),
            )
        return cur.rowcount

    def reap_expired(self, *, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        with self._tx() as conn:
            return self._reap_locked(conn, ts)

    def kill(self, scope_key: str = "global", reason: str = "") -> None:
        key = _clean_name(scope_key, "scope_key")
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO kill_switches (scope_key, reason, activated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET reason=excluded.reason, activated_at=excluded.activated_at
                """,
                (key, _safe(reason)[:200], time.time()),
            )

    def unkill(self, scope_key: str = "global") -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM kill_switches WHERE scope_key = ?", (_clean_name(scope_key, "scope_key"),))

    # ------------------------------------------------------------------ 게이트
    def _validate_ttl(self, ttl_sec: float | None) -> float:
        raw = self.default_ttl_sec if ttl_sec is None else ttl_sec
        try:
            ttl = float(raw)
        except (TypeError, ValueError) as exc:
            raise UsageError(f"ttl_sec는 숫자여야 합니다: {raw!r}", code="BC-U005") from exc
        if not math.isfinite(ttl) or ttl < 1 or ttl > self.max_ttl_sec:
            raise UsageError(
                f"ttl_sec는 1~{format_duration(self.max_ttl_sec)} 범위여야 합니다: {raw!r}", code="BC-U005"
            )
        return ttl

    @staticmethod
    def _validate_tokens(value: int, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise UsageError(f"{name}는 정수여야 합니다", code="BC-U011")
        if value < 0 or value > MAX_TOKENS:
            raise UsageError(f"{name}는 0~{MAX_TOKENS} 범위여야 합니다", code="BC-U011")
        return value

    @staticmethod
    def _validate_est(est_nano: int) -> int:
        if isinstance(est_nano, bool) or not isinstance(est_nano, int):
            raise UsageError("est_nano는 정수여야 합니다", code="BC-U003")
        if est_nano < 0:
            raise UsageError("est_nano는 0 이상이어야 합니다", code="BC-U003")
        if est_nano > MAX_AMOUNT_NANO:
            raise MoneyError(f"est_nano가 단일 금액 상한을 넘습니다: {est_nano}", code="BC-E123")
        return int(est_nano)

    def gate(
        self,
        *,
        job: str,
        model: str,
        est_nano: int | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        session: str = "",
        idem_key: str | None = None,
        ttl_sec: float | None = None,
        now: float | None = None,
    ) -> GateDecision:
        job = _clean_name(job, "job")
        model = normalize_model(model)
        session = _clean_name(session, "session", allow_empty=True)
        if idem_key is not None:
            idem_key = _clean_name(idem_key, "idem_key")
            if len(idem_key) > 200:
                raise UsageError("idem_key는 200자 이하이어야 합니다", code="BC-U010")
        input_tokens = self._validate_tokens(input_tokens, "input_tokens")
        output_tokens = self._validate_tokens(output_tokens, "output_tokens")
        ttl = self._validate_ttl(ttl_sec)
        ts = time.time() if now is None else float(now)
        scope_keys_to_check = ["global", f"job:{job}", f"model:{model}"]
        if session:
            scope_keys_to_check.append(f"session:{session}")

        with self._tx() as conn:
            pricing = self._pricing_from_conn(conn)
            if est_nano is None:
                price = pricing.get(model)  # 미등록 모델은 여기서 BC-E201로 거절(G9)
                est = price.estimate_nano(input_tokens, output_tokens)
                if est > MAX_AMOUNT_NANO:
                    raise MoneyError(f"추정 금액이 단일 금액 상한을 넘습니다: {format_usd(est)}", code="BC-E123")
            else:
                est = self._validate_est(est_nano)
                if not pricing.has(model):
                    # 명시 추정액이 있어도 미등록 모델은 0원 취급하지 않는다(G9).
                    raise PricingError(f"단가표에 등록되지 않은 모델입니다: {model!r}", code="BC-E201")

            reaped = self._reap_locked(conn, ts)

            # 1. 킬 스위치 검사
            placeholders = ",".join("?" for _ in scope_keys_to_check)
            kill_row = conn.execute(
                f"SELECT scope_key, reason FROM kill_switches WHERE scope_key IN ({placeholders}) LIMIT 1",
                scope_keys_to_check,
            ).fetchone()
            if kill_row is not None:
                return GateDecision(
                    allowed=False,
                    reason=f"킬 스위치 활성화 ({_safe(kill_row['scope_key'])}): {_safe(kill_row['reason'])}",
                    code="BC-D001",
                    est_nano=est,
                    reaped=reaped,
                )

            # 2. 쿨다운 검사 (신규·구버전 스코프 키 모두)
            cd_keys = _cooldown_keys(job, model)
            cd_placeholders = ",".join("?" for _ in cd_keys)
            cd_row = conn.execute(
                f"SELECT scope_key, cooldown_until, failures FROM cooldowns "
                f"WHERE scope_key IN ({cd_placeholders}) AND cooldown_until > ? LIMIT 1",
                (*cd_keys, ts),
            ).fetchone()
            if cd_row is not None:
                return GateDecision(
                    allowed=False,
                    reason=f"연속 실패 쿨다운 중 ({_safe(cd_row['scope_key'])}, failures={cd_row['failures']})",
                    code="BC-D002",
                    est_nano=est,
                    reaped=reaped,
                )

            # 3. 멱등키 검사 (진행 중/만료 추정 예약만 재사용 허용, 일반 정산은 거절)
            if idem_key is not None:
                existing = conn.execute(
                    "SELECT id, model, est_nano, state, expires_at, meta_json FROM reservations "
                    "WHERE job = ? AND idem_key = ? AND state != 'void' LIMIT 1",
                    (job, idem_key),
                ).fetchone()
                if existing is not None:
                    if existing["model"] != model or int(existing["est_nano"]) != est:
                        raise UsageError(
                            f"idem_key={idem_key!r} 충돌: 기존 요청과 model/est_nano가 다릅니다",
                            code="BC-U009",
                        )
                    state = str(existing["state"])
                    if state == "reserved" and float(existing["expires_at"]) > ts:
                        return GateDecision(
                            allowed=True,
                            reservation_id=existing["id"],
                            reason="idempotent_hit",
                            code="OK",
                            est_nano=est,
                            reaped=reaped,
                            idempotent_hit=True,
                        )
                    # settled(추정 정산 포함)·만료된 키 재사용은 무과금 반복 호출이 되므로 거절한다(BC-A2).
                    return GateDecision(
                        allowed=False,
                        reservation_id=existing["id"],
                        reason="already_settled",
                        code="BC-D005",
                        est_nano=est,
                        reaped=reaped,
                        idempotent_hit=True,
                    )

            # 4. 다중 스코프 한도 검사
            limits = conn.execute(
                """
                SELECT scope_type, scope_key, window_type, window_sec, max_nano, max_calls
                FROM limits
                WHERE (scope_type='global' AND scope_key='global')
                   OR (scope_type='job' AND scope_key=?)
                   OR (scope_type='model' AND scope_key=?)
                   OR (scope_type='session' AND scope_key=?)
                """,
                (job, model, session),
            ).fetchall()

            usages: list[dict[str, Any]] = []
            for lim in limits:
                stype = lim["scope_type"]
                skey = lim["scope_key"]
                wtype = lim["window_type"]
                wsec = int(lim["window_sec"])
                wstart = _window_start(wtype, wsec, ts, self._tz())

                where = ["started_at >= ?", "started_at <= ?"]
                params: list[Any] = [wstart, ts + CLOCK_SKEW_TOLERANCE_SEC]
                if stype == "job":
                    where.append("job = ?")
                    params.append(skey)
                elif stype == "model":
                    where.append("model = ?")
                    params.append(skey)
                elif stype == "session":
                    where.append("session = ?")
                    params.append(skey)

                row = conn.execute(
                    f"""
                    SELECT
                        COALESCE(SUM(CASE WHEN state='settled' THEN COALESCE(actual_nano, est_nano)
                                          WHEN state='reserved' THEN est_nano ELSE 0 END), 0) AS used_nano,
                        COUNT(*) AS used_calls
                    FROM reservations
                    WHERE {' AND '.join(where)}
                    """,
                    params,
                ).fetchone()
                used_nano = int(row["used_nano"])
                used_calls = int(row["used_calls"])
                max_nano = lim["max_nano"]
                max_calls = lim["max_calls"]

                usages.append(
                    {
                        "scope": f"{stype}:{skey}/{wtype}",
                        "used_nano": used_nano,
                        "max_nano": max_nano,
                        "used_calls": used_calls,
                        "max_calls": max_calls,
                    }
                )
                if max_nano is not None and used_nano + est > int(max_nano):
                    return GateDecision(
                        allowed=False,
                        reason=(
                            f"예산 한도 초과 ({stype}:{_safe(str(skey))}/{wtype}: "
                            f"{format_usd(used_nano + est)} > {format_usd(int(max_nano))})"
                        ),
                        code="BC-D003",
                        est_nano=est,
                        scope_usage=usages,
                        reaped=reaped,
                    )
                if max_calls is not None and used_calls + 1 > int(max_calls):
                    return GateDecision(
                        allowed=False,
                        reason=(
                            f"호출 횟수 한도 초과 ({stype}:{_safe(str(skey))}/{wtype}: "
                            f"{used_calls + 1} > {int(max_calls)})"
                        ),
                        code="BC-D004",
                        est_nano=est,
                        scope_usage=usages,
                        reaped=reaped,
                    )

            # 5. 예약 INSERT
            rid = f"res_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO reservations (
                    id, job, model, session, idem_key, state, est_nano,
                    input_tokens, output_tokens, started_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?)
                """,
                (rid, job, model, session, idem_key, est, input_tokens, output_tokens, ts, ts + ttl),
            )
            return GateDecision(
                allowed=True,
                reservation_id=rid,
                reason="ok",
                code="OK",
                est_nano=est,
                scope_usage=usages,
                reaped=reaped,
            )

    # ------------------------------------------------------------------ 정산/무효
    def settle(self, reservation_id: str, *, actual_nano: int, now: float | None = None) -> dict[str, Any]:
        actual = self._validate_est(actual_nano)
        ts = time.time() if now is None else float(now)
        with self._tx() as conn:
            row = conn.execute(
                "SELECT state, actual_nano, est_nano, expires_at, meta_json FROM reservations WHERE id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                raise ReservationError(f"예약을 찾을 수 없습니다: {reservation_id}", code="BC-E301")
            state = str(row["state"])
            if state == "settled":
                if _estimated(row["meta_json"]):
                    # reap(settle_est)로 추정 정산된 행 → 실측값으로 교체(§6.5, BC-W030).
                    # 같은 금액이어도 estimated 표시를 지워 drift 표본에 들어가게 한다.
                    conn.execute(
                        "UPDATE reservations SET actual_nano=?, settled_at=?, meta_json='{}' "
                        "WHERE id=? AND state='settled'",
                        (actual, ts, reservation_id),
                    )
                    return {
                        "id": reservation_id,
                        "state": "settled",
                        "actual_nano": actual,
                        "idempotent": False,
                        "reconciled": True,
                        "warnings": ["BC-W030: 만료 추정 정산을 실측값으로 교체했습니다"],
                    }
                if int(row["actual_nano"]) == actual:
                    return {
                        "id": reservation_id,
                        "state": "settled",
                        "actual_nano": actual,
                        "idempotent": True,
                        "reconciled": False,
                        "warnings": [],
                    }
                raise ReservationError(f"이미 다른 금액으로 정산된 예약입니다: {reservation_id}", code="BC-E302")
            if state == "void":
                raise ReservationError(f"이미 무효화된 예약입니다: {reservation_id}", code="BC-E303")
            conn.execute(
                "UPDATE reservations SET state='settled', actual_nano=?, settled_at=? WHERE id=?",
                (actual, ts, reservation_id),
            )
            warnings: list[str] = []
            if float(row["expires_at"]) <= ts:
                warnings.append("BC-W030: 만료된 예약을 정산했습니다")
            return {
                "id": reservation_id,
                "state": "settled",
                "actual_nano": actual,
                "idempotent": False,
                "reconciled": False,
                "warnings": warnings,
            }

    def void(self, reservation_id: str, *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self._tx() as conn:
            row = conn.execute("SELECT state FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            if row is None:
                raise ReservationError(f"예약을 찾을 수 없습니다: {reservation_id}", code="BC-E301")
            state = str(row["state"])
            if state == "void":
                return {"id": reservation_id, "state": "void", "idempotent": True}
            if state == "settled":
                raise ReservationError(f"이미 정산된 예약은 void할 수 없습니다: {reservation_id}", code="BC-E302")
            conn.execute("UPDATE reservations SET state='void', settled_at=? WHERE id=?", (ts, reservation_id))
            return {"id": reservation_id, "state": "void", "idempotent": False}

    # ------------------------------------------------------------------ 쿨다운
    def record_failure(
        self,
        *,
        job: str,
        model: str = "",
        threshold: int = 3,
        cooldown_sec: float = 60.0,
        error: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        job = _clean_name(job, "job")
        model = model.strip() if isinstance(model, str) else model
        if model:
            model = normalize_model(model)
        try:
            threshold = int(threshold)
            cooldown = float(cooldown_sec)
        except (TypeError, ValueError) as exc:
            raise UsageError("threshold/cooldown_sec 값이 올바르지 않습니다", code="BC-U005") from exc
        if threshold < 1:
            raise UsageError("threshold는 1 이상이어야 합니다", code="BC-U005")
        if not math.isfinite(cooldown) or cooldown <= 0:
            raise UsageError("cooldown_sec는 0보다 커야 합니다", code="BC-U005")
        ts = time.time() if now is None else float(now)
        scope_key = f"job:model\x1f{job}\x1f{model}" if model else f"job\x1f{job}"
        with self._tx() as conn:
            row = conn.execute("SELECT failures FROM cooldowns WHERE scope_key = ?", (scope_key,)).fetchone()
            failures = (int(row["failures"]) if row else 0) + 1
            until = ts + cooldown if failures >= threshold else 0.0
            conn.execute(
                """
                INSERT INTO cooldowns (scope_key, failures, cooldown_until, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    failures=excluded.failures,
                    cooldown_until=excluded.cooldown_until,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (scope_key, failures, until, _safe(error)[:200], ts),
            )
            return {"scope_key": scope_key, "failures": failures, "cooldown_until": until}

    def record_ok(self, *, job: str, model: str = "", now: float | None = None) -> dict[str, Any]:
        job = _clean_name(job, "job")
        model = model.strip() if isinstance(model, str) else model
        if model:
            model = normalize_model(model)
        ts = time.time() if now is None else float(now)
        keys = _cooldown_keys(job, model)
        with self._tx() as conn:
            for key in keys:
                conn.execute(
                    "UPDATE cooldowns SET failures=0, cooldown_until=0, updated_at=? WHERE scope_key=?",
                    (ts, key),
                )
        return {"reset": keys}

    # ------------------------------------------------------------------ 보고
    def drift(self, *, job: str | None = None, model: str | None = None) -> dict[str, Any]:
        if job is not None:
            job = _clean_name(job, "job")
        if model is not None:
            model = normalize_model(model)
        conn = self._open_connection(write=False)
        try:
            where = ["state='settled'", "actual_nano IS NOT NULL"]
            params: list[Any] = []
            if job:
                where.append("job = ?")
                params.append(job)
            if model:
                where.append("model = ?")
                params.append(model)
            rows = conn.execute(
                f"SELECT est_nano, actual_nano, meta_json FROM reservations WHERE {' AND '.join(where)}",
                params,
            ).fetchall()
        finally:
            conn.close()

        ratios: list[float] = []
        tot_est = 0
        tot_act = 0
        counted = 0
        skipped_estimated = 0
        for r in rows:
            if _estimated(r["meta_json"]):
                # 아직 실측으로 교체되지 않은 만료 추정 정산은 drift 표본에서 뺀다(비율 1.0 오염 방지).
                skipped_estimated += 1
                continue
            est = int(r["est_nano"])
            act = int(r["actual_nano"])
            tot_est += est
            tot_act += act
            counted += 1
            if est > 0:
                ratios.append(act / est)
        ratios.sort()

        def _pct(vals: list[float], p: float) -> float | None:
            if not vals:
                return None
            idx = min(len(vals) - 1, max(0, int((len(vals) - 1) * p + 0.5)))
            return round(vals[idx], 4)

        return {
            "count": counted,
            "skipped_estimated": skipped_estimated,
            "total_est_nano": tot_est,
            "total_actual_nano": tot_act,
            "p50_ratio": _pct(ratios, 0.5),
            "p90_ratio": _pct(ratios, 0.9),
        }

    def status(self) -> dict[str, Any]:
        now = time.time()
        conn = self._open_connection(write=False)
        try:
            limits = [dict(r) for r in conn.execute("SELECT * FROM limits").fetchall()]
            kills = [dict(r) for r in conn.execute("SELECT * FROM kill_switches").fetchall()]
            cooldowns = [
                dict(r)
                for r in conn.execute("SELECT * FROM cooldowns WHERE cooldown_until > ?", (now,)).fetchall()
            ]
            counts = {
                r["state"]: int(r["cnt"])
                for r in conn.execute("SELECT state, COUNT(*) AS cnt FROM reservations GROUP BY state").fetchall()
            }
            app_id, uv = self._read_identity(conn)
        finally:
            conn.close()
        return {
            "db": str(self.db_path),
            "application_id": hex(app_id),
            "schema_version": uv,
            "timezone": str(self.timezone_name or "system-local"),
            "limits": limits,
            "kill_switches": kills,
            "active_cooldowns": cooldowns,
            "reservations": counts,
        }

    # ------------------------------------------------------------------ doctor
    def doctor(self) -> dict[str, Any]:
        """대상 DB의 존재·신원·무결성·읽기/쓰기 가능 여부를 실제로 점검한다."""
        checks: list[dict[str, Any]] = []

        def add(cid: str, name: str, status: str, detail: str = "") -> None:
            checks.append({"id": cid, "name": name, "status": status, "detail": detail})

        if not self.db_path.exists():
            add("D01", "DB 파일 존재", "FAIL", f"파일이 없습니다: {self.db_path} (`budgetctl init`)")
            return self._doctor_result(checks)
        add("D01", "DB 파일 존재", "OK", str(self.db_path))

        try:
            conn = sqlite3.connect(
                f"file:{quote(self.db_path.resolve().as_posix(), safe='/:')}?mode=ro",
                uri=True,
                timeout=max(0.05, self.busy_timeout_ms / 1000.0),
                isolation_level=None,
            )
        except sqlite3.Error as exc:
            add("D02", "파일 열기", "FAIL", str(_as_store_error(exc).message))
            return self._doctor_result(checks)
        conn.row_factory = sqlite3.Row
        try:
            try:
                conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            except sqlite3.Error as exc:
                add("D02", "무결성 검사", "FAIL", str(_as_store_error(exc).message))
                return self._doctor_result(checks)
            if integrity.lower() == "ok":
                add("D02", "무결성 검사", "OK", "ok")
            else:
                add("D02", "무결성 검사", "FAIL", integrity[:300])

            app_id, uv = self._read_identity(conn)
            if app_id == APPLICATION_ID:
                add("D03", "application_id", "OK", hex(app_id))
            else:
                add("D03", "application_id", "FAIL", f"{hex(app_id)} (budgetctl={hex(APPLICATION_ID)})")
            if uv == SCHEMA_VERSION:
                add("D04", "user_version", "OK", str(uv))
            elif uv > SCHEMA_VERSION:
                add("D04", "user_version", "FAIL", f"DB={uv} > 도구={SCHEMA_VERSION} (BC-S503)")
            else:
                add("D04", "user_version", "FAIL", f"DB={uv} < 도구={SCHEMA_VERSION} (init 필요)")

            tables = self._user_tables(conn)
            missing_tables = REQUIRED_TABLES - tables
            if missing_tables:
                add("D05", "필수 표", "FAIL", "누락: " + ", ".join(sorted(missing_tables)))
            else:
                add("D05", "필수 표", "OK", ", ".join(sorted(REQUIRED_TABLES)))

            missing_columns: list[str] = []
            for table, required in REQUIRED_COLUMNS.items():
                if table not in tables:
                    continue
                have = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
                missing_columns.extend(f"{table}.{col}" for col in sorted(required - have))
            if missing_columns:
                add("D06", "필수 열", "FAIL", "누락: " + ", ".join(missing_columns[:8]))
            else:
                add("D06", "필수 열", "OK", "요구 열 존재")

            try:
                mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            except sqlite3.Error:
                mode = "unknown"
            if mode == "wal":
                add("D07", "journal_mode", "OK", mode)
            else:
                add("D07", "journal_mode", "WARN", f"{mode} (권장: wal)")

            try:
                pricing_rows = int(conn.execute("SELECT COUNT(*) FROM pricing").fetchone()[0])
            except sqlite3.Error:
                pricing_rows = 0
            if pricing_rows == 0:
                add("D08", "단가표", "WARN", "DB 단가표가 비어 있음 — 내장 기본 시드 사용 중 (`budgetctl price set`)")
            else:
                add("D08", "단가표", "OK", f"{pricing_rows}개 모델")

            try:
                resolved = self._tz()
            except BudgetError as exc:
                add("D10", "시간대", "FAIL", exc.message)
            else:
                resolved_name = getattr(resolved, "key", None) or str(resolved)
                if self.timezone_name and resolved_name != self.timezone_name:
                    add(
                        "D10",
                        "시간대",
                        "WARN",
                        f"'{self.timezone_name}' tz database 없음 — {resolved_name} 사용 중 (`--timezone` 확인)",
                    )
                else:
                    add("D10", "시간대", "OK", resolved_name)
        finally:
            conn.close()

        # 쓰기 가능 여부: BEGIN IMMEDIATE 후 즉시 롤백(데이터 변경 없음)
        try:
            wconn = sqlite3.connect(
                str(self.db_path),
                timeout=max(0.05, self.busy_timeout_ms / 1000.0),
                isolation_level=None,
            )
            try:
                wconn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
                wconn.execute("BEGIN IMMEDIATE")
                wconn.execute("ROLLBACK")
                add("D09", "쓰기 가능", "OK", "BEGIN IMMEDIATE/ROLLBACK")
            finally:
                wconn.close()
        except sqlite3.Error as exc:
            add("D09", "쓰기 가능", "FAIL", str(_as_store_error(exc).message))

        return self._doctor_result(checks)

    @staticmethod
    def _doctor_result(checks: list[dict[str, Any]]) -> dict[str, Any]:
        failed = [c["id"] for c in checks if c["status"] == "FAIL"]
        warnings = [c["id"] for c in checks if c["status"] == "WARN"]
        return {"ok": not failed, "checks": checks, "failed": failed, "warnings": warnings}


def format_duration(seconds: float) -> str:
    seconds = float(seconds)
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{int(seconds // 3600)}시간"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}분"
    return f"{seconds:g}초"
