"""SQLite WAL 기반 AI 예산 원장: BEGIN IMMEDIATE 게이팅, 멱등성, 쿨다운, 킬 스위치, drift."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator
import uuid

from .errors import (
    ConfigError,
    IntegrityError,
    ReservationError,
    StoreBusy,
    StoreError,
    UsageError,
)
from .money import format_usd
from .pricing import PricingTable

APPLICATION_ID = 0x42554354  # 'BUCT'
SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS limits (
    scope_type TEXT NOT NULL,
    scope_key TEXT NOT NULL,
    window_type TEXT NOT NULL,
    window_sec INTEGER NOT NULL DEFAULT 0,
    max_nano INTEGER,
    max_calls INTEGER,
    updated_at REAL NOT NULL,
    PRIMARY KEY (scope_type, scope_key, window_type, window_sec)
);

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
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_reservations_idem
    ON reservations (job, idem_key)
    WHERE idem_key IS NOT NULL AND state != 'void';

CREATE INDEX IF NOT EXISTS idx_reservations_window
    ON reservations (state, started_at);

CREATE TABLE IF NOT EXISTS cooldowns (
    scope_key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    cooldown_until REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS kill_switches (
    scope_key TEXT PRIMARY KEY,
    reason TEXT NOT NULL DEFAULT '',
    activated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pricing (
    model TEXT PRIMARY KEY,
    input_nano_per_1m INTEGER NOT NULL,
    output_nano_per_1m INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _window_start(window_type: str, window_sec: int, now: float) -> float:
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    if window_type == "day":
        return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()
    if window_type == "month":
        return datetime(dt.year, dt.month, 1, tzinfo=timezone.utc).timestamp()
    if window_type == "rolling":
        return now - max(1, int(window_sec))
    if window_type == "total":
        return 0.0
    raise ConfigError([f"지원하지 않는 window_type: {window_type}"], code="BC-E101")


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
        reap_policy: str = "settle_est",
    ) -> None:
        self.db_path = Path(db_path)
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.default_ttl_sec = float(default_ttl_sec)
        if reap_policy not in ("settle_est", "void"):
            raise ConfigError([f"잘못된 reap_policy: {reap_policy}"], code="BC-E101")
        self.reap_policy = reap_policy

    def _connect(self, *, write: bool = True) -> sqlite3.Connection:
        if write:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=max(0.1, self.busy_timeout_ms / 1000.0),
                isolation_level=None,
                check_same_thread=False,
            )
        except sqlite3.DatabaseError as exc:
            raise IntegrityError(f"DB 열기 실패: {exc}", code="BC-S504") from exc
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            if app_id != 0 and app_id != APPLICATION_ID:
                conn.close()
                raise IntegrityError(
                    f"다른 도구의 SQLite DB입니다 (application_id={hex(app_id)})",
                    code="BC-S404",
                )
        except sqlite3.DatabaseError as exc:
            conn.close()
            raise IntegrityError(f"DB 파일이 손상되었습니다: {exc}", code="BC-S504") from exc
        return conn

    @contextmanager
    def _tx(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self._connect(write=True)
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise StoreBusy(f"DB 잠금 경합 초과: {exc}", code="BC-S501") from exc
            raise StoreError(f"DB 작업 실패: {exc}", code="BC-S500") from exc
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect(write=True)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        finally:
            conn.close()
        with self._tx(immediate=True) as conn:
            conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.executescript(SCHEMA_SQL)

    def set_limit(
        self,
        *,
        scope_type: str,
        scope_key: str,
        window_type: str = "day",
        window_sec: int = 0,
        max_nano: int | None = None,
        max_calls: int | None = None,
    ) -> None:
        if scope_type not in ("global", "job", "model", "session"):
            raise ConfigError([f"잘못된 scope_type: {scope_type}"], code="BC-E101")
        _window_start(window_type, window_sec, time.time())
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO limits (scope_type, scope_key, window_type, window_sec, max_nano, max_calls, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_type, scope_key, window_type, window_sec)
                DO UPDATE SET max_nano=excluded.max_nano, max_calls=excluded.max_calls, updated_at=excluded.updated_at
                """,
                (scope_type, scope_key, window_type, int(window_sec), max_nano, max_calls, time.time()),
            )

    def set_price(self, model: str, input_nano_per_1m: int, output_nano_per_1m: int) -> None:
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO pricing (model, input_nano_per_1m, output_nano_per_1m, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(model) DO UPDATE SET
                    input_nano_per_1m=excluded.input_nano_per_1m,
                    output_nano_per_1m=excluded.output_nano_per_1m,
                    updated_at=excluded.updated_at
                """,
                (model, int(input_nano_per_1m), int(output_nano_per_1m), time.time()),
            )

    def load_pricing(self) -> PricingTable:
        table = PricingTable()
        if not self.db_path.exists():
            return table
        conn = self._connect(write=False)
        try:
            rows = conn.execute("SELECT model, input_nano_per_1m, output_nano_per_1m FROM pricing").fetchall()
            for r in rows:
                table.set_price(r["model"], int(r["input_nano_per_1m"]), int(r["output_nano_per_1m"]))
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
        return table

    def _reap_locked(self, conn: sqlite3.Connection, now: float) -> int:
        if self.reap_policy == "void":
            cur = conn.execute(
                "UPDATE reservations SET state='void', settled_at=? WHERE state='reserved' AND expires_at <= ?",
                (now, now),
            )
        else:
            cur = conn.execute(
                "UPDATE reservations SET state='settled', actual_nano=est_nano, settled_at=? WHERE state='reserved' AND expires_at <= ?",
                (now, now),
            )
        return cur.rowcount

    def reap_expired(self, *, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        with self._tx(immediate=True) as conn:
            return self._reap_locked(conn, ts)

    def kill(self, scope_key: str = "global", reason: str = "") -> None:
        with self._tx(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO kill_switches (scope_key, reason, activated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET reason=excluded.reason, activated_at=excluded.activated_at
                """,
                (scope_key, reason, time.time()),
            )

    def unkill(self, scope_key: str = "global") -> None:
        with self._tx(immediate=True) as conn:
            conn.execute("DELETE FROM kill_switches WHERE scope_key = ?", (scope_key,))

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
        if not job:
            raise UsageError("job은 비어 있을 수 없습니다", code="BC-U002")
        if est_nano is None:
            pt = self.load_pricing()
            est = pt.get(model).estimate_nano(input_tokens, output_tokens)
        else:
            if est_nano < 0:
                raise UsageError("est_nano는 0 이상이어야 합니다", code="BC-U003")
            est = int(est_nano)

        ts = time.time() if now is None else float(now)
        ttl = float(self.default_ttl_sec if ttl_sec is None else ttl_sec)
        scope_keys_to_check = ["global", f"job:{job}", f"model:{model}"]
        if session:
            scope_keys_to_check.append(f"session:{session}")

        with self._tx(immediate=True) as conn:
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
                    reason=f"킬 스위치 활성화 ({kill_row['scope_key']}): {kill_row['reason']}",
                    code="BC-D001",
                    est_nano=est,
                    reaped=reaped,
                )

            # 2. 쿨다운 검사
            cd_keys = [f"job:{job}", f"job_model:{job}:{model}"]
            cd_row = conn.execute(
                "SELECT scope_key, cooldown_until, failures FROM cooldowns WHERE scope_key IN (?, ?) AND cooldown_until > ? LIMIT 1",
                (cd_keys[0], cd_keys[1], ts),
            ).fetchone()
            if cd_row is not None:
                return GateDecision(
                    allowed=False,
                    reason=f"연속 실패 쿨다운 중 ({cd_row['scope_key']}, failures={cd_row['failures']})",
                    code="BC-D002",
                    est_nano=est,
                    reaped=reaped,
                )

            # 3. 멱등키 검사
            if idem_key is not None:
                existing = conn.execute(
                    "SELECT id, model, est_nano FROM reservations WHERE job = ? AND idem_key = ? AND state != 'void' LIMIT 1",
                    (job, idem_key),
                ).fetchone()
                if existing is not None:
                    if existing["model"] != model or int(existing["est_nano"]) != est:
                        raise UsageError(
                            f"idem_key={idem_key!r} 충돌: 기존 요청과 model/est_nano가 다릅니다",
                            code="BC-U009",
                        )
                    return GateDecision(
                        allowed=True,
                        reservation_id=existing["id"],
                        reason="idempotent_hit",
                        code="OK",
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
                wstart = _window_start(wtype, wsec, ts)

                where = ["state IN ('reserved', 'settled')", "started_at >= ?"]
                params: list[Any] = [wstart]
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
                        COALESCE(SUM(CASE WHEN state='settled' THEN COALESCE(actual_nano, est_nano) ELSE est_nano END), 0) AS used_nano,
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
                        reason=f"예산 한도 초과 ({stype}:{skey}/{wtype}: {format_usd(used_nano + est)} > {format_usd(int(max_nano))})",
                        code="BC-D003",
                        est_nano=est,
                        scope_usage=usages,
                        reaped=reaped,
                    )
                if max_calls is not None and used_calls + 1 > int(max_calls):
                    return GateDecision(
                        allowed=False,
                        reason=f"호출 횟수 한도 초과 ({stype}:{skey}/{wtype}: {used_calls + 1} > {int(max_calls)})",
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

    def settle(self, reservation_id: str, *, actual_nano: int, now: float | None = None) -> dict[str, Any]:
        if actual_nano < 0:
            raise UsageError("actual_nano는 0 이상이어야 합니다", code="BC-U003")
        ts = time.time() if now is None else float(now)
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT state, actual_nano FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            if row is None:
                raise ReservationError(f"예약을 찾을 수 없습니다: {reservation_id}", code="BC-E301")
            if row["state"] == "settled":
                if int(row["actual_nano"]) == int(actual_nano):
                    return {"id": reservation_id, "state": "settled", "actual_nano": int(actual_nano), "idempotent": True}
                raise ReservationError(f"이미 다른 금액으로 정산된 예약입니다: {reservation_id}", code="BC-E302")
            if row["state"] == "void":
                raise ReservationError(f"이미 무효화된 예약입니다: {reservation_id}", code="BC-E303")
            conn.execute(
                "UPDATE reservations SET state='settled', actual_nano=?, settled_at=? WHERE id=?",
                (int(actual_nano), ts, reservation_id),
            )
            return {"id": reservation_id, "state": "settled", "actual_nano": int(actual_nano), "idempotent": False}

    def void(self, reservation_id: str, *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT state FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            if row is None:
                raise ReservationError(f"예약을 찾을 수 없습니다: {reservation_id}", code="BC-E301")
            if row["state"] == "void":
                return {"id": reservation_id, "state": "void", "idempotent": True}
            if row["state"] == "settled":
                raise ReservationError(f"이미 정산된 예약은 void할 수 없습니다: {reservation_id}", code="BC-E302")
            conn.execute("UPDATE reservations SET state='void', settled_at=? WHERE id=?", (ts, reservation_id))
            return {"id": reservation_id, "state": "void", "idempotent": False}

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
        ts = time.time() if now is None else float(now)
        scope_key = f"job_model:{job}:{model}" if model else f"job:{job}"
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT failures FROM cooldowns WHERE scope_key = ?", (scope_key,)).fetchone()
            failures = (int(row["failures"]) if row else 0) + 1
            until = ts + float(cooldown_sec) if failures >= threshold else 0.0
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
                (scope_key, failures, until, error[:200], ts),
            )
            return {"scope_key": scope_key, "failures": failures, "cooldown_until": until}

    def record_ok(self, *, job: str, model: str = "", now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        keys = [f"job:{job}"]
        if model:
            keys.append(f"job_model:{job}:{model}")
        with self._tx(immediate=True) as conn:
            for k in keys:
                conn.execute(
                    "UPDATE cooldowns SET failures=0, cooldown_until=0, updated_at=? WHERE scope_key=?",
                    (ts, k),
                )
        return {"reset": keys}

    def drift(self, *, job: str | None = None, model: str | None = None) -> dict[str, Any]:
        conn = self._connect(write=False)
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
                f"SELECT est_nano, actual_nano FROM reservations WHERE {' AND '.join(where)}",
                params,
            ).fetchall()
        finally:
            conn.close()

        ratios: list[float] = []
        tot_est = 0
        tot_act = 0
        for r in rows:
            est = int(r["est_nano"])
            act = int(r["actual_nano"])
            tot_est += est
            tot_act += act
            if est > 0:
                ratios.append(act / est)
        ratios.sort()

        def _pct(vals: list[float], p: float) -> float | None:
            if not vals:
                return None
            idx = min(len(vals) - 1, max(0, int((len(vals) - 1) * p + 0.5)))
            return round(vals[idx], 4)

        return {
            "count": len(rows),
            "total_est_nano": tot_est,
            "total_actual_nano": tot_act,
            "p50_ratio": _pct(ratios, 0.5),
            "p90_ratio": _pct(ratios, 0.9),
        }

    def status(self) -> dict[str, Any]:
        now = time.time()
        conn = self._connect(write=False)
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
        finally:
            conn.close()
        return {"limits": limits, "kill_switches": kills, "active_cooldowns": cooldowns, "reservations": counts}
