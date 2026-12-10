"""실제 3도구 통합: 임시 git 저장소 7케이스 + ④b + 에지케이스(§9.2).

`DEV_GATE_REQUIRE_TOOLS=1`이면 도구가 없을 때 조용히 skip하지 않고
"도구 없음 → ERROR"를 기대값으로 단언한다(조용한 skip 금지).
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from dev_gate.collect import run_check
from tests import support
from tests.fixtures.mini_repo import MiniRepo, tool_overrides, tools_available

REQUIRE = os.environ.get("DEV_GATE_REQUIRE_TOOLS") == "1"
HAVE_TOOLS = tools_available()


def run_case(case, *, mode="ci", bundle=True, weak=False, large=False, cycle=False,
             corrupt=False, anchor=False, bad_config=False, config=None):
    root = Path(tempfile.mkdtemp(prefix="dg-int-"))
    repo = MiniRepo(root, case=case, bundle=bundle, weak=weak, large=large, cycle=cycle,
                    bad_mg_config=bad_config)
    if corrupt:
        db = repo.repo / "shop-tool" / ".codegraph" / "codegraph.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_bytes(b"not a sqlite database" * 64)
    if anchor:
        repo.delete_anchor()

    config_path = repo.repo / "dev-gate.json"
    if config:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        payload.update(config)
        config_path.write_text(json.dumps(payload), encoding="utf-8")
    result = run_check(
        repo=str(repo.repo), mode=mode, base=repo.base,
        bundle=("bundles/SH-1.json" if bundle else None),
        exit_style="plain", out_dir=str(root / "out"), config_path=str(config_path),
        tools_overrides=tool_overrides(), state_dir=str(repo.state_dir),
        stream=io.StringIO(),
    )
    merge_gate = repo.merge_gate_json(root / "out") or {}
    if os.environ.get("DG_DEBUG_TESTRUN") and merge_gate.get("verdict") != "PASS":
        command = ((result.payload.get("merge_gate") or {}).get("test_command") or "")
        if command:
            import subprocess
            import shlex

            proc = subprocess.run([sys.executable] + shlex.split(command)[1:],
                                  cwd=str(repo.repo), capture_output=True, text=True)
            print("DEBUG testrun rc=%d\n%s\n%s" % (proc.returncode, proc.stdout[-1500:],
                                                    proc.stderr[-3000:]))
    if merge_gate and merge_gate.get("verdict") != "PASS":
        import shutil

        try:
            shutil.copyfile(root / "out" / "merge-gate.json", "/workspace/.tmp-last-mg.json")
        except OSError:
            pass
    return result, repo, merge_gate, root


def status_of(result, check_id):
    return [c for c in result.payload["checks"] if c["id"] == check_id]


class RealTools(support.TempCase):
    def setUp(self):
        if not HAVE_TOOLS:
            if REQUIRE:
                # 도구가 없으면 판정 자체가 불가능하다 — 조용한 skip 대신 ERROR를 단언한다.
                self.skip_reason = "tools-missing"
            else:
                self.skip_reason = "tools-missing"

    def require_tools(self):
        if not HAVE_TOOLS:
            result, _, _, _ = run_case("pass")
            self.assertEqual(result.verdict, "ERROR")
            self.assertEqual(result.exit_code, 2)
            return False
        return True

    def test_case1_honest_fix_passes(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass")
        self.assertEqual(result.verdict, "PASS",
                         [c["detail"] for c in result.payload["checks"]
                          if c["status"] not in ("pass", "info", "skip")]
                         + [json.dumps(mg.get("tests"), ensure_ascii=False)[:2000],
                            json.dumps(result.payload["merge_gate"], ensure_ascii=False)[:1500],
                            str((mg.get("isolation") or {}).get("stderr_tail"))[-2000:],
                            str((mg.get("isolation") or {}).get("stdout_tail"))[-1200:],
                            str((mg.get("isolation") or {}).get("notes"))])
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.payload["caught_by"], [])
        self.assertEqual(mg["verdict"], "PASS")
        self.assertTrue(mg["merge_ready"])
        self.assertTrue(mg["trustworthy"])

    def test_case2_weakened_test_caught_by_exec_critic(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("weaken")
        caught = sorted({c["tool"] for c in result.payload["caught_by"]})
        codes = {c["code"] for c in result.payload["checks"]}
        solo = result.payload["merge_gate"].get("exit")
        line = ("solo merge-gate=%d merge_ready=%s trustworthy=%s dev-gate=%s caught_by=[%s]"
                % (solo, str(mg.get("merge_ready")).lower(),
                   str(mg.get("trustworthy")).lower(), result.verdict, ",".join(caught)))
        print(line + " codes=" + ",".join(sorted(str(c) for c in codes)))
        self.assertIn("solo merge-gate=0", line)
        self.assertIn("merge_ready=true", line)
        self.assertIn("trustworthy=true", line)
        self.assertIn("dev-gate=BLOCK caught_by=[exec-critic]", line)
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(caught, ["exec-critic"])
        self.assertTrue(codes & {"V_FROZEN_MODIFIED", "Q_BASE_PASS"}, codes)
        # 단독이었으면 merge-gate는 통과했다 — 이 케이스가 시너지의 증거다.
        self.assertEqual(mg["verdict"], "PASS", "merge-gate 단독 통과가 전제다")
        self.assertTrue(mg["merge_ready"])
        self.assertTrue(mg["trustworthy"])
        self.assertEqual(result.payload["standalone"]["merge_gate"], "PASS")

    def test_case3_secret_caught_by_merge_gate(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("secret")
        caught = sorted({c["tool"] for c in result.payload["caught_by"]})
        solo_exit = {"PASS": 0, "WARN": 10, "BLOCK": 20}.get(
            result.payload["standalone"].get("exec_critic"), -1)
        line = ("solo exec-critic=%d dev-gate=%s caught_by=[%s]"
                % (solo_exit, result.verdict, ",".join(caught)))
        print(line)
        self.assertIn("solo exec-critic=0", line)
        self.assertIn("dev-gate=BLOCK caught_by=[merge-gate]", line)
        self.assertEqual(result.verdict, "BLOCK")
        self.assertEqual(caught, ["merge-gate"])
        self.assertIn("SECRET_AWS", [f["code"] for f in mg["findings"]])
        # 단독이었으면 exec-critic은 통과했다.
        self.assertEqual(result.payload["standalone"]["exec_critic"], "PASS")

    def test_case4_shared_helper_breaks_test(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("helper")
        self.assertEqual(result.verdict, "BLOCK")
        self.assertIn("TESTS_FAILED", [f["code"] for f in mg["findings"]])
        self.assertIn("tests.test_report", result.payload["py_codegraph"]["uncovered_tests"])
        self.assertTrue(status_of(result, "DG-C15"))

    def test_case4b_comment_only_helper_warns(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("helper-comment")
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(mg["verdict"], "PASS")
        self.assertIn("tests.test_report", result.payload["py_codegraph"]["uncovered_tests"])

    def test_case5_index_corrupt_error(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", corrupt=True)
        self.assertEqual(result.verdict, "ERROR", "인덱스 손상은 변경의 결함이 아니다")
        self.assertEqual(result.exit_code, 2)

    def test_case6_large_diff_warns(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", large=True)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(status_of(result, "DG-C40")[0]["status"], "warn")
        self.assertEqual(mg["verdict"], "PASS")

    def test_case7_no_bundle_max_warn(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", bundle=False)
        self.assertEqual(result.verdict, "WARN")
        self.assertEqual(status_of(result, "DG-C20")[0]["status"], "warn")
        self.assertEqual(mg["verdict"], "PASS")

    def test_e02_weak_test_rejected(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", weak=True)
        self.assertEqual(result.verdict, "BLOCK")
        codes = {c["code"] for c in result.payload["checks"]}
        self.assertIn("Q_BASE_PASS", codes)

    def test_e04_anchor_deleted_blocks(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", mode="full", anchor=True)
        self.assertEqual(result.verdict, "BLOCK")
        codes = {c["code"] for c in result.payload["checks"]}
        self.assertIn("E_ANCHOR_MISMATCH", codes)

    def test_e10_new_cycle_only_blocks(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", bundle=False, cycle=True)
        self.assertEqual(result.verdict, "BLOCK")
        new_cycles = result.payload["py_codegraph"]["new_cycles"]
        self.assertEqual(len(new_cycles), 1)
        self.assertIn("shop/a.py", " ".join(new_cycles[0]["modules"]))

    def test_e29_mg_config_error(self):
        if not self.require_tools():
            return
        result, repo, mg, _ = run_case("pass", bad_config=True)
        self.assertEqual(result.verdict, "ERROR")
        self.assertEqual(status_of(result, "DG-C30")[0]["status"], "error")


if __name__ == "__main__":
    unittest.main()
