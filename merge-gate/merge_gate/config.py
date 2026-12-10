"""Configuration defaults, loading, and validation."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from .globmatch import GlobError, matches, translate


class ConfigError(ValueError):
    """Raised when a configuration file is unreadable or invalid."""


#: The gate's own configuration file. It is written by whoever is checked, so
#: changes to it never qualify for the fixture exemption and are reported.
GATE_CONFIG_FILE = "merge-gate.json"

#: Sample paths used to recognise a fixture pattern that exempts everything.
_CATCH_ALL_SAMPLES = ("a.py", "deep/b.py", "deep/er/c.txt", "README.md")


def is_catch_all_pattern(pattern: str) -> bool:
    """True when *pattern* matches essentially every repository path."""
    text = str(pattern).strip()
    if text in ("", "/", "*", "**", "**/*", "**/**", "/*", "**/"):
        return True
    try:
        return all(matches(sample, text) for sample in _CATCH_ALL_SAMPLES)
    except (ValueError, TypeError):
        return True


DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "allow_paths": ["**"],
    "fixture_paths": [],
    "deny_paths": [
        ".env",
        "**/.env",
        "**/id_rsa",
        "**/id_ed25519",
        "**/*.pem",
        "**/*.key",
        "secrets/**",
        "**/secrets/**",
        ".aws/**",
        "**/.aws/**",
        ".ssh/**",
        "**/.ssh/**",
    ],
    "max_file_bytes": 1_048_576,
    "max_file_bytes_block": 5_242_880,
    "max_added_lines": 5000,
    "deletion_ratio_warn": 0.6,
    "deletion_ratio_min_lines": 40,
    "deleted_files_ratio_warn": 0.4,
    "deleted_files_min_count": 3,
    "max_patch_bytes": 50 * 1024 * 1024,
    "done_line_file": "DONE.md",
    "done_line_prefix": "DONE:",
    "evidence_prefix": "EVIDENCE:",
    "evidence_required": True,
    "test_command": None,
    "isolation": {
        "timeout_s": 600,
        "env_allow": [
            "PATH",
            "LANG",
            "LC_ALL",
            "TZ",
            "TERM",
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "COMSPEC",
            "PATHEXT",
        ],
        "allow_network": False,
        "forbid_patterns": [
            "memory/",
            ".ssh",
            ".aws",
            ".config/gh",
            ".pickle",
            ".netrc",
            ".npmrc",
            "node_modules/.cache",
        ],
        "max_output_bytes": 2_000_000,
    },
}

_TOP_LEVEL_TYPES: dict[str, type | tuple[type, ...]] = {
    "version": int,
    "allow_paths": list,
    "fixture_paths": list,
    "deny_paths": list,
    "max_file_bytes": int,
    "max_file_bytes_block": int,
    "max_added_lines": int,
    "deletion_ratio_warn": (int, float),
    "deletion_ratio_min_lines": int,
    "deleted_files_ratio_warn": (int, float),
    "deleted_files_min_count": int,
    "max_patch_bytes": int,
    "done_line_file": str,
    "done_line_prefix": str,
    "evidence_prefix": str,
    "evidence_required": bool,
    "test_command": (str, type(None)),
    "isolation": dict,
}


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value)  # type: ignore[arg-type]
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def validate_config(config: Mapping[str, Any]) -> None:
    problems: list[str] = []
    for key, expected in _TOP_LEVEL_TYPES.items():
        if key not in config:
            continue
        value = config[key]
        if isinstance(value, bool) and expected is not bool and expected is not (str, type(None)):
            problems.append(f"{key}: expected {getattr(expected, '__name__', expected)}")
            continue
        if not isinstance(value, expected):
            problems.append(f"{key}: expected {getattr(expected, '__name__', expected)}, got {type(value).__name__}")
    for key in ("allow_paths", "deny_paths", "fixture_paths"):
        values = config.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            problems.append(f"{key}: must be a list of strings")
            continue
        for pattern in values:
            try:
                translate(pattern)
            except GlobError as exc:
                problems.append(f"{key}: {exc}")
    fixtures = config.get("fixture_paths", [])
    if isinstance(fixtures, list):
        for pattern in fixtures:
            if not isinstance(pattern, str):
                continue
            if is_catch_all_pattern(pattern):
                problems.append(
                    f"fixture_paths: pattern {pattern!r} matches every path; "
                    "a fixture exemption must name the fixture directory"
                )
    isolation = config.get("isolation", {})
    if isinstance(isolation, dict):
        if not isinstance(isolation.get("env_allow", []), list):
            problems.append("isolation.env_allow: must be a list")
        if not isinstance(isolation.get("forbid_patterns", []), list):
            problems.append("isolation.forbid_patterns: must be a list")
        if not isinstance(isolation.get("timeout_s", 600), int):
            problems.append("isolation.timeout_s: must be an int")
    if problems:
        raise ConfigError("invalid configuration: " + "; ".join(problems))


def load_config(
    path: str | Path | None = None,
    repo: str | Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load defaults, then the repo's merge-gate.json, then explicit overrides."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    config_path: Path | None = None
    if path:
        config_path = Path(path)
    elif repo:
        candidate = Path(repo) / GATE_CONFIG_FILE
        if candidate.is_file():
            config_path = candidate
    config_relative: str | None = None
    if config_path is not None and repo is not None:
        try:
            config_relative = config_path.resolve().relative_to(Path(repo).resolve()).as_posix()
        except (OSError, ValueError):
            config_relative = None
    if config_path is not None:
        if not config_path.is_file():
            raise ConfigError(f"config file not found: {config_path}")
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"cannot read config {config_path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"config root must be an object: {config_path}")
        config = deep_merge(config, raw)
    if overrides:
        config = deep_merge(config, overrides)
    validate_config(config)
    # Runtime-only metadata: the checked repo's own gate files. Kept out of
    # the documented schema (leading underscore) so config validation and the
    # JSON report stay unchanged.
    config["_gate_config_file"] = config_relative
    config["_gate_done_file"] = str(config.get("done_line_file", "DONE.md"))
    return config
