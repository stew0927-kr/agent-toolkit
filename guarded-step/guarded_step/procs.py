"""Subprocess execution: timeouts, output limits, env whitelist, encoding.

All nine sub-tool calls of a run go through :func:`run_tool`, and the single
child command goes through :func:`run_child`, so the rules below are applied in
one place (PLAN §6.5).
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

IS_WINDOWS = os.name == "nt"

TOOL_ENV_KEYS = {
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
    "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
    "PROGRAMDATA", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "LANG", "TZ", "PYTHONPATH", "CIRCUIT_GUARD_DB",
}
TOOL_ENV_PREFIXES = ("XDG_", "LC_", "GS_FAKE_")
TOOL_ENV_STRIP = {
    "RUN_JOURNAL_UNATTENDED", "RUN_JOURNAL_DB", "CRON_GUARD_DB",
    "HOBBLE_ROOT", "HOBBLE_AUDIT_DB", "GUARDED_STEP_CONFIG",
    "GUARDED_STEP_HOME",
}


@dataclass
class ProcResult:
    code: int
    signal: int | None
    stdout: str
    stderr: str
    json: dict | None
    timed_out: bool = False
    duration_ms: int = 0
    warnings: tuple = ()
    truncated: bool = False


def tool_env(*, pythonpath: str | None = None, extra: dict | None = None) -> dict:
    """A small, predictable environment for a sub-tool call (E22)."""
    env = {}
    for key, value in os.environ.items():
        if key in TOOL_ENV_STRIP:
            continue
        if key in TOOL_ENV_KEYS or key.startswith(TOOL_ENV_PREFIXES):
            env[key] = value
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if pythonpath:
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (pythonpath + os.pathsep + existing) if existing else pythonpath
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def child_env(base: dict | None = None, extra: dict | None = None) -> dict:
    """The operator's environment minus ``GUARDED_STEP_*``, plus ``GS_*``."""
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.startswith("GUARDED_STEP_"):
            env.pop(key, None)
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def decode(data: bytes) -> tuple[str, bool]:
    """UTF-8 → cp949 → replacement (GS-W010) — Windows consoles emit cp949."""
    if not data:
        return "", False
    try:
        return data.decode("utf-8"), False
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp949"), True
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace"), True


def _popen_kwargs() -> dict:
    kwargs = {"shell": False, "stdin": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return kwargs


def kill_tree(proc: subprocess.Popen, grace: float = 1.0) -> None:
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=max(0.1, grace))
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=max(1.0, grace + 1.0))
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=max(0.1, grace))
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if limit <= 0 or len(text.encode("utf-8", "replace")) <= limit:
        return text, False
    marker = f"\n[gs: truncated at {limit} bytes]"
    return text[: max(0, limit)] + marker, True


def parse_last_json(text: str) -> dict | None:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None
    return None


def run_tool(argv: list, *, env: dict, timeout: float, expect_json: bool,
             limit: int = 1 << 20) -> ProcResult:
    """Run one sub-tool call. A timeout is reported as ``code=-1``."""
    started = time.monotonic()
    warnings: list = []
    try:
        proc = subprocess.Popen([str(a) for a in argv], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, **_popen_kwargs())
    except FileNotFoundError:
        return ProcResult(code=127, signal=None, stdout="", stderr="not found",
                          json=None, duration_ms=0, warnings=("GS-W013",))
    except OSError as exc:
        return ProcResult(code=126, signal=None, stdout="", stderr=str(exc),
                          json=None, duration_ms=0, warnings=("GS-W013",))
    timed_out = False
    try:
        out, err = proc.communicate(timeout=max(0.01, float(timeout)))
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = b"", b""
    code = proc.returncode if proc.returncode is not None else -1
    sig = None
    if code < 0:
        sig = -code
        code = 128 + sig if not IS_WINDOWS else 1
    stdout, w1 = decode(out or b"")
    stderr, w2 = decode(err or b"")
    if w1 or w2:
        warnings.append("GS-W010")
    stdout, t1 = _truncate(stdout, limit)
    stderr, t2 = _truncate(stderr, limit)
    payload = parse_last_json(stdout) if expect_json else None
    if expect_json and payload is None and stdout.strip():
        warnings.append("GS-W011")
    duration = int((time.monotonic() - started) * 1000)
    if timed_out:
        code = -1
        sig = None
    return ProcResult(code=code, signal=sig, stdout=stdout, stderr=stderr,
                      json=payload, timed_out=timed_out, duration_ms=duration,
                      warnings=tuple(warnings), truncated=(t1 or t2))


def exec_exists(argv: list) -> bool:
    if not argv:
        return False
    first = str(argv[0])
    if os.sep in first or (os.altsep and os.altsep in first):
        return Path(first).exists()
    return shutil.which(first) is not None


def run_child(argv: list, *, env: dict, stdout_path: Path, stderr_path: Path,
              limit: int) -> tuple[int, int | None, bool]:
    """Run the actual child, streaming both streams into size-limited files."""
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(a) for a in argv], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, **_popen_kwargs())
    state = {"sent": False}

    def _forward() -> None:
        if state["sent"]:
            return
        state["sent"] = True
        if IS_WINDOWS:
            try:
                proc.terminate()
            except OSError:
                pass
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                pass

    old_handlers = {}

    def _handler(signum, frame):  # noqa: ANN001 - signal handler
        _forward()

    for signame in ("SIGTERM", "SIGINT", "SIGHUP"):
        signum = getattr(signal, signame, None)
        if signum is None:
            continue
        try:
            old_handlers[signum] = signal.signal(signum, _handler)
        except (OSError, ValueError):
            pass

    truncated = {"out": False, "err": False}

    def _pump(stream, path: Path, key: str) -> None:
        written = 0
        try:
            with open(path, "wb") as handle:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    room = limit - written
                    if room > 0:
                        handle.write(chunk[:room])
                        written += min(len(chunk), room)
                    if len(chunk) > room and not truncated[key]:
                        handle.write(b"\n[gs: truncated at %d bytes]\n" % limit)
                        truncated[key] = True
                    handle.flush()
        finally:
            try:
                stream.close()
            except OSError:
                pass

    threads = [threading.Thread(target=_pump, args=(proc.stdout, stdout_path, "out"), daemon=True),
               threading.Thread(target=_pump, args=(proc.stderr, stderr_path, "err"), daemon=True)]
    for thread in threads:
        thread.start()
    code = proc.wait()
    for thread in threads:
        thread.join(timeout=10)
    for signum, handler in old_handlers.items():
        try:
            signal.signal(signum, handler)
        except (OSError, ValueError):
            pass
    sig = None
    if code < 0:
        sig = -code
    return code, sig, (truncated["out"] or truncated["err"])
