"""4종 입력 어댑터 (`docs/PLAN.md` §4.9, §7).

리더는 **값만 낸다**(DB 쓰기 없음). 이웃 도구 파일은 `mode=ro`로만 열고,
경로는 `seal()`로 봉인한다(심링크 거부·크기 상한·realpath).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .errors import InputError
from .jsonio import sha256_hex
from .models import EventInput, JobRow, Pool
from .timeutil import iso_parse
from .units import parse_usd_nano

MAX_DEFAULT_BYTES = 64 * 1024 * 1024
MAX_PREFIX_SKIP = 10
BUDGETCTL_APPLICATION_ID = 0x42554354
HARD_ROW_CAP = 200_000

SELECT_BUDGETCTL: dict[str, str] = {
    "reservations": (
        "SELECT id, job, model, session, state, est_nano, actual_nano,"
        " input_tokens, output_tokens, started_at"
        " FROM reservations WHERE state <> 'void' AND started_at >= ?"
        " ORDER BY started_at LIMIT ?"
    ),
    "ledger": (
        "SELECT id, job, model, session, state, est_nano, actual_nano,"
        " input_tokens, output_tokens, started_at"
        " FROM ledger WHERE state <> 'void' AND started_at >= ?"
        " ORDER BY started_at LIMIT ?"
    ),
}


@dataclass
class ReaderStats:
    """리더가 세는 것을 모아 두는 자리(ledger가 결과로 옮긴다)."""

    lines_seen: int = 0
    accepted: int = 0
    skipped: int = 0
    failed: int = 0
    data_lines: int = 0
    warnings: list[str] = field(default_factory=list)
    error_code: str | None = None

    def warn(self, code: str) -> None:
        self.warnings.append(code)

    def skip_ratio_ppm(self) -> int:
        total = self.data_lines or self.lines_seen
        if total <= 0:
            return 0
        return (self.skipped + self.failed) * 1_000_000 // total


def seal(
    path: str | Path,
    *,
    allow_symlink: bool = False,
    max_bytes: int = MAX_DEFAULT_BYTES,
    must_exist: bool = True,
    allow_dir: bool = False,
) -> Path:
    """경로 봉인(§12.1 T5·§12.4). 심링크 검사는 `realpath` **전에** 한다.

    정규 파일만 받는다: FIFO·소켓·장치를 열면 읽기가 영원히 불록되므로(실측:
    `snapshot --ingest ... --path <fifo>`가 죽지 않았다) `QPG-E309`로 거부한다.
    길이 상한(`QPG-E323`)은 파일시스템 호출 **전에** 본다(ENAMETOOLONG이
    `QPG-E703` 내부 오류로 새는 것을 막는다).
    """
    raw = Path(str(path)).expanduser()
    raw_text = str(raw)
    if len(raw_text) > 1024:
        raise InputError(code="QPG-E323", detail=f"{len(raw_text)}자")
    if not raw.is_absolute():
        raw = Path(os.getcwd()) / raw
    try:
        if raw.is_symlink() and not allow_symlink:
            raise InputError(code="QPG-E311", detail=str(raw))
        real = Path(os.path.realpath(raw))
    except OSError as exc:
        raise InputError(code="QPG-E308", detail=str(exc)) from None
    if must_exist and not real.exists():
        raise InputError(code="QPG-E308", detail=str(real))
    if real.exists():
        try:
            info = real.stat()
        except OSError as exc:
            raise InputError(code="QPG-E308", detail=str(exc)) from None
        if stat.S_ISDIR(info.st_mode):
            if not allow_dir:
                raise InputError(code="QPG-E309", detail=str(real))
        elif not stat.S_ISREG(info.st_mode):
            raise InputError(code="QPG-E309", detail=str(real))
        elif info.st_size > max_bytes:
            raise InputError(code="QPG-E310", detail=f"{info.st_size} bytes > {max_bytes}")
    if len(str(real)) > 1024:
        raise InputError(code="QPG-E323", detail=f"{len(str(real))}자")
    return real


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise InputError(code="QPG-E312", detail=str(path)) from None
    except OSError as exc:
        raise InputError(code="QPG-E308", detail=str(exc)) from None


def _iter_lines(path: Path) -> Iterator[str]:
    """줄 단위 스트리밍(`\\r\\n`·`\\r`·`\\n` 허용, BOM 무시)."""
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            for raw in handle:
                yield raw.rstrip("\r\n").rstrip("\r")
    except UnicodeDecodeError:
        raise InputError(code="QPG-E312", detail=str(path)) from None
    except OSError as exc:
        raise InputError(code="QPG-E308", detail=str(exc)) from None


def _last_json_object(line: str) -> dict[str, Any] | None:
    """줄에 쓰레기가 섞여도 마지막 `{...}`를 쓴다(`raw_decode`로 꼬리 쓰레기를 버린다)."""
    text = line.strip()
    if not text:
        return None
    decoder = json.JSONDecoder(parse_float=Decimal, parse_constant=_reject)
    fallback: dict[str, Any] | None = None
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            loaded, _end = decoder.raw_decode(text[index:])
        except (ValueError, InvalidOperation):
            continue
        if not isinstance(loaded, dict):
            continue
        fallback = loaded
        if "total_cost_usd" in loaded or "type" in loaded:
            return loaded
    return fallback


def _reject(value: str) -> Any:
    raise ValueError(f"non-finite {value}")


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, float):
        return int(round(value))
    if isinstance(value, str):
        try:
            return int(Decimal(value))
        except (InvalidOperation, ValueError):
            return None
    return None


def _first(obj: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in obj:
            value = obj[name]
            if value is not None:
                return value
    return None


class PoolMapping:
    """job/model → pool 귀속 규칙(§7.6)."""

    def __init__(
        self,
        routines: Sequence[Any] = (),
        *,
        job_pool: Mapping[str, str] | None = None,
        model_pool: Mapping[str, str] | None = None,
        defaults: Mapping[str, str] | None = None,
    ) -> None:
        self.routines = tuple(routines)
        self.job_pool = dict(job_pool or {})
        self.model_pool = dict(model_pool or {})
        self.defaults = dict(defaults or {"headless": Pool.CC_HEADLESS.value})

    def resolve(self, *, job: str | None, model: str | None,
                session: str | None = None, source: str | None = None) -> str | None:
        pool, _ = self.resolve_detail(job=job, model=model, session=session, source=source)
        return pool

    def resolve_detail(
        self,
        *,
        job: str | None,
        model: str | None,
        session: str | None = None,
        source: str | None = None,
    ) -> tuple[str | None, tuple[str, ...]]:
        warnings: list[str] = []
        if job:
            if job in self.job_pool:
                return self.job_pool[job], ()
            matched = {b.pool for b in self.routines if b.job_id and b.job_id == job}
            if len(matched) == 1:
                return next(iter(matched)), ()
            if len(matched) > 1:
                return None, ("QPG-W022",)
        if model:
            if model in self.model_pool:
                return self.model_pool[model], ()
            matched = {b.pool for b in self.routines if b.model and b.model == model}
            if len(matched) == 1:
                return next(iter(matched)), ()
            if len(matched) > 1:
                return None, ("QPG-W022",)
        if source and source in self.defaults:
            return self.defaults[source], ()
        return None, tuple(warnings)


# --- budgetctl ---------------------------------------------------------


SQLITE_HEADER = b"SQLite format 3\x00"


def _connect_ro(path: Path) -> sqlite3.Connection:
    try:
        with open(path, "rb") as handle:
            header = handle.read(16)
    except OSError as exc:
        raise InputError(code="QPG-E308", detail=str(exc)) from None
    if header and header != SQLITE_HEADER:
        raise InputError(code="QPG-E313", detail=f"{path}: SQLite 헤더가 아닙니다")
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0,
                              isolation_level=None)
    except sqlite3.Error as exc:
        raise InputError(code="QPG-E313", detail=str(exc)) from None
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.DatabaseError as exc:
        con.close()
        message = str(exc).lower()
        if "not a database" in message or "malformed" in message:
            raise InputError(code="QPG-E313", detail=str(exc)) from None
        raise InputError(code="QPG-E315", detail=str(exc)) from None
    return con


def iter_budgetctl(
    path: Path,
    *,
    table: str = "reservations",
    since: int,
    max_rows: int = HARD_ROW_CAP,
    stats: ReaderStats | None = None,
    mapping: PoolMapping | None = None,
) -> Iterator[EventInput]:
    stats = stats if stats is not None else ReaderStats()
    if table not in SELECT_BUDGETCTL:
        raise InputError(code="QPG-E315", detail=f"table={table!r}")
    con = _connect_ro(Path(path))
    try:
        try:
            app_id = int(con.execute("PRAGMA application_id").fetchone()[0])
        except sqlite3.Error as exc:
            raise InputError(code="QPG-E313", detail=str(exc)) from None
        if app_id != BUDGETCTL_APPLICATION_ID:
            raise InputError(code="QPG-E314", detail="0x%08X" % app_id)
        limit = min(int(max_rows), HARD_ROW_CAP)
        try:
            rows = con.execute(SELECT_BUDGETCTL[table], (int(since), limit)).fetchall()
        except sqlite3.Error as exc:
            raise InputError(code="QPG-E315", detail=str(exc)) from None
        for row in rows:
            stats.lines_seen += 1
            stats.data_lines += 1
            reservation_id = row[0]
            job = row[1]
            model = row[2]
            session = row[3]
            est_nano = _to_int(row[5])
            actual_nano = _to_int(row[6])
            started_at = row[9]
            at = _to_int(started_at)
            if at is None or at <= 0 or not reservation_id:
                stats.skipped += 1
                stats.warn("QPG-W014")
                continue
            cost = actual_nano if actual_nano is not None else est_nano
            pool = None
            if mapping is not None:
                pool, warnings = mapping.resolve_detail(job=job, model=model, session=session)
                for warning in warnings:
                    stats.warn(warning)
            stats.accepted += 1
            yield EventInput(
                at=int(at),
                source="budgetctl",
                source_key=sha256_hex(f"budgetctl|{reservation_id}"),
                pool=pool,
                cost_nano=cost,
                input_tokens=_to_int(row[7]),
                output_tokens=_to_int(row[8]),
                cached_tokens=None,
                lost_tokens=None,
                model=None if model is None else str(model),
                job=None if job is None else str(job),
                window_kind="unknown",
                raw_ref=f"budgetctl:{table}:{str(reservation_id)[:12]}",
            )
    finally:
        con.close()


def budgetctl_summary(path: Path, *, table: str = "reservations") -> dict[str, int]:
    """정산 전(reserved) 건수 같은 요약(§7.7). 쓰지 않는다."""
    con = _connect_ro(Path(path))
    try:
        out: dict[str, int] = {}
        try:
            rows = con.execute(
                f"SELECT state, COUNT(*) FROM {table} GROUP BY state"
            ).fetchall()
        except sqlite3.Error:
            return {}
        for state, count in rows:
            out[str(state)] = int(count)
        return out
    finally:
        con.close()


# --- Claude Code headless JSON ----------------------------------------


def iter_headless(
    path: Path,
    *,
    mapping: PoolMapping | None = None,
    stats: ReaderStats | None = None,
    default_model: str | None = None,
    now: int | None = None,
    max_bytes: int = MAX_DEFAULT_BYTES,
    limit: int | None = None,
) -> Iterator[EventInput]:
    stats = stats if stats is not None else ReaderStats()
    target = Path(path)
    files: list[Path] = []
    if target.is_dir():
        files = sorted(p for p in target.iterdir() if p.is_file() and p.suffix in (".jsonl", ".json"))
    else:
        files = [target]
    found_cost = 0
    emitted = 0
    for file_path in files:
        try:
            mtime: int | None = int(file_path.stat().st_mtime)
        except OSError:
            mtime = None
        for line in _iter_lines(file_path):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            stats.lines_seen += 1
            stats.data_lines += 1
            if limit is not None and emitted >= int(limit):
                return
            obj = _last_json_object(stripped)
            if obj is None:
                stats.skipped += 1
                stats.warn("QPG-W014")
                continue
            raw_cost = obj.get("total_cost_usd")
            cost_nano = None
            if raw_cost is not None:
                try:
                    if isinstance(raw_cost, bool):
                        raise ValueError("bool")
                    cost_nano = parse_usd_nano(raw_cost if isinstance(raw_cost, (int, Decimal, str))
                                               else str(raw_cost))
                except Exception:
                    cost_nano = None
            if cost_nano is None or cost_nano <= 0:
                stats.skipped += 1
                stats.warn("QPG-W014")
                continue
            found_cost += 1
            session_id = obj.get("session_id")
            at = None
            if "at" in obj:
                try:
                    at = iso_parse(obj["at"], field="at")
                except Exception:
                    at = None
            if at is None:
                at = mtime if mtime is not None else now
            if at is None:
                stats.skipped += 1
                stats.warn("QPG-W014")
                continue
            usage = obj.get("usage")
            usage_map = usage if isinstance(usage, dict) else {}
            input_tokens = _to_int(_first(usage_map, "input_tokens", "inputTokens"))
            output_tokens = _to_int(_first(usage_map, "output_tokens", "outputTokens"))
            cached_tokens = _to_int(
                _first(usage_map, "cache_read_input_tokens", "cached_tokens", "cacheReadInputTokens")
            )
            model = obj.get("model") or default_model
            model_str = None if model is None else str(model)
            is_error = bool(obj.get("is_error"))
            job = "headless:error" if is_error else None
            if session_id:
                key = sha256_hex(f"headless|{session_id}|{at}|{cost_nano}")
            else:
                line_hash = hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:8]
                key = sha256_hex(f"headless|anon|{at}|{cost_nano}|{line_hash}")
            pool = None
            if mapping is not None:
                pool, warnings = mapping.resolve_detail(job=job, model=model_str, source="headless")
                for warning in warnings:
                    stats.warn(warning)
            stats.accepted += 1
            emitted += 1
            yield EventInput(
                at=int(at),
                source="headless",
                source_key=key,
                pool=pool,
                cost_nano=int(cost_nano),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                lost_tokens=None,
                model=model_str,
                job=job,
                window_kind="session5h",
                raw_ref=f"headless:{file_path.name}:{obj.get('duration_ms')}",
            )
    if found_cost == 0 and stats.data_lines > 0:
        raise InputError(code="QPG-E316", detail=str(path))


# --- prefix-guard 감사 JSONL ------------------------------------------


def iter_prefix_audit(
    path: Path,
    *,
    mapping: PoolMapping | None = None,
    stats: ReaderStats | None = None,
    limit: int | None = None,
) -> Iterator[EventInput]:
    stats = stats if stats is not None else ReaderStats()
    corrupt = 0
    lines = list(_iter_lines(Path(path)))
    total = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        stats.lines_seen += 1
        record: Any = None
        try:
            record = json.loads(stripped)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            corrupt += 1
            stats.skipped += 1
            stats.warn("QPG-W014")
            if index == total - 1:
                # 자라는 중인 파일의 마지막 불완전 줄은 조용히 넘긴다.
                stats.warnings = [w for w in stats.warnings if w != "QPG-W014"]
                corrupt -= 1
                stats.skipped -= 1
                continue
            if corrupt > MAX_PREFIX_SKIP:
                raise InputError(code="QPG-E318", detail=f"{corrupt}줄")
            continue
        if record.get("type") != "request":
            continue
        stats.data_lines += 1
        if limit is not None and stats.accepted >= int(limit):
            return
        at = None
        if record.get("ts") is not None:
            try:
                at = iso_parse(record["ts"], field="ts")
            except Exception:
                at = None
        if at is None:
            stats.skipped += 1
            stats.warn("QPG-W014")
            continue
        usage = record.get("usage")
        usage_map = usage if isinstance(usage, dict) else {}
        valid = usage_map.get("valid", True)
        input_tokens = _to_int(_first(usage_map, "input_total", "input_tokens")) if valid else None
        cached_tokens = _to_int(_first(usage_map, "cached_read", "cached_tokens")) if valid else None
        lost_tokens = _to_int(record.get("lost"))
        session = record.get("session")
        run_id = record.get("run_id") or ""
        seq = record.get("seq")
        model = record.get("model")
        model_str = None if model is None else str(model)
        job = f"prefix:{str(session)[:32]}" if session else None
        pool = None
        if mapping is not None:
            pool, warnings = mapping.resolve_detail(job=job, model=model_str)
            for warning in warnings:
                stats.warn(warning)
        key = sha256_hex(f"prefix_guard|{run_id}|{session}|{seq}")
        cause = record.get("cause")
        stats.accepted += 1
        yield EventInput(
            at=int(at),
            source="prefix_guard",
            source_key=key,
            pool=pool,
            cost_nano=None,
            input_tokens=input_tokens,
            output_tokens=None,
            cached_tokens=cached_tokens,
            lost_tokens=lost_tokens,
            model=model_str,
            job=job,
            window_kind="session5h",
            raw_ref=f"prefix:{str(run_id)[:12]}:cause={cause}",
        )


# --- cron-guard (읽기 전용, 존재 확인) ---------------------------------


def iter_cron_guard(path: Path) -> Iterator[JobRow]:
    con = _connect_ro(Path(path))
    try:
        try:
            rows = con.execute(
                "SELECT job_id, name, enabled, expected_interval_sec, last_success_at,"
                " disabled_reason FROM jobs ORDER BY job_id"
            ).fetchall()
        except sqlite3.Error as exc:
            raise InputError(code="QPG-E315", detail=str(exc)) from None
        for row in rows:
            yield JobRow(
                job_id=str(row[0]),
                name=None if row[1] is None else str(row[1]),
                enabled=bool(row[2]),
                expected_interval_sec=_to_int(row[3]),
                last_success_at=None if row[4] is None else str(row[4]),
                disabled_reason=None if row[5] is None else str(row[5]),
            )
    finally:
        con.close()


# --- circuit-guard (읽기 전용) ----------------------------------------


def circuit_breaker_open(path: str | Path, name: str | None = None) -> bool:
    """`breaker.state == 'open'`이면 True. 열 수 없으면 False(부가 입력)."""
    try:
        con = _connect_ro(Path(path))
    except InputError:
        return False
    try:
        try:
            if name:
                row = con.execute("SELECT state FROM breaker WHERE name = ?", (name,)).fetchone()
                return bool(row is not None and str(row[0]) == "open")
            row = con.execute("SELECT COUNT(*) FROM breaker WHERE state = 'open'").fetchone()
            return bool(row is not None and int(row[0]) > 0)
        except sqlite3.Error:
            return False
    finally:
        con.close()


def source_name(value: str) -> str:
    """CLI의 `prefix-guard` → 내부 `prefix_guard`."""
    return value.replace("-", "_")
