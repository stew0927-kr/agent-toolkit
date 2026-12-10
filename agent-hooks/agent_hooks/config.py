"""기본값·프로필·설정 로드.

설정 파일은 `.claude/agent-hooks.json` 하나이고, 모든 키는 기본값과 깊은 병합된다.
알 수 없는 키는 경고만 하고 버린다(상위 버전 설정을 만나도 죽지 않게).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Iterable

from .errors import ConfigError
from .globs import pattern_error

CONFIG_VERSION = 1
CONFIG_NAME = "agent-hooks.json"

#: 프로필 공통 기본값. 프로필은 이 위에 덮어쓴다.
DEFAULTS: dict[str, Any] = {
    "version": CONFIG_VERSION,
    "installed_at": "",
    "profile": "strict-dev",
    "toolkit_root": "",
    "project_root": "",
    "state_dir": ".claude/agent-hooks/state",
    "audit_log": ".claude/agent-hooks/audit.jsonl",
    "state_ttl_seconds": 12 * 60 * 60,
    "fail_closed": True,
    "edits": "allow",
    "read_first": {
        "enabled": True,
        "allow_new_files": True,
        "require_fresh": False,
        "exempt": ["**/*.lock", "**/.claude/agent-hooks/**"],
    },
    "paths": {
        "allow": [],
        "deny": [
            "**/.ssh/**",
            "**/id_rsa*",
            "**/*.pem",
            "**/*.key",
            "**/.git/**",
            # The guard's own wiring and policy. An agent that can rewrite
            # these files has removed the guard, not passed it.
            "**/.claude/settings.json",
            "**/.claude/settings.local.json",
            "**/.claude/agent-hooks.json",
            "**/.claude/agent-hooks/state/**",
            "**/.claude/agent-hooks/audit.jsonl",
            "**/.claude/hooks/**",
        ],
    },
    "content": {
        "utf8": True,
        "bom": "warn",
        "nul": "deny",
        "secrets": "deny",
        "secrets_generic": "warn",
        "max_bytes": 2 * 1024 * 1024,
    },
    "bash": {
        "enabled": True,
        "mode": "blocklist",
        "allow": [],
        "extra_block": [],
        "shell_allowlist": [
            # POSIX 읽기 동사
            "ls",
            "cat",
            "head",
            "tail",
            "grep",
            "rg",
            "find",
            "wc",
            "sed",
            "awk",
            "git status",
            "git diff",
            "git log",
            "git show",
            "git rev-parse",
            "git ls-files",
            "pwd",
            "echo",
            "stat",
            "file",
            "jq",
            "tree",
            "which",
            "du",
            "df",
            # Windows 기본 셸(cmd/PowerShell)의 같은 일을 하는 읽기 동사.
            # 없다고 하면 readonly-eval 프로필이 Windows에서 사실상 못 쓰인다(audit B 3-3).
            "dir",
            "type",
            "findstr",
            "where",
            "more",
            "Get-ChildItem",
            "Get-Content",
            "Get-Item",
            "Get-ItemProperty",
            "Get-Location",
            "Get-Date",
            "Get-FileHash",
            "Select-String",
            "Select-Object",
            "Sort-Object",
            "Measure-Object",
            "Test-Path",
            "Resolve-Path",
            "Split-Path",
            "Join-Path",
            "ConvertTo-Json",
        ],
    },
    "post_edit": {"python": True, "json": True, "encoding": True, "nul": True},
    "stop_gate": {
        "enabled": True,
        "require_done": True,
        "require_evidence": True,
        "done_pattern": r"^\s*DONE:\s*\S",
        "evidence_pattern": r"^\s*EVIDENCE:\s*\S",
        "checks": [],
        "check_timeout_seconds": 120,
    },
}

#: 프로필별 덮어쓰기. `strict-dev`는 기본값 그대로, `readonly-eval`은 읽기 전용 평가용.
PROFILES: dict[str, dict[str, Any]] = {
    "strict-dev": {},
    "readonly-eval": {
        "edits": "deny",
        "read_first": {"enabled": False},
        "paths": {"allow": [], "deny": []},
        "bash": {"mode": "allowlist"},
        "stop_gate": {"enabled": False},
    },
}

KNOWN_TOP_KEYS = set(DEFAULTS)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """dict는 재귀 병합, 그 외(리스트 포함)는 통째로 교체."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def unknown_keys(data: dict[str, Any], template: dict[str, Any] = DEFAULTS, prefix: str = "") -> list[str]:
    """템플릿에 없는 키 경로 목록."""
    found: list[str] = []
    for key, value in (data or {}).items():
        path = f"{prefix}{key}"
        if key not in template:
            found.append(path)
            continue
        if isinstance(value, dict) and isinstance(template.get(key), dict):
            found.extend(unknown_keys(value, template[key], prefix=path + "."))
    return found


def validate(data: dict[str, Any]) -> list[str]:
    """타입 수준 검증. 문제가 있으면 사람이 읽을 메시지 목록을 돌려준다."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["설정 최상위가 객체가 아닙니다."]
    profile = data.get("profile", "strict-dev")
    if profile not in PROFILES:
        problems.append(f"알 수 없는 프로필: {profile!r} (가능: {', '.join(sorted(PROFILES))})")
    if data.get("edits") not in ("allow", "deny"):
        problems.append("edits는 'allow' 또는 'deny'여야 합니다.")
    if not isinstance(data.get("fail_closed"), bool):
        problems.append("fail_closed는 불리언이어야 합니다.")
    if not isinstance(data.get("state_ttl_seconds"), (int, float)) or data.get("state_ttl_seconds") <= 0:
        problems.append("state_ttl_seconds는 0보다 큰 수여야 합니다.")
    for group, keys in (
        ("read_first", ("enabled", "allow_new_files", "require_fresh")),
        ("post_edit", ("python", "json", "encoding", "nul")),
        ("stop_gate", ("enabled", "require_done", "require_evidence")),
    ):
        section = data.get(group)
        if not isinstance(section, dict):
            problems.append(f"{group}는 객체여야 합니다.")
            continue
        for key in keys:
            if not isinstance(section.get(key), bool):
                problems.append(f"{group}.{key}는 불리언이어야 합니다.")
    paths = data.get("paths")
    if not isinstance(paths, dict) or not all(isinstance(paths.get(k), list) for k in ("allow", "deny")):
        problems.append("paths.allow / paths.deny는 문자열 목록이어야 합니다.")
    # 글로브 패턴은 매칭 시점이 아니라 설정 로드 시점에 검증한다. 잘못된 패턴이
    # 훅 실행 중에 터지면 모든 편집이 internal-error로 막히고 원인도 보이지 않는다.
    for group, key in (
        (paths, "allow"),
        (paths, "deny"),
        (data.get("read_first"), "exempt"),
    ):
        if not isinstance(group, dict):
            continue
        values = group.get(key)
        if not isinstance(values, list):
            continue
        for pattern in values:
            if not isinstance(pattern, str):
                problems.append(f"{key}의 패턴이 문자열이 아닙니다: {pattern!r}")
                continue
            reason = pattern_error(pattern)
            if reason is not None:
                problems.append(f"{key}의 글로브 패턴이 올바르지 않습니다: {pattern!r} ({reason})")
    bash = data.get("bash")
    if not isinstance(bash, dict):
        problems.append("bash는 객체여야 합니다.")
    else:
        if bash.get("mode") not in ("blocklist", "allowlist"):
            problems.append("bash.mode는 'blocklist' 또는 'allowlist'여야 합니다.")
        for key in ("allow", "extra_block", "shell_allowlist"):
            if not isinstance(bash.get(key), list):
                problems.append(f"bash.{key}는 문자열 목록이어야 합니다.")
    content = data.get("content")
    if isinstance(content, dict):
        for key in ("bom", "nul", "secrets", "secrets_generic"):
            if content.get(key) not in ("deny", "warn", "off"):
                problems.append(f"content.{key}는 'deny'/'warn'/'off' 중 하나여야 합니다.")
    stop_gate = data.get("stop_gate")
    if isinstance(stop_gate, dict):
        if not isinstance(stop_gate.get("checks"), list):
            problems.append("stop_gate.checks는 목록이어야 합니다.")
        else:
            for idx, check in enumerate(stop_gate["checks"]):
                if not isinstance(check, dict) or not isinstance(check.get("command"), str):
                    problems.append(f"stop_gate.checks[{idx}]에 command가 없습니다.")
    return problems


def build(profile: str = "strict-dev", overrides: dict[str, Any] | None = None, project_root: str = "") -> dict[str, Any]:
    """기본값 + 프로필 + 사용자 덮어쓰기로 최종 설정 dict 생성."""
    if profile not in PROFILES:
        raise ConfigError(f"알 수 없는 프로필: {profile!r} (가능: {', '.join(sorted(PROFILES))})")
    data = deep_merge(DEFAULTS, PROFILES[profile])
    data["profile"] = profile
    if overrides:
        data = deep_merge(data, overrides)
        data["profile"] = overrides.get("profile", profile)
    if project_root:
        data["project_root"] = os.path.abspath(project_root)
    return data


def security_weaknesses(data: dict[str, Any]) -> list[str]:
    """Effective security keys that are weaker than the profile baseline.

    A repository can commit an ``.claude/agent-hooks.json`` that turns the guard
    off; loading it silently was a supply-chain hole. These names are surfaced
    in the session context instead of being accepted quietly.
    """
    profile = data.get("profile", "strict-dev")
    if profile not in PROFILES:
        profile = "strict-dev"
    base = deep_merge(DEFAULTS, PROFILES[profile])
    problems: list[str] = []
    if base.get("fail_closed") and not data.get("fail_closed", True):
        problems.append("fail_closed=false")
    for group in ("read_first", "stop_gate", "bash"):
        if base.get(group, {}).get("enabled") and not data.get(group, {}).get("enabled", True):
            problems.append(f"{group}.enabled=false")
    ranks = {"off": 0, "warn": 1, "deny": 2}
    for key in ("secrets", "secrets_generic", "nul"):
        before = base["content"].get(key, "deny")
        after = data.get("content", {}).get(key, before)
        if ranks.get(after, 1) < ranks.get(before, 2):
            problems.append(f"content.{key}={after}")
    missing = sorted(set(base["paths"]["deny"]) - set(data.get("paths", {}).get("deny", [])))
    if missing:
        shown = ", ".join(missing[:3]) + (", …" if len(missing) > 3 else "")
        problems.append(f"paths.deny 축소({shown})")
    allow_rules = data.get("bash", {}).get("allow") or []
    if allow_rules:
        problems.append(f"bash.allow 규칙 추가({len(allow_rules)}건)")
    base_exempt = set(base.get("read_first", {}).get("exempt", []))
    actual_exempt = set(data.get("read_first", {}).get("exempt", []))
    extra_exempt = sorted(actual_exempt - base_exempt)
    if extra_exempt:
        problems.append(f"read_first.exempt 확장({extra_exempt[0]})")
    return problems


def timeout_warnings(data: dict[str, Any]) -> list[str]:
    """Warn when sequential stop-gate checks could outlive the hook timeout."""
    stop = data.get("stop_gate")
    if not isinstance(stop, dict):
        return []
    checks = stop.get("checks") or []
    if not isinstance(checks, list):
        return []
    default = stop.get("check_timeout_seconds", 120)
    total = 0
    for check in checks:
        if not isinstance(check, dict):
            continue
        try:
            total += int(check.get("timeout_seconds") or default)
        except (TypeError, ValueError):
            continue
    if total + 5 > 300:
        return [f"stop_gate 체크 타임아웃 합계 {total}초가 훅 제한 300초를 넘습니다(순차 실행 시 훅이 강제 종료됩니다)"]
    return []


class Config:
    """설정 dict 주위의 얇은 래퍼. 경로 해석과 점 표기 접근을 제공한다."""

    def __init__(
        self,
        data: dict[str, Any],
        path: str | None = None,
        warnings: Iterable[str] = (),
        origin: str = "dict",
    ):
        self.data = data
        self.path = path
        self.warnings = list(warnings)
        #: Where this configuration came from: default | project | parent | env | dict
        self.origin = origin
        self.weaknesses = security_weaknesses(data)

    # -- 생성 ---------------------------------------------------------
    @classmethod
    def from_file(
        cls,
        path: str | os.PathLike[str],
        project_root: str | None = None,
        origin: str = "project",
    ) -> "Config":
        p = Path(path)
        try:
            raw = p.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ConfigError(f"설정 파일이 없습니다: {p}") from exc
        except OSError as exc:
            raise ConfigError(f"설정 파일을 읽을 수 없습니다: {p} ({exc})") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"설정 JSON 문법 오류: {p}:{exc.lineno}:{exc.colno} {exc.msg}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"설정 최상위가 객체가 아닙니다: {p}")
        root = project_root or data.get("project_root") or str(p.parent.parent)
        merged = build(data.get("profile", "strict-dev"), data, project_root=root)
        problems = validate(merged)
        if problems:
            raise ConfigError("설정 오류: " + "; ".join(problems))
        warnings = [f"알 수 없는 설정 키: {key}" for key in unknown_keys(data)]
        warnings.extend(security_weaknesses(merged))
        warnings.extend(timeout_warnings(merged))
        return cls(merged, path=str(p), warnings=warnings, origin=origin)

    @classmethod
    def from_dict(cls, data: dict[str, Any], project_root: str = "", path: str | None = None) -> "Config":
        root = project_root or data.get("project_root") or os.getcwd()
        merged = build(data.get("profile", "strict-dev"), data, project_root=root)
        return cls(
            merged,
            path=path,
            warnings=[f"알 수 없는 설정 키: {key}" for key in unknown_keys(data)],
            origin="dict",
        )

    @classmethod
    def default(cls, profile: str = "strict-dev", project_root: str = "") -> "Config":
        return cls(build(profile, project_root=project_root or os.getcwd()), origin="default")

    # -- 접근 ---------------------------------------------------------
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def severity(self, dotted: str, default: str = "off") -> str:
        value = self.get(dotted, default)
        return value if value in ("deny", "warn", "off") else default

    @property
    def project_root(self) -> str:
        return os.path.abspath(self.get("project_root") or os.getcwd())

    def resolve(self, dotted: str) -> str:
        """설정의 상대 경로를 프로젝트 루트 기준 절대 경로로."""
        value = self.get(dotted, "")
        if not value:
            return ""
        if os.path.isabs(value):
            return os.path.normpath(value)
        return os.path.normpath(os.path.join(self.project_root, value))


def config_candidates(start: str) -> list[str]:
    """설정 파일 탐색 후보 — start에서 위로 5단계."""
    out: list[str] = []
    cur = Path(start).resolve()
    if cur.is_file():
        cur = cur.parent
    for _ in range(6):
        out.append(str(cur / ".claude" / CONFIG_NAME))
        if cur.parent == cur:
            break
        cur = cur.parent
    return out


def find_config(start: str, env: dict[str, str] | None = None) -> str | None:
    env = env if env is not None else os.environ
    explicit = env.get("AGENT_HOOKS_CONFIG")
    if explicit:
        return explicit if os.path.exists(explicit) else explicit  # 호출자가 오류를 보고하게
    project = env.get("CLAUDE_PROJECT_DIR")
    if project:
        candidate = os.path.join(project, ".claude", CONFIG_NAME)
        if os.path.exists(candidate):
            return candidate
    for candidate in config_candidates(start):
        if os.path.exists(candidate):
            return candidate
    return None
