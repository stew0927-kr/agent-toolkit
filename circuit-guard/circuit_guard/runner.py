"""하드 타임아웃 — 자식 프로세스 트리 킬(CLI)."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Sequence

from .clock import Clock, RealClock
from .deadline import HARD_GRACE

IS_WINDOWS = os.name == "nt"
CREATE_NEW_PROCESS_GROUP = 0x00000200


@dataclass(frozen=True)
class ProcessResult:
    argv: tuple[str, ...]
    exit_code: int = 0
    signal: int | None = None
    timed_out: bool = False
    duration: float = 0.0
    stdout: bytes = b""
    stderr: bytes = b""
    truncated: bool = False
    spawn_failed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "argv": list(self.argv),
            "exit_code": self.exit_code,
            "signal": self.signal,
            "timed_out": self.timed_out,
            "duration_s": self.duration,
            "truncated": self.truncated,
            "spawn_failed": self.spawn_failed,
        }


def _trim(data: bytes, limit: int) -> tuple[bytes, bool]:
    if limit <= 0 or len(data) <= limit:
        return data, False
    head = limit // 2
    tail = limit - head
    return data[:head] + b"\n...[truncated]...\n" + data[-tail:], True


class ProcessRunner:
    """`shell=False`, argv 리스트만. 그룹/트리 킬로 손자까지 정리한다."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or RealClock()

    def run(self, argv: Sequence[str], timeout: float, *, capture: bool = False,
            capture_limit: int = 65536, grace: float = HARD_GRACE,
            cwd: str | None = None, env: dict[str, str] | None = None) -> ProcessResult:
        if not argv:
            raise ValueError("argv is empty")
        argv_list = [str(a) for a in argv]
        kwargs: dict[str, Any] = {
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "cwd": cwd,
            "env": env,
        }
        if capture:
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.PIPE
        else:
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
        if IS_WINDOWS:
            kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        started = self.clock.monotonic()
        try:
            proc = subprocess.Popen(argv_list, **kwargs)
        except FileNotFoundError as exc:
            duration = self.clock.monotonic() - started
            return ProcessResult(tuple(argv_list), exit_code=127, duration=duration,
                                 stderr=str(exc).encode("utf-8", "replace"), spawn_failed=True)
        except OSError as exc:
            duration = self.clock.monotonic() - started
            return ProcessResult(tuple(argv_list), exit_code=126, duration=duration,
                                 stderr=str(exc).encode("utf-8", "replace"), spawn_failed=True)
        timed_out = False
        out = b""
        err = b""
        try:
            out, err = proc.communicate(timeout=max(0.01, float(timeout)))
        except subprocess.TimeoutExpired:
            timed_out = True
            self._terminate_tree(proc, grace)
            try:
                out, err = proc.communicate(timeout=max(0.01, self.clock.monotonic() - started + 1.0))
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    out, err = proc.communicate(timeout=1.0)
                except subprocess.TimeoutExpired:
                    out, err = b"", b""
        duration = self.clock.monotonic() - started
        truncated = False
        if capture and capture_limit > 0:
            out, t1 = _trim(out or b"", capture_limit)
            err, t2 = _trim(err or b"", capture_limit)
            truncated = t1 or t2
        code = proc.returncode if proc.returncode is not None else -1
        signal_number = None
        if code < 0:
            signal_number = -code
        return ProcessResult(tuple(argv_list), exit_code=code, signal=signal_number,
                             timed_out=timed_out, duration=duration,
                             stdout=out or b"", stderr=err or b"", truncated=truncated)

    def _terminate_tree(self, proc: subprocess.Popen, grace: float) -> None:
        if IS_WINDOWS:
            try:
                proc.terminate()
            except OSError:
                pass
            if grace > 0:
                try:
                    proc.wait(timeout=grace)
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
        import signal as _signal
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = proc.pid
        if grace >= 0.2:
            try:
                os.killpg(pgid, _signal.SIGTERM)
            except OSError:
                pass
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(pgid, _signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.kill()
        except OSError:
            pass


def python_executable() -> str:
    return sys.executable or "python"
