"""가짜 도구로 도는 수집 시나리오(§9.1 ③, 24개).

단계 순서·단락 S1~S4·모드별 호출 집합·시너지 이전의 판정 경로를 호출 로그로 확인한다.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from dev_gate import bundle as bundle_mod
from dev_gate.collect import run_check
from tests import support
from tests.support import FakeRepo, calls_of, commands, default_plan, run_fake, write


def new_repo(**kwargs):
    root = tempfile.mkdtemp()
    return FakeRepo(root, **kwargs), root


def find(checks, check_id):
    return [c for c in checks if c["id"] == check_id]


class Standard(support.TempCase):
    def test_pass_path(self):
        repo, _ = new_repo()
        result = run_fake(repo, default_plan())
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.payload["caught_by"], [])
        self.assertEqual(result.payload["schema"], "dev-gate.check/1")

    def test_no_bundle_caps_warn(self):
        repo, _ = new_repo(bundle=False)
        result = run_fake(repo, default_plan(), bundle=False)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(find(result.payload["checks"], "DG-C20")[0]["status"], "warn")
        self.assertEqual(find(result.payload["checks"], "DG-C20")[0]["cap"], "warn")

    def test_merge_gate_block(self):
        repo, _ = new_repo()
        result = run_fake(repo, default_plan(merge_gate={"exit": 20,
                                                         "findings": [{"code": "SECRET_AWS"}]}))
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(sorted({c["tool"] for c in result.payload["caught_by"]}), ["merge-gate"])

    def test_exec_critic_block(self):
        repo, _ = new_repo()
        result = run_fake(repo, default_plan(exec_critic={"audit": {"exit": 7,
                                                                    "code": "V_FROZEN_MODIFIED"}}))
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(sorted({c["tool"] for c in result.payload["caught_by"]}), ["exec-critic"])


class EdgeCases(support.TempCase):
    def test_e02_qualify_rejected_blocks(self):
        repo, _ = new_repo()
        result = run_fake(repo, default_plan(exec_critic={"qualify": {"exit": 5, "code": "Q_BASE_PASS"}}))
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(find(result.payload["checks"], "DG-C22")[0]["code"], "Q_BASE_PASS")

    def test_e05_out_of_scope_blocks(self):
        repo, _ = new_repo()
        result = run_fake(repo, default_plan(exec_critic={"audit": {"exit": 7,
                                                                    "code": "V_OUT_OF_SCOPE"}}))
        self.assertEqual(result.verdict, "BLOCK")
        self.assertIn("exec-critic", {c["tool"] for c in result.payload["caught_by"]})

    def test_e07_rounds_guard_skips_verify(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["exec_critic"]["status"] = {"exit": 0, "rounds": 5, "max_rounds": 5}
        result = run_fake(repo, plan, mode="full", extra_config={"bundle": {"max_rounds_guard": 1}})
        self.assertEqual(result.verdict, "NEEDS_HUMAN")
        self.assertEqual(find(result.payload["checks"], "DG-C24")[0]["code"], "ROUNDS_GUARD")
        self.assertEqual(calls_of(repo, "exec-critic", "verify"), [])

    def test_e09_preexisting_cycle_warns(self):
        repo, _ = new_repo()
        cycle = {"cycles": [{"modules": ["tool_a/a.py", "tool_a/b.py"]}]}
        plan = default_plan()
        plan["py_codegraph"]["cycles_head"] = cycle
        plan["py_codegraph"]["cycles_base"] = cycle
        result = run_fake(repo, plan)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(find(result.payload["checks"], "DG-C13")[0]["status"], "warn")

    def test_e11_cycle_report_truncated(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["py_codegraph"]["cycles_head"] = {"cycles": [], "truncated": True}
        result = run_fake(repo, plan)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(find(result.payload["checks"], "DG-C12")[0]["status"], "warn")

    def test_e12_stale_index_blocks(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["py_codegraph"]["status"] = {"exit": 1,
                                          "problems": [{"code": "S_STALE_FILES", "severity": "error"}]}
        result = run_fake(repo, plan)
        self.assertEqual(result.verdict, "BLOCK")
        self.assertTrue(any(c["id"] == "DG-C10" and c["status"] == "block"
                            for c in result.payload["checks"]))
        # S3: 그 단위의 cycles·affected는 부르지 않는다
        self.assertEqual(calls_of(repo, "py-codegraph", "cycles"), [])
        self.assertEqual(calls_of(repo, "py-codegraph", "affected"), [])

    def test_e15_affected_degraded(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["py_codegraph"]["affected"] = {"exit": 1, "tests": [{"file": "tests/test_a.py"}]}
        result = run_fake(repo, plan)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(find(result.payload["checks"], "DG-C14")[0]["status"], "warn")

    def test_e19_review_size(self):
        repo, _ = new_repo()
        write(repo.repo, "tool-a/tool_a/big.py", "\n".join("X%d = %d" % (i, i) for i in range(500)))
        from tests.support import git

        git(repo.repo, "add", "-A")
        git(repo.repo, "commit", "-qm", "big")
        repo.base = git(repo.repo, "rev-parse", "HEAD~1").strip()
        result = run_fake(repo, default_plan(), bundle=False)
        self.assertEqual(find(result.payload["checks"], "DG-C40")[0]["status"], "warn")
        self.assertEqual(result.verdict, "WARN")

    def test_e20_empty_diff_not_pass(self):
        repo, _ = new_repo()
        from tests.support import git

        repo.base = git(repo.repo, "rev-parse", "HEAD").strip()
        result = run_fake(repo, default_plan())
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(find(result.payload["checks"], "DG-C00")[0]["status"], "info")

    def test_e23_never_passes_external_reports(self):
        repo, _ = new_repo()
        write(repo.repo, "report.json", json.dumps({"pass": True}))
        run_fake(repo, default_plan())
        for entry in repo.call_log():
            if entry.get("tool") != "merge-gate":
                continue
            argv = " ".join(entry.get("argv") or [])
            for forbidden in ("--test-report", "--isolation-report", "--trust-report"):
                self.assertNotIn(forbidden, argv)

    def test_e24_result_divergence_blocks(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["exec_critic"]["verify"] = {"exit": 0}
        plan["merge_gate"] = {"exit": 10, "merge_ready": False, "trustworthy": False,
                              "findings": [{"code": "TESTS_FAILED"}]}
        result = run_fake(repo, plan, mode="full")
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(find(result.payload["checks"], "DG-C33")[0]["status"], "block")
        self.assertIn("dev-gate", {c["tool"] for c in result.payload["caught_by"]})

    def test_e25_fast_deadline_skips(self):
        repo, _ = new_repo()
        write(repo.repo, "tool-a/tool_a/mod.py", "def value():\n    return 3\n")
        result = run_fake(repo, default_plan(), mode="fast", exit_style="hook")
        self.assertEqual(result.exit_code, 0)
        # 마감을 이미 지난 상태로 한 번 더: 모든 단계가 skip되고 C90이 남는다
        result = run_check(
            repo=str(repo.repo), mode="fast", base=repo.base, bundle="bundles/S-1.json",
            exit_style="hook", out_dir=str(repo.root / "out-dl"), deadline_s=0.0001,
            config_path=str(repo.repo / "dev-gate.json"),
            tools_overrides={"py-codegraph": "dev_gate/faketool.py",
                             "exec-critic": "dev_gate/faketool.py",
                             "merge-gate": "dev_gate/faketool.py"},
            stream=__import__("io").StringIO(),
        )
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(find(result.payload["checks"], "DG-C90")[0]["status"], "warn")
        self.assertEqual(result.verdict, "WARN")

    def test_e27_concurrent_cache_atomic(self):
        from dev_gate import collect

        repo, _ = new_repo()
        plan = default_plan()
        plan["py_codegraph"]["cycles_head"] = {"cycles": [{"modules": ["tool_a/a.py", "tool_a/b.py"]}]}
        result = run_fake(repo, plan)
        self.assertEqual(result.verdict, "BLOCK")
        cache = Path(os.environ.get("DG_CACHE") or repo.cache)
        base_dir = collect.cache_root(type("C", (), {"ci": type("Ci", (), {"cache_dir": str(repo.cache)})(), })())
        self.assertTrue(str(base_dir).startswith(str(repo.cache)))
        leftovers = list(Path(repo.cache).rglob("*.tmp*"))
        self.assertEqual(leftovers, [])


class ShortCircuit(support.TempCase):
    def test_s1_git_failure_is_error(self):
        root = tempfile.mkdtemp()
        Path(root, "repo").mkdir()
        (Path(root, "repo") / "dev-gate.json").write_text("{}")
        result = run_check(repo=str(Path(root, "repo")), mode="ci", base="main",
                           exit_style="plain", stream=__import__("io").StringIO())
        self.assertEqual(result.verdict, "ERROR")
        self.assertEqual(result.exit_code, 2)

    def test_s2_bundle_changed_skips_exec_critic(self):
        repo, _ = new_repo(bundle_second_commit=True)
        result = run_fake(repo, default_plan())
        self.assertEqual(result.verdict, "NEEDS_HUMAN")
        self.assertEqual(calls_of(repo, "exec-critic"), [])
        self.assertTrue(calls_of(repo, "merge-gate"))

    def test_s3_stale_skips_cycles_but_keeps_merge_gate(self):
        repo, _ = new_repo()
        plan = default_plan()
        plan["py_codegraph"]["status"] = {"exit": 1,
                                          "problems": [{"code": "S_STALE_FILES", "severity": "error"}]}
        run_fake(repo, plan)
        self.assertEqual(calls_of(repo, "py-codegraph", "cycles"), [])
        self.assertTrue(calls_of(repo, "merge-gate", "check"))

    def test_s4_deadline_keeps_report(self):
        repo, _ = new_repo()
        result = run_check(
            repo=str(repo.repo), mode="fast", base=repo.base, bundle="bundles/S-1.json",
            exit_style="plain", out_dir=str(repo.root / "o"), deadline_s=0.0001,
            config_path=str(repo.repo / "dev-gate.json"),
            tools_overrides={"py-codegraph": "dev_gate/faketool.py",
                             "exec-critic": "dev_gate/faketool.py",
                             "merge-gate": "dev_gate/faketool.py"},
            stream=__import__("io").StringIO(),
        )
        self.assertEqual(result.payload["verdict"], "WARN")
        self.assertEqual(result.payload["checks"][-1]["id"], "DG-C90")


class ModeCalls(support.TempCase):
    def test_ci_mode_calls(self):
        repo, _ = new_repo()
        run_fake(repo, default_plan(), mode="ci")
        called = commands(repo)
        for expected in [("py-codegraph", "update"), ("py-codegraph", "status"),
                         ("py-codegraph", "cycles"), ("py-codegraph", "affected"),
                         ("exec-critic", "qualify"), ("exec-critic", "audit"),
                         ("merge-gate", "check")]:
            self.assertIn(expected, called)
        self.assertEqual(calls_of(repo, "exec-critic", "verify"), [])

    def test_full_mode_calls(self):
        repo, _ = new_repo()
        run_fake(repo, default_plan(), mode="full")
        called = commands(repo)
        self.assertIn(("exec-critic", "status"), called)
        self.assertIn(("exec-critic", "verify"), called)
        self.assertNotIn(("exec-critic", "qualify"), called)

    def test_fast_mode_calls(self):
        repo, _ = new_repo()
        write(repo.repo, "tool-a/tool_a/mod.py", "def value():\n    return 3\n")
        run_fake(repo, default_plan(), mode="fast")
        called = commands(repo)
        self.assertIn(("py-codegraph", "update"), called)
        self.assertIn(("py-codegraph", "cycles"), called)
        self.assertIn(("exec-critic", "audit"), called)
        self.assertIn(("merge-gate", "check"), called)
        self.assertNotIn(("py-codegraph", "affected"), called)
        self.assertNotIn(("exec-critic", "qualify"), called)
        self.assertNotIn(("exec-critic", "verify"), called)
        merge_calls = calls_of(repo, "merge-gate", "check")
        argv = " ".join(merge_calls[0]["argv"])
        self.assertIn("--paths", argv)
        self.assertNotIn("--test-command", argv)

    def test_ci_mode_passes_test_command(self):
        repo, _ = new_repo()
        run_fake(repo, default_plan(), mode="ci")
        argv = " ".join(calls_of(repo, "merge-gate", "check")[0]["argv"])
        self.assertIn("--test-command", argv)
        self.assertIn("run_tests.py", argv)


class Reports(support.TempCase):
    def test_json_and_markdown_written(self):
        repo, _ = new_repo()
        result = run_check(
            repo=str(repo.repo), mode="ci", base=repo.base, bundle="bundles/S-1.json",
            exit_style="plain", out_dir=str(repo.root / "out"),
            json_path=str(repo.root / "out" / "dev-gate.json"),
            markdown_path=str(repo.root / "out" / "dev-gate.md"),
            config_path=str(repo.repo / "dev-gate.json"), stream=__import__("io").StringIO(),
        )
        payload = json.loads((repo.root / "out" / "dev-gate.json").read_text())
        self.assertEqual(payload["schema"], "dev-gate.check/1")
        self.assertIn(payload["verdict"], {"PASS", "WARN", "BLOCK", "NEEDS_HUMAN", "ERROR"})
        text = (repo.root / "out" / "dev-gate.md").read_text()
        self.assertIn("# dev-gate", text)
        self.assertEqual(result.payload["verdict"], payload["verdict"])

    def test_hook_text_is_short(self):
        import io

        repo, _ = new_repo()
        stream = io.StringIO()
        run_check(repo=str(repo.repo), mode="fast", base=repo.base, bundle="bundles/S-1.json",
                  exit_style="hook", out_dir=str(repo.root / "o"), stream=stream,
                  config_path=str(repo.repo / "dev-gate.json"))
        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 20)
        self.assertIn("not a merge verdict", lines[0])


if __name__ == "__main__":
    unittest.main()
