"""state.py 테스트 — 읽기 원장, TTL, 락 경합, 손상 복구."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent_hooks.errors import StateError
from agent_hooks.state import (
    MAX_READS,
    SessionState,
    empty_state,
    file_lock,
    state_file,
)


def _process_exists(pid: int) -> bool:
    """Independent liveness probe (does not use state._pid_alive).

    On Windows ``os.kill(pid, 0)`` would terminate the process, so the Win32
    API is used there instead.
    """
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows 전용
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _dead_pid() -> int | None:
    """A PID that is certainly not running right now.

    The test used to hard-code 999, but hosted runners really do run a process
    with PID 999 (systemd guests on ubuntu-latest), so the lock looked live and
    was never stolen. A child that has just exited gives a PID that is free on
    both Linux and Windows; the scan is a fallback for an unlucky PID reuse.
    """
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    candidates = [proc.pid]
    candidates.extend(range(4_190_000, 4_180_000, -1))
    for pid in candidates:
        if pid != os.getpid() and not _process_exists(pid):
            return pid
    return None


class StateFileCase(unittest.TestCase):
    def test_session_key_sanitized(self):
        path = state_file("/s", "abc/../def:1")
        self.assertTrue(path.endswith(".json"))
        name = os.path.basename(path)
        self.assertNotIn("/", name)
        self.assertNotIn(":", name)

    def test_missing_session_default(self):
        self.assertEqual(os.path.basename(state_file("/s", None)), "default.json")

    def test_long_session_truncated(self):
        path = state_file("/s", "x" * 300)
        self.assertLessEqual(len(os.path.basename(path)), 101)


class MemoryStateCase(unittest.TestCase):
    def test_record_and_check(self):
        st = SessionState()
        self.assertFalse(st.was_read("/p/a.py"))
        st.record_read("/p/a.py", size=10, mtime_ns=1)
        self.assertTrue(st.was_read("/p/a.py"))

    def test_ttl_expiry(self):
        st = SessionState(ttl=10)
        st.record_read("/p/a.py")
        st.data["reads"]["/p/a.py"]["at"] = time.time() - 11
        self.assertFalse(st.was_read("/p/a.py"))
        self.assertTrue(st.was_read("/p/a.py", ttl=1000))

    def test_require_fresh_size_change(self):
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as fh:
            fh.write("one")
            name = fh.name
        self.addCleanup(lambda: os.unlink(name))
        st = SessionState()
        os.stat(name)
        stat = os.stat(name)
        st.record_read(name, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
        self.assertTrue(st.was_read(name, require_fresh=True))
        Path(name).write_text("one two three", encoding="utf-8")
        os.utime(name, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertFalse(st.was_read(name, require_fresh=True))

    def test_require_fresh_missing_file(self):
        st = SessionState()
        st.record_read("/p/gone.py", size=1, mtime_ns=1)
        self.assertFalse(st.was_read("/p/gone.py", require_fresh=True))

    def test_edit_and_counters(self):
        st = SessionState()
        st.record_edit("/p/a.py", "Write")
        st.bump("allow")
        st.bump("allow")
        st.bump("deny")
        self.assertEqual(len(st.data["edits"]), 1)
        self.assertEqual(st.data["counters"], {"allow": 2, "warn": 0, "deny": 1})

    def test_stop_block_counter(self):
        st = SessionState()
        self.assertEqual(st.bump_stop_block(), 1)
        self.assertEqual(st.bump_stop_block(), 2)

    def test_prune_caps_reads(self):
        st = SessionState()
        now = time.time()
        st.data["reads"] = {f"/p/{i}.py": {"at": now, "size": 1, "mtime_ns": 1} for i in range(MAX_READS + 5)}
        st.prune()
        self.assertEqual(len(st.data["reads"]), MAX_READS)

    def test_prune_keeps_newest(self):
        st = SessionState()
        now = time.time()
        st.data["reads"] = {f"/p/{i}.py": {"at": now - 1000 + i, "size": 1} for i in range(MAX_READS + 3)}
        st.prune()
        self.assertNotIn("/p/0.py", st.data["reads"])
        self.assertIn(f"/p/{MAX_READS + 2}.py", st.data["reads"])

    def test_reset(self):
        st = SessionState()
        st.record_read("/p/a.py")
        st.bump("deny")
        st.reset()
        self.assertEqual(st.data["reads"], {})
        self.assertEqual(st.data["counters"]["deny"], 0)

    def test_snapshot_is_copy(self):
        st = SessionState()
        snap = st.snapshot()
        snap["reads"]["/x"] = {}
        self.assertEqual(st.data["reads"], {})


class DiskStateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "sess.json")

    def test_persist_and_reload(self):
        st = SessionState(self.path, session_id="s1")
        st.record_read("/p/a.py", size=3, mtime_ns=4)
        again = SessionState(self.path, session_id="s1")
        self.assertTrue(again.was_read("/p/a.py"))

    def test_session_files_isolated(self):
        p1 = state_file(self.tmp.name, "s1")
        p2 = state_file(self.tmp.name, "s2")
        SessionState(p1, session_id="s1").record_read("/p/a.py")
        other = SessionState(p2, session_id="s2")
        self.assertFalse(other.was_read("/p/a.py"))
        self.assertTrue(SessionState(p1, session_id="s1").was_read("/p/a.py"))

    def test_corrupt_file_quarantined(self):
        Path(self.path).write_text("{oops", encoding="utf-8")
        st = SessionState(self.path, session_id="s1")
        self.assertEqual(st.data["reads"], {})
        self.assertTrue(os.path.exists(self.path + ".corrupt"))
        st.record_read("/p/a.py")
        self.assertTrue(os.path.exists(self.path))

    def test_non_dict_quarantined(self):
        Path(self.path).write_text("[]", encoding="utf-8")
        st = SessionState(self.path, session_id="s1")
        self.assertEqual(st.data["reads"], {})

    def test_ttl_pruned_on_mutate(self):
        Path(self.path).write_text(
            json.dumps({"reads": {"/old": {"at": 0}}, "edits": []}), encoding="utf-8"
        )
        st = SessionState(self.path, session_id="s1", ttl=10)
        st.record_read("/new")
        self.assertNotIn("/old", st.data["reads"])
        self.assertIn("/new", st.data["reads"])

    def test_concurrent_record_read(self):
        st0 = SessionState(self.path, session_id="s1")
        st0.save()
        errors: list[BaseException] = []

        def worker(idx: int):
            try:
                st = SessionState(self.path, session_id="s1")
                for j in range(25):
                    st.record_read(f"/p/{idx}-{j}.py")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        data = json.loads(Path(self.path).read_text(encoding="utf-8"))
        self.assertEqual(len(data["reads"]), 200)

    def test_lock_file_released(self):
        with file_lock(self.path):
            self.assertTrue(os.path.exists(self.path + ".lock"))
        self.assertFalse(os.path.exists(self.path + ".lock"))

    def test_stale_lock_removed(self):
        lock = self.path + ".lock"
        pid = _dead_pid()
        if pid is None:
            self.skipTest("죽은 PID를 확보하지 못했습니다")
        Path(lock).write_text(str(pid), encoding="utf-8")
        old = time.time() - 60
        os.utime(lock, (old, old))
        with file_lock(self.path, timeout=1.0, stale=5.0):
            pass
        self.assertFalse(os.path.exists(lock))

    def test_live_lock_is_not_stolen(self):
        """오래돼도 홀더가 살아 있으면 락을 빼앗지 않는다(경계 반대편)."""
        lock = self.path + ".lock"
        Path(lock).write_text(str(os.getpid()), encoding="utf-8")
        old = time.time() - 600
        os.utime(lock, (old, old))
        with self.assertRaises(StateError):
            with file_lock(self.path, timeout=0.2, stale=5.0):
                pass
        self.assertTrue(os.path.exists(lock))

    def test_no_lock_left_on_exception(self):
        with self.assertRaises(RuntimeError):
            with file_lock(self.path):
                raise RuntimeError("boom")
        self.assertFalse(os.path.exists(self.path + ".lock"))

    def test_empty_state_shape(self):
        data = empty_state("x", "/p")
        for key in ("version", "session_id", "created_at", "reads", "edits", "counters"):
            self.assertIn(key, data)


if __name__ == "__main__":
    unittest.main()
