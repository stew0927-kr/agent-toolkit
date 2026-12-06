"""Process execution with byte capture and a real process-tree kill (§7.6)."""

import os
import signal
import subprocess
import time

MAX_CAPTURE_BYTES = 4 * 1024 * 1024


class RunResult(object):
    def __init__(self, argv, rc, stdout, stderr, timed_out, duration_ms, truncated):
        self.argv = list(argv)
        self.rc = rc
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out
        self.duration_ms = duration_ms
        self.truncated = truncated

    @property
    def stdout_text(self):
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self):
        return self.stderr.decode("utf-8", errors="replace")

    def to_dict(self):
        return {
            "argv": self.argv,
            "rc": self.rc,
            "timed_out": self.timed_out,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
        }


def _popen_kwargs():
    if os.name == "posix":
        return {"start_new_session": True}
    flags = 0
    creation = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    flags |= creation
    return {"creationflags": flags}


def _kill_tree(process):
    if os.name == "posix":
        try:
            pgid = os.getpgid(process.pid)
        except OSError:
            pgid = None
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGTERM)
            else:
                process.terminate()
        except OSError:
            pass
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            time.sleep(0.05)
        if process.poll() is None:
            try:
                if pgid is not None:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    process.kill()
            except OSError:
                pass
    else:  # pragma: no cover - Windows only
        try:
            process.terminate()
        except OSError:
            pass
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.05)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except OSError:
            try:
                process.kill()
            except OSError:
                pass


def run(argv, cwd=None, env=None, timeout_s=300, max_output=MAX_CAPTURE_BYTES,
        pass_fds=(), stdin_data=None):
    """Run ``argv`` and return a :class:`RunResult` in bytes.

    ``shell`` is never used; the child gets its own process group so a timeout
    kills grandchildren too.

    ``pass_fds``는 POSIX 전용 subprocess 옵션이다. Windows에서는 상속 가능한
    핸들이 ``close_fds=False``로만 자식에게 전달되므로, 값이 있으면 그렇게 넘긴다
    (호출자가 ``os.set_inheritable``로 상속을 켜 둔 핸들이라는 계약이다).
    """
    started = time.monotonic()
    kwargs = _popen_kwargs()
    if pass_fds:
        if os.name == "posix":
            kwargs["pass_fds"] = tuple(pass_fds)
        else:  # pragma: no cover - Windows
            kwargs["close_fds"] = False
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        **kwargs
    )
    timed_out = False
    try:
        stdout, stderr = process.communicate(input=stdin_data, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - stuck pipe
            stdout, stderr = b"", b""
    duration_ms = int((time.monotonic() - started) * 1000)
    truncated = False
    if len(stdout) > max_output:
        stdout = stdout[:max_output]
        truncated = True
    if len(stderr) > max_output:
        stderr = stderr[:max_output]
        truncated = True
    return RunResult(
        argv=list(argv),
        rc=process.returncode if process.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration_ms=duration_ms,
        truncated=truncated,
    )


def git(repo, *args, timeout_s=120):
    """Run git in ``repo`` and return the RunResult."""
    return run(["git", "-C", repo] + [str(arg) for arg in args], timeout_s=timeout_s)
