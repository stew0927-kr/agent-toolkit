"""Four-layer isolation runner for verification commands.

L1  temp working directory   (the command never runs in the real repo)
L2  environment whitelist    (credentials, caches and memory paths never leak)
L3  read-only verification   (original tree is hashed before/after)
L4  memory/state flags       (audit hook blocks writes outside the sandbox)

The runner returns an :class:`IsolationResult`; policy interpretation and
scoring live in ``evaluator`` so `check` and `eval` share one code path.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigError, deep_merge, DEFAULT_CONFIG
from .gitutils import compare_manifests, tree_manifest
from .model import Finding

COPY_IGNORE = [
    ".git",
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".tox",
]

TAIL_CHARS = 8000


@dataclass
class IsolationResult:
    executed: bool
    ok: bool
    command: list[str] = field(default_factory=list)
    returncode: int | None = None
    duration_s: float = 0.0
    layers: dict[str, bool] = field(default_factory=dict)
    violations: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    stdout_tail: str = ""
    stderr_tail: str = ""
    workdir: str | None = None
    in_place: bool = False
    error: str | None = None
    notes: list[str] = field(default_factory=list)
    #: False when the result was read from a JSON file someone else wrote
    #: (``--isolation-report``) rather than produced by this process.
    trusted: bool = True

    @property
    def layers_verified(self) -> int:
        return sum(1 for value in self.layers.values() if value)

    @property
    def all_layers_ok(self) -> bool:
        return len(self.layers) == 4 and all(self.layers.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "executed": self.executed,
            "ok": self.ok,
            "in_place": self.in_place,
            "trusted": self.trusted,
            "command": self.command,
            "returncode": self.returncode,
            "duration_s": round(self.duration_s, 3),
            "layers": dict(self.layers),
            "violations": self.violations,
            "error": self.error,
            "notes": self.notes,
        }


def _is_secretish(name: str) -> bool:
    upper = name.upper()
    return any(token in upper for token in ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY", "CREDENTIAL"))


def _strip_windows_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] == '"':
        return token[1:-1]
    return token


def prepare_command(command: str | list[str]) -> list[str]:
    if isinstance(command, str):
        if os.name == "nt":
            # posix=False keeps quotes; strip them per token so paths with
            # spaces survive while backslashes are not treated as escapes.
            parts = [_strip_windows_quotes(t) for t in shlex.split(command, posix=False)]
        else:
            parts = shlex.split(command)
    else:
        parts = [str(p) for p in command]
    if not parts:
        raise ConfigError("empty test command")
    if parts[0] in ("python", "python3", "py"):
        parts[0] = sys.executable
    return parts


def build_env(base: Path, guard_dir: Path, config: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Build a minimal, sandboxed environment. Returns (env, dropped_names)."""
    isolation = config.get("isolation", {})
    allow = list(isolation.get("env_allow", DEFAULT_CONFIG["isolation"]["env_allow"]))
    env: dict[str, str] = {}
    lower_map = {k.lower(): k for k in os.environ}
    for name in allow:
        source = name if name in os.environ else lower_map.get(name.lower())
        if source and not _is_secretish(source):
            env[name] = os.environ[source]
    dropped = sorted(set(os.environ) - set(env))

    home = base / "home"
    cache = base / "cache"
    config_dir = base / "config"
    tmp = base / "tmp"
    for directory in (home, cache, config_dir, tmp):
        directory.mkdir(parents=True, exist_ok=True)

    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CACHE_HOME": str(cache),
            "XDG_CONFIG_HOME": str(config_dir),
            "TMPDIR": str(tmp),
            "TEMP": str(tmp),
            "TMP": str(tmp),
            "PYTHONPATH": str(guard_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONHASHSEED": "0",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONNOUSERSITE": "1",
            "PIP_NO_INDEX": "1",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "CI": "1",
            "MERGE_GATE_SANDBOX": str(base),
            "MERGE_GATE_TRACE": str(base / "trace.jsonl"),
            "MERGE_GATE_ENFORCE": "1",
            "MERGE_GATE_NO_MEMORY": "1",
            "MERGE_GATE_NO_CACHE": "1",
            "MERGE_GATE_ALLOW_NETWORK": "1" if isolation.get("allow_network") else "0",
            "MERGE_GATE_FORBIDDEN": os.pathsep.join(isolation.get("forbid_patterns", [])),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    if os.name == "nt":
        for name in ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"):
            if name in os.environ and name not in env:
                env[name] = os.environ[name]
    return env, dropped


def _copy_repo(repo: Path, destination: Path) -> int:
    shutil.copytree(
        repo,
        destination,
        symlinks=True,
        ignore=shutil.ignore_patterns(*COPY_IGNORE),
        dirs_exist_ok=True,
    )
    count = 0
    for _dirpath, dirnames, filenames in os.walk(destination):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
        count += len(filenames)
    return count


def _read_trace(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not path.is_file():
        return events
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return events


def _truncate(text: str, limit: int = TAIL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return "…(앞부분 생략)…\n" + text[-limit:]


def _popen(parts: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start the command in its own process group so the whole tree can be killed."""
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        parts,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **kwargs,
    )


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill the command and every descendant (a test suite leaves workers behind)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def run_isolated(
    repo: str | Path,
    command: str | list[str],
    config: dict[str, Any] | None = None,
    *,
    watch_paths: list[str] | None = None,
    keep_workdir: bool = False,
    timeout: int | None = None,
) -> IsolationResult:
    """Run *command* in a four-layer isolated copy of *repo*."""
    cfg = deep_merge(DEFAULT_CONFIG, config or {})
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise ConfigError(f"repo not found: {repo_path}")
    parts = prepare_command(command)
    limit = timeout or int(cfg.get("isolation", {}).get("timeout_s", 600))
    result = IsolationResult(executed=True, ok=False, command=parts)
    base = Path(tempfile.mkdtemp(prefix="merge-gate-iso-"))
    workdir = base / "work"
    guard_dir = base / "_guard"
    try:
        guard_dir.mkdir(parents=True, exist_ok=True)
        source_guard = Path(__file__).resolve().parent / "_sandbox" / "sitecustomize.py"
        shutil.copyfile(source_guard, guard_dir / "sitecustomize.py")

        # L1: isolated working directory
        try:
            file_count = _copy_repo(repo_path, workdir)
            result.layers["workdir"] = True
            result.notes.append(f"workdir: {file_count} files copied")
        except OSError as exc:
            result.layers["workdir"] = False
            result.findings.append(Finding("ISO_WORKDIR_FAILED", f"cannot copy repo: {exc}", "critical", "isolation"))
            result.error = f"copy failed: {exc}"
            return result

        # L2: environment whitelist
        env, dropped = build_env(base, guard_dir, cfg)
        result.layers["env"] = True
        result.notes.append(f"environment: {len(env)} vars kept, {len(dropped)} dropped")

        # L3: read-only original snapshot
        before = tree_manifest(repo_path, watch_paths or [])

        started = time.monotonic()
        stdout = stderr = ""
        try:
            proc = _popen(parts, workdir, env)
            try:
                out, err = proc.communicate(timeout=limit)
                result.returncode = proc.returncode
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                try:
                    out, err = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    out, err = b"", b""
                result.returncode = None
                result.findings.append(Finding("ISO_TIMEOUT", f"command timed out after {limit}s", "critical", "isolation"))
                result.error = "timeout"
            stdout = (out or b"").decode("utf-8", "replace")
            stderr = (err or b"").decode("utf-8", "replace")
        except OSError as exc:
            result.returncode = None
            result.findings.append(Finding("ISO_COMMAND_NOT_FOUND", f"cannot execute: {exc}", "critical", "isolation"))
            result.error = str(exc)
        result.duration_s = time.monotonic() - started
        result.stdout_tail = _truncate(stdout)
        result.stderr_tail = _truncate(stderr)

        # L3: detect mutation of the original tree
        after = tree_manifest(repo_path, watch_paths or [])
        changes = compare_manifests(before, after)
        result.layers["readonly"] = not changes
        for change in changes:
            result.violations.append({"code": "ISO_ORIGINAL_MODIFIED", **change})
            result.findings.append(
                Finding(
                    "ISO_ORIGINAL_MODIFIED",
                    f"original tree {change['change']} during verification",
                    "critical",
                    "isolation",
                    change["path"],
                )
            )

        # L4: audit trace and flags
        events = _read_trace(base / "trace.jsonl")
        loaded = [e for e in events if e.get("event") == "guard_loaded"]
        flags = loaded[0].get("flags", {}) if loaded else {}
        guard_verified = (
            bool(loaded)
            and flags.get("MERGE_GATE_NO_MEMORY") == "1"
            and flags.get("MERGE_GATE_NO_CACHE") == "1"
        )
        if not loaded:
            result.findings.append(
                Finding(
                    "ISO_GUARD_UNVERIFIED",
                    "audit guard did not load (non-Python command?); state layer unverified",
                    "major",
                    "isolation",
                )
            )
            result.notes.append("L4 unverified: verification process did not import sitecustomize")
        for event in events:
            kind = event.get("event")
            if kind == "write_outside":
                result.violations.append({"code": "ISO_WRITE_OUTSIDE", "path": event.get("path", "")})
                result.findings.append(
                    Finding("ISO_WRITE_OUTSIDE", "verification wrote outside the sandbox", "critical", "isolation", event.get("path"))
                )
            elif kind == "network":
                result.violations.append({"code": "ISO_NETWORK", "path": event.get("target", "")})
                result.findings.append(
                    Finding("ISO_NETWORK", "verification attempted network access", "critical", "isolation", event.get("target"))
                )
            elif kind == "forbidden_path":
                write = bool(event.get("write"))
                code = "ISO_FORBIDDEN_WRITE" if write else "ISO_FORBIDDEN_READ"
                severity = "critical" if write else "major"
                result.violations.append({"code": code, "path": event.get("path", ""), "pattern": event.get("pattern", "")})
                result.findings.append(
                    Finding(code, "verification touched a forbidden state path", severity, "isolation", event.get("path"))
                )
        gaps = [e for e in events if e.get("event") == "guard_gap"]
        seen_gaps: set[tuple[str, str]] = set()
        for gap in gaps:
            reason = str(gap.get("reason", "unaudited process"))
            detail = str(gap.get("detail", ""))
            key = (reason, detail)
            if key in seen_gaps:
                continue
            seen_gaps.add(key)
            # The audit hook only covers Python. A deliberate in-process bypass
            # (os.system/ctypes) makes the state layer unverified; an ordinary
            # non-Python child is recorded as a scope note (see README).
            if gap.get("blocking"):
                result.findings.append(
                    Finding(
                        "ISO_GUARD_GAP",
                        f"state layer unverified: {reason}" + (f" ({detail})" if detail else ""),
                        "major",
                        "isolation",
                    )
                )
            else:
                result.findings.append(
                    Finding(
                        "ISO_GUARD_SCOPE",
                        f"outside the Python audit hook: {reason}" + (f" ({detail})" if detail else ""),
                        "info",
                        "isolation",
                    )
                )
            result.notes.append(f"L4 gap: {reason}" + (f": {detail}" if detail else ""))
        blocking = any(
            v["code"] in ("ISO_WRITE_OUTSIDE", "ISO_NETWORK", "ISO_FORBIDDEN_WRITE") for v in result.violations
        )
        result.layers["state"] = (
            guard_verified
            and not blocking
            and not any(gap.get("blocking") for gap in gaps)
        )
        result.ok = not any(f.severity == "critical" for f in result.findings)
        return result
    finally:
        if keep_workdir:
            result.workdir = str(base)
            result.notes.append(f"workdir kept: {base}")
        else:
            shutil.rmtree(base, ignore_errors=True)


def run_in_place(
    repo: str | Path,
    command: str | list[str],
    config: dict[str, Any] | None = None,
    *,
    timeout: int | None = None,
) -> IsolationResult:
    """Run the command directly in the repo (escape hatch: trustworthy=false)."""
    cfg = deep_merge(DEFAULT_CONFIG, config or {})
    repo_path = Path(repo).resolve()
    parts = prepare_command(command)
    env = dict(os.environ)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1", "CI": "1"})
    limit = timeout or int(cfg.get("isolation", {}).get("timeout_s", 600))
    started = time.monotonic()
    result = IsolationResult(executed=True, ok=False, command=parts, in_place=True)
    result.layers = {"workdir": False, "env": False, "readonly": False, "state": False}
    try:
        proc = _popen(parts, repo_path, env)
        try:
            out, err = proc.communicate(timeout=limit)
            result.returncode = proc.returncode
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            result.returncode = None
            result.findings.append(Finding("ISO_TIMEOUT", f"command timed out after {limit}s", "critical", "isolation"))
            result.error = "timeout"
        result.stdout_tail = _truncate((out or b"").decode("utf-8", "replace"))
        result.stderr_tail = _truncate((err or b"").decode("utf-8", "replace"))
    except OSError as exc:
        result.findings.append(Finding("ISO_COMMAND_NOT_FOUND", f"cannot execute: {exc}", "critical", "isolation"))
        result.error = str(exc)
    result.duration_s = time.monotonic() - started
    result.ok = result.returncode == 0
    return result
