"""가짜 도구로 도는 테스트용 저장소(단위 테스트 공용)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

DEV_GATE_ROOT = Path(__file__).resolve().parents[1]
FAKE = str(DEV_GATE_ROOT / "dev_gate" / "faketool.py")

#: 테스트가 만든 임시 디렉터리. 한 프로세스에서 157개 테스트를 돌리면 /tmp(128MB)가
#: 차므로 테스트마다 지운다.
_TRACKED: list = []


def track(path):
    target = Path(path)
    _TRACKED.append(target)
    return target


def cleanup_tracked() -> None:
    while _TRACKED:
        shutil.rmtree(_TRACKED.pop(), ignore_errors=True)


class TempCase(unittest.TestCase):
    """만든 임시 디렉터리를 테스트가 끝날 때 지운다."""

    def tearDown(self):
        cleanup_tracked()


def _env(extra=None):
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "fake")
    env.setdefault("GIT_AUTHOR_EMAIL", "fake@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "fake")
    env.setdefault("GIT_COMMITTER_EMAIL", "fake@example.com")
    env.update(extra or {})
    return env


def git(repo, *args):
    result = subprocess.run(["git"] + [str(a) for a in args], cwd=str(repo),
                            env=_env(), capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError("git %s 실패: %s %s" % (args, result.stdout, result.stderr))
    return result.stdout


def write(repo, relative, text):
    path = Path(repo) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class FakeRepo:
    """도구 폴더 1개 + 가짜 하위 도구로 도는 임시 저장소."""

    def __init__(self, root, *, bundle=True, bundle_second_commit=False, config=None,
                 bundle_dir="bundles"):
        self.root = track(root)
        self.repo = self.root / "repo"
        self.repo.mkdir(parents=True, exist_ok=True)
        self.calls = self.root / "calls.jsonl"
        self.plan = self.root / "plan.json"
        self.cache = self.root / "cache"
        git(self.repo, "init", "-q", "-b", "main", ".")
        git(self.repo, "config", "user.email", "fake@example.com")
        git(self.repo, "config", "user.name", "fake")
        # `git commit`은 gc.auto가 켜져 있으면 백그라운드 maintenance를 띄운다.
        # 이 컨테이너의 pid 1은 좀비를 거두지 않아 프로세스 한도(256)가 찬다 → 끈다.
        git(self.repo, "config", "gc.auto", "0")
        git(self.repo, "config", "maintenance.auto", "false")
        write(self.repo, ".gitignore", ".exec-critic/\n.codegraph/\n__pycache__/\n")
        payload = {"version": 1, "base_ref": "main"}
        if config:
            payload.update(config)
        write(self.repo, "dev-gate.json", json.dumps(payload))
        write(self.repo, "merge-gate.json", json.dumps({"version": 1}))
        write(self.repo, "tool-a/tool_a/__init__.py", "")
        write(self.repo, "tool-a/tool_a/mod.py", "def value():\n    return 1\n")
        write(self.repo, "tool-a/tests/__init__.py", "")
        write(self.repo, "tool-a/tests/test_a.py",
              "import unittest\n\nfrom tool_a.mod import value\n\n\n"
              "class TestA(unittest.TestCase):\n    def test_value(self):\n"
              "        self.assertEqual(value(), 1)\n")
        write(self.repo, "tool-a/tests/test_b.py",
              "import unittest\n\n\nclass TestB(unittest.TestCase):\n"
              "    def test_b(self):\n        self.assertTrue(True)\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        self.base_sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.base = self.base_sha
        if bundle:
            self._bundle(bundle_dir)
        write(self.repo, "tool-a/tool_a/mod.py", "def value():\n    return 2\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "fix")
        if bundle_second_commit:
            self._touch_bundle(bundle_dir)

    def _bundle(self, bundle_dir):
        data = {
            "schema": "exec-critic.test-bundle/1",
            "issue_id": "S-1",
            "attempt_id": "S-1-a1",
            "base_commit": self.base_sha,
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
        write(self.repo, "%s/S-1.json" % bundle_dir, json.dumps(data, ensure_ascii=False, indent=2))
        write(self.repo, "%s/S-1.frozen.json" % bundle_dir,
              json.dumps({"issue_id": "S-1", "attempt_id": "S-1-a1", "base": {"commit": self.base_sha}}))
        git(self.repo, "add", "%s/S-1.json" % bundle_dir, "%s/S-1.frozen.json" % bundle_dir)
        git(self.repo, "commit", "-qm", "bundle: S-1")
        self.base = git(self.repo, "rev-parse", "HEAD").strip()

    def _touch_bundle(self, bundle_dir):
        write(self.repo, "%s/S-1.json" % bundle_dir,
              (self.repo / bundle_dir / "S-1.json").read_text(encoding="utf-8").replace("60", "61"))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "bundle edited with the fix")

    def write_plan(self, plan: dict) -> Path:
        self.plan.write_text(json.dumps(plan), encoding="utf-8")
        return self.plan

    def call_log(self) -> list:
        if not self.calls.is_file():
            return []
        entries = []
        for line in self.calls.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
        return entries


def default_plan(**overrides) -> dict:
    plan = {
        "py_codegraph": {
            "update": 0,
            "status": {"exit": 0, "problems": []},
            "cycles_head": {"cycles": [], "truncated": False},
            "cycles_base": {"cycles": [], "truncated": False},
            "affected": {"exit": 0, "tests": [{"file": "tests/test_a.py"}]},
        },
        "exec_critic": {
            "status": {"exit": 0, "rounds": 0, "max_rounds": 5},
            "qualify": {"exit": 0, "code": None},
            "audit": {"exit": 0, "code": None},
            "verify": {"exit": 0, "code": None},
        },
        "merge_gate": {"exit": 0, "merge_ready": True, "trustworthy": True, "findings": []},
    }
    for key, value in overrides.items():
        section = plan.get(key)
        if isinstance(section, dict) and isinstance(value, dict):
            section.update(value)
        else:
            plan[key] = value
    return plan


def run_fake(repo: FakeRepo, plan: dict, *, mode="ci", exit_style="plain", bundle=True,
             extra_config=None, stream=None, attempt=None, state_dir=None):
    """가짜 도구 환경에서 `run_check`를 한 번 돌린다."""
    from dev_gate.collect import run_check

    repo.write_plan(plan)
    overrides = {"py-codegraph": FAKE, "exec-critic": FAKE, "merge-gate": FAKE}
    config_path = repo.repo / "dev-gate.json"
    if extra_config:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        for key, value in extra_config.items():
            if isinstance(value, dict) and isinstance(payload.get(key), dict):
                payload[key].update(value)
            else:
                payload[key] = value
        config_path.write_text(json.dumps(payload), encoding="utf-8")
    saved = {
        "DG_FAKE_PLAN": os.environ.get("DG_FAKE_PLAN"),
        "DG_FAKE_LOG": os.environ.get("DG_FAKE_LOG"),
        "DG_CACHE": os.environ.get("DG_CACHE"),
    }
    os.environ["DG_FAKE_PLAN"] = str(repo.plan)
    os.environ["DG_FAKE_LOG"] = str(repo.calls)
    os.environ["DG_CACHE"] = str(repo.cache)
    try:
        result = run_check(
            repo=str(repo.repo),
            mode=mode,
            base=repo.base,
            bundle=("bundles/S-1.json" if bundle else None),
            attempt=attempt,
            exit_style=exit_style,
            out_dir=str(repo.root / ("out-" + mode)),
            config_path=str(config_path),
            tools_overrides=overrides,
            state_dir=state_dir,
            stream=stream or io.StringIO(),
        )
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return result


def calls_of(repo: FakeRepo, tool=None, sub=None) -> list:
    entries = repo.call_log()
    result = []
    for entry in entries:
        if tool and entry.get("tool") != tool:
            continue
        argv = entry.get("argv") or []
        command = argv[0] if argv else ""
        if sub and command != sub:
            continue
        result.append(entry)
    return result


def commands(repo: FakeRepo) -> set:
    return {(entry.get("tool"), (entry.get("argv") or [""])[0]) for entry in repo.call_log()}
