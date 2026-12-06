"""설정 로드 — cron-guard.json이 없으면 기본값.

파일이 있으면 모르는 키를 오류로 잡는다(오타가 조용히 무시되면 판정이 틀어진다).
상대 ``db_path``는 설정 파일 위치 기준으로 푼다.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from .errors import ConfigError
from .timeutil import resolve_tz

CONFIG_FILENAME = "cron-guard.json"
ENV_CONFIG = "CRON_GUARD_CONFIG"
ENV_DB = "CRON_GUARD_DB"

TOP_LEVEL_KEYS = {
    "version",
    "db_path",
    "display_tz",
    "busy_timeout_ms",
    "default_grace_sec",
    "failure_threshold",
    "critical_failure_threshold",
    "stale_critical_multiplier",
    "stdout_tail_bytes",
    "stderr_tail_bytes",
    "run_stale_sec",
    "outbox",
    "board",
}
OUTBOX_KEYS = {
    "max_attempts",
    "base_backoff_sec",
    "max_backoff_sec",
    "claim_ttl_sec",
    "timeout_sec",
    "webhook_url",
}
BOARD_KEYS = {"recent_runs"}


@dataclass
class OutboxConfig:
    max_attempts: int = 8
    base_backoff_sec: int = 30
    max_backoff_sec: int = 3600
    claim_ttl_sec: int = 300
    timeout_sec: float = 10.0
    webhook_url: Optional[str] = None


@dataclass
class Config:
    version: int = 1
    db_path: str = "data/cron-guard.db"
    display_tz: str = "Asia/Seoul"
    busy_timeout_ms: int = 5000
    default_grace_sec: int = 300
    failure_threshold: int = 3
    critical_failure_threshold: int = 5
    stale_critical_multiplier: float = 3.0
    stdout_tail_bytes: int = 4096
    stderr_tail_bytes: int = 4096
    #: A `running` row older than this (or whose local PID is gone) is reclaimed
    #: as orphaned so a crashed job is not silently stuck forever.
    run_stale_sec: int = 12 * 3600
    outbox: OutboxConfig = field(default_factory=OutboxConfig)
    board_recent_runs: int = 3
    source_path: Optional[Path] = None

    def policy(self):
        from .migration import Policy

        return Policy(
            failure_threshold=self.failure_threshold,
            critical_failure_threshold=self.critical_failure_threshold,
            stale_critical_multiplier=self.stale_critical_multiplier,
            default_grace_sec=self.default_grace_sec,
        )

    def tz(self):
        return resolve_tz(self.display_tz)

    def as_dict(self, *, include_source: bool = True) -> dict[str, Any]:
        data = {
            "version": self.version,
            "db_path": self.db_path,
            "display_tz": self.display_tz,
            "busy_timeout_ms": self.busy_timeout_ms,
            "default_grace_sec": self.default_grace_sec,
            "failure_threshold": self.failure_threshold,
            "critical_failure_threshold": self.critical_failure_threshold,
            "stale_critical_multiplier": self.stale_critical_multiplier,
            "stdout_tail_bytes": self.stdout_tail_bytes,
            "stderr_tail_bytes": self.stderr_tail_bytes,
            "run_stale_sec": self.run_stale_sec,
            "outbox": {
                "max_attempts": self.outbox.max_attempts,
                "base_backoff_sec": self.outbox.base_backoff_sec,
                "max_backoff_sec": self.outbox.max_backoff_sec,
                "claim_ttl_sec": self.outbox.claim_ttl_sec,
                "timeout_sec": self.outbox.timeout_sec,
                "webhook_url": self.outbox.webhook_url,
            },
            "board": {"recent_runs": self.board_recent_runs},
        }
        if include_source and self.source_path is not None:
            data["source_path"] = str(self.source_path)
        return data


def _int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name}는 정수여야 합니다: {value!r}")
    if value < minimum:
        raise ConfigError(f"{name}는 {minimum} 이상이어야 합니다: {value!r}")
    return value


def _number(value: Any, name: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name}는 숫자여야 합니다: {value!r}")
    if value < minimum:
        raise ConfigError(f"{name}는 {minimum} 이상이어야 합니다: {value!r}")
    return float(value)


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name}는 비어 있지 않은 문자열이어야 합니다: {value!r}")
    return value.strip()


def find_config_path(explicit: Optional[str] = None) -> Optional[Path]:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise ConfigError(f"설정 파일이 없습니다: {path}")
        return path
    env_path = os.environ.get(ENV_CONFIG)
    if env_path:
        path = Path(env_path).expanduser()
        if not path.exists():
            raise ConfigError(f"{ENV_CONFIG}가 가리키는 설정 파일이 없습니다: {path}")
        return path
    candidate = Path.cwd() / CONFIG_FILENAME
    return candidate if candidate.exists() else None


def load_config(explicit: Optional[str] = None, *, db_override: Optional[str] = None) -> Config:
    path = find_config_path(explicit)
    config = Config(source_path=path)

    if path is not None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"{path.name}: JSON 문법 오류 — line {exc.lineno} col {exc.colno}: {exc.msg}"
            ) from exc
        except UnicodeDecodeError as exc:
            raise ConfigError(f"{path.name}이 UTF-8이 아닙니다") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{path.name}: 최상위가 객체여야 합니다")
        _apply(config, raw, path)
        base_dir = path.parent.resolve()
    else:
        base_dir = Path.cwd()

    if db_override:
        candidate = Path(db_override).expanduser()
        if not candidate.is_absolute():
            candidate = (Path.cwd() / candidate).resolve()
        config.db_path = str(candidate)
    elif not Path(config.db_path).is_absolute():
        config.db_path = str((base_dir / config.db_path).resolve())
    else:
        config.db_path = str(Path(config.db_path).expanduser())

    env_db = os.environ.get(ENV_DB)
    if db_override is None and env_db:
        config.db_path = str(Path(env_db).expanduser().resolve())

    resolve_tz(config.display_tz)  # 이름 검증(실패 시 KST 폴백은 resolve_tz 책임)
    return config


def _apply(config: Config, raw: Mapping[str, Any], path: Path) -> None:
    unknown = set(raw) - TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(f"{path.name}: 알 수 없는 설정 키 — {', '.join(sorted(unknown))}")

    if "version" in raw:
        config.version = _int(raw["version"], "version", minimum=1)
        if config.version != 1:
            raise ConfigError(f"지원하지 않는 설정 버전입니다: {config.version}")
    if "db_path" in raw:
        config.db_path = _string(raw["db_path"], "db_path")
    if "display_tz" in raw:
        config.display_tz = _string(raw["display_tz"], "display_tz")
    if "busy_timeout_ms" in raw:
        config.busy_timeout_ms = _int(raw["busy_timeout_ms"], "busy_timeout_ms", minimum=1)
    if "default_grace_sec" in raw:
        config.default_grace_sec = _int(raw["default_grace_sec"], "default_grace_sec")
    if "failure_threshold" in raw:
        config.failure_threshold = _int(raw["failure_threshold"], "failure_threshold", minimum=1)
    if "critical_failure_threshold" in raw:
        config.critical_failure_threshold = _int(
            raw["critical_failure_threshold"], "critical_failure_threshold", minimum=1
        )
    if "stale_critical_multiplier" in raw:
        config.stale_critical_multiplier = _number(
            raw["stale_critical_multiplier"], "stale_critical_multiplier", minimum=1.0
        )
    if "stdout_tail_bytes" in raw:
        config.stdout_tail_bytes = _int(raw["stdout_tail_bytes"], "stdout_tail_bytes")
    if "stderr_tail_bytes" in raw:
        config.stderr_tail_bytes = _int(raw["stderr_tail_bytes"], "stderr_tail_bytes")
    if "run_stale_sec" in raw:
        config.run_stale_sec = _int(raw["run_stale_sec"], "run_stale_sec", minimum=60)

    if config.critical_failure_threshold < config.failure_threshold:
        raise ConfigError(
            "critical_failure_threshold는 failure_threshold보다 작을 수 없습니다"
        )

    if "outbox" in raw:
        outbox = raw["outbox"]
        if not isinstance(outbox, dict):
            raise ConfigError("outbox는 객체여야 합니다")
        unknown_outbox = set(outbox) - OUTBOX_KEYS
        if unknown_outbox:
            raise ConfigError(f"outbox: 알 수 없는 키 — {', '.join(sorted(unknown_outbox))}")
        if "max_attempts" in outbox:
            config.outbox.max_attempts = _int(outbox["max_attempts"], "outbox.max_attempts", minimum=1)
        if "base_backoff_sec" in outbox:
            config.outbox.base_backoff_sec = _int(
                outbox["base_backoff_sec"], "outbox.base_backoff_sec", minimum=1
            )
        if "max_backoff_sec" in outbox:
            config.outbox.max_backoff_sec = _int(
                outbox["max_backoff_sec"], "outbox.max_backoff_sec", minimum=1
            )
        if "claim_ttl_sec" in outbox:
            config.outbox.claim_ttl_sec = _int(
                outbox["claim_ttl_sec"], "outbox.claim_ttl_sec", minimum=1
            )
        if "timeout_sec" in outbox:
            config.outbox.timeout_sec = _number(
                outbox["timeout_sec"], "outbox.timeout_sec", minimum=0.1
            )
        if "webhook_url" in outbox and outbox["webhook_url"] is not None:
            config.outbox.webhook_url = _string(outbox["webhook_url"], "outbox.webhook_url")

    if "board" in raw:
        board = raw["board"]
        if not isinstance(board, dict):
            raise ConfigError("board는 객체여야 합니다")
        unknown_board = set(board) - BOARD_KEYS
        if unknown_board:
            raise ConfigError(f"board: 알 수 없는 키 — {', '.join(sorted(unknown_board))}")
        if "recent_runs" in board:
            config.board_recent_runs = _int(board["recent_runs"], "board.recent_runs", minimum=1)
