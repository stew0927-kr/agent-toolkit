"""CLI contract, doctor injections, status alerts, stdlib-only, coverage."""

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from guarded_step.config import StatusCfg
from guarded_step.contract import CtxPaths, write_verdict
from guarded_step.status_alerts import compute_alerts

PKG = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
PY = [sys.executable, "-m", "guarded_step"]


def run_cli(*args, env=None, cwd=None):
    base = dict(os.environ, PYTHONPATH=str(PKG), PYTHONUTF8="1")
    if env:
        base.update(env)
    return subprocess.run([*PY, * args], capture_output=True, text=True,
                          env=base, cwd=cwd or str(PKG))


class CliContract(unittest.TestCase):
    def test_version(self):
        result = run_cli("--version")
        self.assertEqual(result.returncode, 0)
        self.assertIn("guarded-step", result.stdout)

    def test_missing_command_is_usage_error(self):
        result = run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn("error [GS-", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_argparse_error_is_wrapped(self):
        result = run_cli("run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("error [GS-U001]", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_json_error_shape(self):
        result = run_cli("--json", "run")
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["exit"], 1)
        self.assertTrue(payload["error"]["code"].startswith("GS-"))

    def test_bad_tool_option(self):
        result = run_cli("--tool", "nope", "status")
        self.assertEqual(result.returncode, 1)
        self.assertIn("GS-U002", result.stderr)


class ToolResolution(unittest.TestCase):
    def test_e16_explicit_tool_path_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "c.json"
            cfg.write_text(json.dumps({"version": 1, "steps": {}}))
            result = run_cli("--config", str(cfg), "--tool",
                             f"circuit-guard={tmp}/missing", "doctor")
            self.assertEqual(result.returncode, 1)
            self.assertIn("GS-U020", result.stdout + result.stderr)

    def test_e16_tool_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "c.json"
            cfg.write_text(json.dumps({"version": 1, "steps": {}}))
            env = {"GS_NO_SIBLING": "1", "PATH": "", "GS_TOOL_RUN_JOURNAL": "",
                   "GS_TOOL_BUDGETCTL": "", "GS_TOOL_CIRCUIT_GUARD": ""}
            result = run_cli("--config", str(cfg), "--json", "doctor", env=env)
            self.assertEqual(result.returncode, 20)
            payload = json.loads(result.stdout)
            fails = {c["id"] for c in payload["checks"] if c["status"] == "FAIL"}
            self.assertTrue({"D03", "D04", "D05"} <= fails)


class DoctorInjections(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_d12_onedrive_warn(self):
        home = self.dir / "OneDrive" / "guarded-step"
        result = run_cli("--home", str(home), "--json", "doctor",
                         env={"GS_NO_SIBLING": "0"})
        payload = json.loads(result.stdout)
        checks = {c["id"]: c for c in payload["checks"]}
        self.assertEqual(checks["D12"]["status"], "WARN")
        self.assertEqual(result.returncode, 10)

    def test_d13_same_db_file(self):
        home = self.dir / "home"
        home.mkdir()
        (home / "journal.db").write_bytes(b"x")
        os.link(home / "journal.db", home / "budget.db")
        result = run_cli("--home", str(home), "--json", "doctor")
        payload = json.loads(result.stdout)
        checks = {c["id"]: c for c in payload["checks"]}
        self.assertEqual(checks["D13"]["status"], "FAIL")
        self.assertEqual(result.returncode, 20)

    def test_d09_foreign_budget_db(self):
        home = self.dir / "home"
        home.mkdir()
        env = dict(os.environ, PYTHONPATH=str(PKG.parent / "run-journal"))
        foreign = subprocess.run(
            [sys.executable, "-m", "run_journal", "--db", str(home / "budget.db"),
             "init"], capture_output=True, text=True, env=env)
        self.assertEqual(foreign.returncode, 0, foreign.stderr)
        cfg = self.dir / "c.json"
        cfg.write_text(json.dumps({"version": 1, "home": str(home), "steps": {
            "s1": {"breaker": "b1",
                   "budget": {"job": "J", "model": "free-local", "est_usd": "0.01"}}}}))
        result = run_cli("--config", str(cfg), "--json", "doctor")
        payload = json.loads(result.stdout)
        checks = {c["id"]: c for c in payload["checks"]}
        self.assertEqual(checks["D09"]["status"], "FAIL")
        self.assertEqual(result.returncode, 20)


class StatusAlerts(unittest.TestCase):
    def entries(self, verdicts, step="s1"):
        return [{"run": "r", "step": step, "exit": {"OK": 0, "HELD": 20,
                                                    "FAILED": 30, "NEEDS_HUMAN": 40,
                                                    "SKIPPED": 10}[v],
                 "verdict": v, "reason": "", "at": i, "file": "f"}
                for i, v in enumerate(verdicts)]

    def ids(self, entries, dead=None):
        return [a["id"] for a in compute_alerts(entries, StatusCfg(),
                                                dead_letters=dead or [])]

    def test_a001_boundary(self):
        self.assertNotIn("GS-A001", self.ids(self.entries(["NEEDS_HUMAN"])))
        self.assertIn("GS-A001", self.ids(self.entries(["NEEDS_HUMAN"] * 2)))

    def test_a002_ratio_needs_twenty(self):
        entries = self.entries(["NEEDS_HUMAN"] * 3 + ["OK"] * 17)  # 15%
        self.assertIn("GS-A002", self.ids(entries))
        small = self.entries(["NEEDS_HUMAN"] + ["OK"] * 9)  # 10 records < 20
        self.assertNotIn("GS-A002", self.ids(small))

    def test_a003_held_streak(self):
        self.assertIn("GS-A003", self.ids(self.entries(["HELD"] * 12)))
        self.assertNotIn("GS-A003", self.ids(self.entries(["HELD"] * 11)))
        self.assertNotIn("GS-A003", self.ids(self.entries(["HELD"] * 12 + ["OK"])))

    def test_a004_dead_letter(self):
        dead = [{"run": "r", "step": "s1", "generation": 2}]
        self.assertIn("GS-A004", self.ids([], dead=dead))

    def test_status_alert_dead_letter(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / "ctx").mkdir(parents=True)
            dead = [{"run": "r1", "step": "s1", "generation": 3}]
            alerts = compute_alerts([], StatusCfg(), dead_letters=dead)
            self.assertEqual([a["id"] for a in alerts], ["GS-A004"])
            self.assertEqual(alerts[0]["detail"], "r1/s1")

    def test_status_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            ctx = home / "ctx" / "r1"
            ctx.mkdir(parents=True)
            write_verdict(CtxPaths(home, "r1", "s1"), 1,
                          {"run": "r1", "step": "s1", "exit": 40,
                           "verdict": "NEEDS_HUMAN", "reason": "x"},
                          "20261211T000000.000Z", 1)
            result = run_cli("--home", str(home), "--json", "status")
            self.assertEqual(result.returncode, 40, result.stdout)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["schema"], "guarded-step.status/1")
            self.assertEqual(len(payload["needs_human"]), 1)


class PreVerdictName(unittest.TestCase):
    def test_e29_pre_verdict_name_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = CtxPaths(Path(tmp), "r1", "s1")
            names = {write_verdict(paths, None, {"exit": 20},
                                   "20261211T000000.000Z", 42)
                     for _ in range(5)}
            self.assertEqual(len(names), 5)
            self.assertTrue(all(path.exists() for path in names))


class TestStdlibOnly(unittest.TestCase):
    def test_no_third_party_imports(self):
        allowed = set(sys.stdlib_module_names) | {"guarded_step"}
        offenders = []
        for path in (PKG / "guarded_step").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    root = name.split(".")[0]
                    if root not in allowed and root not in ("tests",):
                        offenders.append((str(path), name))
        self.assertEqual(offenders, [])


class CliApi(unittest.TestCase):
    def test_cli_and_api_same_verdict(self):
        from guarded_step.api import run
        from guarded_step._fakes.fake_tool import wrapper_source

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            home = tmp / "home"
            home.mkdir()
            fake = PKG / "guarded_step" / "_fakes" / "fake_tool.py"
            wrappers = {}
            for tool in ("run-journal", "budgetctl", "circuit-guard"):
                path = tmp / f"{tool}.py"
                path.write_text(wrapper_source(str(fake), tool), encoding="utf-8")
                wrappers[tool] = str(path)
            plan = tmp / "plan.json"
            plan.write_text(json.dumps({
                "circuit-guard": {"run": [{"code": 3, "json": {"state": "open"}},
                                              {"code": 3, "json": {"state": "open"}}]},
            }))
            cfg = tmp / "c.json"
            cfg.write_text(json.dumps({"version": 1, "home": str(home),
                                       "steps": {"s1": {"breaker": "b1"}}}))
            env = {"GS_TOOL_RUN_JOURNAL": wrappers["run-journal"],
                   "GS_TOOL_BUDGETCTL": wrappers["budgetctl"],
                   "GS_TOOL_CIRCUIT_GUARD": wrappers["circuit-guard"],
                   "GS_FAKE_PLAN": str(plan), "GS_FAKE_LOG": str(tmp / "log.jsonl"),
                   "GS_FAKE_STATE": str(tmp / "state.json")}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                result = run("r1", "s1", ["python", "-c", "pass"],
                             config=str(cfg), home=str(home))
                cli = run_cli("--config", str(cfg), "--home", str(home), "--json",
                              "run", "--run", "r1", "--step", "s1",
                              "--", "python", "-c", "pass")
            finally:
                for key, value in old.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            self.assertEqual(result.exit_code, 20)
            self.assertEqual(cli.returncode, 20)
            payload = json.loads(cli.stdout)
            self.assertEqual(payload["verdict"], result.verdict)
            self.assertEqual(payload["exit"], result.payload["exit"])


class TestPlanCoverage(unittest.TestCase):
    """Every edge case in ARCHITECTURE.md names a test that really exists."""

    def test_all_documented_tests_exist(self):
        doc = PKG / "docs" / "ARCHITECTURE.md"
        self.assertTrue(doc.exists())
        text = doc.read_text(encoding="utf-8")
        block = re.search(r"<!-- edge:start -->(.*?)<!-- edge:end -->", text, re.S)
        self.assertIsNotNone(block)
        names = re.findall(r"`((?:test_)?[a-z_]+)\.((?:test_)?[a-zA-Z0-9_]+)`",
                           block.group(1))
        self.assertGreaterEqual(len(names), 30)
        for module, test in names:
            full = f"tests.{module}"
            try:
                mod = __import__(full, fromlist=["x"])
            except ImportError as exc:
                self.fail(f"{full} 를 불러올 수 없다: {exc}")
            found = hasattr(mod, test) or any(
                hasattr(value, test) for value in vars(mod).values()
                if isinstance(value, type) and issubclass(value, unittest.TestCase))
            self.assertTrue(found, f"{full}.{test} 가 없다")


if __name__ == "__main__":
    unittest.main()
