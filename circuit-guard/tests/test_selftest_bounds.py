"""selftest 시나리오는 반드시 끝나야 한다 — 교착이 CI를 30분 잡아먹지 않게."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest

from circuit_guard.selftest import SCENARIO_TIMEOUT_S, _thread_stacks, run_selftest


class SelftestBoundsTests(unittest.TestCase):
    def test_every_scenario_passes_and_leaves_no_thread(self):
        import threading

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

    def test_blocked_scenario_fails_fast_instead_of_hanging(self):
        """A scenario that never returns must end the command with 8, not hang."""
        script = textwrap.dedent(
            """
            import sys, threading
            from circuit_guard import selftest as st

            st.SCENARIO_TIMEOUT_S = 0.5

            def stuck():
                threading.Event().wait()      # 영원히 잠든다(교착 흉내)

            st.SCENARIOS = [("S99", "stuck", stuck)]

            from circuit_guard.cli import main
            sys.exit(main(["selftest"]))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            # Windows 러너의 기본 로케일은 cp1252라 한국어 UTF-8 출력이
            # _readerthread에서 UnicodeDecodeError로 끊긴다(그러면 stdout=None).
            encoding="utf-8",
            errors="replace",
            env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
        )
        self.assertEqual(proc.returncode, 8, proc.stderr)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        self.assertIn("S99", stdout)
        self.assertIn("교착", stdout)
        # 진행 로그는 stderr로 가고, 덤프에 잠든 스레드가 보여야 한다.
        self.assertIn("S99", stderr)
        self.assertIn("남은 스레드 덤프", stderr)

    def test_thread_stacks_names_live_threads(self):
        import threading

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
