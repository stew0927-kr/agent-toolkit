"""T-AH01~T-AH12 — 2026-12-14 적대적 감독(2차) 회귀.

각 테스트는 그 감독에서 **실제로 재현된 결함 하나**에 대응한다.
`docs/PLAN.md` 부록 H(감독 결과)의 표와 같은 번호를 쓴다.
"""

from __future__ import annotations

import io
import os
import stat
import sys
import unittest
from pathlib import Path

import support
from support import LedgerTest

from quota_pool_guard import cli as cli_module
from quota_pool_guard import jsonio
from quota_pool_guard.checklist import build_release, journal_lines
from quota_pool_guard.config import RoutineBinding
from quota_pool_guard.errors import InputError
from quota_pool_guard.ingest import seal
from quota_pool_guard.models import Hold, Pool


class NeighborCommandTest(LedgerTest):
    """이웃 도구 명령 줄은 그 도구의 실제 argparse와 맞아야 한다."""

    def _hold(self) -> Hold:
        return Hold("b" * 32, "duet-routine", "manual", self.now, self.now + 3600,
                    "감독 회귀 동결 사유", "local-user", None, {})

    # T-AH01
    def test_ah01_circuit_guard_reset_has_no_reason(self) -> None:
        """circuit-guard `reset`는 `--reason`을 받지 않는다(실측: unrecognized arguments, exit 1)."""
        hold = self._hold()
        effects = build_release(
            hold, (RoutineBinding("wr", "duet-routine", "duet"),),
            circuit_db="cg.db", disable_breaker="claude-api",
        )
        commands = [effect.command for effect in effects if effect.target_tool == "circuit-guard"]
        self.assertEqual(commands, ["circuit-guard --db cg.db reset claude-api"])
        for command in commands:
            self.assertNotIn("--reason", command)

    # T-AH02
    def test_ah02_journal_starts_run_first(self) -> None:
        """`run-journal step`은 `start`가 만든 run에서만 동작한다(없으면 exit 5 NOT_FOUND)."""
        hold = self._hold()
        lines = journal_lines(hold)
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("run-journal start "))
        self.assertIn(f"--run freeze-{hold.hold_id}", lines[0])
        self.assertIn("--steps freeze:duet-routine", lines[0])
        self.assertIn("run-journal step ", lines[1])
        self.assertIn("--step freeze:duet-routine", lines[1])
        self.assertIn("run-journal intent ", lines[2])
        self.assertIn("run-journal complete ", lines[3])
        # start의 steps 이름과 step의 step 이름이 같아야 start한 run에서 step이 성립한다.
        self.assertIn("--steps freeze:duet-routine", lines[0])
        self.assertNotIn("--steps", lines[1])

    # T-AH03
    def test_ah03_headless_hint_uses_program_name(self) -> None:
        """체크리스트가 인쇄하는 프로그램 이름은 실제 실행 파일 이름이어야 한다."""
        hold = self._hold()
        from quota_pool_guard import checklist as checklist_module

        effects = checklist_module.build(
            hold, (RoutineBinding("nightly", "duet-routine", "cc-headless"),)
        )
        self.assertEqual(len(effects), 1)
        command = effects[0].command
        self.assertTrue(command.startswith("quota-pool-guard check --pool cc-headless"))
        self.assertNotIn(" qpg check", command)


class SealTest(LedgerTest):
    # T-AH04
    def test_ah04_fifo_is_rejected(self) -> None:
        """FIFO를 입력으로 받으면 읽기가 영원히 블록된다 — 정규 파일만 허용한다."""
        if not hasattr(os, "mkfifo") or sys.platform.startswith("win"):
            self.skipTest("FIFO를 만들 수 없는 환경")
        fifo = self.tmp / "audit.fifo"
        os.mkfifo(fifo)
        with self.assertRaises(InputError) as caught:
            seal(fifo)
        self.assertEqual(caught.exception.code, "QPG-E309")

    # T-AH05
    def test_ah05_device_behind_fifo_check(self) -> None:
        """`/dev/null` 같은 문자 장치도 정규 파일이 아니다."""
        target = Path("/dev/null")
        if not target.exists() or stat.S_ISREG(target.stat().st_mode):
            self.skipTest("문자 장치가 없는 환경")
        with self.assertRaises(InputError) as caught:
            seal(target)
        self.assertEqual(caught.exception.code, "QPG-E309")

    # T-AH06
    def test_ah06_overlong_path_is_usage_error(self) -> None:
        """길이 상한(QPG-E323)은 파일시스템 호출 전에 걸린다(E703 내부 오류 금지)."""
        with self.assertRaises(InputError) as caught:
            seal(self.tmp / ("a" * 1040))
        self.assertEqual(caught.exception.code, "QPG-E323")

    # T-AH07
    def test_ah07_regular_file_still_sealed(self) -> None:
        target = self.tmp / "audit.jsonl"
        target.write_text("{}\n", encoding="utf-8", newline="\n")
        self.assertEqual(seal(target), Path(os.path.realpath(target)))


class OutputHygieneTest(LedgerTest):
    # T-AH08
    def test_ah08_write_line_sanitizes(self) -> None:
        """§12.3 — 모든 출력 줄은 `sanitize` 1회를 지난다(터미널 주입 T6)."""
        buffer = io.StringIO()
        jsonio.write_line("a\x1b[2Jb\x07c", buffer)
        self.assertEqual(buffer.getvalue(), "abc\n")
        buffer = io.StringIO()
        jsonio.write_line("a\x1b]52;c;ZXZpbA==\x07b", buffer)
        self.assertEqual(buffer.getvalue(), "ab\n")

    # T-AH09
    def test_ah09_error_detail_redacted(self) -> None:
        """§11 — 오류 `detail`은 리다크션·제어문자 정리 후 값이다."""
        secret = "sk-SECRET123"
        code, out, err = support.cli(
            "--json", "init", "--config", str(self.tmp / f"api_key={secret}" / "qpg.json"),
            cwd=self.tmp,
        )
        self.assertEqual(code, 1)
        self.assertNotIn(secret, out)
        self.assertIn("api_key=***", out)
        payload = support.envelope(out)["error"]
        self.assertNotIn(secret, str(payload))

    # T-AH10
    def test_ah10_human_error_sanitized(self) -> None:
        code, out, err = support.cli(
            "init", "--config", str(self.tmp / "bad\x1b[2Jname.json"), cwd=self.tmp
        )
        self.assertEqual(code, 1)
        self.assertNotIn("\x1b", err)
        self.assertNotIn("\x1b", out)

    # T-AH11
    def test_ah11_out_file_sanitized(self) -> None:
        target = self.tmp / "out.md"
        cli_module._write_out(target, "ok\x1b[2J\x07\n")
        data = target.read_bytes()
        self.assertNotIn(b"\x1b", data)
        self.assertEqual(data, b"ok\n")


class ReportHoldWarningTest(LedgerTest):
    # T-AH12
    def test_ah12_expired_hold_warns(self) -> None:
        """만료됐지만 해제 기록이 없는 홀드는 report에서 QPG-W010으로 남는다."""
        ledger = self.open_ledger()
        self.snapshot(ledger, weekly=800_000)
        ledger.freeze(pool=Pool.DUET_ROUTINE, reason="만료 경고 확인 사유", minutes=1,
                      now=self.now)
        report = ledger.report(now=self.now + 600)
        self.assertEqual(report.holds, ())
        self.assertIn("QPG-W010", report.warnings)


if __name__ == "__main__":
    unittest.main()
