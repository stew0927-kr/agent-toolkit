"""세션 상태 원장 — 어떤 파일을 읽었는지.

`read-track`(PostToolUse)이 쓰고 `pre-edit`(PreToolUse)이 읽는다. 상태는 세션당 JSON
파일 하나이고, 락 파일 + 원자적 교체로 동시 훅 호출에서도 기록을 잃지 않는다.

TTL이 지난 읽기 기록은 인정하지 않는다. 12시간 전에 읽은 파일을 지금 덮어쓰는 것은
"읽고 고쳤다"가 아니기 때문이다.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .errors import StateError

DEFAULT_TTL = 12 * 60 * 60
MAX_READS = 2000
MAX_EDITS = 500
DEFAULT_SESSION = "default"


def state_file(state_dir: str | os.PathLike[str], session_id: str | None, suffix: str = ".json") -> str:
    """세션 id를 파일명으로 안전하게 바꾼다."""
    sid = session_id or DEFAULT_SESSION
    key = re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid))[:96] or DEFAULT_SESSION
    return os.path.join(str(state_dir), key + suffix)


def _pid_alive(pid: int) -> bool:
    """Best-effort liveness check for a lock holder.

    On Windows ``os.kill(pid, 0)`` would *terminate* the process, so the Win32
    API is used there instead. Anything unknown counts as alive: never steal a
    lock we cannot prove is dead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows 전용
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return bool(kernel32.GetLastError() == 5)  # ACCESS_DENIED: it exists
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - unknown means alive
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError, AttributeError):
        return True
    return True


def _lock_holder_alive(lock_path: str) -> bool:
    try:
        raw = Path(lock_path).read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return True
    first = raw.split()[0] if raw else ""
    try:
        pid = int(first)
    except ValueError:
        return True
    return _pid_alive(pid)


@contextmanager
def file_lock(target: str | os.PathLike[str], timeout: float = 2.0, stale: float = 30.0) -> Iterator[None]:
    """`<target>.lock`을 O_CREAT|O_EXCL로 잡는다. 오래된 락은 stale로 보고 제거.

    A lock is only stolen when it is older than ``stale`` *and* its recorded
    PID is gone. The old rule (mtime only, 10 s) could steal a lock from a hook
    still writing, losing the read/modify/write the lock exists to protect.

    Windows에서는 이미 다른 프로세스가 연 락 파일에 O_EXCL을 걸면 EEXIST가 아니라
    EACCES(PermissionError)가 온다. 한 스레드가 락을 지우는 중(delete pending)이면
    이름이 사라져 exists()는 False인데 생성은 다시 EACCES로 실패하기도 한다.
    그래서 두 경우 모두 timeout 안에서 재시도하고, 시간이 다 되면 원인을 구분해 알린다.
    """
    lock_path = str(target) + ".lock"
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    deadline = time.monotonic() + max(0.0, timeout)
    fd: int | None = None
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except OSError as exc:
            if not isinstance(exc, (FileExistsError, PermissionError)):
                raise StateError(f"상태 락 파일을 만들 수 없습니다: {lock_path} ({exc})") from exc
            try:
                age: float | None = time.time() - os.path.getmtime(lock_path)
            except OSError:
                age = None
            if age is not None and age > stale and not _lock_holder_alive(lock_path):
                try:
                    os.unlink(lock_path)
                except OSError:
                    # Windows: the holder may be mid-delete. Without this pause
                    # the loop would spin on the same stale file until the
                    # deadline instead of letting the deletion finish.
                    time.sleep(0.005)
                continue

            if time.monotonic() > deadline:
                if age is None and isinstance(exc, PermissionError):
                    raise StateError(f"상태 락 파일을 만들 수 없습니다: {lock_path} ({exc})") from exc
                raise StateError(f"상태 락을 잡지 못했습니다(다른 훅이 오래 실행 중?): {lock_path}") from exc
            time.sleep(0.005)
    try:
        if fd is not None:
            try:
                os.write(fd, f"{os.getpid()} {time.time():.3f}".encode("ascii"))
            except OSError:
                pass
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(lock_path)
        except OSError:
            pass


def _now() -> float:
    return time.time()


def empty_state(session_id: str | None, cwd: str = "") -> dict[str, Any]:
    now = _now()
    return {
        "version": 1,
        "session_id": session_id or DEFAULT_SESSION,
        "created_at": now,
        "updated_at": now,
        "cwd": cwd,
        "reads": {},
        "edits": [],
        "counters": {"allow": 0, "warn": 0, "deny": 0},
        "stop_blocks": 0,
    }


@dataclass
class ReadEntry:
    path: str
    at: float
    size: int | None = None
    mtime_ns: int | None = None
    tool: str = "Read"


class SessionState:
    """세션 하나의 상태. `path=None`이면 메모리 전용(테스트·시뮬레이터)."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        session_id: str | None = None,
        ttl: float = DEFAULT_TTL,
        cwd: str = "",
    ):
        self.path = str(path) if path is not None else None
        self.session_id = session_id
        self.ttl = ttl
        self.cwd = cwd
        self.data = self._read_raw() if self.path else empty_state(session_id, cwd)

    # -- 읽기/쓰기 -----------------------------------------------------
    def _read_raw(self) -> dict[str, Any]:
        p = Path(self.path)  # type: ignore[arg-type]
        try:
            raw = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            return empty_state(self.session_id, self.cwd)
        except OSError:
            return empty_state(self.session_id, self.cwd)
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._quarantine(p)
            return empty_state(self.session_id, self.cwd)
        if not isinstance(data, dict):
            self._quarantine(p)
            return empty_state(self.session_id, self.cwd)
        data.setdefault("reads", {})
        data.setdefault("edits", [])
        data.setdefault("counters", {"allow": 0, "warn": 0, "deny": 0})
        data.setdefault("stop_blocks", 0)
        if not isinstance(data.get("reads"), dict):
            data["reads"] = {}
        if not isinstance(data.get("edits"), list):
            data["edits"] = []
        if self.session_id:
            data["session_id"] = data.get("session_id") or self.session_id
        return data

    def _quarantine(self, p: Path) -> None:
        """손상 파일은 옆으로 치우고 빈 상태로 시작한다 — 상태 하나로 영구 차단되지 않게."""
        target = p.with_suffix(p.suffix + ".corrupt")
        if target.exists():
            target = p.with_suffix(p.suffix + f".corrupt.{int(time.time())}")
        try:
            os.replace(p, target)
        except OSError:
            try:
                p.unlink()
            except OSError:
                pass

    def _write_raw(self) -> None:
        if not self.path:
            return
        p = Path(self.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = _now()
        payload = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        fd, tmp = tempfile.mkstemp(prefix="." + p.name + ".", suffix=".tmp", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def mutate(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        """락 안에서 읽고-고치고-쓴다."""
        if not self.path:
            self.prune()
            result = fn(self.data)
            self.data["updated_at"] = _now()
            return result
        with file_lock(self.path):
            self.data = self._read_raw()
            self.prune()
            result = fn(self.data)
            self._write_raw()
            return result

    def save(self) -> None:
        if not self.path:
            return
        with file_lock(self.path):
            self._write_raw()

    # -- 기록 ---------------------------------------------------------
    def prune(self, ttl: float | None = None) -> int:
        """TTL 지난 읽기 기록과 상한 초과분을 정리. 제거한 개수 반환."""
        ttl = self.ttl if ttl is None else ttl
        reads: dict[str, dict[str, Any]] = self.data.get("reads", {})
        cutoff = _now() - ttl
        removed = 0
        for path in [k for k, v in reads.items() if not isinstance(v, dict) or v.get("at", 0) < cutoff]:
            reads.pop(path, None)
            removed += 1
        if len(reads) > MAX_READS:
            ordered = sorted(reads.items(), key=lambda kv: kv[1].get("at", 0))
            for path, _ in ordered[: len(reads) - MAX_READS]:
                reads.pop(path, None)
                removed += 1
        edits: list[dict[str, Any]] = self.data.get("edits", [])
        if len(edits) > MAX_EDITS:
            del edits[: len(edits) - MAX_EDITS]
        return removed

    def record_read(
        self,
        path: str,
        size: int | None = None,
        mtime_ns: int | None = None,
        tool: str = "Read",
    ) -> None:
        def op(data: dict[str, Any]) -> None:
            data.setdefault("reads", {})[path] = {
                "at": _now(),
                "size": size,
                "mtime_ns": mtime_ns,
                "tool": tool,
            }

        self.mutate(op)

    def read_entry(self, path: str) -> ReadEntry | None:
        entry = (self.data.get("reads") or {}).get(path)
        if not isinstance(entry, dict):
            return None
        return ReadEntry(
            path=path,
            at=float(entry.get("at", 0.0)),
            size=entry.get("size"),
            mtime_ns=entry.get("mtime_ns"),
            tool=str(entry.get("tool", "Read")),
        )

    def was_read(self, path: str, require_fresh: bool = False, ttl: float | None = None) -> bool:
        if not self.data.get("reads"):
            self.data = self._read_raw() if self.path else self.data
        entry = self.read_entry(path)
        if entry is None:
            return False
        ttl = self.ttl if ttl is None else ttl
        if entry.at < _now() - ttl:
            return False
        if require_fresh:
            try:
                st = os.stat(path)
            except OSError:
                return False
            if entry.size is not None and entry.size != st.st_size:
                return False
            if entry.mtime_ns is not None and entry.mtime_ns != st.st_mtime_ns:
                return False
        return True

    def record_edit(self, path: str, tool: str = "Edit") -> None:
        def op(data: dict[str, Any]) -> None:
            data.setdefault("edits", []).append({"path": path, "at": _now(), "tool": tool})

        self.mutate(op)

    def bump(self, action: str) -> None:
        def op(data: dict[str, Any]) -> None:
            counters = data.setdefault("counters", {})
            counters[action] = int(counters.get(action, 0)) + 1

        self.mutate(op)

    def bump_stop_block(self) -> int:
        def op(data: dict[str, Any]) -> int:
            data["stop_blocks"] = int(data.get("stop_blocks", 0)) + 1
            return data["stop_blocks"]

        return int(self.mutate(op))

    def reset(self) -> None:
        def op(data: dict[str, Any]) -> None:
            data.clear()
            data.update(empty_state(self.session_id, self.cwd))

        self.mutate(op)

    def snapshot(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.data))


def read_tracking_hook_state(state_dir: str, session_id: str | None, ttl: float = DEFAULT_TTL) -> SessionState:
    """`read-track`이 쓸 상태 객체."""
    return SessionState(state_file(state_dir, session_id), session_id=session_id, ttl=ttl)
