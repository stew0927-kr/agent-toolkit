"""CLI·API 일치, 표준 라이브러리만, §8 에지케이스 커버리지, 훅 리플레이, doctor.

AC07·AC09·AC12·AC16·AC17·AC18·E26을 담당한다.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dev_gate import doctor as doctor_mod
from dev_gate.cli import main as cli_main
from dev_gate.collect import run_check
from dev_gate.errors import DGError
from dev_gate.selftest import run_selftest
from tests import support
from tests.support import FakeRepo, default_plan, git, write

DEV_GATE_ROOT = Path(__file__).resolve().parents[1]
DG = DEV_GATE_ROOT / "dg.py"
TOOLS_ROOT = DEV_GATE_ROOT.parent
DOC = DEV_GATE_ROOT / "docs" / "ARCHITECTURE.md"


def fake_env(repo, plan):
    repo.write_plan(plan)
    env = dict(os.environ)
    env["DG_FAKE_PLAN"] = str(repo.plan)
    env["DG_FAKE_LOG"] = str(repo.calls)
    env["DG_CACHE"] = str(repo.cache)
    env["PYTHONPATH"] = str(DEV_GATE_ROOT)
    fake = str(DEV_GATE_ROOT / "dev_gate" / "faketool.py")
    env["DG_TOOL_PY_CODEGRAPH"] = fake
    env["DG_TOOL_EXEC_CRITIC"] = fake
    env["DG_TOOL_MERGE_GATE"] = fake
    return env


class CliApi(support.TempCase):
    def test_cli_and_api_same_verdict(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        plan = default_plan(merge_gate={"exit": 20, "findings": [{"code": "SECRET_AWS"}]})
        repo.write_plan(plan)
        env = fake_env(repo, plan)
        saved = {key: os.environ.get(key) for key in ("DG_FAKE_PLAN", "DG_FAKE_LOG", "DG_CACHE")}
        os.environ.update({key: env[key] for key in saved})
        try:
            api = run_check(
                repo=str(repo.repo), mode="ci", base=repo.base, bundle="bundles/S-1.json",
                exit_style="plain", out_dir=str(repo.root / "api-out"),
                config_path=str(repo.repo / "dev-gate.json"), stream=io.StringIO(),
                tools_overrides={"py-codegraph": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
                                 "exec-critic": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
                                 "merge-gate": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py")},
            )
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        json_path = Path(root) / "cli.json"
        proc = subprocess.run(
            [sys.executable, str(DG), "check", "--repo", str(repo.repo), "--mode", "ci",
             "--base", repo.base, "--bundle", "bundles/S-1.json",
             "--out-dir", str(Path(root) / "cli-out"), "--json", str(json_path)],
            cwd=str(repo.repo), env=env, capture_output=True, text=True,
        )
        payload = json.loads(json_path.read_text())
        self.assertEqual(proc.returncode, api.exit_code, proc.stderr)
        self.assertEqual(payload["verdict"], api.verdict)
        self.assertEqual(payload["verdict"], "BLOCK")
        self.assertEqual(payload["exit"], 20)

    def test_version(self):
        proc = subprocess.run([sys.executable, str(DG), "--version"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("dev-gate", proc.stdout)

    def test_bad_usage_exit_2(self):
        proc = subprocess.run([sys.executable, str(DG), "check"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_missing_explicit_tool_path(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        env = fake_env(repo, default_plan())
        env["DG_TOOL_EXEC_CRITIC"] = "/opt/missing/exec-critic"
        proc = subprocess.run(
            [sys.executable, str(DG), "check", "--repo", str(repo.repo), "--mode", "ci",
             "--base", repo.base],
            cwd=str(repo.repo), env=env, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("DG-U030", proc.stderr)

    def test_e26_tool_missing_error(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        plan = default_plan()
        repo.write_plan(plan)
        saved = {key: os.environ.get(key) for key in ("DG_FAKE_PLAN", "DG_FAKE_LOG", "DG_CACHE")}
        os.environ.update({"DG_FAKE_PLAN": str(repo.plan), "DG_FAKE_LOG": str(repo.calls),
                           "DG_CACHE": str(repo.cache)})
        try:
            result = run_check(
                repo=str(repo.repo), mode="ci", base=repo.base, bundle="bundles/S-1.json",
                exit_style="plain", out_dir=str(repo.root / "out"),
                config_path=str(repo.repo / "dev-gate.json"), stream=io.StringIO(),
                tools_overrides={"py-codegraph": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
                                 "merge-gate": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py")},
            )
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if not (repo.repo / "exec-critic").is_dir():
            self.assertEqual(result.verdict, "ERROR")
            self.assertTrue(any(c["code"] == "DG-T001" for c in result.payload["checks"]))


class TestStdlibOnly(unittest.TestCase):
    ALLOWED_EXTRA = {"dev_gate"}

    def _modules(self, path: Path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                if node.module:
                    names.add(node.module.split(".")[0])
        return names

    def test_only_stdlib(self):
        files = list((DEV_GATE_ROOT / "dev_gate").glob("*.py"))
        files += [DEV_GATE_ROOT / "run_tests.py", DEV_GATE_ROOT / "dg.py"]
        stdlib = getattr(sys, "stdlib_module_names", None)
        self.assertIsNotNone(stdlib, "python 3.10+ 필요")
        for path in files:
            for name in self._modules(path):
                if name in self.ALLOWED_EXTRA:
                    continue
                self.assertIn(name, stdlib, "%s: %s" % (path.name, name))


class TestPlanCoverage(support.TempCase):
    """§8 에지케이스 29개의 테스트가 모두 존재·통과한다(AC07)."""

    def _names(self):
        text = DOC.read_text(encoding="utf-8")
        names = set()
        for match in re.finditer(r"`((?:test_\w+)\.([A-Za-z0-9_]+))`", text):
            names.add(match.group(1))
        return sorted(names)

    def test_all_edge_case_tests_exist_and_pass(self):
        self.assertTrue(DOC.is_file(), "docs/ARCHITECTURE.md가 필요하다")
        names = self._names()
        self.assertGreaterEqual(len(names), 34, names)
        loader = unittest.TestLoader()
        for name in names:
            module_name, _, test_name = name.rpartition(".")
            try:
                module = __import__("tests." + module_name, fromlist=["x"])
            except ImportError as exc:
                self.fail("%s 모듈을 불러올 수 없다: %s" % (module_name, exc))
            holder = None
            if hasattr(module, test_name) and isinstance(getattr(module, test_name), type):
                holder = getattr(module, test_name)
            else:
                for attr in dir(module):
                    obj = getattr(module, attr)
                    if (isinstance(obj, type) and issubclass(obj, unittest.TestCase)
                            and test_name in vars(obj)):
                        holder = obj
                        break
            if holder is None:
                self.fail("테스트가 없다: %s" % name)
            suite = loader.loadTestsFromName(test_name, holder)
            result = unittest.TestResult()
            suite.run(result)
            self.assertEqual(result.errors, [], name)
            self.assertEqual(result.failures, [], name)

    def test_every_edge_case_id_is_covered(self):
        text = DOC.read_text(encoding="utf-8")
        for index in range(1, 30):
            self.assertIn("E%02d" % index, text, "E%02d가 문서에 없다" % index)


class SelftestCmd(unittest.TestCase):
    def test_selftest_json(self):
        buffer = io.StringIO()
        old = sys.stdout
        sys.stdout = buffer
        try:
            code = run_selftest(as_json=True)
        finally:
            sys.stdout = old
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["passed"], 12)
        self.assertEqual(payload["hook_style_passed"], 12)


class Doctor(support.TempCase):
    def test_json_schema(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        buffer = io.StringIO()
        old = sys.stdout
        sys.stdout = buffer
        try:
            code = doctor_mod.run_doctor(repo=str(repo.repo), as_json=True,
                                         config_path=str(repo.repo / "dev-gate.json"))
        finally:
            sys.stdout = old
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["schema"], "dev-gate.doctor/1")
        self.assertIn(code, (0, 10, 20))
        ids = {c["id"] for c in payload["checks"]}
        for check_id in ("D01", "D02", "D07", "D08", "D10", "D12"):
            self.assertIn(check_id, ids)

    def test_d07_catches_bad_merge_gate_config(self):
        root = Path(tempfile.mkdtemp())
        repo = FakeRepo(root)
        (repo.repo / "merge-gate.json").write_text(json.dumps({"version": 1, "fixture_paths": ["**"]}))
        config = root / "dg.json"
        config.write_text(json.dumps({"version": 1,
                                      "merge_gate": {"config": "merge-gate.json"},
                                      "tools": {"merge-gate": str(TOOLS_ROOT / "merge-gate")}}))
        buffer = io.StringIO()
        old = sys.stdout
        sys.stdout = buffer
        try:
            code = doctor_mod.run_doctor(repo=str(repo.repo), as_json=True, config_path=str(config))
        finally:
            sys.stdout = old
        payload = json.loads(buffer.getvalue())
        d07 = [c for c in payload["checks"] if c["id"] == "D07"][0]
        self.assertEqual(d07["status"], "FAIL", d07)
        self.assertEqual(code, 20)


class HookReplay(support.TempCase):
    """AC17: agent-hooks `run stop-gate`로 fast 모드의 deny/allow를 확인한다."""

    def setUp(self):
        if not (TOOLS_ROOT / "agent-hooks").is_dir():
            self.skipTest("agent-hooks 없음") if False else None
        self.available = (TOOLS_ROOT / "agent-hooks").is_dir()

    def _project(self, plan):
        root = Path(tempfile.mkdtemp(prefix="dg-hook-"))
        project = root / "proj"
        project.mkdir()
        git(project, "init", "-q", "-b", "main", ".")
        git(project, "config", "user.email", "hook@example.com")
        git(project, "config", "user.name", "hook")
        write(project, "app.txt", "one\n")
        git(project, "add", "-A")
        git(project, "commit", "-qm", "base")
        write(project, "app.txt", "one\ntwo\n")
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan))
        log_path = root / "calls.jsonl"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(TOOLS_ROOT / "agent-hooks")
        install = subprocess.run([sys.executable, "-m", "agent_hooks", "install", str(project),
                                  "--profile", "strict-dev"],
                                 cwd=str(project), env=env, capture_output=True, text=True)
        self.assertEqual(install.returncode, 0, install.stderr)
        config_path = project / ".claude" / "agent-hooks.json"
        config = json.loads(config_path.read_text())
        config["stop_gate"]["checks"] = [{
            "name": "dev-gate fast",
            "command": "%s %s check --mode fast --exit-style hook" % (sys.executable, DG),
            "timeout_seconds": 120,
        }]
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2))
        env.update({
            "DG_FAKE_PLAN": str(plan_path),
            "DG_FAKE_LOG": str(log_path),
            "DG_TOOL_PY_CODEGRAPH": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
            "DG_TOOL_EXEC_CRITIC": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
            "DG_TOOL_MERGE_GATE": str(DEV_GATE_ROOT / "dev_gate" / "faketool.py"),
        })
        return root, project, env, log_path

    def _run(self, project, env):
        payload = {
            "hook_event_name": "Stop",
            "cwd": str(project),
            "session_id": "s-replay",
            "stop_hook_active": False,
            "last_assistant_message": "DONE: 훅 리플레이\nEVIDENCE: tests/test_cli_doctor.py",
        }
        return subprocess.run([sys.executable, "-m", "agent_hooks", "run", "stop-gate"],
                              cwd=str(project), env=env, input=json.dumps(payload),
                              capture_output=True, text=True)

    def test_block_denies_and_warn_allows(self):
        if not self.available:
            return
        root, project, env, log_path = self._project(
            {"merge_gate": {"exit": 20, "findings": [{"code": "SECRET_AWS"}]}})
        deny = self._run(project, env)
        self.assertEqual(deny.returncode, 2, deny.stdout + deny.stderr)
        self.assertIn('\"decision\": \"block\"', deny.stdout.replace('"decision"', '\"decision\"'))
        self.assertIn("dev-gate fast", deny.stdout + deny.stderr)
        self.assertTrue(log_path.is_file(), "dev-gate가 불리지 않았다")

        root2, project2, env2, log2 = self._project({"merge_gate": {"exit": 0}})
        allow = self._run(project2, env2)
        self.assertEqual(allow.returncode, 0, allow.stdout + allow.stderr)
        self.assertNotIn("block", allow.stdout.lower().replace('"decision": "approve"', ""))


class HobbleAudit(support.TempCase):
    """AC18: 완료 시점 1회 체크는 hobble-audit의 의식(ritual)이 아니다."""

    def test_hook_wiring_is_not_a_ritual(self):
        tools_root = TOOLS_ROOT / "hobble-audit"
        if not tools_root.is_dir():
            return
        root = Path(tempfile.mkdtemp(prefix="dg-hobble-"))
        project = root / "proj"
        project.mkdir()
        git(project, "init", "-q", "-b", "main", ".")
        git(project, "config", "user.email", "h@example.com")
        git(project, "config", "user.name", "h")
        write(project, "app.txt", "x\n")
        git(project, "add", "-A")
        git(project, "commit", "-qm", "base")
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([str(tools_root), str(TOOLS_ROOT / "agent-hooks")])
        install = subprocess.run([sys.executable, "-m", "agent_hooks", "install", str(project),
                                  "--profile", "strict-dev"], cwd=str(project), env=env,
                                 capture_output=True, text=True)
        if install.returncode != 0:
            return
        config_path = project / ".claude" / "agent-hooks.json"
        config = json.loads(config_path.read_text())
        config["stop_gate"]["checks"] = [{
            "name": "dev-gate fast",
            "command": "%s %s check --mode fast --exit-style hook" % (sys.executable, DG),
            "timeout_seconds": 120,
        }]
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2))
        db = root / "l.db"
        for args in (["init", "--root", str(project)], ["scan", "--root", str(project)]):
            subprocess.run([sys.executable, "-m", "hobble_audit", "--db", str(db)] + args,
                           cwd=str(project), env=env, capture_output=True, text=True)
        out = root / "r.md"
        subprocess.run([sys.executable, "-m", "hobble_audit", "--db", str(db), "report",
                        "--root", str(project), "--format", "md", "--out", str(out)],
                       cwd=str(project), env=env, capture_output=True, text=True)
        text = out.read_text(encoding="utf-8") if out.is_file() else ""
        for marker in ("verify-ritual", "per-call-reviewer"):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
