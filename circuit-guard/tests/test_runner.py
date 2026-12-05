"""T76~T83 — 실행기(soft 타임아웃·자식 프로세스 킬·캡처)."""

from __future__ import annotations

import os
import sys
import time
import unittest

from tests.helpers import TempDirMixin, real_guard

from circuit_guard.clock import RealClock
from circuit_guard.outcome import Outcome
from circuit_guard.policy import BreakerPolicy
from circuit_guard.runner import ProcessRunner


class SoftTimeoutTests(unittest.TestCase):
    def test_t76_soft_timeout_keeps_task_running(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.05, max_elapsed=0.5,
                                         slow_after=0.01))
        result = guard.invoke(time.sleep, 0.12, name="s")
        self.assertIs(result.outcome, Outcome.TIMEOUT)
        self.assertEqual(result.attempts, 1)
        time.sleep(0.2)   # 작업이 늦게 끝난다
        codes = {e.code for e in guard.events("s", 20)}
        self.assertIn("CG-W004", codes)
        row = guard.status("s")[0].row
        self.assertEqual(row.total_calls, 1)   # 기록은 정확히 1회
        guard.close(wait=False)

    def test_t77_task_exception_preserved(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9))
        error = ValueError("original")

        def boom() -> None:
            raise error

        result = guard.invoke(boom, name="s")
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertIs(result.error, error)
        guard.close(wait=False)

    def test_t78_stuck_worker_rejects_new_calls(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=0.05, max_elapsed=0.3,
                                         slow_after=0.01))
        guard.config = type(guard.config)(breakers={"s": guard.config.policy_for("s")})
        from circuit_guard.policy import BulkheadPolicy
        guard.config = type(guard.config)(breakers={"s": guard.config.policy_for("s")},
                                          bulkheads={"s": BulkheadPolicy(limit=1, queue=0,
                                                                         queue_wait=0.0)})
        first = guard.invoke(time.sleep, 0.4, name="s")
        self.assertIs(first.outcome, Outcome.TIMEOUT)
        pool = guard._pools["s"]
        pool.grace = 0.0
        time.sleep(0.1)
        self.assertGreaterEqual(pool.stuck(), 1)
        second = guard.invoke(lambda: 1, name="s")
        self.assertIs(second.outcome, Outcome.REJECTED_BULKHEAD)
        self.assertEqual(second.reason, "bulkhead_full")
        guard.close(wait=False)


def _is_alive_sleep(pid: int) -> bool:
    """샌드박스는 호스트 PID 네임스페이스를 보여 준다 — cmdline으로 확인한다."""
    path = f"/proc/{pid}/cmdline"
    if os.path.exists("/proc"):
        try:
            with open(path, "rb") as handle:
                return b"sleep" in handle.read()
        except FileNotFoundError:
            return False
        except OSError:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ProcessRunnerTests(TempDirMixin, unittest.TestCase):
    def test_t79_posix_grandchild_killed(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX 전용")
        pidfile = os.path.join(self.tmpdir, "child.pid")
        script = f"sleep 5 & echo $! > {pidfile}; wait"
        runner = ProcessRunner(RealClock())
        started = time.monotonic()
        result = runner.run(["sh", "-c", script], timeout=0.5, grace=0.3)
        elapsed = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertLess(elapsed, 3.0)
        time.sleep(0.2)
        with open(pidfile, encoding="utf-8") as handle:
            grandchild = int(handle.read().strip())
        self.assertFalse(_is_alive_sleep(grandchild), "손자 프로세스가 살아 있다")

    def test_t80_windows_tree_kill(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows 전용: taskkill /T는 POSIX에 없다")
        runner = ProcessRunner(RealClock())
        result = runner.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3)
        self.assertTrue(result.timed_out)

    def test_t81_child_exit_3_is_failure(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=2.0, max_elapsed=3.0,
                                         slow_after=0.5))
        result = guard.run_process("s", [sys.executable, "-c", "raise SystemExit(3)"])
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertEqual(result.child.exit_code, 3)
        self.assertEqual(result.exit_code, 2)
        self.assertIn("CG-E305", result.reason or "")
        guard.close(wait=False)

    def test_t82_missing_executable(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=1.0, max_elapsed=2.0,
                                         slow_after=0.5))
        result = guard.run_process("s", ["definitely-not-a-real-binary-xyz"])
        self.assertIs(result.outcome, Outcome.FAILURE)
        self.assertIn("CG-E307", result.reason or "")
        self.assertEqual(result.exit_code, 2)
        guard.close(wait=False)

    def test_t83_capture_truncates(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=5.0, max_elapsed=8.0,
                                         slow_after=2.0))
        code = "import sys; sys.stdout.write('x' * 100000)"
        result = guard.run_process("s", [sys.executable, "-c", code], capture=True,
                                   capture_limit=65536)
        self.assertTrue(result.child.truncated)
        self.assertLessEqual(len(result.child.stdout), 65536 + 64)
        guard.close(wait=False)

    def test_t113_two_megabyte_output_no_deadlock(self) -> None:
        guard = real_guard(BreakerPolicy(minimum_calls=10 ** 9, timeout=10.0, max_elapsed=12.0,
                                         slow_after=5.0))
        code = "import sys; sys.stdout.write('y' * (2 * 1024 * 1024))"
        started = time.monotonic()
        result = guard.run_process("s", [sys.executable, "-c", code], capture=True,
                                   capture_limit=65536)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10.0)
        self.assertIs(result.outcome, Outcome.SUCCESS)
        self.assertTrue(result.child.truncated)
        guard.close(wait=False)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
