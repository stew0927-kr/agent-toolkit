"""`dev-gate.json` 로드·검증(§5.1).

파일이 없으면 기본값으로 돈다(설정 파일은 필수가 아니다).
모르는 키는 오타 방지용으로 오류다(`DG-E103`).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DGError

MAX_CONFIG_BYTES = 1024 * 1024

DEFAULT_SIZE_EXCLUDE = ("**/fixtures/**", "**/evals/**", "**/*.lock")
DEFAULT_AGENT_PREFIXES = ("agent/", "claude/")
DEFAULT_AGENT_LABELS = ("agent-pr",)


@dataclass(frozen=True)
class ChangedCfg:
    source: str | None = None
    exclude: tuple[str, ...] = ("**/.codegraph/**",)


@dataclass(frozen=True)
class UnitsCfg:
    detect: str = "package-folders"
    nonpy_change_tests: str = "all"


@dataclass(frozen=True)
class BundleCfg:
    dir: str = "bundles"
    frozen_copy_suffix: str = ".frozen.json"
    state_dir: str | None = None
    max_rounds_guard: int = 1
    require_for_agent_pr: bool = False


@dataclass(frozen=True)
class PolicyCfg:
    max_lines: int = 400
    size_exclude: tuple[str, ...] = DEFAULT_SIZE_EXCLUDE
    cycles_preexisting: str = "warn"
    cycle_max_report: int = 10000
    agent_branch_prefixes: tuple[str, ...] = DEFAULT_AGENT_PREFIXES
    agent_labels: tuple[str, ...] = DEFAULT_AGENT_LABELS


@dataclass(frozen=True)
class MergeGateCfg:
    config: str = "merge-gate.json"
    done_file: str = "DONE.md"


@dataclass(frozen=True)
class CiCfg:
    mode: str = "ci"
    exit_style: str = "ci"
    cache_dir: str | None = None


@dataclass(frozen=True)
class HookCfg:
    fast_mode: bool = True
    deadline_s: int = 100
    exit_style: str = "hook"


@dataclass(frozen=True)
class TimeoutsCfg:
    tool_call_s: int = 120
    full_total_s: int = 1800


@dataclass(frozen=True)
class Config:
    version: int = 1
    repo: str = "."
    base_ref: str = "origin/main"
    changed: ChangedCfg = field(default_factory=ChangedCfg)
    tools: dict = field(default_factory=dict)
    units: UnitsCfg = field(default_factory=UnitsCfg)
    bundle: BundleCfg = field(default_factory=BundleCfg)
    policy: PolicyCfg = field(default_factory=PolicyCfg)
    merge_gate: MergeGateCfg = field(default_factory=MergeGateCfg)
    ci: CiCfg = field(default_factory=CiCfg)
    hook: HookCfg = field(default_factory=HookCfg)
    timeouts: TimeoutsCfg = field(default_factory=TimeoutsCfg)
    path: str | None = None

    def merge_gate_fixture_paths(self) -> tuple[str, ...]:
        """루트 `merge-gate.json`의 `fixture_paths`(리뷰 용량 계산에서 뺀다, §14 Q7)."""
        target = Path(self.repo).resolve() / self.merge_gate.config
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        values = data.get("fixture_paths") if isinstance(data, dict) else None
        if not isinstance(values, list):
            return ()
        return tuple(str(v) for v in values if isinstance(v, str))


_TOOL_NAMES = ("py-codegraph", "exec-critic", "merge-gate", "agent-hooks")


def _require_mapping(value, code, what):
    if not isinstance(value, dict):
        raise DGError("%s는 객체여야 한다: %r" % (what, value), code=code)
    return value


def _reject_unknown(data: dict, allowed: dict, where: str) -> None:
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise DGError(
            "%s에 모르는 키: %s (허용: %s)"
            % (where, ", ".join(unknown), ", ".join(sorted(allowed))),
            code="DG-E103",
        )


def _as_bool(value, where):
    if isinstance(value, bool):
        return value
    raise DGError("%s는 true/false여야 한다: %r" % (where, value), code="DG-E103")


def _as_int(value, where, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise DGError("%s는 정수여야 한다: %r" % (where, value), code="DG-E103")
    if minimum is not None and value < minimum:
        raise DGError("%s는 %d 이상이어야 한다: %d" % (where, minimum, value), code="DG-E103")
    if maximum is not None and value > maximum:
        raise DGError("%s는 %d 이하여야 한다: %d" % (where, maximum, value), code="DG-E103")
    return value


def _as_str(value, where):
    if not isinstance(value, str) or not value:
        raise DGError("%s는 비어 있지 않은 문자열이어야 한다: %r" % (where, value), code="DG-E103")
    return value


def _as_str_list(value, where):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise DGError("%s는 문자열 목록이어야 한다: %r" % (where, value), code="DG-E103")
    return tuple(value)


def _as_optional_str(value, where):
    if value is None:
        return None
    return _as_str(value, where)


def load_config(path: str | None = None, repo: str | Path | None = None) -> Config:
    """설정을 읽는다. `path`가 없으면 기본값(파일 필수 아님)."""
    target = None
    if path:
        candidate = Path(path)
        if not candidate.is_file():
            raise DGError("설정 파일이 없다: %s" % path, code="DG-E101")
        target = candidate
    elif repo is not None:
        candidate = Path(repo) / "dev-gate.json"
        if candidate.is_file():
            target = candidate
    elif Path("dev-gate.json").is_file():
        target = Path("dev-gate.json")

    data: dict = {}
    if target is not None:
        try:
            raw = target.read_bytes()
        except OSError as exc:
            raise DGError("설정 파일을 읽을 수 없다: %s (%s)" % (target, exc), code="DG-E101")
        if len(raw) > MAX_CONFIG_BYTES:
            raise DGError("설정 파일이 너무 크다: %d bytes" % len(raw), code="DG-E101")
        try:
            data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            raise DGError("설정 JSON이 깨졌다: %s (%s)" % (target, exc), code="DG-E101")
        if not isinstance(data, dict):
            raise DGError("설정은 최상위 객체여야 한다", code="DG-E101")

    return parse_config(data, repo=repo, path=str(target) if target else None)


def _reject_constant(name):
    raise ValueError("JSON 상수는 허용하지 않는다: %s" % name)


_ALLOWED_TOP = {
    "version": None,
    "repo": None,
    "base_ref": None,
    "changed_paths": None,
    "tools": None,
    "units": None,
    "bundle": None,
    "policy": None,
    "merge_gate": None,
    "ci": None,
    "hook": None,
    "timeouts": None,
}

_ALLOWED = {
    "changed_paths": {"source": None, "exclude": None},
    "units": {"detect": None, "nonpy_change_tests": None},
    "bundle": {
        "dir": None,
        "frozen_copy_suffix": None,
        "state_dir": None,
        "max_rounds_guard": None,
        "require_for_agent_pr": None,
    },
    "policy": {
        "max_lines": None,
        "size_exclude": None,
        "cycles_preexisting": None,
        "cycle_max_report": None,
        "agent_branch_prefixes": None,
        "agent_labels": None,
    },
    "merge_gate": {"config": None, "done_file": None},
    "ci": {"mode": None, "exit_style": None, "cache_dir": None},
    "hook": {"fast_mode": None, "deadline_s": None, "exit_style": None},
    "timeouts": {"tool_call_s": None, "full_total_s": None},
}


def parse_config(data: dict, *, repo: str | Path | None = None, path: str | None = None) -> Config:
    """검증된 `Config`를 만든다(테스트가 직접 부를 수 있게 분리)."""
    _reject_unknown(data, _ALLOWED_TOP, "dev-gate.json")
    for section, allowed in _ALLOWED.items():
        if section in data:
            _require_mapping(data[section], "DG-E103", section)
            _reject_unknown(data[section], allowed, section)

    version = data.get("version", 1)
    if version != 1:
        raise DGError("version 1만 지원한다: %r" % (version,), code="DG-E101")

    repo_value = data.get("repo", ".")
    _as_str(repo_value, "repo")

    base_ref = _as_str(data.get("base_ref", "origin/main"), "base_ref")

    changed_raw = data.get("changed_paths", {})
    source = changed_raw.get("source")
    if source is not None and source not in ("range", "staged", "worktree"):
        raise DGError("changed_paths.source는 range/staged/worktree: %r" % (source,), code="DG-E103")
    changed = ChangedCfg(
        source=source,
        exclude=_as_str_list(changed_raw.get("exclude", list(ChangedCfg().exclude)), "changed_paths.exclude"),
    )

    tools_raw = data.get("tools", {})
    _reject_unknown(tools_raw, {name: None for name in _TOOL_NAMES}, "tools")
    tools = {}
    for name in _TOOL_NAMES:
        tools[name] = _as_optional_str(tools_raw.get(name), "tools.%s" % name)

    units_raw = data.get("units", {})
    detect = units_raw.get("detect", "package-folders")
    if detect != "package-folders":
        raise DGError("units.detect는 package-folders만 지원한다: %r" % (detect,), code="DG-E103")
    nonpy = units_raw.get("nonpy_change_tests", "all")
    if nonpy not in ("all", "none"):
        raise DGError("units.nonpy_change_tests는 all/none: %r" % (nonpy,), code="DG-E103")
    units = UnitsCfg(detect=detect, nonpy_change_tests=nonpy)

    bundle_raw = data.get("bundle", {})
    bundle = BundleCfg(
        dir=_as_str(bundle_raw.get("dir", "bundles"), "bundle.dir"),
        frozen_copy_suffix=_as_str(
            bundle_raw.get("frozen_copy_suffix", ".frozen.json"), "bundle.frozen_copy_suffix"
        ),
        state_dir=_as_optional_str(bundle_raw.get("state_dir"), "bundle.state_dir"),
        max_rounds_guard=_as_int(bundle_raw.get("max_rounds_guard", 1), "bundle.max_rounds_guard", 0),
        require_for_agent_pr=_as_bool(
            bundle_raw.get("require_for_agent_pr", False), "bundle.require_for_agent_pr"
        ),
    )

    policy_raw = data.get("policy", {})
    cycles_preexisting = policy_raw.get("cycles_preexisting", "warn")
    if cycles_preexisting not in ("warn", "ignore"):
        raise DGError(
            "policy.cycles_preexisting은 warn/ignore: %r" % (cycles_preexisting,), code="DG-E103"
        )
    policy = PolicyCfg(
        max_lines=_as_int(policy_raw.get("max_lines", 400), "policy.max_lines", 1),
        size_exclude=_as_str_list(
            policy_raw.get("size_exclude", list(DEFAULT_SIZE_EXCLUDE)), "policy.size_exclude"
        ),
        cycles_preexisting=cycles_preexisting,
        cycle_max_report=_as_int(
            policy_raw.get("cycle_max_report", 10000), "policy.cycle_max_report", 1
        ),
        agent_branch_prefixes=_as_str_list(
            policy_raw.get("agent_branch_prefixes", list(DEFAULT_AGENT_PREFIXES)),
            "policy.agent_branch_prefixes",
        ),
        agent_labels=_as_str_list(
            policy_raw.get("agent_labels", list(DEFAULT_AGENT_LABELS)), "policy.agent_labels"
        ),
    )

    merge_raw = data.get("merge_gate", {})
    merge_gate = MergeGateCfg(
        config=_as_str(merge_raw.get("config", "merge-gate.json"), "merge_gate.config"),
        done_file=_as_str(merge_raw.get("done_file", "DONE.md"), "merge_gate.done_file"),
    )

    ci_raw = data.get("ci", {})
    ci = CiCfg(
        mode=_as_str(ci_raw.get("mode", "ci"), "ci.mode"),
        exit_style=_as_str(ci_raw.get("exit_style", "ci"), "ci.exit_style"),
        cache_dir=_as_optional_str(ci_raw.get("cache_dir"), "ci.cache_dir"),
    )

    hook_raw = data.get("hook", {})
    hook = HookCfg(
        fast_mode=_as_bool(hook_raw.get("fast_mode", True), "hook.fast_mode"),
        deadline_s=_as_int(hook_raw.get("deadline_s", 100), "hook.deadline_s", 10, 280),
        exit_style=_as_str(hook_raw.get("exit_style", "hook"), "hook.exit_style"),
    )

    timeouts_raw = data.get("timeouts", {})
    timeouts = TimeoutsCfg(
        tool_call_s=_as_int(timeouts_raw.get("tool_call_s", 120), "timeouts.tool_call_s", 1),
        full_total_s=_as_int(timeouts_raw.get("full_total_s", 1800), "timeouts.full_total_s", 1),
    )

    resolved_repo = repo if repo is not None else repo_value
    return Config(
        version=1,
        repo=str(resolved_repo),
        base_ref=base_ref,
        changed=changed,
        tools=tools,
        units=units,
        bundle=bundle,
        policy=policy,
        merge_gate=merge_gate,
        ci=ci,
        hook=hook,
        timeouts=timeouts,
        path=path,
    )


def agent_hooks_check_timeout(repo: str | Path) -> int:
    """`.claude/agent-hooks.json`의 `stop_gate.checks[]` 최대 타임아웃(없으면 120)."""
    path = Path(repo) / ".claude" / "agent-hooks.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 120
    stop = data.get("stop_gate") if isinstance(data, dict) else None
    if not isinstance(stop, dict):
        return 120
    default = stop.get("check_timeout_seconds", 120)
    try:
        default = int(default)
    except (TypeError, ValueError):
        default = 120
    best = default
    checks = stop.get("checks")
    if isinstance(checks, list):
        for check in checks:
            if not isinstance(check, dict):
                continue
            try:
                best = max(best, int(check.get("timeout_seconds") or default))
            except (TypeError, ValueError):
                continue
    return best


def check_hook_deadline(cfg: Config) -> None:
    """`hook.deadline_s`가 훅 체크 타임아웃보다 충분히 작은지(DG-E110)."""
    limit = agent_hooks_check_timeout(cfg.repo)
    if cfg.hook.deadline_s + 10 > limit:
        raise DGError(
            "hook.deadline_s(%d) + 10 > 훅 체크 타임아웃(%d). 훅이 먼저 죽는다"
            % (cfg.hook.deadline_s, limit),
            code="DG-E110",
        )
