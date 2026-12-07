"""풀 등록 락 재진입 교착 회귀 — windows-latest selftest가 30분 걸린 원인."""

from __future__ import annotations

import subprocess
import sys
import threading
import unittest

from circuit_guard import bulkhead
from circuit_guard.selftest import SCENARIO_TIMEOUT_S, _thread_stacks, run_selftest


class PoolRegistryLockTests(unittest.TestCase):
    def test_registry_lock_is_reentrant(self):
        """`_OPEN_POOLS.add(pool)`은 같은 스레드에서 finalize → close()를 부른다.

        그 finalizer는 `pool.close()`로 이 락을 다시 잡으므로, 일반 Lock이면
        한 스레드가 자기 자신을 막아 영원히 멈춘다(실측: circuit-guard selftest
        S13, windows-latest, 30분 타임아웃).
        """
        self.assertIsInstance(bulkhead._OPEN_POOLS_LOCK, type(threading.RLock()))

    def test_close_from_inside_the_registry_lock_does_not_block(self):
        """락을 쥔 채 close()를 불러도 끝나야 한다(재진입).

        회귀하면 자식 프로세스가 멈추므로, 서브프로세스 + 타임아웃으로 돌려
        이 테스트가 다시 30분짜리 교착이 되지 않게 한다.
        """
        script = (
            "import sys\n"
            "from circuit_guard import bulkhead\n"
            "from circuit_guard.clock import ManualClock\n"
            "pool = bulkhead.BoundedWorkerPool('s', 1, 0, ManualClock())\n"
            "with bulkhead._OPEN_POOLS_LOCK:\n"
            "    pool.close(wait=True, timeout=0.1)\n"
            "print('closed', file=sys.stderr)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("closed", proc.stderr or "")


class SelftestBoundsTests(unittest.TestCase):
    def test_every_scenario_passes_and_leaves_no_thread(self):
        before = {t.ident for t in threading.enumerate()}
        report = run_selftest()
        after = {t.ident for t in threading.enumerate()}
        self.assertEqual(report["failed"], 0, [s for s in report["scenarios"] if not s["ok"]])
        self.assertNotIn("stuck_at", report)
        # 시나리오가 만든 스레드는 그 시나리오가 닫는다 — 40개를 돌려도 쌓이지 않는다.
        self.assertEqual(after - before, set())

    def test_default_timeout_is_bounded(self):
        self.assertGreater(SCENARIO_TIMEOUT_S, 0)
        self.assertLessEqual(SCENARIO_TIMEOUT_S, 300)

    def test_selftest_command_completes(self):
        """명령으로 돌린 selftest도 끝나야 한다(행은 120초 안에)."""
        proc = subprocess.run(
            [sys.executable, "-m", "circuit_guard", "selftest"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, (proc.stdout or "")[-2000:] + (proc.stderr or "")[-2000:])
        self.assertIn("40/40", proc.stdout or "")

    def test_blocked_scenario_fails_fast_instead_of_hanging(self):
        """A scenario that never returns must end the command with 8, not hang."""
        script = (
            "import sys, threading\n"
            "from circuit_guard import selftest as st\n"
            "st.SCENARIO_TIMEOUT_S = 0.5\n"
            "def stuck():\n"
            "    threading.Event().wait()\n"
            "st.SCENARIOS = [('S99', 'stuck', stuck)]\n"
            "from circuit_guard.cli import main\n"
            "sys.exit(main(['selftest']))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            # Windows 러너의 기본 로케일은 cp1252라 한국어 UTF-8 출력이
            # _readerthread에서 UnicodeDecodeError로 끊긴다(그러면 stdout=None).
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 8, proc.stderr)
        stderr = proc.stderr or ""
        # 진행 로그는 stderr로 가고, 걸린 시나리오와 잠든 스레드 스택이 보여야 한다.
        self.assertIn("S99", stderr)
        self.assertIn("끝나지 않았습니다", stderr)
        self.assertIn("남은 스레드 덤프", stderr)

    def test_thread_stacks_names_live_threads(self):
        event = threading.Event()
        thread = threading.Thread(target=event.wait, name="cg-test-sleeper", daemon=True)
        thread.start()
        try:
            dump = _thread_stacks()
        finally:
            event.set()
            thread.join(timeout=5)
        self.assertIn("cg-test-sleeper", dump)


if __name__ == "__main__":
    unittest.main()
