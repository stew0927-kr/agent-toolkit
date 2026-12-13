"""검증된 파라미터 (`docs/PLAN.md` §4.4) — 파일 읽기를 모른다."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import ConfigError
from .models import POOLS, Pool
from .units import PPM_FULL, _half_up, check_int

DEFAULT_EST_PPM: dict[str, int] = {
    Pool.CC_INTERACTIVE.value: 5_000,
    Pool.CC_HEADLESS.value: 20_000,
    Pool.DUET_BRIEF.value: 2_000,
    Pool.DUET_ROUTINE.value: 5_000,
}


@dataclass(frozen=True, slots=True)
class Thresholds:
    guarded_remaining_ppm: int = 300_000
    tight_remaining_ppm: int = 150_000
    critical_remaining_ppm: int = 50_000
    session_high_ppm: int = 800_000
    session_critical_ppm: int = 950_000
    spike_ratio_ppm: int = 2_000_000
    spike_min_delta_ppm: int = 20_000
    baseline_days: int = 7
    baseline_min_days: int = 3

    def validate(self) -> None:
        if not (self.guarded_remaining_ppm >= self.tight_remaining_ppm >=
                self.critical_remaining_ppm >= 0):
            raise ConfigError(
                code="QPG-E209",
                detail=(
                    f"guarded={self.guarded_remaining_ppm} tight={self.tight_remaining_ppm} "
                    f"critical={self.critical_remaining_ppm}"
                ),
            )
        if self.session_high_ppm > self.session_critical_ppm:
            raise ConfigError(
                code="QPG-E209",
                detail=f"session_high={self.session_high_ppm} > critical={self.session_critical_ppm}",
            )
        if self.baseline_min_days > self.baseline_days:
            raise ConfigError(
                code="QPG-E209",
                detail=f"baseline_min_days={self.baseline_min_days} > baseline_days={self.baseline_days}",
            )
        for name, value in (
            ("guarded_remaining_ppm", self.guarded_remaining_ppm),
            ("tight_remaining_ppm", self.tight_remaining_ppm),
            ("critical_remaining_ppm", self.critical_remaining_ppm),
            ("session_high_ppm", self.session_high_ppm),
            ("session_critical_ppm", self.session_critical_ppm),
        ):
            if value < 0 or value > PPM_FULL:
                raise ConfigError(code="QPG-E205", detail=f"thresholds.{name}={value}")
        if self.spike_ratio_ppm < 1_000_000 or self.spike_ratio_ppm > 10_000_000:
            raise ConfigError(code="QPG-E205", detail=f"thresholds.spike_ratio_ppm={self.spike_ratio_ppm}")
        if self.spike_min_delta_ppm < 0 or self.spike_min_delta_ppm > PPM_FULL:
            raise ConfigError(code="QPG-E205", detail=f"thresholds.spike_min_delta_ppm={self.spike_min_delta_ppm}")
        if self.baseline_days < 3 or self.baseline_days > 14:
            raise ConfigError(code="QPG-E205", detail=f"thresholds.baseline_days={self.baseline_days}")
        if self.baseline_min_days < 1:
            raise ConfigError(code="QPG-E205", detail=f"thresholds.baseline_min_days={self.baseline_min_days}")

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any] | None) -> "Thresholds":
        if raw is None:
            return cls()
        base = cls()
        values: dict[str, int] = {}
        for name in (
            "guarded_remaining_ppm",
            "tight_remaining_ppm",
            "critical_remaining_ppm",
            "session_high_ppm",
            "session_critical_ppm",
            "spike_ratio_ppm",
            "spike_min_delta_ppm",
            "baseline_days",
            "baseline_min_days",
        ):
            if name in raw:
                values[name] = check_int(
                    raw[name], field=f"thresholds.{name}", type_code="QPG-E204", range_code="QPG-E205"
                )
        thresholds = cls(**{**{k: getattr(base, k) for k in values}, **values}) if values else base
        thresholds.validate()
        return thresholds


@dataclass(frozen=True, slots=True)
class Freshness:
    snapshot_max_age_sec: int = 21_600
    session_max_age_sec: int = 3_600

    def validate(self) -> None:
        if not 60 <= self.snapshot_max_age_sec <= 604_800:
            raise ConfigError(code="QPG-E205", detail=f"snapshot_max_age_sec={self.snapshot_max_age_sec}")
        if not 60 <= self.session_max_age_sec <= 21_600:
            raise ConfigError(code="QPG-E205", detail=f"session_max_age_sec={self.session_max_age_sec}")


@dataclass(frozen=True, slots=True)
class PolicyParams:
    max_hold_minutes: int = 10_080
    default_hold_minutes: int = 120
    policy_hold_minutes: int = 720
    reason_min_len: int = 8
    hobble_factor_ppm: int = 1_110_000
    plan_max_age_sec: int = 21_600
    est_ppm_default: Mapping[str, int] = field(default_factory=lambda: dict(DEFAULT_EST_PPM))

    def est_for(self, pool: Pool | str) -> int:
        key = pool.value if isinstance(pool, Pool) else str(pool)
        return int(self.est_ppm_default.get(key, DEFAULT_EST_PPM.get(key, 5_000)))

    def validate(self) -> None:
        if not 1 <= self.max_hold_minutes <= 10_080:
            raise ConfigError(code="QPG-E205", detail=f"policy.max_hold_minutes={self.max_hold_minutes}")
        if not 1 <= self.default_hold_minutes <= self.max_hold_minutes:
            raise ConfigError(
                code="QPG-E205",
                detail=f"policy.default_hold_minutes={self.default_hold_minutes} > max={self.max_hold_minutes}",
            )
        if not 1 <= self.policy_hold_minutes <= self.max_hold_minutes:
            raise ConfigError(
                code="QPG-E205",
                detail=f"policy.policy_hold_minutes={self.policy_hold_minutes} > max={self.max_hold_minutes}",
            )
        if not 4 <= self.reason_min_len <= 200:
            raise ConfigError(code="QPG-E205", detail=f"policy.reason_min_len={self.reason_min_len}")
        if not 1_000_000 <= self.hobble_factor_ppm <= 2_000_000:
            raise ConfigError(code="QPG-E205", detail=f"policy.hobble_factor_ppm={self.hobble_factor_ppm}")
        if not 60 <= self.plan_max_age_sec <= 86_400:
            raise ConfigError(code="QPG-E205", detail=f"policy.plan_max_age_sec={self.plan_max_age_sec}")
        for key, value in self.est_ppm_default.items():
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100_000:
                raise ConfigError(code="QPG-E205", detail=f"policy.est_ppm_default.{key}={value!r}")


@dataclass(frozen=True, slots=True)
class QuotaParams:
    weekly_nano: int | None = None

    def validate(self) -> None:
        if self.weekly_nano is None:
            return
        if isinstance(self.weekly_nano, bool) or not isinstance(self.weekly_nano, int):
            raise ConfigError(code="QPG-E204", detail=f"quota.weekly_nano={self.weekly_nano!r}")
        if not NANO_MIN <= self.weekly_nano <= NANO_MAX:
            raise ConfigError(code="QPG-E205", detail=f"quota.weekly_nano={self.weekly_nano}")

    def cost_to_ppm(self, cost_nano: int) -> int | None:
        """`quota.weekly_nano`가 없으면 None(환산하지 않는다)."""
        if self.weekly_nano is None:
            return None
        return _half_up(int(cost_nano) * PPM_FULL, int(self.weekly_nano))

    def require_ppm(self, cost_nano: int) -> int:
        """환산이 **필요한** 호출자용 — 설정이 없으면 `QPG-E206`."""
        value = self.cost_to_ppm(cost_nano)
        if value is None:
            raise ConfigError(code="QPG-E206")
        return value


NANO_MIN = 1_000_000_000
NANO_MAX = 10**15


@dataclass(frozen=True, slots=True)
class PoolRow:
    pool: str
    weight_ppm: int
    reserve_ppm: int
    priority: int
    enabled: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "pool": self.pool,
            "weight_ppm": self.weight_ppm,
            "reserve_ppm": self.reserve_ppm,
            "priority": self.priority,
            "enabled": self.enabled,
        }


DEFAULT_POOL_ROWS: tuple[PoolRow, ...] = (
    PoolRow(Pool.CC_INTERACTIVE.value, 400_000, 50_000, 1, True),
    PoolRow(Pool.CC_HEADLESS.value, 300_000, 0, 2, True),
    PoolRow(Pool.DUET_BRIEF.value, 200_000, 0, 3, True),
    PoolRow(Pool.DUET_ROUTINE.value, 100_000, 0, 4, True),
)


def check_pools(rows: "list[PoolRow] | tuple[PoolRow, ...]") -> tuple[PoolRow, ...]:
    """풀 설정 불변식(§2.3.2): 가중치 합·priority 유일·reserve는 대화형 전용."""
    if len(rows) != len(POOLS):
        raise ConfigError(code="QPG-E205", detail=f"pools 정의가 {len(rows)}개입니다(4개 필요)")
    seen = {row.pool for row in rows}
    if seen != set(Pool.values()):
        raise ConfigError(code="QPG-E205", detail=f"pools={sorted(seen)}")
    total = sum(row.weight_ppm for row in rows)
    if total > PPM_FULL:
        raise ConfigError(code="QPG-E210", detail=f"가중치 합 {total}ppm")
    priorities = [row.priority for row in rows]
    if len(set(priorities)) != len(priorities):
        raise ConfigError(code="QPG-E214", detail=f"priority={priorities}")
    for row in rows:
        if row.pool != Pool.CC_INTERACTIVE.value and row.reserve_ppm != 0:
            raise ConfigError(code="QPG-E215", detail=f"{row.pool}.reserve_ppm={row.reserve_ppm}")
        if not 0 <= row.weight_ppm <= PPM_FULL:
            raise ConfigError(code="QPG-E205", detail=f"{row.pool}.weight_ppm={row.weight_ppm}")
        if not 0 <= row.reserve_ppm <= PPM_FULL:
            raise ConfigError(code="QPG-E205", detail=f"{row.pool}.reserve_ppm={row.reserve_ppm}")
        if not 1 <= row.priority <= 4:
            raise ConfigError(code="QPG-E205", detail=f"{row.pool}.priority={row.priority}")
    return tuple(sorted(rows, key=lambda row: row.priority))
