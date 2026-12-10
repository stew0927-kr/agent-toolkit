"""서브프로세스 실행: 마감 시각·프로세스 트리 종료·출력 상한·UTF-8 디코드(§6.6).

하위 도구는 언제나 별도 프로세스다(§2.4). agent-hooks의 `shell=True` 타임아웃은
셸만 죽이고 손자 프로세스를 남기므로(`guards.py` 813~826행), dev-gate는 자기
자식을 프로세스 그룹으로 띄워 마감 시 트리째 정리한다.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

MAX_OUTPUT_BYTES = 2 * 1024 * 1024


@dataclass
class ProcResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    started: bool = True
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def tail(self, lines: int = 20, width: int = 4000) -> str:
        text = (self.stdout or "") + ("\n" + self.stderr if self.stderr else "")
        rows = [line for line in text.splitlines() if line.strip()]
        return "\n".join(rows[-lines:])[:width]


def decode_output(data: bytes) -> str:
    """UTF-8 → cp949 → 치환. Windows 콘솔 인코딩에서도 죽지 않게."""
    if not data:
        return ""
    for encoding in ("utf-8", "cp949"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def python_executable() -> str:
    return sys.executable or "python"


def child_env(base: dict | None = None, *, tool: str | None = None, pythonpath: list[str] | None = None) -> dict:
    """자식 환경을 만든다. 운영자 환경을 그대로 두고 필요한 것만 더한다.

    `PYTHONPATH`를 지우지 않는 이유: merge-gate L2가 그 변수로 `sitecustomize.py`를
    올려 L4 감사 훅을 건다(`isolation.py` 147·279~280행). 덮어쓰면 자식 프로세스에서
    L4가 빠진다(§6.5).
    """
    env = dict(os.environ if base is None else base)
    if pythonpath:
        parts = [p for p in pythonpath if p]
        existing = env.get("PYTHONPATH")
        if existing:
            parts.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(parts)
    if tool:
        env["DG_TOOL_NAME"] = tool
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _popen_kwargs() -> dict:
    if os.name == "nt":  # pragma: no cover - Windows 전용 경로
        creationflags = 0
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": creationflags}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen) -> None:
    """자식과 그 손자까지 정리한다."""
    if proc.poll() is not None:
        return
    if os.name == "nt":  # pragma: no cover - Windows 전용 경로
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
        except OSError:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def run(
    argv: list[str],
    *,
    cwd: str | os.PathLike | None = None,
    env: dict | None = None,
    timeout: float | None = None,
    deadline: float | None = None,
    stdin_data: str | None = None,
) -> ProcResult:
    """명령 하나를 실행한다. 마감(monotonic)과 호출 타임아웃 중 이른 쪽을 쓴다."""
    started_at = time.monotonic()
    limit = None
    if timeout is not None:
        limit = float(timeout)
    if deadline is not None:
        remaining = deadline - started_at
        limit = remaining if limit is None else min(limit, remaining)
    if limit is not None and limit <= 0:
        return ProcResult(argv=list(argv), returncode=124, stdout="", stderr="",
                          duration_s=0.0, timed_out=True, started=False)
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_popen_kwargs(),
        )
    except FileNotFoundError as exc:
        return ProcResult(argv=list(argv), returncode=127, stdout="", stderr=str(exc),
                          duration_s=time.monotonic() - started_at, started=False)
    except OSError as exc:
        return ProcResult(argv=list(argv), returncode=126, stdout="", stderr=str(exc),
                          duration_s=time.monotonic() - started_at, started=False)

    timed_out = False
    try:
        out, err = proc.communicate(
            input=(stdin_data.encode("utf-8") if stdin_data is not None else None),
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - 마지막 방어선
            out, err = b"", b""
    finally:
        if timed_out:
            _kill_tree(proc)

    stdout = decode_output(out or b"")
    stderr = decode_output(err or b"")
    if len(stdout) > MAX_OUTPUT_BYTES:
        stdout = stdout[:MAX_OUTPUT_BYTES] + "\n…(출력 잘림)"
    if len(stderr) > MAX_OUTPUT_BYTES:
        stderr = stderr[:MAX_OUTPUT_BYTES] + "\n…(출력 잘림)"
    duration = time.monotonic() - started_at
    return ProcResult(
        argv=list(argv),
        returncode=124 if timed_out else int(proc.returncode if proc.returncode is not None else -1),
        stdout=stdout,
        stderr=stderr,
        duration_s=duration,
        timed_out=timed_out,
    )


def find_orphans(marker: str) -> list[int]:
    """이 프로세스의 자손 중 `marker`가 보이는 PID(테스트·doctor 진단용)."""
    pids: list[int] = []
    if os.name == "nt":  # pragma: no cover - Windows 전용 경로
        return pids
    try:
        children = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True)
    except OSError:  # pragma: no cover
        return pids
    for line in (children.stdout or "").splitlines():
        if marker in line:
            token = line.strip().split(None, 1)[0]
            if token.isdigit():
                pids.append(int(token))
    return pids
