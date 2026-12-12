"""bridge.toml → Config (L2). 키 화이트리스트·범위 검증."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import money
from .errors import CfbError
from .paths import check_db_path, check_out_path, is_link, is_within, norm_key
from .text import CONTROL_RE, SECRET_PATTERNS, compile_patterns, redact
from .tomlsubset import TomlDoc, parse_file

_MISSING = object()


@dataclass(frozen=True)
class BridgeCfg:
    version: int
    default_mode: str
    reconcile_after_min: int
    actor: str


@dataclass(frozen=True)
class RepoCfg:
    path: str
    allow_dirty: bool


@dataclass(frozen=True)
class LedgerCfg:
    dir: str
    db: str


@dataclass(frozen=True)
class LocalCfg:
    command: str
    args: tuple
    prompt_arg: bool
    timeout_sec: int
    model: str


@dataclass(frozen=True)
class CloudCfg:
    base_url: str
    routine_id: str
    token_env: str
    research_preview: bool
    anthropic_beta: str
    timeout_sec: int
    allow_insecure_loopback: bool
    body_extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LimitsCfg:
    per_task_per_hour: int
    per_account_per_hour: int
    window_sec: int


@dataclass(frozen=True)
class BudgetCfg:
    enabled: bool
    budgetctl: str
    db: str
    model: str
    hard_cap_micros: int
    ttl_sec: int
    settle_estimate: bool


@dataclass(frozen=True)
class JournalCfg:
    enabled: bool
    command: str
    db: str
    required: bool
    run_prefix: str
    timeout_sec: int


@dataclass(frozen=True)
class RedactionCfg:
    extra_patterns: tuple
    max_capture_bytes: int


@dataclass(frozen=True)
class Config:
    path: Path
    dir: Path
    sha256: str
    bridge: BridgeCfg
    repo: RepoCfg
    ledger: LedgerCfg
    local: LocalCfg
    cloud: CloudCfg
    limits: LimitsCfg
    budget: BudgetCfg
    journal: JournalCfg
    redaction: RedactionCfg
    warnings: tuple = ()

    def ledger_dir(self) -> Path:
        p = Path(os.path.expanduser(self.ledger.dir))
        if not p.is_absolute():
            p = self.dir / p
        forbid = None
        if str(self.repo.path) and Path(os.path.expanduser(self.repo.path)).exists():
            forbid = Path(os.path.expanduser(self.repo.path))
        return check_out_path(p, allow_dir=True, forbid_within=forbid)

    def ledger_db(self) -> Path:
        # DB 파일 자체도 봉인한다(§15.4): 링킬을 따라 쓰면 남의 SQLite 파일을
        # 초기화할 수 있고, 디렉터리를 가리키면 X001로 새는 대신 E104로 거절된다.
        return check_db_path(self.ledger_dir() / self.ledger.db)

    def evidence_dir(self) -> Path:
        return self.ledger_dir() / "evidence"

    def attempts_dir(self) -> Path:
        return self.ledger_dir() / "attempts"

    def repo_real(self) -> Path | None:
        raw = Path(os.path.expanduser(self.repo.path)) if self.repo.path else None
        if raw is None or not raw.exists():
            return None
        return Path(os.path.realpath(str(raw)))

    def patterns(self) -> tuple:
        return compile_patterns(self.redaction.extra_patterns)

    def actor(self, env: Mapping[str, str] | None = None) -> str:
        if env and env.get("CFB_ACTOR"):
            return env["CFB_ACTOR"][:64]
        return self.bridge.actor or "local-user"


# dotted key → (kind, default)
_SPECS: dict[str, tuple[str, Any]] = {
    "bridge.version": ("int", _MISSING),
    "bridge.default_mode": ("str", "local"),
    "bridge.reconcile_after_min": ("int", 20),
    "bridge.actor": ("str", ""),
    "repo.path": ("str", _MISSING),
    "repo.allow_dirty": ("bool", False),
    "ledger.dir": ("str", ".cfb"),
    "ledger.db": ("str", "ledger.db"),
    "executor.local.command": ("str", "claude"),
    "executor.local.args": ("strlist", ["-p", "--output-format", "json"]),
    "executor.local.prompt_arg": ("bool", False),
    "executor.local.timeout_sec": ("int", 900),
    "executor.local.model": ("str", ""),
    "executor.cloud.base_url": ("str", "https://api.claude.ai"),
    "executor.cloud.routine_id": ("str", ""),
    "executor.cloud.token_env": ("str", "CFB_CLOUD_TOKEN"),
    "executor.cloud.research_preview": ("bool", True),
    "executor.cloud.anthropic_beta": ("str", ""),
    "executor.cloud.timeout_sec": ("int", 60),
    "executor.cloud.allow_insecure_loopback": ("bool", False),
    "executor.cloud.body_extra_json": ("str", ""),
    "limits.per_task_per_hour": ("int", 30),
    "limits.per_account_per_hour": ("int", 100),
    "limits.window_sec": ("int", 3600),
    "budget.enabled": ("bool", True),
    "budget.budgetctl": ("str", "budgetctl"),
    "budget.db": ("str", "~/.budgetctl/ledger.db"),
    "budget.model": ("str", "free-local"),
    "budget.hard_cap_usd": ("str", "5.00"),
    "budget.ttl_sec": ("int", 300),
    "budget.settle_estimate": ("bool", True),
    "journal.enabled": ("bool", False),
    "journal.command": ("str", "run-journal"),
    "journal.db": ("str", ""),
    "journal.required": ("bool", False),
    "journal.run_prefix": ("str", "cfb"),
    "journal.timeout_sec": ("int", 20),
    "redaction.extra_patterns": ("strlist", []),
    "redaction.max_capture_bytes": ("int", 1048576),
}

_ALLOWED_TABLES = (
    "bridge", "repo", "ledger", "executor", "executor.local", "executor.cloud",
    "limits", "budget", "journal", "redaction",
)

_RE_ROUTINE = re.compile(r"^[A-Za-z0-9._-]{0,128}$")
_RE_TOKEN_ENV = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_RE_MODEL = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_RE_RUN_PREFIX = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_RE_BETA = re.compile(r"^[A-Za-z0-9._~+,;= /-]{0,200}$")
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "127.0.0.2"}


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            if path not in _ALLOWED_TABLES:
                raise CfbError("CFB-E103", detail=path)
            out.update(_flatten(value, path))
        else:
            out[path] = value
    return out


def _as_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CfbError("CFB-E104", detail=f"{key}: 정수가 아닙니다")
    return value


def _as_bool(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise CfbError("CFB-E104", detail=f"{key}: true/false가 아닙니다")
    return value


def _as_str(value: Any, key: str) -> str:
    if not isinstance(value, str):
        raise CfbError("CFB-E104", detail=f"{key}: 문자열이 아닙니다")
    return value


def _as_strlist(value: Any, key: str) -> list:
    if not isinstance(value, list):
        raise CfbError("CFB-E104", detail=f"{key}: 배열이 아닙니다")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise CfbError("CFB-E104", detail=f"{key}: 배열 원소가 문자열이 아닙니다")
        out.append(item)
    return out


def _range(value: int, low: int, high: int, key: str) -> int:
    if value < low or value > high:
        raise CfbError("CFB-E109", detail=f"{key} = {value} (허용 {low}..{high})")
    return value


def _no_control(value: str, key: str) -> str:
    if CONTROL_RE.search(value):
        raise CfbError("CFB-E109", detail=f"{key}: 제어문자")
    return value


def _validate_base_url(url: str, allow_insecure: bool) -> str:
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("https", "http"):
        raise CfbError("CFB-E109", detail=f"base_url scheme: {scheme or '(없음)'}")
    if not parts.netloc:
        raise CfbError("CFB-E109", detail="base_url host가 없습니다")
    if parts.username or parts.password:
        raise CfbError("CFB-E109", detail="base_url에 userinfo가 있습니다")
    if parts.path not in ("", "/"):
        raise CfbError("CFB-E109", detail=f"base_url path: {parts.path}")
    if parts.query or parts.fragment:
        raise CfbError("CFB-E109", detail="base_url에 query/fragment가 있습니다")
    host = (parts.hostname or "").lower()
    if scheme == "http":
        if host not in _LOOPBACK:
            raise CfbError("CFB-E109", detail="http는 loopback만 허용됩니다")
        if not allow_insecure:
            raise CfbError("CFB-E109",
                           detail="http loopback은 allow_insecure_loopback=true일 때만")
    return url.rstrip("/")


def _check_secret_trace(flat: Mapping[str, Any]) -> None:
    for key, value in flat.items():
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, str):
                continue
            redacted, count = redact(item, SECRET_PATTERNS)
            if count:
                raise CfbError("CFB-E109",
                               detail=f"{key}: 비밀값으로 보이는 문자열 "
                                      "(자격증명은 환경변수 이름만 쓰세요)")


def find_config_path(explicit: str | None, *, cwd: Path | None = None,
                     env: Mapping[str, str] | None = None) -> Path:
    if explicit:
        return Path(os.path.abspath(os.path.expanduser(str(explicit))))
    env = env if env is not None else os.environ
    if env.get("CFB_CONFIG"):
        return Path(os.path.abspath(os.path.expanduser(env["CFB_CONFIG"])))
    base = Path(cwd) if cwd is not None else Path.cwd()
    for name in ("bridge.toml",):
        candidate = base / name
        if candidate.is_file():
            return candidate
    raise CfbError("CFB-E101", detail="bridge.toml (--config 또는 $CFB_CONFIG)")


def load_config(path: str | Path | None = None, *,
                env: Mapping[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else dict(env)
    if path is None:
        found = find_config_path(None, env=env)
    else:
        found = Path(os.path.abspath(os.path.expanduser(str(path))))
        if not found.is_file():
            raise CfbError("CFB-E101", detail=str(found))
    doc = parse_file(found)
    return parse_config(doc, path=found, env=env)


def parse_config(doc: TomlDoc, *, path: Path, env: Mapping[str, str]) -> Config:
    flat = _flatten(doc.data)
    for key in flat:
        if key not in _SPECS:
            raise CfbError("CFB-E103", detail=key)
    values: dict[str, Any] = {}
    for key, (kind, default) in _SPECS.items():
        if key in flat:
            raw = flat[key]
            if kind == "int":
                values[key] = _as_int(raw, key)
            elif kind == "bool":
                values[key] = _as_bool(raw, key)
            elif kind == "str":
                values[key] = _as_str(raw, key)
            else:
                values[key] = _as_strlist(raw, key)
        elif default is _MISSING:
            raise CfbError("CFB-E105", detail=key)
        else:
            values[key] = list(default) if isinstance(default, list) else default

    _check_secret_trace(flat)

    warnings: list[str] = []

    if values["bridge.version"] != 1:
        raise CfbError("CFB-E104", detail=f"bridge.version = {values['bridge.version']}")
    default_mode = values["bridge.default_mode"]
    if default_mode not in ("local", "cloud"):
        raise CfbError("CFB-E109", detail=f"default_mode = {default_mode}")
    reconcile_after = _range(values["bridge.reconcile_after_min"], 5, 1440,
                             "bridge.reconcile_after_min")
    actor_cfg = _no_control(values["bridge.actor"], "bridge.actor")
    if len(actor_cfg) > 64:
        raise CfbError("CFB-E109", detail="bridge.actor가 64자를 넘습니다")

    repo_path = values["repo.path"]
    if not repo_path:
        raise CfbError("CFB-E105", detail="repo.path")
    if len(repo_path) > 1024:
        raise CfbError("CFB-E110", detail="repo.path")
    repo_p = Path(os.path.expanduser(repo_path))
    repo_real: Path | None = None
    if repo_p.exists():
        if is_link(repo_p):
            raise CfbError("CFB-E107", detail=repo_path)
        if not repo_p.is_dir():
            raise CfbError("CFB-E106", detail=repo_path)
        repo_real = Path(os.path.realpath(str(repo_p)))
    else:
        warnings.append("CFB-W017")

    ledger_dir = _no_control(values["ledger.dir"], "ledger.dir")
    if len(ledger_dir) > 512:
        raise CfbError("CFB-E110", detail="ledger.dir")
    ledger_p = Path(os.path.expanduser(ledger_dir))
    if not ledger_p.is_absolute():
        ledger_p = path.parent / ledger_p
    if repo_real is not None and is_within(repo_real, Path(os.path.abspath(str(ledger_p)))):
        raise CfbError("CFB-E109",
                       detail="ledger.dir이 저장소 안입니다 (저장소 밖 경로를 쓰세요)")
    db_name = values["ledger.db"]
    if not db_name or os.sep in db_name or (os.altsep and os.altsep in db_name) \
            or "/" in db_name or "\\" in db_name:
        raise CfbError("CFB-E104", detail=f"ledger.db: {db_name}")
    if db_name in (".", "..") or len(db_name) > 255:
        raise CfbError("CFB-E104", detail="ledger.db")

    command = _no_control(values["executor.local.command"], "executor.local.command")
    if not 1 <= len(command) <= 260:
        raise CfbError("CFB-E109", detail="executor.local.command 길이")
    args = values["executor.local.args"]
    if len(args) > 32:
        raise CfbError("CFB-E104", detail="executor.local.args: 32개 초과")
    for arg in args:
        if len(arg) > 200:
            raise CfbError("CFB-E104", detail="executor.local.args: 200자 초과")
        if "\x00" in arg:
            raise CfbError("CFB-E104", detail="executor.local.args: NUL")
    local_timeout = _range(values["executor.local.timeout_sec"], 30, 86400,
                           "executor.local.timeout_sec")
    model = _no_control(values["executor.local.model"], "executor.local.model")
    if len(model) > 100:
        raise CfbError("CFB-E109", detail="executor.local.model 길이")

    base_url = _validate_base_url(values["executor.cloud.base_url"],
                                  values["executor.cloud.allow_insecure_loopback"])
    routine_id = values["executor.cloud.routine_id"]
    if not _RE_ROUTINE.match(routine_id):
        raise CfbError("CFB-E109", detail="routine_id 형식")
    token_env = values["executor.cloud.token_env"]
    if not _RE_TOKEN_ENV.match(token_env):
        raise CfbError("CFB-E109", detail="token_env 형식")
    beta = values["executor.cloud.anthropic_beta"]
    if not _RE_BETA.match(beta):
        raise CfbError("CFB-E109", detail="anthropic_beta 헤더 문자")
    cloud_timeout = _range(values["executor.cloud.timeout_sec"], 5, 600,
                           "executor.cloud.timeout_sec")
    body_extra: dict[str, Any] = {}
    raw_body = values["executor.cloud.body_extra_json"]
    if raw_body:
        if len(raw_body.encode("utf-8")) > 4096:
            raise CfbError("CFB-E104", detail="body_extra_json: 4 KiB 초과")
        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise CfbError("CFB-E104", detail=f"body_extra_json: {exc}")
        if not isinstance(parsed, dict):
            raise CfbError("CFB-E104", detail="body_extra_json: 객체가 아닙니다")
        for reserved in ("prompt", "metadata"):
            if reserved in parsed:
                raise CfbError("CFB-E103",
                               detail=f"body_extra_json이 {reserved}를 덮으려 합니다")
        body_extra = parsed

    per_task = _range(values["limits.per_task_per_hour"], 1, 10000,
                      "limits.per_task_per_hour")
    per_account = _range(values["limits.per_account_per_hour"], 1, 100000,
                         "limits.per_account_per_hour")
    window = _range(values["limits.window_sec"], 60, 86400, "limits.window_sec")

    budgetctl = _no_control(values["budget.budgetctl"], "budget.budgetctl")
    if not 1 <= len(budgetctl) <= 260:
        raise CfbError("CFB-E109", detail="budget.budgetctl 길이")
    budget_db = values["budget.db"]
    if budget_db:
        bdb = Path(os.path.expanduser(budget_db))
        if bdb.exists() and is_link(bdb):
            raise CfbError("CFB-E119", detail=budget_db)
    budget_model = values["budget.model"]
    if not _RE_MODEL.match(budget_model):
        raise CfbError("CFB-E109", detail="budget.model 형식")
    hard_cap = money.parse_usd(values["budget.hard_cap_usd"], allow_zero=False)
    ttl = _range(values["budget.ttl_sec"], 60, 86400, "budget.ttl_sec")

    journal_cmd = _no_control(values["journal.command"], "journal.command")
    if not 1 <= len(journal_cmd) <= 260:
        raise CfbError("CFB-E109", detail="journal.command 길이")
    journal_db = values["journal.db"]
    if journal_db:
        jdb = Path(os.path.expanduser(journal_db))
        if jdb.exists() and is_link(jdb):
            raise CfbError("CFB-E119", detail=journal_db)
    run_prefix = values["journal.run_prefix"]
    if not _RE_RUN_PREFIX.match(run_prefix):
        raise CfbError("CFB-E109", detail="journal.run_prefix 형식")
    journal_timeout = _range(values["journal.timeout_sec"], 5, 120,
                             "journal.timeout_sec")

    extra = values["redaction.extra_patterns"]
    if len(extra) > 20:
        raise CfbError("CFB-E109", detail="extra_patterns: 20개 초과")
    for pattern in extra:
        if len(pattern) > 200:
            raise CfbError("CFB-E109", detail="extra_patterns: 200자 초과")
    compile_patterns(extra)
    max_capture = _range(values["redaction.max_capture_bytes"], 65536, 16777216,
                         "redaction.max_capture_bytes")

    return Config(
        path=path,
        dir=path.parent,
        sha256=doc.sha256,
        bridge=BridgeCfg(version=1, default_mode=default_mode,
                         reconcile_after_min=reconcile_after, actor=actor_cfg),
        repo=RepoCfg(path=repo_path, allow_dirty=values["repo.allow_dirty"]),
        ledger=LedgerCfg(dir=ledger_dir, db=db_name),
        local=LocalCfg(command=command, args=tuple(args),
                       prompt_arg=values["executor.local.prompt_arg"],
                       timeout_sec=local_timeout, model=model),
        cloud=CloudCfg(base_url=base_url, routine_id=routine_id,
                       token_env=token_env,
                       research_preview=values["executor.cloud.research_preview"],
                       anthropic_beta=beta, timeout_sec=cloud_timeout,
                       allow_insecure_loopback=values["executor.cloud.allow_insecure_loopback"],
                       body_extra=body_extra),
        limits=LimitsCfg(per_task_per_hour=per_task,
                         per_account_per_hour=per_account, window_sec=window),
        budget=BudgetCfg(enabled=values["budget.enabled"], budgetctl=budgetctl,
                         db=budget_db, model=budget_model,
                         hard_cap_micros=hard_cap, ttl_sec=ttl,
                         settle_estimate=values["budget.settle_estimate"]),
        journal=JournalCfg(enabled=values["journal.enabled"], command=journal_cmd,
                           db=journal_db, required=values["journal.required"],
                           run_prefix=run_prefix, timeout_sec=journal_timeout),
        redaction=RedactionCfg(extra_patterns=tuple(extra),
                               max_capture_bytes=max_capture),
        warnings=tuple(warnings),
    )
