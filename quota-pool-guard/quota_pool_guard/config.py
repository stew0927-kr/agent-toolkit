"""`qpg.json` 로드·화이트리스트·기본값·routines (`docs/PLAN.md` §2.3)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import ConfigError, UsageError
from .models import POOLS, Pool
from .params import (
    DEFAULT_EST_PPM,
    DEFAULT_POOL_ROWS,
    Freshness,
    PolicyParams,
    PoolRow,
    QuotaParams,
    Thresholds,
    check_pools,
)
from .timeutil import tz_for
from .units import check_int

DEFAULT_DB_NAME = "qpg.db"
DEFAULT_HOME_DIR = ".quota-pool-guard"
DEFAULT_CONFIG_NAME = "qpg.json"

_ROUTINE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_POOL_TOOLS = {
    Pool.CC_INTERACTIVE.value: ("cc-headless", "cron-guard", "manual"),
    Pool.CC_HEADLESS.value: ("cc-headless", "cron-guard", "manual"),
    Pool.DUET_BRIEF.value: ("duet", "cron-guard"),
    Pool.DUET_ROUTINE.value: ("duet", "cron-guard"),
}
TOOLS: tuple[str, ...] = ("duet", "cc-headless", "cron-guard", "manual")

_TOP_KEYS = frozenset(
    {
        "version",
        "db_path",
        "display_tz",
        "utc_offset_minutes",
        "actor",
        "busy_timeout_ms",
        "snapshot_max_age_sec",
        "session_max_age_sec",
        "thresholds",
        "policy",
        "pools",
        "quota",
        "ingest",
        "routines",
        "chain_anchor_path",
        "report",
    }
)
_THRESHOLD_KEYS = frozenset(
    {
        "guarded_remaining_ppm",
        "tight_remaining_ppm",
        "critical_remaining_ppm",
        "session_high_ppm",
        "session_critical_ppm",
        "spike_ratio_ppm",
        "spike_min_delta_ppm",
        "baseline_days",
        "baseline_min_days",
    }
)
_POLICY_KEYS = frozenset(
    {
        "max_hold_minutes",
        "default_hold_minutes",
        "policy_hold_minutes",
        "reason_min_len",
        "hobble_factor_ppm",
        "plan_max_age_sec",
        "est_ppm_default",
    }
)
_POOL_KEYS = frozenset({"weight_ppm", "reserve_ppm", "priority", "enabled"})
_QUOTA_KEYS = frozenset({"weekly_nano"})
_INGEST_KEYS = frozenset(
    {"budgetctl", "headless", "prefix_guard", "cron_guard", "circuit_guard", "max_bytes",
     "max_skip_ratio_ppm"}
)
_INGEST_SOURCE_KEYS = {
    "budgetctl": frozenset({"enabled", "path", "table", "since_days"}),
    "headless": frozenset({"enabled", "path", "default_model"}),
    "prefix_guard": frozenset({"enabled", "path"}),
    "cron_guard": frozenset({"enabled", "path"}),
    "circuit_guard": frozenset({"enabled", "path"}),
}
_REPORT_KEYS = frozenset({"default_since", "max_rows"})
_ROUTINE_KEYS = frozenset({"id", "pool", "tool", "job_id", "model"})


@dataclass(frozen=True, slots=True)
class IngestSourceConfig:
    enabled: bool = False
    path: str | None = None
    table: str | None = None
    since_days: int | None = None
    default_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"enabled": self.enabled, "path": self.path}
        if self.table is not None:
            data["table"] = self.table
        if self.since_days is not None:
            data["since_days"] = self.since_days
        if self.default_model is not None:
            data["default_model"] = self.default_model
        return data


@dataclass(frozen=True, slots=True)
class IngestConfig:
    budgetctl: IngestSourceConfig = field(
        default_factory=lambda: IngestSourceConfig(table="reservations", since_days=30)
    )
    headless: IngestSourceConfig = field(default_factory=IngestSourceConfig)
    prefix_guard: IngestSourceConfig = field(default_factory=IngestSourceConfig)
    cron_guard: IngestSourceConfig = field(default_factory=IngestSourceConfig)
    circuit_guard: IngestSourceConfig = field(default_factory=IngestSourceConfig)
    max_bytes: int = 67_108_864
    max_skip_ratio_ppm: int = 100_000

    def source(self, name: str) -> IngestSourceConfig:
        key = name.replace("-", "_")
        if key not in _INGEST_SOURCE_KEYS:
            return IngestSourceConfig()
        return getattr(self, key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "budgetctl": self.budgetctl.to_dict(),
            "headless": self.headless.to_dict(),
            "prefix_guard": self.prefix_guard.to_dict(),
            "cron_guard": self.cron_guard.to_dict(),
            "circuit_guard": self.circuit_guard.to_dict(),
            "max_bytes": self.max_bytes,
            "max_skip_ratio_ppm": self.max_skip_ratio_ppm,
        }


@dataclass(frozen=True, slots=True)
class ReportConfig:
    default_since: str = "7d"
    max_rows: int = 200


@dataclass(frozen=True, slots=True)
class RoutineBinding:
    id: str
    pool: str
    tool: str
    job_id: str | None = None
    model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "pool": self.pool,
            "tool": self.tool,
            "job_id": self.job_id,
            "model": self.model,
        }


@dataclass(frozen=True, slots=True)
class Config:
    config_path: Path | None
    version: int
    db_path: Path
    display_tz: str
    utc_offset_minutes: int | None
    actor: str
    busy_timeout_ms: int
    thresholds: Thresholds
    freshness: Freshness
    policy: PolicyParams
    pools: tuple[PoolRow, ...]
    quota: QuotaParams
    ingest: IngestConfig
    routines: tuple[RoutineBinding, ...]
    chain_anchor_path: str | None
    report: ReportConfig
    tz: Any
    warnings: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)

    # --- 편의 ---
    def pool_row(self, pool: Pool | str) -> PoolRow:
        key = pool.value if isinstance(pool, Pool) else str(pool)
        for row in self.pools:
            if row.pool == key:
                return row
        raise ConfigError(code="QPG-E205", detail=f"pools에 {key}가 없습니다")

    def pool_enabled(self, pool: Pool | str) -> bool:
        return self.pool_row(pool).enabled

    def routines_for(self, pool: Pool | str) -> tuple[RoutineBinding, ...]:
        key = pool.value if isinstance(pool, Pool) else str(pool)
        return tuple(binding for binding in self.routines if binding.pool == key)

    def resolve_path(self, value: str | Path) -> Path:
        path = Path(str(value)).expanduser()
        if path.is_absolute():
            return path
        base = self.config_path.parent if self.config_path is not None else Path.cwd()
        return (base / path).resolve()

    def with_overrides(self, **changes: Any) -> "Config":
        return replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "config_path": None if self.config_path is None else str(self.config_path),
            "db_path": str(self.db_path),
            "display_tz": self.display_tz,
            "utc_offset_minutes": self.utc_offset_minutes,
            "actor": self.actor,
            "busy_timeout_ms": self.busy_timeout_ms,
            "snapshot_max_age_sec": self.freshness.snapshot_max_age_sec,
            "session_max_age_sec": self.freshness.session_max_age_sec,
            "thresholds": {
                "guarded_remaining_ppm": self.thresholds.guarded_remaining_ppm,
                "tight_remaining_ppm": self.thresholds.tight_remaining_ppm,
                "critical_remaining_ppm": self.thresholds.critical_remaining_ppm,
                "session_high_ppm": self.thresholds.session_high_ppm,
                "session_critical_ppm": self.thresholds.session_critical_ppm,
                "spike_ratio_ppm": self.thresholds.spike_ratio_ppm,
                "spike_min_delta_ppm": self.thresholds.spike_min_delta_ppm,
                "baseline_days": self.thresholds.baseline_days,
                "baseline_min_days": self.thresholds.baseline_min_days,
            },
            "policy": {
                "max_hold_minutes": self.policy.max_hold_minutes,
                "default_hold_minutes": self.policy.default_hold_minutes,
                "policy_hold_minutes": self.policy.policy_hold_minutes,
                "reason_min_len": self.policy.reason_min_len,
                "hobble_factor_ppm": self.policy.hobble_factor_ppm,
                "plan_max_age_sec": self.policy.plan_max_age_sec,
                "est_ppm_default": dict(self.policy.est_ppm_default),
            },
            "pools": {row.pool: row.to_dict() for row in self.pools},
            "quota": {"weekly_nano": self.quota.weekly_nano},
            "ingest": self.ingest.to_dict(),
            "routines": [binding.to_dict() for binding in self.routines],
            "chain_anchor_path": self.chain_anchor_path,
            "report": {
                "default_since": self.report.default_since,
                "max_rows": self.report.max_rows,
            },
        }


def _resolve_ingest_paths(ingest: IngestConfig, base_dir: Path) -> IngestConfig:
    """`ingest.*.path`는 설정 파일 위치 기준 상대 경로를 절대 경로로 바꾼다(§2.3)."""

    def _resolve(source: IngestSourceConfig) -> IngestSourceConfig:
        if source.path is None:
            return source
        path = Path(str(source.path)).expanduser()
        if not path.is_absolute():
            path = base_dir / path
        return replace(source, path=str(path))

    return replace(
        ingest,
        budgetctl=_resolve(ingest.budgetctl),
        headless=_resolve(ingest.headless),
        prefix_guard=_resolve(ingest.prefix_guard),
        cron_guard=_resolve(ingest.cron_guard),
        circuit_guard=_resolve(ingest.circuit_guard),
    )


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite number {value}")


def _require_bool(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ConfigError(code="QPG-E204", detail=f"{field_name}={value!r}")


def _require_str(value: Any, field_name: str, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str):
        raise ConfigError(code="QPG-E204", detail=f"{field_name}={value!r}")
    return value


def _check_keys(raw: Mapping[str, Any], allowed: frozenset[str], prefix: str) -> None:
    for key in raw:
        if key not in allowed:
            raise ConfigError(code="QPG-E203", detail=f"{prefix}{key}")


def _positive_int(value: Any, field_name: str, minimum: int, maximum: int) -> int:
    try:
        return check_int(value, field=field_name, minimum=minimum, maximum=maximum,
                         type_code="QPG-E204", range_code="QPG-E205")
    except UsageError as exc:
        raise ConfigError(code=exc.code, detail=exc.detail) from None


def _build_pools(raw: Any, warnings: list[str]) -> tuple[PoolRow, ...]:
    rows: list[PoolRow] = []
    given: Mapping[str, Any] = {}
    if raw is not None:
        if not isinstance(raw, dict):
            raise ConfigError(code="QPG-E204", detail="pools는 객체여야 합니다")
        given = raw
        for key, value in given.items():
            if key not in Pool.values():
                raise ConfigError(code="QPG-E203", detail=f"pools.{key}")
            if not isinstance(value, dict):
                raise ConfigError(code="QPG-E204", detail=f"pools.{key}")
            _check_keys(value, _POOL_KEYS, f"pools.{key}.")
    for default in DEFAULT_POOL_ROWS:
        entry = given.get(default.pool)
        if entry is None:
            rows.append(default)
            warnings.append("QPG-W016")
            continue
        weight = default.weight_ppm
        if "weight_ppm" in entry:
            weight = _positive_int(entry["weight_ppm"], f"pools.{default.pool}.weight_ppm", 0, 1_000_000)
        else:
            warnings.append("QPG-W016")
        reserve = default.reserve_ppm
        if "reserve_ppm" in entry:
            reserve = _positive_int(entry["reserve_ppm"], f"pools.{default.pool}.reserve_ppm", 0, 1_000_000)
        priority = default.priority
        if "priority" in entry:
            priority = _positive_int(entry["priority"], f"pools.{default.pool}.priority", 1, 4)
        else:
            warnings.append("QPG-W016")
        enabled = default.enabled
        if "enabled" in entry:
            enabled = _require_bool(entry["enabled"], f"pools.{default.pool}.enabled")
        rows.append(PoolRow(default.pool, weight, reserve, priority, enabled))
    return check_pools(rows)


def _build_routines(raw: Any) -> tuple[RoutineBinding, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(code="QPG-E204", detail="routines는 배열이어야 합니다")
    bindings: list[RoutineBinding] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ConfigError(code="QPG-E208", detail=f"routines[{index}]")
        _check_keys(entry, _ROUTINE_KEYS, f"routines[{index}].")
        routine_id = entry.get("id")
        if not isinstance(routine_id, str) or not _ROUTINE_ID.match(routine_id):
            raise ConfigError(code="QPG-E208", detail=f"routines[{index}].id={routine_id!r}")
        if routine_id in seen:
            raise ConfigError(code="QPG-E208", detail=f"중복 id {routine_id}")
        seen.add(routine_id)
        pool_value = entry.get("pool")
        try:
            pool = Pool.parse(pool_value)
        except Exception:
            raise ConfigError(code="QPG-E208", detail=f"{routine_id}.pool={pool_value!r}") from None
        tool = entry.get("tool")
        if tool not in TOOLS:
            raise ConfigError(code="QPG-E208", detail=f"{routine_id}.tool={tool!r}")
        if tool not in _POOL_TOOLS[pool.value]:
            raise ConfigError(
                code="QPG-E207", detail=f"{routine_id}: pool={pool.value} tool={tool}"
            )
        job_id = entry.get("job_id")
        if job_id is not None:
            job_id = _require_str(job_id, f"{routine_id}.job_id")
            if not 1 <= len(job_id) <= 128:
                raise ConfigError(code="QPG-E208", detail=f"{routine_id}.job_id 길이")
        if tool == "cron-guard" and not job_id:
            raise ConfigError(code="QPG-E208", detail=f"{routine_id}: cron-guard는 job_id가 필요합니다")
        model = entry.get("model")
        if model is not None:
            model = _require_str(model, f"{routine_id}.model")
            if not 1 <= len(model) <= 128:
                raise ConfigError(code="QPG-E208", detail=f"{routine_id}.model 길이")
        bindings.append(RoutineBinding(routine_id, pool.value, tool, job_id, model))
    return tuple(bindings)


def _build_ingest(raw: Any, warnings: list[str]) -> IngestConfig:
    if raw is None:
        return IngestConfig()
    if not isinstance(raw, dict):
        raise ConfigError(code="QPG-E204", detail="ingest는 객체여야 합니다")
    _check_keys(raw, _INGEST_KEYS, "ingest.")
    sources: dict[str, IngestSourceConfig] = {}
    for name, allowed in _INGEST_SOURCE_KEYS.items():
        entry = raw.get(name)
        if entry is None:
            sources[name] = IngestConfig().source(name)
            continue
        if not isinstance(entry, dict):
            raise ConfigError(code="QPG-E204", detail=f"ingest.{name}")
        _check_keys(entry, allowed, f"ingest.{name}.")
        enabled = _require_bool(entry.get("enabled", False), f"ingest.{name}.enabled")
        path = _require_str(entry.get("path"), f"ingest.{name}.path", allow_none=True)
        table = None
        since_days = None
        default_model = None
        if name == "budgetctl":
            table = _require_str(entry.get("table", "reservations"), "ingest.budgetctl.table")
            if table not in ("reservations", "ledger"):
                raise ConfigError(code="QPG-E205", detail=f"ingest.budgetctl.table={table!r}")
            since_days = _positive_int(entry.get("since_days", 30), "ingest.budgetctl.since_days", 0, 365)
        if name == "headless":
            default_model = _require_str(
                entry.get("default_model"), "ingest.headless.default_model", allow_none=True
            )
        if enabled and not path:
            raise ConfigError(code="QPG-E205", detail=f"ingest.{name}.path가 필요합니다")
        sources[name] = IngestSourceConfig(
            enabled=enabled, path=path, table=table, since_days=since_days, default_model=default_model
        )
    max_bytes = 67_108_864
    if "max_bytes" in raw:
        max_bytes = _positive_int(raw["max_bytes"], "ingest.max_bytes", 1_048_576, 1_073_741_824)
    max_skip = 100_000
    if "max_skip_ratio_ppm" in raw:
        max_skip = _positive_int(raw["max_skip_ratio_ppm"], "ingest.max_skip_ratio_ppm", 0, 500_000)
    return IngestConfig(
        budgetctl=sources["budgetctl"],
        headless=sources["headless"],
        prefix_guard=sources["prefix_guard"],
        cron_guard=sources["cron_guard"],
        circuit_guard=sources["circuit_guard"],
        max_bytes=max_bytes,
        max_skip_ratio_ppm=max_skip,
    )


def _build_policy(raw: Any, warnings: list[str]) -> PolicyParams:
    base = PolicyParams()
    if raw is None:
        warnings.append("QPG-W016")
        return base
    if not isinstance(raw, dict):
        raise ConfigError(code="QPG-E204", detail="policy는 객체여야 합니다")
    _check_keys(raw, _POLICY_KEYS, "policy.")
    values: dict[str, Any] = {}
    for name, minimum, maximum in (
        ("max_hold_minutes", 1, 10_080),
        ("default_hold_minutes", 1, 10_080),
        ("policy_hold_minutes", 1, 10_080),
        ("reason_min_len", 4, 200),
        ("hobble_factor_ppm", 1_000_000, 2_000_000),
        ("plan_max_age_sec", 60, 86_400),
    ):
        if name in raw:
            values[name] = _positive_int(raw[name], f"policy.{name}", minimum, maximum)
        else:
            warnings.append("QPG-W016")
    est = dict(DEFAULT_EST_PPM)
    if "est_ppm_default" in raw:
        raw_est = raw["est_ppm_default"]
        if not isinstance(raw_est, dict):
            raise ConfigError(code="QPG-E204", detail="policy.est_ppm_default")
        for key, value in raw_est.items():
            if key not in Pool.values():
                raise ConfigError(code="QPG-E203", detail=f"policy.est_ppm_default.{key}")
            est[key] = _positive_int(value, f"policy.est_ppm_default.{key}", 0, 100_000)
    else:
        warnings.append("QPG-W016")
    params = PolicyParams(est_ppm_default=est, **values)
    params.validate()
    return params


def _build_report(raw: Any) -> ReportConfig:
    base = ReportConfig()
    if raw is None:
        return base
    if not isinstance(raw, dict):
        raise ConfigError(code="QPG-E204", detail="report는 객체여야 합니다")
    _check_keys(raw, _REPORT_KEYS, "report.")
    since = base.default_since
    if "default_since" in raw:
        since = _require_str(raw["default_since"], "report.default_since") or base.default_since
        if not re.match(r"^(\d+[dh]|\d{4}-\d{2}-\d{2}.*)$", since):
            raise ConfigError(code="QPG-E205", detail=f"report.default_since={since!r}")
    max_rows = base.max_rows
    if "max_rows" in raw:
        max_rows = _positive_int(raw["max_rows"], "report.max_rows", 1, 5_000)
    return ReportConfig(default_since=since, max_rows=max_rows)


def _default_config(display_tz: str, utc_offset_minutes: int | None) -> tuple[Any, tuple[str, ...]]:
    tz, tz_warnings = tz_for(
        display_tz, utc_offset_minutes=utc_offset_minutes, allow_system_local=False
    )
    return tz, tz_warnings


def locate_config(explicit: str | Path | None = None, *, environ: Mapping[str, str] | None = None,
                  cwd: Path | None = None) -> tuple[Path | None, bool]:
    """탐색 순서(§2.3). (경로, 명시 여부)를 돌려준다."""
    env = os.environ if environ is None else environ
    if explicit is not None:
        path = Path(str(explicit)).expanduser()
        if not path.is_absolute() and cwd is not None:
            path = cwd / path
        return path, True
    env_path = env.get("QPG_CONFIG")
    if env_path:
        path = Path(env_path).expanduser()
        if not path.is_absolute() and cwd is not None:
            path = cwd / path
        return path, True
    base = Path.cwd() if cwd is None else cwd
    local = base / DEFAULT_CONFIG_NAME
    if local.exists():
        return local, False
    home = Path(env.get("HOME", str(Path.home()))) / DEFAULT_HOME_DIR / DEFAULT_CONFIG_NAME
    if home.exists():
        return home, False
    return None, False


def load_config(
    path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Config:
    """설정을 읽는다. 파일이 없으면 내장 기본값(경고 없음, T-C01)."""
    env = os.environ if environ is None else environ
    warnings: list[str] = []
    found, explicit = locate_config(path, environ=env, cwd=cwd)
    if found is None:
        config_path = None
        data: dict[str, Any] = {}
    else:
        config_path = Path(found)
        if explicit and not config_path.exists():
            raise ConfigError(code="QPG-E201", detail=str(config_path))
        if not config_path.exists():
            data = {}
            config_path = None
        else:
            try:
                text = config_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigError(code="QPG-E201", detail=f"{config_path}: {exc}") from None
            try:
                loaded = json.loads(text, parse_constant=_reject_constant, parse_float=_as_decimal_float)
            except ValueError as exc:
                raise ConfigError(code="QPG-E202", detail=f"{config_path}: {exc}") from None
            if not isinstance(loaded, dict):
                raise ConfigError(code="QPG-E202", detail=f"{config_path}: 최상위가 객체가 아닙니다")
            data = loaded

    if data:
        _check_keys(data, _TOP_KEYS, "")
        version = data.get("version")
        if version is None:
            raise ConfigError(code="QPG-E213", detail="version 키가 없습니다")
        if isinstance(version, bool) or not isinstance(version, int):
            raise ConfigError(code="QPG-E204", detail="version")
        if version != 1:
            raise ConfigError(code="QPG-E213", detail=f"version={version}")

    display_tz = data.get("display_tz", "Asia/Seoul")
    if not isinstance(display_tz, str):
        raise ConfigError(code="QPG-E204", detail="display_tz")
    utc_offset_minutes = data.get("utc_offset_minutes")
    if utc_offset_minutes is not None:
        utc_offset_minutes = _positive_int(
            utc_offset_minutes, "utc_offset_minutes", -840, 840
        )
    if data:
        tz, tz_warnings = tz_for(
            display_tz, utc_offset_minutes=utc_offset_minutes, allow_system_local=False
        )
        warnings.extend(tz_warnings)
    else:
        tz, tz_warnings = _default_config(display_tz, utc_offset_minutes)
        if tz_warnings:
            warnings.extend(tz_warnings)

    actor = data.get("actor", "local-user")
    if not isinstance(actor, str) or not 1 <= len(actor) <= 64 or _CONTROL.search(actor):
        raise ConfigError(code="QPG-E205", detail=f"actor={actor!r}")

    busy_timeout_ms = 5_000
    if "busy_timeout_ms" in data:
        busy_timeout_ms = _positive_int(data["busy_timeout_ms"], "busy_timeout_ms", 100, 60_000)

    freshness = Freshness(
        snapshot_max_age_sec=21_600,
        session_max_age_sec=3_600,
    )
    if "snapshot_max_age_sec" in data:
        freshness = Freshness(
            snapshot_max_age_sec=_positive_int(
                data["snapshot_max_age_sec"], "snapshot_max_age_sec", 60, 604_800
            ),
            session_max_age_sec=freshness.session_max_age_sec,
        )
    if "session_max_age_sec" in data:
        freshness = Freshness(
            snapshot_max_age_sec=freshness.snapshot_max_age_sec,
            session_max_age_sec=_positive_int(
                data["session_max_age_sec"], "session_max_age_sec", 60, 21_600
            ),
        )
    freshness.validate()

    thresholds_raw = data.get("thresholds")
    if thresholds_raw is not None and not isinstance(thresholds_raw, dict):
        raise ConfigError(code="QPG-E204", detail="thresholds")
    if isinstance(thresholds_raw, dict):
        _check_keys(thresholds_raw, _THRESHOLD_KEYS, "thresholds.")
    thresholds = Thresholds.from_raw(thresholds_raw)

    policy = _build_policy(data.get("policy"), warnings)
    pools = _build_pools(data.get("pools"), warnings)
    routines = _build_routines(data.get("routines"))

    quota = QuotaParams()
    quota_raw = data.get("quota")
    if quota_raw is not None:
        if not isinstance(quota_raw, dict):
            raise ConfigError(code="QPG-E204", detail="quota")
        _check_keys(quota_raw, _QUOTA_KEYS, "quota.")
        weekly_nano = quota_raw.get("weekly_nano")
        if weekly_nano is not None:
            quota = QuotaParams(
                weekly_nano=_positive_int(weekly_nano, "quota.weekly_nano", 1_000_000_000, 10**15)
            )
    quota.validate()

    ingest = _build_ingest(data.get("ingest"), warnings)
    report = _build_report(data.get("report"))

    chain_anchor_path = data.get("chain_anchor_path")
    if chain_anchor_path is not None:
        chain_anchor_path = _require_str(chain_anchor_path, "chain_anchor_path")

    db_path_raw = data.get("db_path", DEFAULT_DB_NAME)
    if not isinstance(db_path_raw, str) or len(db_path_raw) > 512:
        raise ConfigError(code="QPG-E205", detail=f"db_path={db_path_raw!r}")
    base_dir = config_path.parent if config_path is not None else (Path.cwd() if cwd is None else Path(cwd))
    db_path = Path(db_path_raw).expanduser()
    if not db_path.is_absolute():
        db_path = (base_dir / db_path).resolve()

    if not data:
        warnings = [warning for warning in warnings if warning != "QPG-W016"]

    ingest = _resolve_ingest_paths(ingest, base_dir)

    return Config(
        config_path=None if config_path is None else Path(config_path).resolve(),
        version=1,
        db_path=db_path,
        display_tz=display_tz,
        utc_offset_minutes=utc_offset_minutes,
        actor=actor,
        busy_timeout_ms=busy_timeout_ms,
        thresholds=thresholds,
        freshness=freshness,
        policy=policy,
        pools=pools,
        quota=quota,
        ingest=ingest,
        routines=routines,
        chain_anchor_path=chain_anchor_path,
        report=report,
        tz=tz,
        warnings=tuple(sorted(set(warnings))),
        raw=data,
    )


def _as_decimal_float(text: str) -> Any:
    """설정의 소수는 정수 설정에서 거부되도록 원문을 그대로 돌려준다."""
    return float(text)


def resolve_db_path(config: Config, db_arg: str | None, environ: Mapping[str, str] | None = None) -> Path:
    """`--db` > `QPG_DB` > `config.db_path` > `~/.quota-pool-guard/qpg.db`."""
    env = os.environ if environ is None else environ
    if db_arg:
        return Path(str(db_arg)).expanduser().resolve()
    env_db = env.get("QPG_DB")
    if env_db:
        return Path(env_db).expanduser().resolve()
    if config.db_path is not None:
        return Path(config.db_path)
    home = Path(env.get("HOME", str(Path.home())))
    return (home / DEFAULT_HOME_DIR / DEFAULT_DB_NAME).resolve()


def resolve_actor(config: Config, actor_arg: str | None,
                  environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    candidate = actor_arg or env.get("QPG_ACTOR") or config.actor or "local-user"
    if not isinstance(candidate, str) or not 1 <= len(candidate) <= 64 or _CONTROL.search(candidate):
        raise ConfigError(code="QPG-E205", detail=f"actor={candidate!r}")
    return candidate


def dumps_config(config: Config) -> str:
    return json.dumps(config.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)


def default_config() -> Config:
    return load_config(None, environ={"HOME": os.environ.get("HOME", "/tmp")}, cwd=Path(os.getcwd()))
