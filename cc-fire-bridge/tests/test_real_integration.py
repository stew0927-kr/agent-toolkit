"""실제 이웃 도구(budgetctl·run-journal)와의 연동 실측 테스트.

`tests/`의 가짜 래퍼는 계약(exit code·JSON 필드)만 재현한다. 이 파일은 같은
모노레포의 **실제 CLI**를 붙여 `gate→settle/void`와 `start→step→intent→complete`가
한 번에 맞물리는지 확인한다. 이웃 도구가 없는 단독 체크아웃에서는 건너뛴다.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support

PKG_PARENT = Path(__file__).resolve().parent.parent
MONOREPO = PKG_PARENT.parent


def _tool(name: str, entry: str) -> Path | None:
    base = MONOREPO / name / "bin" / entry
    if os.name == "nt":
        cmd = base.with_name(entry + ".cmd")
        return cmd if cmd.is_file() else None
    return base if base.is_file() else None


BUDGETCTL = _tool("budgetctl", "budgetctl")
RUN_JOURNAL = _tool("run-journal", "run-journal")
HAVE_TOOLS = BUDGETCTL is not None and RUN_JOURNAL is not None and os.name != "nt"


def _run(argv, *, env=None):
    full = dict(os.environ)
    full.update(env or {})
    return subprocess.run([str(a) for a in argv], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=full, timeout=120)


def _json_of(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    return {}


@unittest.skipUnless(HAVE_TOOLS, "실제 budgetctl·run-journal이 있는 모노레포에서만 실행")
class RealIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.repo = support.make_root(cls.tmp, name="repo")
        (cls.repo / "notes.txt").write_text("hello\n", encoding="utf-8")
        cls.budget_db = cls.tmp / "budget.db"
        cls.journal_db = cls.tmp / "journal.db"
        assert _run([BUDGETCTL, "--db", cls.budget_db, "init"]).returncode == 0
        assert _run([RUN_JOURNAL, "--db", cls.journal_db, "init"]).returncode == 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def make_env(self, name: str, **overrides):
        fake = support.fake_claude(self.tmp, name=f"claude-{name}.py")
        budget_db = self.tmp / f"budget-{name}.db"
        journal_db = self.tmp / f"journal-{name}.db"
        if overrides.pop("fresh_budget", True):
            self.assertEqual(_run([BUDGETCTL, "--db", budget_db, "init"]).returncode, 0)
        if overrides.pop("fresh_journal", True):
            self.assertEqual(_run([RUN_JOURNAL, "--db", journal_db, "init"]).returncode, 0)
        values = {
            "budget.enabled": True,
            "budget.budgetctl": str(BUDGETCTL),
            "budget.db": str(budget_db),
            "budget.model": "free-local",
            "journal.enabled": True,
            "journal.command": str(RUN_JOURNAL),
            "journal.db": str(journal_db),
            "journal.required": True,
        }
        values.update(overrides)
        return support.make_env(self.tmp, name, claude_script=fake, **values)

    def test_ri01_budget_and_journal_full_cycle(self):
        """gate → start → step → intent → (실행) → settle → complete가 실도구로 맞물린다."""
        repo, cfg, config = self.make_env("ri01")
        task = support.make_task(self.tmp / "ri01.json", task_id="RI-001",
                                 acceptance_criteria=[
                                     {"id": "AC1", "text": "DONE",
                                      "check": {"kind": "result_contains",
                                                "value": "DONE"}},
                                     {"id": "AC2", "text": "notes.txt 변경",
                                      "check": {"kind": "file_changed",
                                                "path": "notes.txt"}}])
        init = support.run_cli(["--config", str(cfg), "init", "--json"])
        self.assertEqual(init.code, 0, init.err)

        result = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                  "--json"])
        self.assertEqual(result.code, 0, result.out + result.err)
        payload = result.payload()
        self.assertEqual(payload["status"], "collected", payload)
        attempt = payload["attempt"]
        reservation = attempt["budget"]["reservation_id"]
        self.assertTrue(reservation and reservation.startswith("res_"), reservation)
        self.assertTrue(attempt["budget"]["settled"], attempt["budget"])

        # budgetctl: 예약이 정산으로 끝났다(살아 있는 예약 0)
        budget_status = _json_of(_run([BUDGETCTL, "--db", config.budget.db,
                                       "--json", "status"]).stdout)
        reservations = budget_status.get("reservations") or {}
        self.assertEqual(int(reservations.get("settled", 0)), 1, budget_status)

        # run-journal: run이 완료로 닫혔다
        runs = _json_of(_run([RUN_JOURNAL, "--db", config.journal.db,
                              "--json", "inspect"]).stdout).get("runs") or []
        self.assertEqual(len(runs), 1, runs)
        self.assertEqual(runs[0]["state"], "COMPLETED", runs)
        self.assertEqual(runs[0]["done"], 1, runs)

    def test_ri02_budget_denial_maps_to_gate(self):
        """실제 budgetctl의 한도 거절(BC-D003)이 브리지 게이트 거절 exit 2로 매핑된다."""
        repo, cfg, config = self.make_env("ri02")
        limit = _run([BUDGETCTL, "--db", config.budget.db, "limit",
                      "--scope", "global", "--max-usd", "0.01"])
        self.assertEqual(limit.returncode, 0, limit.stderr)
        task = support.make_task(self.tmp / "ri02.json", task_id="RI-002")
        support.run_cli(["--config", str(cfg), "init", "--json"])
        result = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                  "--json"])
        self.assertEqual(result.code, 2, result.out + result.err)
        self.assertIn(result.error_code(), ("CFB-G002", "CFB-G003"),
                      result.error_code())
        self.assertEqual(result.payload().get("status"), "blocked")

    def test_ri03_void_on_spawn_failure(self):
        """실행기를 찾지 못하면 실제 budgetctl 예약을 void로 되돌린다."""
        repo, cfg, config = self.make_env(
            "ri03", **{"executor.local.command": str(self.tmp / "no-such-executor"),
                       "journal.enabled": False, "journal.required": False})
        task = support.make_task(self.tmp / "ri03.json", task_id="RI-003")
        support.run_cli(["--config", str(cfg), "init", "--json"])
        result = support.run_cli(["--config", str(cfg), "fire", "--task", str(task),
                                  "--json"])
        self.assertEqual(result.code, 1, result.out + result.err)
        self.assertEqual(result.payload()["status"], "failed")
        budget_status = _json_of(_run([BUDGETCTL, "--db", config.budget.db,
                                       "--json", "status"]).stdout)
        reservations = budget_status.get("reservations") or {}
        self.assertEqual(int(reservations.get("settled", 0)), 0, budget_status)
        self.assertEqual(int(reservations.get("void", 0)), 1, budget_status)


if __name__ == "__main__":
    unittest.main()
