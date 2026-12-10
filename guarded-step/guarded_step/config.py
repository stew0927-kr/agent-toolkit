"""Load and strictly validate ``guarded-step.json`` (PLAN §5.1).

Unknown keys are errors on purpose: a typo must not silently disable a
protection (the same policy as circuit-guard ``CG-E101``).
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError

MAX_CONFIG_BYTES = 1024 * 1024

BREAKER_RE = re.compile(r"^[a-z0-9_.:-]{1,64}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")

TOP_KEYS = {"version", "home", "tools", "defaults", "steps", "status",
            "circuit_config"}
TOOL_NAMES = ("run-journal", "budgetctl", "circuit-guard", "stream-guard")
STEP_KEYS = {"breaker", "kind", "budget", "key_input_required", "sse"}
BUDGET_KEYS = {"job", "model", "est_usd"}
SSE_KEYS = {"url", "method", "headers_env", "data_file", "text_path",
            "require_done"}
STATUS_KEYS = {"alert_needs_human_per_step", "alert_needs_human_ratio",
               "alert_held_streak"}

# keys that may appear in "defaults" and be overridden per step
PARAM_KEYS = ("timeout", "max_elapsed", "retry", "idempotent", "pure",
              "max_attempts", "precheck", "lease_margin_s",
              "budget_ttl_margin_s", "cooldown", "log_limit_bytes",
              "subprocess_timeout_s")

DEFAULTS = {
    "timeout": 10.0,
    "max_elapsed": 30.0,
    "retry": 1,
    "idempotent": False,
    "pure": False,
    "max_attempts": 3,
    "precheck": True,
    "lease_margin_s": 60,
    "budget_ttl_margin_s": 120,
    "cooldown": {"threshold": 3, "cooldown_sec": 600},
    "log_limit_bytes": 1048576,
    "subprocess_timeout_s": 30.0,
}


def default_home() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local")
        return Path(base) / "guarded-step"
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    return Path(base) / "guarded-step"


def resolve_home(cli_home: str | None, cfg_home: str | None) -> Path:
    if cli_home:
        return Path(os.path.abspath(Path(cli_home).expanduser()))
    env = os.environ.get("GS_HOME")
    if env:
        return Path(os.path.abspath(Path(env).expanduser()))
    if cfg_home:
        return Path(os.path.abspath(Path(cfg_home).expanduser()))
    return default_home()


@dataclass(frozen=True)
class BudgetCfg:
    job: str
    model: str
    est_usd: str


@dataclass(frozen=True)
class CooldownCfg:
    threshold: int
    cooldown_sec: int


@dataclass(frozen=True)
class SseCfg:
    url: str
    method: str = "POST"
    headers_env: dict = field(default_factory=dict)
    data_file: str | None = None
    text_path: str | None = None
    require_done: bool = True


@dataclass(frozen=True)
class StepCfg:
    step_id: str
    breaker: str
    kind: str = "cmd"
    pure: bool = False
    timeout: float = 10.0
    max_elapsed: float = 30.0
    retry: int = 1
    idempotent: bool = False
    max_attempts: int = 3
    precheck: bool = True
    lease_margin_s: int = 60
    budget_ttl_margin_s: int = 120
    cooldown: CooldownCfg | None = None
    log_limit_bytes: int = 1048576
    subprocess_timeout_s: float = 30.0
    key_input_required: bool = False
    budget: BudgetCfg | None = None
    sse: SseCfg | None = None

    @property
    def lease_ttl_s(self) -> float:
        return float(self.max_elapsed) + float(self.lease_margin_s)

    @property
    def budget_ttl_s(self) -> int:
        raw = int(round(float(self.max_elapsed) + float(self.budget_ttl_margin_s)))
        return max(1, min(86400, raw))

    @property
    def needs_budget(self) -> bool:
        return self.budget is not None

    @property
    def needs_stream(self) -> bool:
        return self.kind == "sse"


@dataclass(frozen=True)
class StatusCfg:
    alert_needs_human_per_step: int = 2
    alert_needs_human_ratio: float = 0.10
    alert_held_streak: int = 12


@dataclass(frozen=True)
class Config:
    path: str | None
    version: int
    home: str | None
    tools: dict
    steps: dict
    status: StatusCfg
    circuit_config: str | None = None
    raw: dict = field(default_factory=dict)
    base_dir: str = "."

    @property
    def step_ids(self) -> list[str]:
        return list(self.steps)

    def step(self, step_id: str) -> StepCfg:
        try:
            return self.steps[step_id]
        except KeyError:
            raise ConfigError(
                f"설정에 없는 단계다: {step_id!r} (설정: {', '.join(self.steps) or '없음'})",
                code="GS-U010") from None

    @property
    def needs_budget(self) -> bool:
        return any(s.needs_budget for s in self.steps.values())

    @property
    def needs_stream(self) -> bool:
        return any(s.needs_stream for s in self.steps.values())


def _bad(message: str, code: str = "GS-E104") -> ConfigError:
    return ConfigError(message, code=code)


def _number(value, key: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad(f"{key} 는 숫자여야 한다: {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise _bad(f"{key} 는 유한한 수여야 한다: {value!r}", "GS-E103")
    if minimum is not None and number < minimum:
        raise _bad(f"{key} 는 {minimum} 이상이어야 한다: {value!r}", "GS-E105")
    if maximum is not None and number > maximum:
        raise _bad(f"{key} 는 {maximum} 이하여야 한다: {value!r}", "GS-E105")
    return number


def _integer(value, key: str, *, minimum: int | None = None,
             maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad(f"{key} 는 정수여야 한다: {value!r}")
    if minimum is not None and value < minimum:
        raise _bad(f"{key} 는 {minimum} 이상이어야 한다: {value!r}", "GS-E105")
    if maximum is not None and value > maximum:
        raise _bad(f"{key} 는 {maximum} 이하여야 한다: {value!r}", "GS-E105")
    return value


def _boolean(value, key: str) -> bool:
    if not isinstance(value, bool):
        raise _bad(f"{key} 는 true/false 여야 한다: {value!r}")
    return value


def _string(value, key: str, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not value:
        raise _bad(f"{key} 는 비어 있지 않은 문자열이어야 한다: {value!r}")
    return value


def _unknown(raw: dict, allowed: set, where: str) -> None:
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ConfigError(f"{where} 에 모르는 키: {', '.join(extra)}",
                          code="GS-E102")


def _parse_cooldown(value, key: str) -> CooldownCfg | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _bad(f"{key} 는 객체 또는 null 이어야 한다: {value!r}")
    _unknown(value, {"threshold", "cooldown_sec"}, key)
    threshold = _integer(value.get("threshold", 3), f"{key}.threshold", minimum=1)
    cooldown = _integer(value.get("cooldown_sec", 600), f"{key}.cooldown_sec", minimum=1)
    return CooldownCfg(threshold=threshold, cooldown_sec=cooldown)


def _parse_budget(value, key: str) -> BudgetCfg | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _bad(f"{key} 는 객체 또는 null 이어야 한다: {value!r}")
    _unknown(value, BUDGET_KEYS, key)
    job = _string(value.get("job"), f"{key}.job")
    model = _string(value.get("model"), f"{key}.model")
    est = value.get("est_usd")
    if not isinstance(est, str):
        raise _bad(f"{key}.est_usd 는 십진 문자열만 받는다(float 거절): {est!r}",
                   "GS-E130")
    if not DECIMAL_RE.match(est):
        raise _bad(f"{key}.est_usd 형식이 잘못됐다('0.02' 처럼): {est!r}", "GS-E131")
    return BudgetCfg(job=job, model=model, est_usd=est)


def _parse_sse(value, key: str) -> SseCfg | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _bad(f"{key} 는 객체여야 한다: {value!r}")
    _unknown(value, SSE_KEYS, key)
    url = _string(value.get("url"), f"{key}.url")
    if not re.match(r"^https?://", url):
        raise _bad(f"{key}.url 은 http(s) URL 이어야 한다: {url!r}", "GS-E122")
    method = value.get("method", "POST")
    if not isinstance(method, str) or not method.isalpha():
        raise _bad(f"{key}.method 형식이 잘못됐다: {method!r}", "GS-E122")
    headers = value.get("headers_env") or {}
    if not isinstance(headers, dict):
        raise _bad(f"{key}.headers_env 는 객체여야 한다", "GS-E121")
    for header, env_name in headers.items():
        if not isinstance(header, str) or not header:
            raise _bad(f"{key}.headers_env 헤더 이름이 잘못됐다", "GS-E121")
        if not isinstance(env_name, str) or not ENV_NAME_RE.match(env_name):
            raise _bad(
                f"{key}.headers_env['{header}'] 는 환경변수 **이름**이어야 한다"
                f"(값을 설정에 쓰지 않는다): {env_name!r}", "GS-E121")
    data_file = value.get("data_file")
    if data_file is not None:
        data_file = _string(data_file, f"{key}.data_file")
    text_path = value.get("text_path")
    if text_path is not None:
        text_path = _string(text_path, f"{key}.text_path")
    require_done = _boolean(value.get("require_done", True), f"{key}.require_done")
    return SseCfg(url=url, method=method.upper(), headers_env=dict(headers),
                  data_file=data_file, text_path=text_path,
                  require_done=require_done)


def _parse_status(value) -> StatusCfg:
    if value is None:
        return StatusCfg()
    if not isinstance(value, dict):
        raise _bad("status 는 객체여야 한다")
    _unknown(value, STATUS_KEYS, "status")
    per_step = _integer(value.get("alert_needs_human_per_step", 2),
                        "status.alert_needs_human_per_step", minimum=1)
    ratio = _number(value.get("alert_needs_human_ratio", 0.10),
                    "status.alert_needs_human_ratio", minimum=0.0, maximum=1.0)
    streak = _integer(value.get("alert_held_streak", 12),
                      "status.alert_held_streak", minimum=1)
    return StatusCfg(alert_needs_human_per_step=per_step,
                     alert_needs_human_ratio=ratio,
                     alert_held_streak=streak)


def _parse_step(step_id: str, raw: dict, defaults: dict) -> StepCfg:
    where = f"steps.{step_id}"
    if not isinstance(raw, dict):
        raise _bad(f"{where} 는 객체여야 한다")
    _unknown(raw, set(PARAM_KEYS) | STEP_KEYS, where)
    merged = dict(defaults)
    merged.update({k: v for k, v in raw.items() if k in PARAM_KEYS})

    breaker = _string(raw.get("breaker"), f"{where}.breaker")
    if not BREAKER_RE.match(breaker):
        raise ConfigError(
            f"{where}.breaker 는 ^[a-z0-9_.:-]{{1,64}}$ 형식이어야 한다"
            f"(circuit-guard 이름 규칙): {breaker!r}", code="GS-E111")
    kind = raw.get("kind", "cmd")
    if kind not in ("cmd", "sse"):
        raise _bad(f"{where}.kind 는 cmd 또는 sse 여야 한다: {kind!r}", "GS-E112")

    timeout = _number(merged.get("timeout"), f"{where}.timeout", minimum=0.000001)
    max_elapsed = _number(merged.get("max_elapsed"), f"{where}.max_elapsed",
                          minimum=0.000001)
    retry = _integer(merged.get("retry"), f"{where}.retry", minimum=1, maximum=5)
    idempotent = _boolean(merged.get("idempotent"), f"{where}.idempotent")
    pure = _boolean(merged.get("pure"), f"{where}.pure")
    max_attempts = _integer(merged.get("max_attempts"), f"{where}.max_attempts",
                            minimum=1, maximum=20)
    precheck = _boolean(merged.get("precheck"), f"{where}.precheck")
    lease_margin = _integer(merged.get("lease_margin_s"), f"{where}.lease_margin_s",
                            minimum=10)
    budget_margin = _integer(merged.get("budget_ttl_margin_s"),
                             f"{where}.budget_ttl_margin_s", minimum=10)
    log_limit = _integer(merged.get("log_limit_bytes"), f"{where}.log_limit_bytes",
                         minimum=1024)
    sub_timeout = _number(merged.get("subprocess_timeout_s"),
                          f"{where}.subprocess_timeout_s", minimum=0.1)
    cooldown = _parse_cooldown(merged.get("cooldown"), f"{where}.cooldown")
    budget = _parse_budget(raw.get("budget"), f"{where}.budget")
    key_input_required = _boolean(raw.get("key_input_required", False),
                                  f"{where}.key_input_required")
    sse = _parse_sse(raw.get("sse"), f"{where}.sse")

    if retry > 1 and not idempotent:
        raise ConfigError(
            f"{where}: retry={retry} 는 idempotent: true 가 필요하다"
            "(circuit-guard 재시도 규칙)", code="GS-E110")
    if kind == "sse":
        if not pure:
            raise ConfigError(f"{where}: kind=\"sse\" 는 pure: true 만 허용한다",
                              code="GS-E120")
        if sse is None:
            raise ConfigError(f"{where}: kind=\"sse\" 에는 sse 객체가 필요하다",
                              code="GS-E120")
    elif sse is not None:
        raise ConfigError(f"{where}: sse 객체는 kind=\"sse\" 에서만 쓴다",
                          code="GS-E120")
    if timeout > max_elapsed:
        raise ConfigError(
            f"{where}: timeout({timeout}) 이 max_elapsed({max_elapsed}) 보다 크다",
            code="GS-E105")

    return StepCfg(
        step_id=step_id, breaker=breaker, kind=kind, pure=pure,
        timeout=timeout, max_elapsed=max_elapsed, retry=retry,
        idempotent=idempotent, max_attempts=max_attempts, precheck=precheck,
        lease_margin_s=lease_margin, budget_ttl_margin_s=budget_margin,
        cooldown=cooldown, log_limit_bytes=log_limit,
        subprocess_timeout_s=sub_timeout, key_input_required=key_input_required,
        budget=budget, sse=sse)


def _reject_constant(text: str):
    raise ValueError(f"NaN/Infinity 는 설정에 쓸 수 없다: {text}")


def load_config(path: str | None, *, require: bool = True) -> Config:
    """Load ``path`` (or ``$GS_CONFIG`` / ``./guarded-step.json``)."""
    if path is None:
        path = os.environ.get("GS_CONFIG") or None
        if path is None:
            candidate = Path("guarded-step.json")
            path = str(candidate) if candidate.exists() else None
    if path is None:
        if require:
            raise ConfigError(
                "설정 파일이 없다: --config PATH, $GS_CONFIG 또는 ./guarded-step.json",
                code="GS-E100")
        return Config(path=None, version=1, home=None, tools={}, steps={},
                      status=StatusCfg())

    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise ConfigError(f"설정 파일을 읽을 수 없다: {path} ({exc})",
                          code="GS-E100") from None
    if size > MAX_CONFIG_BYTES:
        raise ConfigError(f"설정 파일이 {MAX_CONFIG_BYTES} 바이트를 넘는다: {path}",
                          code="GS-E106")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            raw = json.load(handle, parse_constant=_reject_constant)
    except ValueError as exc:
        if "NaN/Infinity" in str(exc):
            raise ConfigError(str(exc), code="GS-E103") from None
        raise ConfigError(f"설정 JSON 오류: {exc}", code="GS-E101") from None
    except OSError as exc:
        raise ConfigError(f"설정 파일을 읽을 수 없다: {path} ({exc})",
                          code="GS-E100") from None
    if not isinstance(raw, dict):
        raise _bad("설정 최상위는 객체여야 한다", "GS-E101")
    _unknown(raw, TOP_KEYS, "설정")

    version = raw.get("version")
    if isinstance(version, bool) or version != 1:
        raise ConfigError(f"version 은 1 이어야 한다: {version!r}", code="GS-E101")

    tools_raw = raw.get("tools") or {}
    if not isinstance(tools_raw, dict):
        raise _bad("tools 는 객체여야 한다")
    _unknown(tools_raw, set(TOOL_NAMES), "tools")
    tools = {}
    for name in TOOL_NAMES:
        value = tools_raw.get(name)
        if value is not None:
            value = _string(value, f"tools.{name}")
        tools[name] = value

    defaults_raw = raw.get("defaults") or {}
    if not isinstance(defaults_raw, dict):
        raise _bad("defaults 는 객체여야 한다")
    _unknown(defaults_raw, set(PARAM_KEYS), "defaults")
    defaults = dict(DEFAULTS)
    defaults.update(defaults_raw)
    # validate the merged defaults once through a synthetic step
    _parse_step("__defaults__", {"breaker": "defaults.check",
                                 **{k: v for k, v in defaults.items()}},
                dict(DEFAULTS))

    steps_raw = raw.get("steps") or {}
    if not isinstance(steps_raw, dict):
        raise _bad("steps 는 객체여야 한다")
    steps = {}
    for step_id, spec in steps_raw.items():
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", step_id):
            raise ConfigError(
                f"steps 키가 단계 id 형식이 아니다: {step_id!r} "
                "(^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$)", code="GS-E113")
        steps[step_id] = _parse_step(step_id, spec, defaults)

    status = _parse_status(raw.get("status"))
    home = raw.get("home")
    if home is not None:
        home = _string(home, "home")
    circuit_config = raw.get("circuit_config")
    if circuit_config is not None:
        circuit_config = _string(circuit_config, "circuit_config")
        if not os.path.isabs(os.path.expanduser(circuit_config)):
            circuit_config = str(Path(path).resolve().parent / circuit_config)

    home_dir = resolve_home(None, home)
    if home and not os.path.isabs(os.path.expanduser(home)):
        home_dir = Path(path).resolve().parent / os.path.expanduser(home)
        home_dir = Path(os.path.abspath(home_dir))
    for step in steps.values():
        if step.sse and step.sse.data_file:
            data_path = Path(step.sse.data_file)
            if not data_path.is_absolute():
                data_path = Path(path).resolve().parent / data_path
            if not data_path.exists():
                raise ConfigError(
                    f"steps.{step.step_id}.sse.data_file 이 없다: {data_path}",
                    code="GS-E123")
    return Config(path=str(path), version=1, home=str(home_dir),
                  tools=tools, steps=steps, status=status,
                  circuit_config=circuit_config, raw=raw,
                  base_dir=str(Path(path).resolve().parent))
