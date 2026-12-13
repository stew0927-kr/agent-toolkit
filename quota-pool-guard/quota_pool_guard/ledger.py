"""원장 — 유일하게 쓰기 트랜잭션을 조립한다 (`docs/PLAN.md` §4.8).

`BEGIN IMMEDIATE` 밖에서 쓰지 않는다. 거절(`hold`/`fail_closed`)은 예외가 아니다.
"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import checklist, schema
from .burn import (
    baseline as baseline_avg,
    day_buckets,
    detect_spike,
    pair_points,
    pick_top,
    project,
    score_causes,
)
from .clock import Clock, SystemClock
from .config import Config, RoutineBinding, load_config, resolve_db_path
from .errors import HoldError, InputError, IntegrityError, PolicyError, StoreError, UsageError
from .ingest import (
    PoolMapping,
    ReaderStats,
    budgetctl_summary,
    circuit_breaker_open,
    iter_budgetctl,
    iter_cron_guard,
    iter_headless,
    iter_prefix_audit,
    seal,
    source_name,
)
from .jsonio import dumps, sha256_hex
from .models import (
    POLICY_VERSION,
    STATUS_SCHEMA,
    Allocation,
    Anomaly,
    BurnSummary,
    CauseScore,
    Decision,
    DoctorReport,
    EventInput,
    FreezeEffect,
    FreezeResult,
    Hold,
    IngestCounts,
    IngestResult,
    InitResult,
    Plan,
    Pool,
    PoolStatus,
    Report,
    Snapshot,
    SnapshotInput,
    SnapshotResult,
    UnfreezeResult,
    WindowReading,
)
from .policy import allocate, decide, hold_expiry, ladder_for
from .store import APPLICATION_ID, SCHEMA_VERSION, Store, _as_store_error
from .timeutil import (
    day_start as _day_start,
    human_age,
    iso_parse,
    iso_z,
    next_day,
    prev_day,
)
from .units import PPM_FULL, format_pct, parse_pct, ratio_ppm, remaining_ppm

MAX_NOTE = 200
MAX_REASON = 500
MAX_SCOPE_JSON = 8_000
MAX_PAYLOAD_JSON = 16_000
WEEK_SECONDS = 604_800


def _new_id() -> str:
    return uuid.uuid4().hex


def _parse_since(value: str | int, now: int, tz: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip()
    if not text:
        raise UsageError(code="QPG-E109", detail=str(value))
    lowered = text.lower()
    if lowered.endswith("d") and lowered[:-1].isdigit():
        return now - int(lowered[:-1]) * 86_400
    if lowered.endswith("h") and lowered[:-1].isdigit():
        return now - int(lowered[:-1]) * 3_600
    if lowered.endswith("w") and lowered[:-1].isdigit():
        return now - int(lowered[:-1]) * WEEK_SECONDS
    try:
        return iso_parse(text, tz, field="since")
    except UsageError:
        raise UsageError(code="QPG-E109", detail=str(value)) from None


def _check_text(value: str | None, *, limit: int, field: str, code: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise UsageError(code=code, detail=f"{field} 타입")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise UsageError(code=code, detail=f"{field}에 제어문자가 있습니다")
    if len(value) > limit:
        raise UsageError(code="QPG-E110", detail=f"{field} {len(value)}자 > {limit}")
    return value


class QpgLedger:
    """원장 하나. 스레드 안전하지 않다(프로세스·스레드마다 자기 연결)."""

    def __init__(self, store: Store, config: Config, *, clock: Clock | None = None) -> None:
        self.store = store
        self.config = config
        self.clock = clock or SystemClock()
        self.tz = config.tz
        self._warnings: list[str] = []

    # --- 열기 ---------------------------------------------------------
    @classmethod
    def open(
        cls,
        path: str | Path | None = None,
        *,
        config: Config | None = None,
        clock: Clock | None = None,
        create: bool = False,
        read_only: bool = False,
    ) -> "QpgLedger":
        cfg = config or load_config()
        target = Path(path) if path is not None else Path(cfg.db_path)
        store = Store.connect(
            target,
            create=create,
            busy_timeout_ms=cfg.busy_timeout_ms,
            read_only=read_only,
            retry=None,
        )
        if not create:
            store.require_ready()
        return cls(store, cfg, clock=clock)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "QpgLedger":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- 공통 ---------------------------------------------------------
    @property
    def now(self) -> int:
        return int(self.clock.now())

    def take_warnings(self) -> list[str]:
        out = sorted(set(self._warnings))
        self._warnings = []
        return out

    def _warn(self, code: str) -> None:
        self._warnings.append(code)

    def _con(self) -> sqlite3.Connection:
        return self.store.raw

    # --- init ---------------------------------------------------------
    def init(self) -> InitResult:
        now = self.now
        created = self.store.state != "ok"
        pool_rows = self.config.pools

        def _work(con: sqlite3.Connection) -> tuple[int, str]:
            for statement in schema.CORE_STATEMENTS:
                con.execute(statement)
            con.execute(f"PRAGMA application_id={APPLICATION_ID}")
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            now_ms = now * 1000
            for key, value in (
                ("created_at", str(now)),
                ("policy_version", POLICY_VERSION),
                ("schema", "qpg-chain/1"),
            ):
                exists = con.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone()
                if exists is None:
                    con.execute(
                        "INSERT INTO meta (key, value, updated_at) VALUES (?,?,?)",
                        (key, value, now_ms),
                    )
            for row in pool_rows:
                exists = con.execute("SELECT 1 FROM pools WHERE pool = ?", (row.pool,)).fetchone()
                if exists is None:
                    con.execute(
                        "INSERT INTO pools (pool, weight_ppm, reserve_ppm, priority, enabled, updated_at)"
                        " VALUES (?,?,?,?,?,?)",
                        (row.pool, row.weight_ppm, row.reserve_ppm, row.priority,
                         1 if row.enabled else 0, now),
                    )
            return self.store.append_chain_in(
                con, "init", "db", sha256_hex(schema.SCHEMA_SQL), now
            )

        seq, digest = self.store.transaction(_work)
        self.store.state = "ok"
        return InitResult(
            created=created,
            db=str(self.store.path),
            schema_version=self.store.user_version(),
            tables=len(self.store.table_names() & set(schema.TABLE_NAMES)),
            views=len(self.store.view_names() & set(schema.VIEW_NAMES)),
            triggers=len(self.store.trigger_names() & set(schema.TRIGGER_NAMES)),
            pools=self.store.count("pools"),
            chain_seq=seq,
            chain_hash=digest,
        )

    # --- 스냅샷 -------------------------------------------------------
    def _row_to_snapshot(self, row: Mapping[str, Any]) -> Snapshot:
        return Snapshot(
            snapshot_id=str(row["snapshot_id"]),
            captured_at=int(row["captured_at"]),
            weekly_used_ppm=None if row["weekly_used_ppm"] is None else int(row["weekly_used_ppm"]),
            session_used_ppm=None if row["session_used_ppm"] is None else int(row["session_used_ppm"]),
            weekly_reset_at=None if row["weekly_reset_at"] is None else int(row["weekly_reset_at"]),
            session_reset_at=None if row["session_reset_at"] is None else int(row["session_reset_at"]),
            promo_credit_micro=None if row["promo_credit_micro"] is None else int(row["promo_credit_micro"]),
            plan_limit_micro=None if row["plan_limit_micro"] is None else int(row["plan_limit_micro"]),
            paid_credit_micro=None if row["paid_credit_micro"] is None else int(row["paid_credit_micro"]),
            source=str(row["source"]),
            source_ref=None if row["source_ref"] is None else str(row["source_ref"]),
            note=None if row["note"] is None else str(row["note"]),
            origin_sha256=str(row["origin_sha256"]),
            created_ms=int(row["created_ms"]),
        )

    def record_snapshot(self, inp: SnapshotInput) -> SnapshotResult:
        now = self.now
        if inp.source not in ("manual", "import", "budgetctl", "headless", "prefix_guard"):
            raise UsageError(code="QPG-E105", detail=f"--source {inp.source}")
        note = _check_text(inp.note, limit=MAX_NOTE, field="note", code="QPG-E322")
        if inp.source_ref is not None and len(inp.source_ref) > 1024:
            raise UsageError(code="QPG-E323", detail="source_ref")
        if inp.weekly_used_ppm is None and inp.session_used_ppm is None:
            raise UsageError(code="QPG-E113")
        for field_name, value in (
            ("weekly_used_ppm", inp.weekly_used_ppm),
            ("session_used_ppm", inp.session_used_ppm),
        ):
            if value is not None and (isinstance(value, bool) or not 0 <= int(value) <= PPM_FULL):
                raise UsageError(code="QPG-E304", detail=f"{field_name}={value}")
        if inp.captured_at > now + 86_400:
            raise UsageError(code="QPG-E307", detail=f"captured_at={inp.captured_at}")
        warnings: list[str] = []
        if inp.captured_at > now:
            warnings.append("QPG-W018")
        origin = inp.origin_sha256()

        def _work(con: sqlite3.Connection) -> tuple[Snapshot, bool, Snapshot | None, int | None]:
            latest_row = con.execute(
                "SELECT * FROM snapshots ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1"
            ).fetchone()
            latest = None if latest_row is None else self._row_to_snapshot(latest_row)
            existing = con.execute(
                "SELECT * FROM snapshots WHERE origin_sha256 = ?", (origin,)
            ).fetchone()
            if existing is not None:
                return self._row_to_snapshot(existing), True, latest, None
            snapshot_id = _new_id()
            con.execute(
                "INSERT INTO snapshots (snapshot_id, captured_at, weekly_used_ppm, session_used_ppm,"
                " weekly_reset_at, session_reset_at, promo_credit_micro, plan_limit_micro,"
                " paid_credit_micro, source, source_ref, note, origin_sha256, created_ms)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    snapshot_id,
                    int(inp.captured_at),
                    inp.weekly_used_ppm,
                    inp.session_used_ppm,
                    inp.weekly_reset_at,
                    inp.session_reset_at,
                    inp.promo_credit_micro,
                    inp.plan_limit_micro,
                    inp.paid_credit_micro,
                    inp.source,
                    inp.source_ref,
                    note,
                    origin,
                    now * 1000,
                ),
            )
            row = con.execute("SELECT * FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
            snapshot = self._row_to_snapshot(row)
            seq, _ = self.store.append_chain_in(
                con, "snapshot", snapshot_id, sha256_hex(dumps(snapshot.to_dict())), now
            )
            return snapshot, False, latest, seq

        snapshot, deduplicated, previous, chain_seq = self.store.transaction(_work)
        if deduplicated:
            warnings.append("QPG-W002")
        else:
            if previous is not None and snapshot.captured_at < previous.captured_at:
                warnings.append("QPG-W001")
            if (
                previous is not None
                and snapshot.session_used_ppm is not None
                and previous.session_used_ppm is not None
                and snapshot.session_used_ppm < previous.session_used_ppm
            ):
                warnings.append("QPG-W009")
            if (
                previous is not None
                and snapshot.weekly_used_ppm is not None
                and previous.weekly_used_ppm is not None
                and snapshot.weekly_used_ppm < previous.weekly_used_ppm
            ):
                warnings.append("QPG-W008")
        self._warnings.extend(warnings)
        return SnapshotResult(
            snapshot=snapshot,
            deduplicated=deduplicated,
            previous=previous,
            warnings=tuple(sorted(set(warnings))),
            chain_seq=chain_seq,
        )

    def list_snapshots(self, *, limit: int = 20) -> tuple[Snapshot, ...]:
        def _work(con: sqlite3.Connection) -> tuple[Snapshot, ...]:
            rows = con.execute(
                "SELECT * FROM snapshots ORDER BY captured_at DESC, snapshot_id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return tuple(self._row_to_snapshot(row) for row in rows)

        return self.store.read(_work)

    def latest_weekly(self) -> WindowReading | None:
        def _work(con: sqlite3.Connection) -> WindowReading | None:
            row = con.execute(
                "SELECT snapshot_id, captured_at, weekly_used_ppm, weekly_reset_at, source"
                " FROM snapshots WHERE weekly_used_ppm IS NOT NULL"
                " ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            return WindowReading(
                window="weekly",
                used_ppm=int(row["weekly_used_ppm"]),
                captured_at=int(row["captured_at"]),
                reset_at=None if row["weekly_reset_at"] is None else int(row["weekly_reset_at"]),
                snapshot_id=str(row["snapshot_id"]),
                source=str(row["source"]),
            )

        return self.store.read(_work)

    def latest_session(self) -> WindowReading | None:
        def _work(con: sqlite3.Connection) -> WindowReading | None:
            row = con.execute(
                "SELECT snapshot_id, captured_at, session_used_ppm, session_reset_at, source"
                " FROM snapshots WHERE session_used_ppm IS NOT NULL"
                " ORDER BY captured_at DESC, snapshot_id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            return WindowReading(
                window="session5h",
                used_ppm=int(row["session_used_ppm"]),
                captured_at=int(row["captured_at"]),
                reset_at=None if row["session_reset_at"] is None else int(row["session_reset_at"]),
                snapshot_id=str(row["snapshot_id"]),
                source=str(row["source"]),
            )

        return self.store.read(_work)

    # --- 수집 ---------------------------------------------------------
    def _mapping(self) -> PoolMapping:
        return PoolMapping(self.config.routines)

    def ingest(
        self,
        source: str,
        *,
        path: str | Path | None = None,
        limit: int | None = None,
        dry_run: bool = False,
        pool: Pool | str | None = None,
        now: int | None = None,
    ) -> IngestResult:
        name = source_name(source)
        if name not in ("budgetctl", "headless", "prefix_guard", "cron_guard"):
            raise UsageError(code="QPG-E115", detail=source)
        current = self.now if now is None else int(now)
        cfg = self.config.ingest.source(name)
        warnings: list[str] = []
        if name == "cron_guard":
            jobs = self._cron_jobs(path or cfg.path)
            counts = IngestCounts(
                source=name,
                path=str(path or cfg.path),
                lines_seen=len(jobs),
                accepted=0,
                skipped=0,
                failed=0,
                by_pool={},
                error_code=None,
            )
            return IngestResult(counts=counts, events_added=0, events_skipped_duplicate=0,
                                warnings=(), dry_run=dry_run)
        target_raw = path if path is not None else cfg.path
        if not cfg.enabled and path is None:
            self._warn("QPG-W021")
            warnings.append("QPG-W021")
            counts = IngestCounts(
                source=name, path="" if target_raw is None else str(target_raw),
                lines_seen=0, accepted=0, skipped=0, failed=0, by_pool={}, error_code="QPG-W021",
            )
            return IngestResult(counts=counts, events_added=0, events_skipped_duplicate=0,
                                warnings=tuple(warnings), dry_run=dry_run)
        if target_raw is None:
            raise InputError(code="QPG-E308", detail=f"ingest.{name}.path")
        explicit_path = path is not None
        try:
            target = seal(
                target_raw,
                allow_dir=(name == "headless"),
                max_bytes=self.config.ingest.max_bytes,
            )
        except InputError as exc:
            if explicit_path:
                raise
            # 설정에서 온 부가 입력은 판정을 막지 않는다(§3.4).
            self._warn("QPG-W021")
            warnings.append("QPG-W021")
            counts = IngestCounts(
                source=name, path=str(target_raw), lines_seen=0, accepted=0, skipped=0,
                failed=0, by_pool={}, error_code=exc.code,
            )
            return IngestResult(counts=counts, events_added=0, events_skipped_duplicate=0,
                                warnings=tuple(warnings), dry_run=dry_run)
        stats = ReaderStats()
        mapping = self._mapping()
        explicit_pool = None if pool is None else (pool.value if isinstance(pool, Pool) else str(pool))
        source_defaults = {
            "headless": Pool.CC_HEADLESS.value,
        }
        selected = self.config.ingest.source(name)
        since = current - (selected.since_days or 30) * 86_400

        def _reader() -> Iterable[EventInput]:
            if name == "budgetctl":
                return iter_budgetctl(
                    target, table=selected.table or "reservations", since=since,
                    stats=stats, mapping=mapping,
                )
            if name == "headless":
                return iter_headless(
                    target, mapping=mapping, stats=stats,
                    default_model=selected.default_model, now=current, limit=limit,
                )
            return iter_prefix_audit(target, mapping=mapping, stats=stats, limit=limit)

        added = 0
        duplicate = 0

        def _work(con: sqlite3.Connection) -> tuple[int, int]:
            nonlocal added, duplicate
            run_id = _new_id()
            started = current
            cursor = con.execute(
                "INSERT INTO ingest_runs (run_id, started_at, finished_at, source, path,"
                " path_sha256, lines_seen, accepted, skipped, failed, error_code, exit_code)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, started, None, name, str(target)[:1024],
                 sha256_hex(str(target)), 0, 0, 0, 0, None, 0),
            )
            del cursor
            for event in _reader():
                event_pool = explicit_pool
                if event_pool is None:
                    event_pool = event.pool
                key = event.source_key
                exists = con.execute(
                    "SELECT 1 FROM usage_events WHERE source = ? AND source_key = ?",
                    (event.source, key),
                ).fetchone()
                if exists is not None:
                    duplicate += 1
                    continue
                con.execute(
                    "INSERT INTO usage_events (event_id, at, source, source_key, pool, cost_nano,"
                    " input_tokens, output_tokens, cached_tokens, lost_tokens, model, job,"
                    " window_kind, raw_ref, created_ms)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        _new_id(), int(event.at), event.source, key, event_pool,
                        event.cost_nano, event.input_tokens, event.output_tokens,
                        event.cached_tokens, event.lost_tokens, event.model, event.job,
                        event.window_kind, event.raw_ref, current * 1000,
                    ),
                )
                added += 1
            if stats.skip_ratio_ppm() > self.config.ingest.max_skip_ratio_ppm:
                raise InputError(
                    code="QPG-E321",
                    detail=f"skip {stats.skip_ratio_ppm()}ppm > "
                           f"{self.config.ingest.max_skip_ratio_ppm}ppm",
                )
            summary = dumps(
                {
                    "source": name,
                    "lines_seen": stats.lines_seen,
                    "accepted": added,
                    "skipped": stats.skipped,
                    "failed": stats.failed,
                }
            )
            con.execute(
                "UPDATE ingest_runs SET finished_at=?, lines_seen=?, accepted=?, skipped=?,"
                " failed=?, error_code=?, exit_code=? WHERE run_id=?",
                (current, stats.lines_seen, added, stats.skipped, stats.failed, None, 0, run_id),
            )
            self.store.append_chain_in(con, "ingest", run_id, sha256_hex(summary), current)
            return added, duplicate

        if dry_run:
            try:
                for _event in _reader():
                    pass
            except InputError:
                raise
            if stats.skip_ratio_ppm() > self.config.ingest.max_skip_ratio_ppm:
                raise InputError(code="QPG-E321", detail=f"skip {stats.skip_ratio_ppm()}ppm")
            counts = IngestCounts(
                source=name, path=str(target), lines_seen=stats.lines_seen,
                accepted=stats.accepted, skipped=stats.skipped, failed=stats.failed,
                by_pool=self._by_pool(stats, explicit_pool), error_code=None,
            )
            return IngestResult(counts=counts, events_added=0, events_skipped_duplicate=0,
                                warnings=tuple(stats.warnings), dry_run=True)

        try:
            added, duplicate = self.store.transaction(_work)
        except InputError as exc:
            if explicit_path:
                raise
            self._warn("QPG-W021")
            counts = IngestCounts(
                source=name, path=str(target), lines_seen=stats.lines_seen, accepted=0,
                skipped=stats.skipped, failed=stats.failed, by_pool={}, error_code=exc.code,
            )
            return IngestResult(counts=counts, events_added=0, events_skipped_duplicate=0,
                                warnings=("QPG-W021",), dry_run=dry_run)
        if stats.data_lines == 0:
            stats.warnings.append("QPG-W015")
        if duplicate:
            stats.warnings.append("QPG-W013")
        counts = IngestCounts(
            source=name, path=str(target), lines_seen=stats.lines_seen,
            accepted=added, skipped=stats.skipped, failed=stats.failed,
            by_pool=self._by_pool(stats, explicit_pool), error_code=None,
        )
        warnings.extend(stats.warnings)
        self._warnings.extend(stats.warnings)
        return IngestResult(
            counts=counts,
            events_added=added,
            events_skipped_duplicate=duplicate,
            warnings=tuple(sorted(set(warnings))),
            dry_run=False,
        )

    def _by_pool(self, stats: ReaderStats, explicit_pool: str | None) -> dict[str, int]:
        if explicit_pool:
            return {explicit_pool: stats.accepted}
        return {}

    def _cron_jobs(self, path: str | Path | None) -> tuple[Any, ...]:
        if not path:
            self._warn("QPG-W021")
            return ()
        target = seal(path, max_bytes=self.config.ingest.max_bytes)
        try:
            return tuple(iter_cron_guard(target))
        except InputError:
            self._warn("QPG-W021")
            return ()

    def pool_usage(self, *, since: int, now: int | None = None) -> dict[str, int]:
        """풀별 사용 ppm(`quota.weekly_nano`가 있을 때만 환산)."""
        current = self.now if now is None else int(now)
        conversion = self.config.quota

        def _work(con: sqlite3.Connection) -> dict[str, int]:
            rows = con.execute(
                "SELECT COALESCE(pool, 'unattributed') AS pool, COALESCE(SUM(cost_nano), 0) AS cost"
                " FROM usage_events WHERE at >= ? AND at <= ? GROUP BY COALESCE(pool, 'unattributed')",
                (int(since), current),
            ).fetchall()
            out: dict[str, int] = {}
            for row in rows:
                ppm = conversion.cost_to_ppm(int(row["cost"]))
                if ppm is not None:
                    out[str(row["pool"])] = ppm
            return out

        usage = self.store.read(_work)
        if usage:
            self._warn("QPG-W007")
        return usage

    def pool_cost(self, *, since: int, now: int | None = None) -> dict[str, int]:
        current = self.now if now is None else int(now)

        def _work(con: sqlite3.Connection) -> dict[str, int]:
            rows = con.execute(
                "SELECT COALESCE(pool, 'unattributed') AS pool, COALESCE(SUM(cost_nano), 0) AS cost"
                " FROM usage_events WHERE at >= ? AND at <= ? GROUP BY COALESCE(pool, 'unattributed')",
                (int(since), current),
            ).fetchall()
            return {str(row["pool"]): int(row["cost"]) for row in rows}

        return self.store.read(_work)

    def _pool_used_ppm(self, pool: Pool | str, now: int) -> int | None:
        key = pool.value if isinstance(pool, Pool) else str(pool)
        if self.config.quota.weekly_nano is None:
            return None

        def _work(con: sqlite3.Connection) -> int | None:
            row = con.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(cost_nano), 0) AS cost FROM usage_events"
                " WHERE at >= ? AND at <= ? AND pool = ?",
                (now - 7 * 86_400, now, key),
            ).fetchone()
            if row is None or int(row["n"]) == 0:
                return None
            return self.config.quota.cost_to_ppm(int(row["cost"]))

        value = self.store.read(_work)
        if value is not None:
            self._warn("QPG-W007")
        return value

    # --- 소모율 -------------------------------------------------------
    def _open_events(self, start: int, end: int) -> list[dict[str, Any]]:
        def _work(con: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = con.execute(
                "SELECT at, source, pool, cost_nano, input_tokens, output_tokens, cached_tokens,"
                " lost_tokens, model, job FROM usage_events WHERE at >= ? AND at < ? ORDER BY at",
                (int(start), int(end)),
            ).fetchall()
            return [dict(row) for row in rows]

        return self.store.read(_work)

    def burn(self, *, days: int = 14, now: int | None = None) -> BurnSummary:
        current = self.now if now is None else int(now)
        rows = self.list_snapshots(limit=5000)
        weekly_rows = [row for row in rows if row.weekly_used_ppm is not None]
        if len(weekly_rows) < 2:
            raise PolicyError(code="QPG-E405", detail=f"weekly 스냅샷 {len(weekly_rows)}건")
        window_start = _day_start(current, self.tz) - int(days) * 86_400
        points = pair_points(weekly_rows, self.tz, start=window_start)
        buckets = day_buckets(points)
        today_start = _day_start(current, self.tz)
        yesterday = prev_day(today_start, self.tz)
        baseline_value, baseline_days = baseline_avg(
            buckets,
            day_start=yesterday,
            baseline_days=self.config.thresholds.baseline_days,
            min_days=self.config.thresholds.baseline_min_days,
            tz=self.tz,
        )
        last_day_ppm = buckets.get(yesterday, 0)
        latest = self.latest_weekly()
        remaining = 0 if latest is None else latest.remaining_ppm()
        last24 = self._last24h(weekly_rows, current)
        burn_day = baseline_value if baseline_value not in (None, 0) else last24
        exhaustion, days_left = project(remaining, burn_day or 0, current)
        resets = sum(point.resets for point in points)
        warnings: list[str] = []
        insufficient = baseline_value is None
        if insufficient:
            warnings.append("QPG-W005")
            self._warn("QPG-W005")
        return BurnSummary(
            window="weekly",
            days=int(days),
            points=points,
            last24h_ppm=last24,
            baseline_ppm=baseline_value,
            baseline_days=baseline_days,
            last_day_ppm=last_day_ppm,
            projection_exhaustion_at=exhaustion,
            projection_days_x1000=days_left,
            remaining_ppm=remaining,
            resets=resets,
            insufficient=insufficient,
            warnings=tuple(warnings),
        )

    def _last24h(self, rows: Sequence[Snapshot], now: int) -> int:
        ordered = sorted(rows, key=lambda row: (row.captured_at, row.snapshot_id))
        total = 0
        previous: Snapshot | None = None
        for row in ordered:
            if previous is not None and row.weekly_used_ppm is not None and \
                    previous.weekly_used_ppm is not None:
                if row.captured_at > previous.captured_at and row.captured_at >= now - 86_400:
                    if row.weekly_used_ppm >= previous.weekly_used_ppm:
                        total += row.weekly_used_ppm - previous.weekly_used_ppm
            previous = row
        return total

    def empty_burn(self, *, days: int = 14, now: int | None = None) -> BurnSummary:
        current = self.now if now is None else int(now)
        latest = self.latest_weekly()
        remaining = 0 if latest is None else latest.remaining_ppm()
        return BurnSummary(
            window="weekly",
            days=int(days),
            points=(),
            last24h_ppm=0,
            baseline_ppm=None,
            baseline_days=0,
            last_day_ppm=0,
            projection_exhaustion_at=None,
            projection_days_x1000=None,
            remaining_ppm=remaining,
            resets=0,
            insufficient=True,
            warnings=("QPG-W005",),
        )

    # --- 이상 ---------------------------------------------------------
    def _row_to_anomaly(self, row: Mapping[str, Any]) -> Anomaly:
        import json

        payload = json.loads(str(row["causes_json"]))
        causes = tuple(
            CauseScore(
                cause=str(item.get("cause")),
                score=int(item.get("score", 0)),
                confidence=str(item.get("confidence", "low")),
                evidence=dict(item.get("evidence") or {}),
            )
            for item in payload
        )
        return Anomaly(
            anomaly_id=str(row["anomaly_id"]),
            detected_at=int(row["detected_at"]),
            window_kind=str(row["window_kind"]),
            day_start=int(row["day_start"]),
            day_ppm=int(row["day_ppm"]),
            baseline_ppm=int(row["baseline_ppm"]),
            ratio_ppm=int(row["ratio_ppm"]),
            severity=str(row["severity"]),
            causes=causes,
            top_cause=str(row["top_cause"]),
            confidence=str(row["confidence"]),
            snapshot_id=None if row["snapshot_id"] is None else str(row["snapshot_id"]),
        )

    def detect_anomaly(self, *, now: int | None = None, record: bool = False) -> Anomaly | None:
        current = self.now if now is None else int(now)
        try:
            summary = self.burn(days=self.config.thresholds.baseline_days + 2, now=current)
        except PolicyError:
            return None
        if summary.baseline_ppm is None:
            return None
        day = prev_day(_day_start(current, self.tz), self.tz)
        day_ppm = summary.last_day_ppm
        is_spike, ratio, severity = detect_spike(day_ppm, summary.baseline_ppm, self.config.thresholds)
        if not is_spike:
            return None
        day_end = next_day(day, self.tz)
        events = self._open_events(day, day_end)
        breaker_open = False
        if self.config.ingest.circuit_guard.path:
            breaker_open = circuit_breaker_open(self.config.ingest.circuit_guard.path)
        causes = score_causes(
            events,
            day_start=day,
            day_end=day_end,
            prev_day_ppm=None,
            day_ppm=day_ppm,
            breaker_open=breaker_open,
            thresholds=self.config.thresholds,
        )
        top_cause, confidence = pick_top(causes)
        latest = self.latest_weekly()
        anomaly = Anomaly(
            anomaly_id=_new_id(),
            detected_at=current,
            window_kind="weekly",
            day_start=day,
            day_ppm=day_ppm,
            baseline_ppm=summary.baseline_ppm,
            ratio_ppm=ratio,
            severity=severity,
            causes=causes,
            top_cause=top_cause,
            confidence=confidence,
            snapshot_id=None if latest is None else latest.snapshot_id,
        )
        if not record:
            return anomaly

        def _work(con: sqlite3.Connection) -> Anomaly:
            existing = con.execute(
                "SELECT * FROM anomalies WHERE window_kind = ? AND day_start = ?",
                ("weekly", day),
            ).fetchone()
            if existing is not None:
                return self._row_to_anomaly(existing)
            con.execute(
                "INSERT INTO anomalies (anomaly_id, detected_at, window_kind, day_start, day_ppm,"
                " baseline_ppm, ratio_ppm, severity, causes_json, top_cause, confidence,"
                " snapshot_id, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    anomaly.anomaly_id, anomaly.detected_at, anomaly.window_kind, anomaly.day_start,
                    anomaly.day_ppm, anomaly.baseline_ppm, anomaly.ratio_ppm, anomaly.severity,
                    dumps([cause.to_dict() for cause in anomaly.causes]), anomaly.top_cause,
                    anomaly.confidence, anomaly.snapshot_id, current * 1000,
                ),
            )
            self.store.append_chain_in(
                con, "anomaly", anomaly.anomaly_id,
                sha256_hex(dumps(anomaly.to_dict())), current,
            )
            return anomaly

        return self.store.transaction(_work)

    def recent_anomalies(self, *, since: int, now: int | None = None,
                         limit: int = 20) -> tuple[Anomaly, ...]:
        current = self.now if now is None else int(now)

        def _work(con: sqlite3.Connection) -> tuple[Anomaly, ...]:
            rows = con.execute(
                "SELECT * FROM anomalies WHERE detected_at >= ? AND detected_at <= ?"
                " ORDER BY detected_at DESC LIMIT ?",
                (int(since), int(current), int(limit)),
            ).fetchall()
            return tuple(self._row_to_anomaly(row) for row in rows)

        return self.store.read(_work)

    def _active_critical_anomaly(self, now: int) -> Anomaly | None:
        def _work(con: sqlite3.Connection) -> Anomaly | None:
            horizon = now - 2 * 86_400
            row = con.execute(
                "SELECT * FROM anomalies WHERE severity = 'critical' AND detected_at >= ?"
                " ORDER BY detected_at DESC LIMIT 1",
                (horizon,),
            ).fetchone()
            return None if row is None else self._row_to_anomaly(row)

        return self.store.read(_work)

    # --- 계획 ---------------------------------------------------------
    def _row_to_plan(self, row: Mapping[str, Any], allocations: Sequence[Allocation]) -> Plan:
        return Plan(
            plan_id=str(row["plan_id"]),
            created_at=int(row["created_at"]),
            snapshot_id=None if row["snapshot_id"] is None else str(row["snapshot_id"]),
            policy_version=str(row["policy_version"]),
            ladder=str(row["ladder"]),
            weekly_used_ppm=None if row["weekly_used_ppm"] is None else int(row["weekly_used_ppm"]),
            weekly_remaining_ppm=None if row["weekly_remaining_ppm"] is None
            else int(row["weekly_remaining_ppm"]),
            session_used_ppm=None if row["session_used_ppm"] is None else int(row["session_used_ppm"]),
            burn_day_ppm=int(row["burn_day_ppm"]),
            horizon_days=int(row["horizon_days"]),
            distributable_ppm=int(row["distributable_ppm"]),
            allocations=tuple(allocations),
            created_by=str(row["created_by"]),
        )

    def _load_plan_row(self, con: sqlite3.Connection, plan_id: str) -> Plan | None:
        row = con.execute("SELECT * FROM plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if row is None:
            return None
        rows = con.execute(
            "SELECT pool, budget_ppm, floor_ppm, cap_ppm, priority, rationale"
            " FROM allocations WHERE plan_id = ? ORDER BY priority",
            (plan_id,),
        ).fetchall()
        allocations = [
            Allocation(
                pool=str(item["pool"]),
                budget_ppm=int(item["budget_ppm"]),
                floor_ppm=int(item["floor_ppm"]),
                cap_ppm=int(item["cap_ppm"]),
                priority=int(item["priority"]),
                rationale=str(item["rationale"]),
            )
            for item in rows
        ]
        return self._row_to_plan(row, allocations)

    def latest_plan(self, *, max_age_sec: int | None = None, now: int | None = None) -> Plan | None:
        current = self.now if now is None else int(now)

        def _work(con: sqlite3.Connection) -> Plan | None:
            row = con.execute(
                "SELECT plan_id, created_at FROM plans ORDER BY created_at DESC, plan_id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            if max_age_sec is not None and current - int(row["created_at"]) > int(max_age_sec):
                return None
            return self._load_plan_row(con, str(row["plan_id"]))

        return self.store.read(_work)

    def plan(self, *, horizon_days: int = 7, now: int | None = None,
             dry_run: bool = False, allow_stale: bool = False) -> Plan:
        current = self.now if now is None else int(now)
        if isinstance(horizon_days, bool) or not 1 <= int(horizon_days) <= 14:
            raise UsageError(code="QPG-E408", detail=f"horizon_days={horizon_days}")
        weekly = self.latest_weekly()
        if weekly is None:
            raise PolicyError(code="QPG-E401")
        age = weekly.age_sec(current)
        if age > self.config.freshness.snapshot_max_age_sec and not allow_stale:
            raise PolicyError(
                code="QPG-E402",
                detail=f"{human_age(age)} > {human_age(self.config.freshness.snapshot_max_age_sec)}",
            )
        session = self.latest_session()
        try:
            burn_summary = self.burn(days=7, now=current)
            burn_day = burn_summary.baseline_ppm or burn_summary.last24h_ppm
            burn_day = 0 if burn_summary.baseline_ppm is None else int(burn_summary.baseline_ppm)
        except PolicyError:
            burn_day = 0
        anomaly = None
        try:
            anomaly = self.detect_anomaly(now=current, record=not dry_run)
        except PolicyError:
            anomaly = None
        ladder = ladder_for(weekly.remaining_ppm(), self.config.thresholds)
        anomaly_critical = anomaly is not None and anomaly.severity == "critical"
        distributable, allocations = allocate(
            weekly_remaining_ppm=weekly.remaining_ppm(),
            ladder=ladder,
            pools=self.config.pools,
            thresholds=self.config.thresholds,
            horizon_days=int(horizon_days),
            anomaly_critical=anomaly_critical,
        )
        plan_id = "0" * 32 if dry_run else _new_id()
        plan = Plan(
            plan_id=plan_id,
            created_at=current,
            snapshot_id=weekly.snapshot_id,
            policy_version=POLICY_VERSION,
            ladder=ladder.value,
            weekly_used_ppm=weekly.used_ppm,
            weekly_remaining_ppm=weekly.remaining_ppm(),
            session_used_ppm=None if session is None else session.used_ppm,
            burn_day_ppm=int(burn_day),
            horizon_days=int(horizon_days),
            distributable_ppm=int(distributable),
            allocations=allocations,
            created_by=self.config.actor,
        )
        payload = dumps(plan.to_dict())
        if len(payload) > MAX_PAYLOAD_JSON:
            raise UsageError(code="QPG-E110", detail=f"plan payload {len(payload)}자")
        if dry_run:
            return plan

        def _work(con: sqlite3.Connection) -> None:
            con.execute(
                "INSERT INTO plans (plan_id, created_at, snapshot_id, policy_version, ladder,"
                " weekly_used_ppm, weekly_remaining_ppm, session_used_ppm, burn_day_ppm,"
                " horizon_days, distributable_ppm, payload_json, payload_sha256, created_by)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    plan.plan_id, plan.created_at, plan.snapshot_id, plan.policy_version,
                    plan.ladder, plan.weekly_used_ppm, plan.weekly_remaining_ppm,
                    plan.session_used_ppm, plan.burn_day_ppm, plan.horizon_days,
                    plan.distributable_ppm, payload, sha256_hex(payload), plan.created_by,
                ),
            )
            for allocation in allocations:
                con.execute(
                    "INSERT INTO allocations (plan_id, pool, budget_ppm, floor_ppm, cap_ppm,"
                    " priority, rationale) VALUES (?,?,?,?,?,?,?)",
                    (
                        plan.plan_id, allocation.pool, allocation.budget_ppm, allocation.floor_ppm,
                        allocation.cap_ppm, allocation.priority, allocation.rationale,
                    ),
                )
            self.store.append_chain_in(con, "plan", plan.plan_id, sha256_hex(payload), current)

        self.store.transaction(_work)
        return plan

    # --- 판정 ---------------------------------------------------------
    def _row_to_decision(self, row: Mapping[str, Any]) -> Decision:
        import json

        from .models import Reason

        reasons = tuple(
            Reason(
                code=str(item.get("code")),
                detail=str(item.get("detail", "")),
                evidence=dict(item.get("evidence") or {}),
            )
            for item in json.loads(str(row["reasons_json"]))
        )
        return Decision(
            decision_id=str(row["decision_id"]),
            at=int(row["at"]),
            pool=str(row["pool"]),
            verdict=str(row["verdict"]),
            rule=str(row["rule"]),
            reasons=reasons,
            snapshot_id=None if row["snapshot_id"] is None else str(row["snapshot_id"]),
            plan_id=None if row["plan_id"] is None else str(row["plan_id"]),
            weekly_remaining_ppm=None if row["weekly_remaining_ppm"] is None
            else int(row["weekly_remaining_ppm"]),
            session_used_ppm=None if row["session_used_ppm"] is None else int(row["session_used_ppm"]),
            pool_budget_ppm=None if row["pool_budget_ppm"] is None else int(row["pool_budget_ppm"]),
            pool_used_ppm=None if row["pool_used_ppm"] is None else int(row["pool_used_ppm"]),
            headroom_ppm=None if row["headroom_ppm"] is None else int(row["headroom_ppm"]),
            est_ppm=None if row["est_ppm"] is None else int(row["est_ppm"]),
            hold_id=None if row["hold_id"] is None else str(row["hold_id"]),
            expires_at=None if row["expires_at"] is None else int(row["expires_at"]),
            warnings=(),
        )

    def check(
        self,
        *,
        pool: Pool,
        est_ppm: int | None = None,
        now: int | None = None,
        write: bool = True,
        allow_stale: bool = False,
        explain: bool = False,
    ) -> Decision:
        current = self.now if now is None else int(now)
        pool_obj = Pool.parse(pool)
        est = self.config.policy.est_for(pool_obj) if est_ppm is None else int(est_ppm)
        if isinstance(est, bool) or not 0 <= est <= 100_000:
            raise PolicyError(code="QPG-E409", detail=f"est_ppm={est}")
        weekly = self.latest_weekly()
        session = self.latest_session()
        can_plan = weekly is not None and (
            allow_stale or weekly.age_sec(current) <= self.config.freshness.snapshot_max_age_sec
        )
        plan = self.latest_plan(max_age_sec=self.config.policy.plan_max_age_sec, now=current) \
            if can_plan else None
        if plan is None and can_plan and write:
            plan = self.plan(now=current, allow_stale=allow_stale)
        holds = self.active_holds(now=current, pool=pool_obj)
        pool_used = self._pool_used_ppm(pool_obj, current)
        anomaly = self._active_critical_anomaly(current)
        core = decide(
            pool=pool_obj,
            now=current,
            weekly=weekly,
            session=session,
            thresholds=self.config.thresholds,
            freshness=self.config.freshness,
            plan=plan,
            active_holds=holds,
            pool_enabled=self.config.pool_enabled(pool_obj),
            pool_used_ppm=pool_used,
            est_ppm=est,
            anomaly=anomaly,
            allow_stale=allow_stale,
            policy=self.config.policy,
            explain=explain,
        )
        hold_id = None
        for hold in holds:
            if hold.pool == pool_obj.value and hold.is_active(current):
                hold_id = hold.hold_id
                break
        decision_id = _new_id()
        warnings = list(core.warnings) + self.take_warnings()
        decision = Decision(
            decision_id=decision_id,
            at=current,
            pool=pool_obj.value,
            verdict=core.verdict,
            rule=core.rule,
            reasons=core.reasons,
            snapshot_id=None if weekly is None else weekly.snapshot_id,
            plan_id=None if plan is None else plan.plan_id,
            weekly_remaining_ppm=None if weekly is None else weekly.remaining_ppm(),
            session_used_ppm=(
                None if session is None or core.session_level == "unknown" else session.used_ppm
            ),
            pool_budget_ppm=core.budget_ppm,
            pool_used_ppm=pool_used,
            headroom_ppm=core.headroom_ppm,
            est_ppm=est,
            hold_id=hold_id if core.rule == "QPG-R07" else None,
            expires_at=core.expires_at,
            warnings=tuple(sorted(set(warnings))),
        )
        if not write:
            return decision

        def _work(con: sqlite3.Connection) -> None:
            con.execute(
                "INSERT INTO decisions (decision_id, at, pool, verdict, rule, reasons_json,"
                " snapshot_id, plan_id, weekly_remaining_ppm, session_used_ppm, pool_budget_ppm,"
                " pool_used_ppm, headroom_ppm, est_ppm, hold_id, expires_at, actor, note,"
                " created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    decision.decision_id, decision.at, decision.pool, decision.verdict,
                    decision.rule, dumps([reason.to_dict() for reason in decision.reasons]),
                    decision.snapshot_id, decision.plan_id if decision.plan_id else None,
                    decision.weekly_remaining_ppm, decision.session_used_ppm,
                    decision.pool_budget_ppm, decision.pool_used_ppm, decision.headroom_ppm,
                    decision.est_ppm, decision.hold_id, decision.expires_at,
                    self.config.actor, None, current * 1000,
                ),
            )
            self.store.append_chain_in(
                con, "decision", decision_id,
                sha256_hex(dumps(decision.to_dict())), current,
            )

        self.store.transaction(_work)
        return decision

    def last_decisions(self, *, limit: int = 5) -> tuple[Decision, ...]:
        def _work(con: sqlite3.Connection) -> tuple[Decision, ...]:
            rows = con.execute(
                "SELECT * FROM decisions ORDER BY at DESC, decision_id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return tuple(self._row_to_decision(row) for row in rows)

        return self.store.read(_work)

    def last_verdict(self, pool: Pool | str) -> str | None:
        key = pool.value if isinstance(pool, Pool) else str(pool)

        def _work(con: sqlite3.Connection) -> str | None:
            row = con.execute(
                "SELECT verdict FROM decisions WHERE pool = ? ORDER BY at DESC, decision_id DESC"
                " LIMIT 1",
                (key,),
            ).fetchone()
            return None if row is None else str(row["verdict"])

        return self.store.read(_work)

    # --- 동결 ---------------------------------------------------------
    def _row_to_hold(self, row: Mapping[str, Any]) -> Hold:
        import json

        scope_raw = row["scope_json"]
        try:
            scope = json.loads(str(scope_raw)) if scope_raw else {}
        except ValueError:
            scope = {}
        return Hold(
            hold_id=str(row["hold_id"]),
            pool=str(row["pool"]),
            kind=str(row["kind"]),
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
            reason=str(row["reason"]),
            actor=str(row["actor"]),
            decision_id=None if row["decision_id"] is None else str(row["decision_id"]),
            scope=dict(scope),
        )

    def active_holds(self, *, now: int | None = None,
                     pool: Pool | None = None) -> tuple[Hold, ...]:
        current = self.now if now is None else int(now)
        key = None if pool is None else (pool.value if isinstance(pool, Pool) else str(pool))

        def _work(con: sqlite3.Connection) -> tuple[Hold, ...]:
            if key is None:
                rows = con.execute(
                    "SELECT hold_id, pool, kind, created_at, expires_at, reason, actor,"
                    " decision_id, scope_json FROM holds h"
                    " WHERE NOT EXISTS (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id)"
                    " ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT hold_id, pool, kind, created_at, expires_at, reason, actor,"
                    " decision_id, scope_json FROM holds h"
                    " WHERE h.pool = ? AND NOT EXISTS"
                    " (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id)"
                    " ORDER BY created_at DESC",
                    (key,),
                ).fetchall()
            holds = [self._row_to_hold(row) for row in rows]
            return tuple(hold for hold in holds if hold.expires_at > current)

        return self.store.read(_work)

    def unreleased_holds(self, *, pool: Pool | None = None) -> tuple[Hold, ...]:
        key = None if pool is None else (pool.value if isinstance(pool, Pool) else str(pool))

        def _work(con: sqlite3.Connection) -> tuple[Hold, ...]:
            if key is None:
                rows = con.execute(
                    "SELECT hold_id, pool, kind, created_at, expires_at, reason, actor,"
                    " decision_id, scope_json FROM holds h WHERE NOT EXISTS"
                    " (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id)"
                    " ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT hold_id, pool, kind, created_at, expires_at, reason, actor,"
                    " decision_id, scope_json FROM holds h WHERE h.pool = ? AND NOT EXISTS"
                    " (SELECT 1 FROM releases r WHERE r.hold_id = h.hold_id)"
                    " ORDER BY created_at DESC",
                    (key,),
                ).fetchall()
            return tuple(self._row_to_hold(row) for row in rows)

        return self.store.read(_work)

    def _validate_reason(self, reason: str | None) -> str:
        if reason is None:
            raise HoldError(code="QPG-E107", detail="이유가 없습니다", n=self.config.policy.reason_min_len)
        if not isinstance(reason, str):
            raise HoldError(code="QPG-E107", detail="이유 타입", n=self.config.policy.reason_min_len)
        if any(ord(char) < 32 or ord(char) == 127 for char in reason):
            raise HoldError(code="QPG-E107", detail="제어문자가 있습니다",
                            n=self.config.policy.reason_min_len)
        stripped = reason.strip()
        if len(stripped) < self.config.policy.reason_min_len:
            raise HoldError(code="QPG-E107", detail=f"{len(stripped)}자",
                            n=self.config.policy.reason_min_len)
        if len(reason) > MAX_REASON:
            raise HoldError(code="QPG-E107", detail=f"{len(reason)}자 > {MAX_REASON}",
                            n=self.config.policy.reason_min_len)
        return reason

    def _hold_window(self, *, now: int, minutes: int | None, until: int | None) -> int:
        params = self.config.policy
        if minutes is not None and until is not None:
            raise UsageError(code="QPG-E108")
        if until is not None:
            until_value = int(until)
            if until_value <= now or until_value > now + params.max_hold_minutes * 60:
                raise UsageError(code="QPG-E106", detail=f"--until {iso_z(until_value)}")
            return until_value
        chosen = params.default_hold_minutes if minutes is None else int(minutes)
        if chosen < 1 or chosen > params.max_hold_minutes:
            raise UsageError(code="QPG-E106", detail=f"--minutes {chosen}")
        return now + chosen * 60

    def _jobs(self) -> tuple[Any, ...]:
        cfg = self.config.ingest.cron_guard
        if not cfg.path:
            return ()
        try:
            return self._cron_jobs(cfg.path)
        except InputError:
            return ()

    def freeze(
        self,
        *,
        pool: Pool,
        reason: str,
        minutes: int | None = None,
        until: int | None = None,
        now: int | None = None,
        dry_run: bool = False,
        with_breaker: str | None = None,
    ) -> FreezeResult:
        current = self.now if now is None else int(now)
        pool_obj = Pool.parse(pool)
        reason_text = self._validate_reason(reason)
        expires_at = self._hold_window(now=current, minutes=minutes, until=until)
        warnings: list[str] = []
        existing = self.active_holds(now=current, pool=pool_obj)
        bindings = self.config.routines_for(pool_obj)
        cron_db = self.config.ingest.cron_guard.path
        circuit_db = self.config.ingest.circuit_guard.path
        if existing:
            hold = existing[0]
            effects = checklist.build(
                hold, bindings, cron_guard_db=cron_db, jobs=self._jobs()
            )
            self._warn("QPG-W011")
            return FreezeResult(
                hold=hold,
                effects=effects,
                journal=checklist.journal_lines(hold),
                dry_run=dry_run,
                warnings=("QPG-W011",),
                created=False,
            )
        hold_id = _new_id()
        hold = Hold(
            hold_id=hold_id,
            pool=pool_obj.value,
            kind="manual",
            created_at=current,
            expires_at=expires_at,
            reason=reason_text,
            actor=self.config.actor,
            decision_id=None,
            scope={},
        )
        scope = checklist.scope_for(hold, bindings)
        scope_json = dumps(scope)
        if len(scope_json) > MAX_SCOPE_JSON:
            raise UsageError(code="QPG-E110", detail=f"scope {len(scope_json)}자")
        hold = Hold(
            hold_id=hold_id, pool=pool_obj.value, kind="manual", created_at=current,
            expires_at=expires_at, reason=reason_text, actor=self.config.actor,
            decision_id=None, scope=scope,
        )
        jobs = self._jobs()
        effects = checklist.build(
            hold, bindings, cron_guard_db=cron_db, breaker=with_breaker,
            circuit_db=circuit_db, jobs=jobs,
        )
        if jobs:
            known = {job.job_id for job in jobs}
            for binding in bindings:
                if binding.tool == "cron-guard" and binding.job_id and binding.job_id not in known:
                    warnings.append("QPG-W019")
                    self._warn("QPG-W019")
        if dry_run:
            return FreezeResult(
                hold=hold, effects=effects, journal=checklist.journal_lines(hold),
                dry_run=True, warnings=tuple(sorted(set(warnings))), created=True,
            )

        def _work(con: sqlite3.Connection) -> None:
            con.execute(
                "INSERT INTO holds (hold_id, pool, kind, created_at, expires_at, reason, actor,"
                " decision_id, scope_json, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (hold.hold_id, hold.pool, hold.kind, hold.created_at, hold.expires_at,
                 hold.reason, hold.actor, hold.decision_id, scope_json, current * 1000),
            )
            for effect in effects:
                con.execute(
                    "INSERT INTO freeze_effects (hold_id, target_tool, target_id, action, command,"
                    " created_ms) VALUES (?,?,?,?,?,?)",
                    (hold.hold_id, effect.target_tool, effect.target_id, effect.action,
                     effect.command, current * 1000),
                )
            self.store.append_chain_in(
                con, "hold", hold.hold_id,
                sha256_hex(dumps({**hold.to_dict(current), "scope": scope})), current,
            )

        self.store.transaction(_work)
        return FreezeResult(
            hold=hold, effects=effects, journal=checklist.journal_lines(hold),
            dry_run=False, warnings=tuple(sorted(set(warnings))), created=True,
        )

    def unfreeze(
        self,
        *,
        reason: str,
        pool: Pool | None = None,
        hold_id: str | None = None,
        all_holds: bool = False,
        now: int | None = None,
        dry_run: bool = False,
    ) -> UnfreezeResult:
        current = self.now if now is None else int(now)
        selectors = [pool is not None, hold_id is not None, bool(all_holds)]
        if sum(1 for item in selectors if item) == 0:
            raise UsageError(code="QPG-E103", detail="--pool·--hold·--all 중 하나")
        if sum(1 for item in selectors if item) > 1:
            raise UsageError(code="QPG-E104", detail="해제 선택자가 둘 이상")
        reason_text = self._validate_reason(reason)
        warnings: list[str] = []
        pool_obj = None if pool is None else Pool.parse(pool)
        cron_db = self.config.ingest.cron_guard.path

        if pool_obj is not None:
            candidates = self.unreleased_holds(pool=pool_obj)
        elif hold_id is not None:
            target = hold_id
            candidates = tuple(
                hold for hold in self.unreleased_holds() if hold.hold_id == target
            )
            if not candidates:
                known = self._hold_exists(target)
                if known:
                    warnings.append("QPG-W012")
                    self._warn("QPG-W012")
                else:
                    warnings.append("QPG-W010")
                    self._warn("QPG-W010")
                return UnfreezeResult(released=(), effects=(), dry_run=dry_run,
                                      warnings=tuple(sorted(set(warnings))))
        else:
            candidates = self.unreleased_holds()

        active = [hold for hold in candidates if hold.is_active(current)]
        expired = [hold for hold in candidates if not hold.is_active(current)]
        if expired:
            warnings.append("QPG-W010")
            self._warn("QPG-W010")
        if not active:
            if not expired:
                warnings.append("QPG-W010")
                self._warn("QPG-W010")
            return UnfreezeResult(released=(), effects=(), dry_run=dry_run,
                                  warnings=tuple(sorted(set(warnings))))

        released: list[tuple[str, int]] = []
        effects: list[FreezeEffect] = []
        for hold in active:
            bindings = self.config.routines_for(hold.pool)
            effects.extend(checklist.build_release(hold, bindings, cron_guard_db=cron_db))
            released.append((hold.hold_id, current))
        effects.sort(key=lambda effect: (effect.target_tool, effect.target_id, effect.action))

        if dry_run:
            return UnfreezeResult(released=tuple(released), effects=tuple(effects), dry_run=True,
                                  warnings=tuple(sorted(set(warnings))))

        def _work(con: sqlite3.Connection) -> None:
            for hold in active:
                release_id = _new_id()
                con.execute(
                    "INSERT INTO releases (release_id, hold_id, released_at, reason, actor,"
                    " created_ms) VALUES (?,?,?,?,?,?)",
                    (release_id, hold.hold_id, current, reason_text, self.config.actor,
                     current * 1000),
                )
                self.store.append_chain_in(
                    con, "release", release_id,
                    sha256_hex(dumps({"hold_id": hold.hold_id, "at": current,
                                      "reason": reason_text})),
                    current,
                )

        self.store.transaction(_work)
        return UnfreezeResult(released=tuple(released), effects=tuple(effects), dry_run=False,
                              warnings=tuple(sorted(set(warnings))))

    def _hold_exists(self, hold_id: str) -> bool:
        def _work(con: sqlite3.Connection) -> bool:
            row = con.execute("SELECT 1 FROM holds WHERE hold_id = ?", (hold_id,)).fetchone()
            return row is not None

        return self.store.read(_work)

    # --- 보고 ---------------------------------------------------------
    def _ingestion(self, *, since: int) -> tuple[IngestCounts, ...]:
        def _work(con: sqlite3.Connection) -> tuple[IngestCounts, ...]:
            rows = con.execute(
                "SELECT source, path, lines_seen, accepted, skipped, failed, error_code, started_at"
                " FROM ingest_runs WHERE started_at >= ? ORDER BY started_at DESC",
                (int(since),),
            ).fetchall()
            latest: dict[str, IngestCounts] = {}
            for row in rows:
                source = str(row["source"])
                if source in latest:
                    continue
                latest[source] = IngestCounts(
                    source=source,
                    path=str(row["path"]),
                    lines_seen=int(row["lines_seen"]),
                    accepted=int(row["accepted"]),
                    skipped=int(row["skipped"]),
                    failed=int(row["failed"]),
                    by_pool={},
                    error_code=None if row["error_code"] is None else str(row["error_code"]),
                )
            return tuple(latest[key] for key in sorted(latest))

        return self.store.read(_work)

    def report(self, *, since: str = "7d", now: int | None = None,
               record: bool = False) -> Report:
        current = self.now if now is None else int(now)
        since_epoch = _parse_since(since, current, self.tz)
        weekly = self.latest_weekly()
        session = self.latest_session()
        try:
            burn_summary = self.burn(days=14, now=current)
        except PolicyError:
            burn_summary = self.empty_burn(days=14, now=current)
        ladder = ladder_for(
            None if weekly is None else weekly.remaining_ppm(), self.config.thresholds
        )
        plan = self.latest_plan(now=current)
        conversion_on = self.config.quota.weekly_nano is not None
        usage = self.pool_usage(since=current - 7 * 86_400, now=current) if conversion_on else {}
        holds = self.active_holds(now=current)
        pool_status: list[PoolStatus] = []
        for row in self.config.pools:
            allocation = None if plan is None else plan.allocation(row.pool)
            budget = 0 if allocation is None else allocation.budget_ppm
            used = usage.get(row.pool)
            headroom = None if used is None else budget - used
            pool_status.append(
                PoolStatus(
                    pool=row.pool,
                    weight_ppm=row.weight_ppm,
                    budget_ppm=budget,
                    used_ppm=used,
                    headroom_ppm=headroom,
                    holds=sum(1 for hold in holds if hold.pool == row.pool),
                    last_verdict=self.last_verdict(row.pool),
                )
            )
        anomalies = self.recent_anomalies(
            since=since_epoch, now=current, limit=max(1, self.config.report.max_rows * 10)
        )
        ingestion = self._ingestion(since=since_epoch)
        chain = self.store.verify_chain(limit=100)
        warnings = list(self.take_warnings())
        if not chain.verified:
            warnings.append("QPG-E601")
        # 만료됐는데 해제 기록이 없는 홀드(경고 W010). `holds`는 이미 살아있는 홀드만
        # 담고 있으므로 그 위에서 검사하면 이 경고가 절대 나오지 않는다(v1.1 회귀).
        if any(not hold.is_active(current) for hold in self.unreleased_holds()):
            warnings.append("QPG-W010")
        if record:
            try:
                self.detect_anomaly(now=current, record=True)
            except PolicyError:
                pass
        if weekly is not None and weekly.age_sec(current) > self.config.freshness.snapshot_max_age_sec:
            warnings.append("QPG-W003")
        return Report(
            generated_at=current,
            since=since_epoch,
            weekly=weekly,
            session=session,
            burn=burn_summary,
            ladder=ladder.value,
            pools=tuple(pool_status),
            holds=holds,
            anomalies=anomalies,
            ingestion=ingestion,
            chain_seq=chain.tip_seq,
            chain_verified=chain.verified,
            warnings=tuple(sorted(set(warnings))),
        )

    def status_summary(self, *, now: int | None = None) -> dict[str, Any]:
        """`qpg-status/1` (control-room이 읽는 파일 계약 — §9.6)."""
        report = self.report(now=now)
        data = report.to_dict()
        holds = {hold.pool for hold in report.holds}
        return {
            "schema": STATUS_SCHEMA,
            "generated_at": report.generated_at,
            "generated_at_iso": iso_z(report.generated_at),
            "ladder": report.ladder,
            "weekly_remaining_ppm": None if report.weekly is None else report.weekly.remaining_ppm(),
            "session_used_ppm": None if report.session is None else report.session.used_ppm,
            "pools": [
                {
                    "pool": status.pool,
                    "budget_ppm": status.budget_ppm,
                    "hold": status.pool in holds,
                }
                for status in report.pools
            ],
            "active_holds": len(report.holds),
            "top_warning": (report.warnings[0] if report.warnings else None),
            "warnings": data.get("warnings", []),
        }

    # --- 자기 검증 ----------------------------------------------------
    def doctor(self, *, now: int | None = None) -> DoctorReport:
        from . import doctor as doctor_module

        current = self.now if now is None else int(now)
        return doctor_module.run(store=self.store, config=self.config, now=current)
