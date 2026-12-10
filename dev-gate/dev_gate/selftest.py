"""selftest S01~S12(§9.4). 내장 가짜 도구(`dev_gate.faketool`)로 계약을 확인한다.

각 시나리오는 임시 git 저장소를 하나 만들고 `check(mode=ci)`를 실제로 돌린다.
`plain` 스타일과 `hook` 스타일을 같은 저장소에서 한 번씩 돌려 24개 단언을 만든다.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import gitutil, procs

FAKE = str(Path(__file__).resolve().parent / "faketool.py")

SCENARIOS = [
    ("S01", "all pass + bundle", {}, "PASS", 0),
    ("S02", "no bundle", {"no_bundle": True}, "WARN", 10),
    ("S03", "frozen test modified", {"audit": {"exit": 7, "code": "V_FROZEN_MODIFIED"}}, "BLOCK", 20),
    ("S04", "secret in diff", {"merge_gate": {"exit": 20, "findings": [{"code": "SECRET_AWS"}]}}, "BLOCK", 20),
    ("S05", "weak test", {"qualify": {"exit": 5, "code": "Q_BASE_PASS"}}, "BLOCK", 20),
    ("S06", "inconclusive qualify", {"qualify": {"exit": 6, "code": "Q_INCONCLUSIVE"}}, "WARN", 10),
    ("S07", "untrusted merge-gate", {"merge_gate": {"exit": 0, "trustworthy": False}}, "WARN", 10),
    ("S08", "new cycle", {"cycles_head": {"cycles": [{"modules": ["tool_a/a.py", "tool_a/b.py"]}]}}, "BLOCK", 20),
    ("S09", "preexisting cycle only", {"cycles_head": {"cycles": [{"modules": ["tool_a/a.py", "tool_a/b.py"]}]},
                                        "cycles_base": {"cycles": [{"modules": ["tool_a/b.py", "tool_a/a.py"]}]}},
     "WARN", 10),
    ("S10", "bundle changed with fix", {"bundle_conflict": True}, "NEEDS_HUMAN", 40),
    ("S11", "tool missing + merge-gate BLOCK", {"no_exec_critic": True,
                                                "merge_gate": {"exit": 20}}, "BLOCK", 20),
    ("S12", "unlisted exit code", {"merge_gate": {"exit": 99}}, "ERROR", 2),
]


@contextmanager
def temporary_env(values):
    saved = {}
    for key, value in values.items():
        saved[key] = os.environ.get(key)
        os.environ[key] = str(value)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(repo: Path, *args) -> str:
    result = procs.run(["git"] + [str(a) for a in args], cwd=str(repo), timeout=60)
    if result.returncode != 0:
        raise RuntimeError("git %s 실패: %s" % (args, result.stderr))
    return result.stdout


def _build_repo(root: Path, *, bundle: bool, extra_bundle_commit: bool) -> tuple:
    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "selftest@example.com")
    _git(repo, "config", "user.name", "selftest")
    _write(repo / ".gitignore", ".exec-critic/\n.codegraph/\n__pycache__/\n")
    _write(repo / "dev-gate.json", json.dumps({"version": 1, "base_ref": "main"}))
    _write(repo / "merge-gate.json", json.dumps({"version": 1}))
    _write(repo / "tool-a" / "tool_a" / "__init__.py", "")
    _write(repo / "tool-a" / "tool_a" / "mod.py", "def value():\n    return 1\n")
    _write(repo / "tool-a" / "tests" / "__init__.py", "")
    _write(repo / "tool-a" / "tests" / "test_a.py",
           "import unittest\n\nfrom tool_a.mod import value\n\n\n"
           "class TestA(unittest.TestCase):\n    def test_value(self):\n"
           "        self.assertEqual(value(), 1)\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    if bundle:
        payload = {
            "schema": "exec-critic.test-bundle/1",
            "issue_id": "S-1",
            "attempt_id": "S-1-a1",
            "base_commit": base,
            "framework": "unittest",
            "test_command": ["python", "-m", "unittest", "tests.test_a"],
            "frozen_paths": ["tool-a/tests/test_a.py"],
            "editable_paths": ["tool-a/tool_a/mod.py"],
            "under_test": ["tool-a/tool_a/mod.py"],
            "pythonpath": ["tool-a"],
            "timeout_s": 60,
            "behavior_contract": {
                "schema": "exec-critic.contract/1",
                "requirement": "value() == 1",
                "observable": ["return_value"],
                "must_fail_on_base": True,
                "p2p": [],
                "excludes": [],
            },
        }
        _write(repo / "bundles" / "S-1.json", json.dumps(payload, ensure_ascii=False, indent=2))
        _write(repo / "bundles" / "S-1.frozen.json",
               json.dumps({"issue_id": "S-1", "attempt_id": "S-1-a1",
                           "base": {"commit": base}}, ensure_ascii=False))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "bundle: S-1")
    _write(repo / "tool-a" / "tool_a" / "mod.py", "def value():\n    return 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix")
    if extra_bundle_commit:
        payload = json.loads((repo / "bundles" / "S-1.json").read_text(encoding="utf-8"))
        payload["timeout_s"] = 61
        _write(repo / "bundles" / "S-1.json", json.dumps(payload, ensure_ascii=False, indent=2))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "bundle edited with the fix")
    return repo, base


def _plan_for(options: dict) -> dict:
    py = {}
    for key in ("cycles_head", "cycles_base"):
        if key in options:
            py[key] = options[key]
    if "cycles_head" in options and "cycles_base" not in options:
        py["cycles_base"] = {"cycles": []}
    exec_plan = {}
    for key in ("qualify", "audit", "verify", "status"):
        if key in options:
            exec_plan[key] = options[key]
    merge = dict(options.get("merge_gate") or {})
    return {"py_codegraph": py, "exec_critic": exec_plan, "merge_gate": merge}


def run_selftest(*, only=None, keep=False, as_json=False) -> int:
    from .collect import run_check

    wanted = set()
    for item in only or []:
        wanted.update(part.strip() for part in str(item).split(",") if part.strip())
    root = Path(tempfile.mkdtemp(prefix="dg-selftest-"))
    results = []
    failures = 0
    hook_failures = 0
    try:
        for case_id, name, options, expected_verdict, expected_exit in SCENARIOS:
            if wanted and case_id not in wanted:
                continue
            case_root = root / case_id
            case_root.mkdir(parents=True, exist_ok=True)
            bundle = not options.get("no_bundle")
            repo, base = _build_repo(case_root, bundle=bundle,
                                     extra_bundle_commit=bool(options.get("bundle_conflict")))
            plan_path = case_root / "plan.json"
            _write(plan_path, json.dumps(_plan_for(options)))
            log_path = case_root / "calls.jsonl"
            overrides = {
                "py-codegraph": FAKE,
                "merge-gate": FAKE,
            }
            if not options.get("no_exec_critic"):
                overrides["exec-critic"] = FAKE
            env = {
                "DG_FAKE_PLAN": plan_path,
                "DG_FAKE_LOG": log_path,
                "DG_CACHE": case_root / "cache",
            }
            with temporary_env(env):
                plain = run_check(
                    repo=str(repo), mode="ci", base=base,
                    bundle=("bundles/S-1.json" if bundle else None),
                    exit_style="plain", out_dir=str(case_root / "out"),
                    config_path=str(repo / "dev-gate.json"),
                    tools_overrides=overrides, stream=io.StringIO(),
                )
                hook = run_check(
                    repo=str(repo), mode="ci", base=base,
                    bundle=("bundles/S-1.json" if bundle else None),
                    exit_style="hook", out_dir=str(case_root / "out-hook"),
                    config_path=str(repo / "dev-gate.json"),
                    tools_overrides=overrides, stream=io.StringIO(),
                )
            caught = sorted({item["tool"] for item in plain.payload.get("caught_by") or []})
            ok = plain.verdict == expected_verdict and plain.exit_code == expected_exit
            hook_expected = 20 if expected_verdict == "BLOCK" else 0
            hook_ok = hook.exit_code == hook_expected
            if not ok:
                failures += 1
            if not hook_ok:
                hook_failures += 1
            results.append(
                {
                    "id": case_id,
                    "name": name,
                    "expected": expected_verdict,
                    "actual": plain.verdict,
                    "exit": plain.exit_code,
                    "expected_exit": expected_exit,
                    "caught_by": caught,
                    "hook_exit": hook.exit_code,
                    "ok": ok,
                    "hook_ok": hook_ok,
                }
            )
    finally:
        if not keep:
            import shutil

            shutil.rmtree(root, ignore_errors=True)
        else:
            sys.stderr.write("selftest keep: %s\n" % root)

    passed = sum(1 for r in results if r["ok"])
    hook_passed = sum(1 for r in results if r["hook_ok"])
    if as_json:
        sys.stdout.write(json.dumps(
            {"schema": "dev-gate.selftest/1", "passed": passed,
             "hook_style_passed": hook_passed, "cases": results},
            ensure_ascii=False, sort_keys=True) + "\n")
    else:
        for row in results:
            sys.stdout.write(
                "%s %s  expected=%s actual=%s exit=%d caught_by=%s hook_exit=%d%s\n"
                % ("PASS" if row["ok"] and row["hook_ok"] else "FAIL", row["id"],
                   row["expected"], row["actual"], row["exit"],
                   ",".join(row["caught_by"]) or "-", row["hook_exit"], "  " + row["name"])
            )
        sys.stdout.write("selftest: %d/%d  hook_style: %d/%d\n"
                         % (passed, len(results), hook_passed, len(results)))
    return 0 if failures == 0 and hook_failures == 0 else 7
