"""정책·설정 — 데이터클래스와 엄격한 검증(`CG-E1xx`)."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Mapping

from .errors import ConfigIssue
from .outcome import Outcome
from .retry import JITTER_MODES

NAME_PATTERN = r"^[a-z0-9_.:-]{1,64}$"


@dataclass(frozen=True)
class WindowSpec:
    kind: str = "count"        # count | time
    size: int = 20
    min_calls: int = 10


@dataclass(frozen=True)
class BreakerPolicy:
    failure_rate: float = 0.5
    slow_rate: float = 0.5
    slow_after: float = 5.0
    minimum_calls: int = 10
    window: WindowSpec = field(default_factory=WindowSpec)
    open_duration: float = 30.0
    open_duration_max: float = 600.0
    open_multiplier: float = 2.0
    open_jitter: float = 0.2
    half_open_successes: int = 1
    probe_ttl: float | None = None
    reset_after: float = 300.0
    clock_drift_tolerance: float = 2.0
    clock_drift_large: float = 3600.0
    client_error: str = "ignore"
    permanent_status: frozenset[int] = frozenset({501})
    ignore_exceptions: tuple[type[BaseException], ...] = ()
    timeout: float = 10.0
    max_elapsed: float = 30.0

    # --- 파생 값 ---
    @property
    def resolved_probe_ttl(self) -> float:
        if self.probe_ttl is not None:
            return float(self.probe_ttl)
        return max(self.max_elapsed + 5.0, 30.0)

    def backoff(self, trip_count: int, rng: Any) -> float:
        """열림 지속시간(초). `trip_count`는 **증가 후** 값."""
        count = max(1, int(trip_count))
        raw = self.open_duration * (self.open_multiplier ** (count - 1))
        capped = min(self.open_duration_max, raw)
        jittered = capped * (1.0 + rng.uniform(-self.open_jitter, self.open_jitter))
        return max(self.open_duration * 0.5, jittered)

    def with_overrides(self, **kwargs: Any) -> "BreakerPolicy":
        clean = {k: v for k, v in kwargs.items() if v is not None}
        if not clean:
            return self
        return replace(self, **clean)


@dataclass(frozen=True)
class BulkheadPolicy:
    limit: int = 4
    queue: int = 2
    queue_wait: float = 0.25
    mode: str = "local"
    lease_ttl: float | None = None

    def resolved_lease_ttl(self, max_elapsed: float = 30.0) -> float:
        if self.lease_ttl is not None:
            return float(self.lease_ttl)
        return max(max_elapsed + 5.0, 30.0)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 1
    base_delay: float = 0.25
    max_delay: float = 5.0
    jitter: str = "full"
    retry_on: frozenset[Outcome] = frozenset({Outcome.FAILURE, Outcome.TIMEOUT})
    retry_status: frozenset[int] | None = None
    respect_retry_after: bool = True
    retry_after_max: float = 30.0
    idempotent: bool = False
    allow_unsafe_retry: bool = False
    budget_ratio: float = 0.2
    budget_burst: int = 10
    min_retry_delay: float = 0.01
    budget_enabled: bool = True


@dataclass(frozen=True)
class StorageConfig:
    path: str | None = None
    busy_timeout_ms: int = 5000


@dataclass(frozen=True)
class RuntimeConfig:
    unknown: str = "deny"            # deny | allow
    max_total_threads: int | None = None
    allow_unsafe_retry: bool = False
    heartbeat: bool = True


@dataclass(frozen=True)
class RetryBudgetConfig:
    enabled: bool = True
    ratio: float = 0.2
    burst: int = 10


@dataclass(frozen=True)
class GuardConfig:
    version: int = 1
    storage: StorageConfig = field(default_factory=StorageConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    default_timeout: float = 10.0
    default_slow_after: float = 5.0
    default_max_elapsed: float = 30.0
    default_retry: RetryPolicy = field(default_factory=RetryPolicy)
    default_bulkhead: BulkheadPolicy = field(default_factory=BulkheadPolicy)
    breakers: Mapping[str, BreakerPolicy] = field(default_factory=dict)
    bulkheads: Mapping[str, BulkheadPolicy] = field(default_factory=dict)
    retry_overrides: Mapping[str, RetryPolicy] = field(default_factory=dict)
    retry_budget: RetryBudgetConfig = field(default_factory=RetryBudgetConfig)
    source: str | None = None

    # --- 해석 ---
    def policy_for(self, name: str) -> BreakerPolicy:
        base = self.breakers.get(name)
        if base is None:
            base = BreakerPolicy(timeout=self.default_timeout, slow_after=self.default_slow_after,
                                 max_elapsed=self.default_max_elapsed)
        return base

    def retry_for(self, name: str) -> RetryPolicy:
        base = self.retry_overrides.get(name) or self.default_retry
        if not self.retry_budget.enabled:
            base = replace(base, budget_enabled=False)
        return base

    def bulkhead_for(self, name: str) -> BulkheadPolicy:
        return self.bulkheads.get(name) or self.default_bulkhead


# --------------------------------------------------------------------------
# 설정 로딩·검증
# --------------------------------------------------------------------------

_BREAKER_KEYS = {f.name for f in fields(BreakerPolicy)}
_BULKHEAD_KEYS = {f.name for f in fields(BulkheadPolicy)}
_RETRY_KEYS = {f.name for f in fields(RetryPolicy)}
_WINDOW_KEYS = {f.name for f in fields(WindowSpec)}
_TOP_KEYS = {"version", "storage", "runtime", "defaults", "breakers", "bulkheads",
             "retry_overrides", "retry"}
_STORAGE_KEYS = {"path", "busy_timeout_ms"}
_RUNTIME_KEYS = {"unknown", "max_total_threads", "allow_unsafe_retry", "heartbeat"}
_RETRY_ROOT_KEYS = {"budget"}
_BUDGET_KEYS = {"enabled", "ratio", "burst"}
_DEFAULTS_KEYS = {"timeout", "slow_after", "max_elapsed", "retry", "bulkhead"}


def _is_number(value: Any) -> bool:
    """Finite int/float (bool 제외).

    `json.loads` is allowed `NaN`/`Infinity` by default, and ``NaN`` slips through
    every range check (``nan <= 0`` is False), so a config with
    ``"timeout": NaN`` was accepted and then disabled timeouts altogether.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):  # 1e400 같은 int는 float로 못 바꿉나다
        return False


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _merge_frozen(cls: Any, base: Any, data: Mapping[str, Any], issues: list[ConfigIssue],
                  key: str, allowed: set[str]) -> Any:
    clean: dict[str, Any] = {}
    for k, v in data.items():
        if k not in allowed:
            issues.append(ConfigIssue("CG-E101", f"{key}.{k}", "알 수 없는 키"))
            continue
        clean[k] = v
    try:
        return replace(base, **clean)
    except TypeError as exc:
        issues.append(ConfigIssue("CG-E102", key, f"타입 오류: {exc}"))
        return base


def _parse_breaker(data: Mapping[str, Any], key: str, issues: list[ConfigIssue]) -> BreakerPolicy:
    policy = BreakerPolicy()
    window_data = data.get("window")
    flat = {k: v for k, v in data.items() if k != "window"}
    policy = _merge_frozen(BreakerPolicy, policy, flat, issues, key, _BREAKER_KEYS)
    if window_data is not None:
        if not isinstance(window_data, dict):
            issues.append(ConfigIssue("CG-E102", f"{key}.window", "객체가 아님"))
        else:
            window = _merge_frozen(WindowSpec, WindowSpec(), window_data, issues,
                                   f"{key}.window", _WINDOW_KEYS)
            policy = replace(policy, window=window)
    if "permanent_status" in data and data["permanent_status"] is not None:
        try:
            policy = replace(policy, permanent_status=frozenset(int(x) for x in data["permanent_status"]))
        except (TypeError, ValueError):
            issues.append(ConfigIssue("CG-E102", f"{key}.permanent_status", "정수 목록이 아님"))
    return policy


def _parse_retry(data: Mapping[str, Any], key: str, issues: list[ConfigIssue],
                 base: RetryPolicy | None = None) -> RetryPolicy:
    policy = base or RetryPolicy()
    flat = {k: v for k, v in data.items() if k != "budget"}
    policy = _merge_frozen(RetryPolicy, policy, flat, issues, key, _RETRY_KEYS)
    budget = data.get("budget")
    if isinstance(budget, dict):
        if "enabled" in budget:
            policy = replace(policy, budget_enabled=bool(budget["enabled"]))
        if "ratio" in budget:
            policy = replace(policy, budget_ratio=budget["ratio"])
        if "burst" in budget:
            policy = replace(policy, budget_burst=budget["burst"])
        for k in budget:
            if k not in _BUDGET_KEYS:
                issues.append(ConfigIssue("CG-E101", f"{key}.budget.{k}", "알 수 없는 키"))
    return policy


def from_dict(data: Mapping[str, Any], source: str | None = None) -> tuple[GuardConfig, list[ConfigIssue]]:
    """설정 dict → (GuardConfig, 문제 목록). 모든 문제를 모은다."""
    issues: list[ConfigIssue] = []
    config = GuardConfig(source=source)
    for k in data:
        if k not in _TOP_KEYS:
            issues.append(ConfigIssue("CG-E101", k, "알 수 없는 키"))
    version = data.get("version", 1)
    if version != 1:
        issues.append(ConfigIssue("CG-E102", "version", "지원하지 않는 설정 버전"))
    storage_data = data.get("storage") or {}
    if not isinstance(storage_data, dict):
        issues.append(ConfigIssue("CG-E102", "storage", "객체가 아님"))
        storage_data = {}
    storage = StorageConfig()
    for k, v in storage_data.items():
        if k not in _STORAGE_KEYS:
            issues.append(ConfigIssue("CG-E101", f"storage.{k}", "알 수 없는 키"))
        elif k == "path":
            storage = replace(storage, path=None if v is None else str(v))
        elif k == "busy_timeout_ms":
            if not _is_int(v) or v < 0:
                issues.append(ConfigIssue("CG-E102", "storage.busy_timeout_ms", "0 이상의 정수"))
            else:
                storage = replace(storage, busy_timeout_ms=v)
    runtime_data = data.get("runtime") or {}
    if not isinstance(runtime_data, dict):
        issues.append(ConfigIssue("CG-E102", "runtime", "객체가 아님"))
        runtime_data = {}
    runtime = RuntimeConfig()
    for k, v in runtime_data.items():
        if k not in _RUNTIME_KEYS:
            issues.append(ConfigIssue("CG-E101", f"runtime.{k}", "알 수 없는 키"))
        elif k == "unknown":
            if v not in ("deny", "allow"):
                issues.append(ConfigIssue("CG-E102", "runtime.unknown", "deny|allow"))
            else:
                runtime = replace(runtime, unknown=v)
        elif k == "max_total_threads":
            if v is None:
                runtime = replace(runtime, max_total_threads=None)
            elif not _is_int(v) or v < 1:
                issues.append(ConfigIssue("CG-E102", "runtime.max_total_threads", "1 이상의 정수"))
            else:
                runtime = replace(runtime, max_total_threads=v)
        else:
            if not isinstance(v, bool):
                issues.append(ConfigIssue("CG-E102", f"runtime.{k}", "bool"))
            else:
                runtime = replace(runtime, **{k: v})
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        issues.append(ConfigIssue("CG-E102", "defaults", "객체가 아님"))
        defaults = {}
    d_timeout = config.default_timeout
    d_slow = config.default_slow_after
    d_max = config.default_max_elapsed
    d_retry = config.default_retry
    d_bulkhead = config.default_bulkhead
    for k, v in defaults.items():
        if k not in _DEFAULTS_KEYS:
            issues.append(ConfigIssue("CG-E101", f"defaults.{k}", "알 수 없는 키"))
        elif k in ("timeout", "slow_after", "max_elapsed"):
            if not _is_number(v) or v <= 0:
                issues.append(ConfigIssue("CG-E102", f"defaults.{k}", "0보다 큰 수"))
            elif k == "timeout":
                d_timeout = float(v)
            elif k == "slow_after":
                d_slow = float(v)
            else:
                d_max = float(v)
        elif k == "retry":
            if not isinstance(v, dict):
                issues.append(ConfigIssue("CG-E102", "defaults.retry", "객체가 아님"))
            else:
                d_retry = _parse_retry(v, "defaults.retry", issues, d_retry)
        elif k == "bulkhead":
            if not isinstance(v, dict):
                issues.append(ConfigIssue("CG-E102", "defaults.bulkhead", "객체가 아님"))
            else:
                d_bulkhead = _merge_frozen(BulkheadPolicy, d_bulkhead, v, issues,
                                          "defaults.bulkhead", _BULKHEAD_KEYS)
    breakers: dict[str, BreakerPolicy] = {}
    for name, spec in (data.get("breakers") or {}).items():
        if not isinstance(spec, dict):
            issues.append(ConfigIssue("CG-E102", f"breakers.{name}", "객체가 아님"))
            continue
        breakers[name] = _parse_breaker(spec, f"breakers.{name}", issues)
    bulkheads: dict[str, BulkheadPolicy] = {}
    for name, spec in (data.get("bulkheads") or {}).items():
        if not isinstance(spec, dict):
            issues.append(ConfigIssue("CG-E102", f"bulkheads.{name}", "객체가 아님"))
            continue
        bulkheads[name] = _merge_frozen(BulkheadPolicy, BulkheadPolicy(), spec, issues,
                                        f"bulkheads.{name}", _BULKHEAD_KEYS)
    retry_overrides: dict[str, RetryPolicy] = {}
    for name, spec in (data.get("retry_overrides") or {}).items():
        if not isinstance(spec, dict):
            issues.append(ConfigIssue("CG-E102", f"retry_overrides.{name}", "객체가 아님"))
            continue
        retry_overrides[name] = _parse_retry(spec, f"retry_overrides.{name}", issues)
    budget = RetryBudgetConfig()
    retry_root = data.get("retry") or {}
    if isinstance(retry_root, dict):
        for k in retry_root:
            if k not in _RETRY_ROOT_KEYS:
                issues.append(ConfigIssue("CG-E101", f"retry.{k}", "알 수 없는 키"))
        bdata = retry_root.get("budget") or {}
        if isinstance(bdata, dict):
            for k, v in bdata.items():
                if k not in _BUDGET_KEYS:
                    issues.append(ConfigIssue("CG-E101", f"retry.budget.{k}", "알 수 없는 키"))
                elif k == "enabled":
                    budget = replace(budget, enabled=bool(v))
                elif k == "ratio":
                    budget = replace(budget, ratio=v)
                elif k == "burst":
                    budget = replace(budget, burst=v)
    config = GuardConfig(
        version=1, storage=storage, runtime=runtime,
        default_timeout=d_timeout, default_slow_after=d_slow, default_max_elapsed=d_max,
        default_retry=d_retry, default_bulkhead=d_bulkhead,
        breakers=breakers, bulkheads=bulkheads, retry_overrides=retry_overrides,
        retry_budget=budget, source=source,
    )
    issues.extend(validate_config(config))
    return config, issues


def load(path: str | os.PathLike[str] | None = None) -> tuple[GuardConfig, list[ConfigIssue]]:
    if path is None:
        return GuardConfig(), []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return GuardConfig(), [ConfigIssue("CG-E107", str(path), "설정 파일 없음")]
    except json.JSONDecodeError as exc:
        return GuardConfig(), [ConfigIssue("CG-E102", str(path), f"JSON 오류: {exc}")]
    except OSError as exc:
        return GuardConfig(), [ConfigIssue("CG-E107", str(path), f"읽기 실패: {exc}")]
    if not isinstance(raw, dict):
        return GuardConfig(), [ConfigIssue("CG-E102", str(path), "최상위가 객체가 아님")]
    return from_dict(raw, source=str(path))


def validate_name(name: str) -> str | None:
    import re
    if not isinstance(name, str) or not re.match(NAME_PATTERN, name):
        return "이름은 [a-z0-9_.:-]{1,64} 형식이어야 합니다"
    return None


def validate_policy(policy: BreakerPolicy, key: str = "breaker") -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    window = policy.window
    if window.kind not in ("count", "time"):
        issues.append(ConfigIssue("CG-E108", f"{key}.window.kind", "count|time"))
    if not _is_int(window.size) or window.size < 1:
        issues.append(ConfigIssue("CG-E108", f"{key}.window.size", "1 이상의 정수"))
    if not _is_int(policy.minimum_calls) or policy.minimum_calls < 1:
        issues.append(ConfigIssue("CG-E102", f"{key}.minimum_calls", "1 이상의 정수"))
    if not _is_int(window.min_calls) or window.min_calls < 1:
        issues.append(ConfigIssue("CG-E108", f"{key}.window.min_calls", "1 이상의 정수"))
    elif window.kind == "count" and window.size >= 1 and window.min_calls > window.size:
        issues.append(ConfigIssue("CG-E108", f"{key}.window.min_calls", "count 윈도 크기 이하"))
    if not _is_number(policy.failure_rate) or not (0 < policy.failure_rate <= 1):
        issues.append(ConfigIssue("CG-E102", f"{key}.failure_rate", "0 < x <= 1"))
    if not _is_number(policy.slow_rate) or not (0 < policy.slow_rate <= 1):
        issues.append(ConfigIssue("CG-E102", f"{key}.slow_rate", "0 < x <= 1"))
    if not _is_number(policy.timeout) or policy.timeout <= 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.timeout", "0보다 큰 수"))
    if not _is_number(policy.max_elapsed) or policy.max_elapsed <= 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.max_elapsed", "0보다 큰 수"))
    if _is_number(policy.timeout) and _is_number(policy.max_elapsed) and policy.timeout > policy.max_elapsed:
        issues.append(ConfigIssue("CG-E110", f"{key}.timeout", "timeout > max_elapsed"))
    if _is_number(policy.slow_after) and _is_number(policy.timeout) and policy.slow_after >= policy.timeout:
        issues.append(ConfigIssue("CG-E103", f"{key}.slow_after", "slow_after >= timeout"))
    if policy.probe_ttl is not None and _is_number(policy.max_elapsed):
        if not _is_number(policy.probe_ttl) or policy.probe_ttl <= policy.max_elapsed:
            issues.append(ConfigIssue("CG-E104", f"{key}.probe_ttl", "probe_ttl <= max_elapsed"))
    if not _is_number(policy.open_duration) or policy.open_duration <= 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.open_duration", "0보다 큰 수"))
    if _is_number(policy.open_duration_max) and _is_number(policy.open_duration):
        if policy.open_duration_max < policy.open_duration:
            issues.append(ConfigIssue("CG-E102", f"{key}.open_duration_max", "open_duration 이상"))
    if not _is_number(policy.open_multiplier) or policy.open_multiplier < 1:
        issues.append(ConfigIssue("CG-E102", f"{key}.open_multiplier", "1 이상"))
    if not _is_number(policy.open_jitter) or not (0 <= policy.open_jitter < 1):
        issues.append(ConfigIssue("CG-E102", f"{key}.open_jitter", "0 <= x < 1"))
    if not _is_int(policy.half_open_successes) or policy.half_open_successes < 1:
        issues.append(ConfigIssue("CG-E102", f"{key}.half_open_successes", "1 이상"))
    if policy.client_error not in ("ignore", "failure"):
        issues.append(ConfigIssue("CG-E102", f"{key}.client_error", "ignore|failure"))
    return issues


def validate_retry(policy: RetryPolicy, key: str = "retry") -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if not _is_int(policy.max_attempts) or policy.max_attempts < 1:
        issues.append(ConfigIssue("CG-E106", f"{key}.max_attempts", "1 이상"))
    if policy.max_attempts > 1 and not policy.idempotent and not policy.allow_unsafe_retry:
        issues.append(ConfigIssue("CG-E109", f"{key}.max_attempts",
                                  "max_attempts > 1에는 멱등 선언이 필요합니다"))
    if policy.jitter not in JITTER_MODES:
        issues.append(ConfigIssue("CG-E102", f"{key}.jitter", "|".join(JITTER_MODES)))
    if not _is_number(policy.base_delay) or policy.base_delay < 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.base_delay", "0 이상"))
    if not _is_number(policy.max_delay) or policy.max_delay < 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.max_delay", "0 이상"))
    if not _is_number(policy.retry_after_max) or policy.retry_after_max <= 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.retry_after_max", "0보다 큰 수"))
    if not _is_number(policy.budget_ratio) or policy.budget_ratio < 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.budget_ratio", "0 이상"))
    if not _is_int(policy.budget_burst) or policy.budget_burst < 1:
        issues.append(ConfigIssue("CG-E102", f"{key}.budget_burst", "1 이상"))
    return issues


def validate_bulkhead(policy: BulkheadPolicy, key: str = "bulkhead",
                      max_elapsed: float = 30.0) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if not _is_int(policy.limit) or policy.limit < 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.limit", "0 이상의 정수"))
    if not _is_int(policy.queue) or policy.queue < 0:
        issues.append(ConfigIssue("CG-E102", f"{key}.queue", "0 이상의 정수"))
    if _is_int(policy.limit) and _is_int(policy.queue):
        # limit=0, queue=0은 "부가 호출 금지"로 허용한다(M-4).
        if policy.limit == 0 and policy.queue != 0:
            issues.append(ConfigIssue("CG-E112", f"{key}.queue", "limit=0이면 queue=0"))
    if policy.mode not in ("local", "lease"):
        issues.append(ConfigIssue("CG-E102", f"{key}.mode", "local|lease"))
    if policy.mode == "lease":
        ttl = policy.resolved_lease_ttl(max_elapsed)
        if not _is_number(ttl) or ttl <= max_elapsed:
            issues.append(ConfigIssue("CG-E105", f"{key}.lease_ttl", "lease_ttl <= max_elapsed"))
    return issues


def validate_config(config: GuardConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    if config.runtime.unknown not in ("deny", "allow"):
        issues.append(ConfigIssue("CG-E102", "runtime.unknown", "deny|allow"))
    if config.runtime.max_total_threads is not None:
        if not _is_int(config.runtime.max_total_threads) or config.runtime.max_total_threads < 1:
            issues.append(ConfigIssue("CG-E112", "runtime.max_total_threads", "1 이상의 정수"))
    default_policy = BreakerPolicy(timeout=config.default_timeout, slow_after=config.default_slow_after,
                                   max_elapsed=config.default_max_elapsed)
    issues.extend(validate_policy(default_policy, "defaults"))
    issues.extend(validate_retry(config.default_retry, "defaults.retry"))
    issues.extend(validate_bulkhead(config.default_bulkhead, "defaults.bulkhead", config.default_max_elapsed))
    for name, policy in config.breakers.items():
        issues.extend(validate_policy(policy, f"breakers.{name}"))
    for name, policy in config.bulkheads.items():
        # lease_ttl은 그 이름의 breaker max_elapsed와 비교해야 한다(N-4).
        issues.extend(validate_bulkhead(policy, f"bulkheads.{name}",
                                       config.policy_for(name).max_elapsed))
    for name, policy in config.retry_overrides.items():
        issues.extend(validate_retry(policy, f"retry_overrides.{name}"))
    return issues


def config_as_dict(config: GuardConfig) -> dict[str, Any]:
    return {
        "version": config.version,
        "storage": asdict(config.storage),
        "runtime": asdict(config.runtime),
        "defaults": {
            "timeout": config.default_timeout,
            "slow_after": config.default_slow_after,
            "max_elapsed": config.default_max_elapsed,
            "retry": asdict(config.default_retry),
            "bulkhead": asdict(config.default_bulkhead),
        },
        "breakers": {name: asdict(policy) for name, policy in config.breakers.items()},
        "bulkheads": {name: asdict(policy) for name, policy in config.bulkheads.items()},
        "retry_overrides": {name: asdict(policy) for name, policy in config.retry_overrides.items()},
        "retry": {"budget": asdict(config.retry_budget)},
    }
