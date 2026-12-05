"""Shared fixtures for the exec-critic test suite (standard library only)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from exec_critic import canon, model, proc

BUG = "def total(values):\n    return 42\n"
FIX = "def total(values):\n    return sum(values)\n"
INIT = "from .orders import total\n"
TEST = (
    "import unittest\n"
    "from shop import total\n\n"
    "class TestOrders(unittest.TestCase):\n"
    "    def test_sum(self):\n"
    "        self.assertEqual(total([1, 2]), 3)\n"
)

CONTRACT = {
    "schema": "exec-critic.contract/1",
    "requirement": "total returns the sum of the numbers",
    "observable": ["return_value"],
    "must_fail_on_base": True,
    "excludes": ["empty input returns 42"],
}


def write(root, rel, text, mode=None):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    if mode is not None:
        os.chmod(path, mode)
    return path


def git(root, *args, check=True):
    return subprocess.run(["git", "-C", root] + list(args), check=check,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def init_repo(root):
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "base")


def make_bundle(**over):
    data = {
        "schema": "exec-critic.test-bundle/1",
        "issue_id": "CR-1",
        "attempt_id": "CR-1-a1",
        "base_commit": "HEAD",
        "framework": "unittest",
        "test_command": ["python", "-m", "unittest", "test_orders.TestOrders.test_sum"],
        "frozen_paths": ["tests/test_orders.py"],
        "editable_paths": ["src/shop/orders.py"],
        "under_test": ["src/shop/orders.py"],
        "pythonpath": ["src", "tests"],
        "timeout_s": 30,
        "behavior_contract": dict(CONTRACT),
    }
    data.update(over)
    return data


def write_bundle(root, data):
    path = os.path.join(root, "bundle.json")
    canon.atomic_write_json(path, data)
    return path


def report(nonce="n", tests=None, rc=0, collection_errors=None, summary=None,
           framework="unittest"):
    tests = list(tests or [])
    counts = {
        "collected": len(tests) + len(collection_errors or []),
        "passed": sum(1 for test in tests if test["outcome"] == "passed"),
        "failed": sum(1 for test in tests if test["outcome"] == "failed"),
        "errors": sum(1 for test in tests if test["outcome"] == "errored"),
        "skipped": sum(1 for test in tests if test["outcome"] == "skipped"),
        "xfailed": sum(1 for test in tests if test["outcome"] == "xfailed"),
        "xpassed": sum(1 for test in tests if test["outcome"] == "xpassed"),
        "deselected": 0,
    }
    if summary:
        counts.update(summary)
    return {
        "schema": "exec-critic.report/1",
        "nonce": nonce,
        "nonce_source": "fd",
        "framework": framework,
        "started_at": "2026-12-05T00:00:00Z",
        "duration_ms": 1,
        "exit_code": rc,
        "python": {"version": "3.12.0", "implementation": "CPython", "platform": "linux"},
        "summary": counts,
        "collection_errors": list(collection_errors or []),
        "tests": tests,
        "runner": {"version": "1", "errors": [], "truncated": False},
    }


def test_entry(identifier, outcome="passed", exc_type=None, frames=None, phase="test",
               message=""):
    return {
        "id": identifier,
        "file": "tests/test_orders.py",
        "outcome": outcome,
        "phase": phase,
        "exc_type": exc_type,
        "exc_mro": [exc_type] if exc_type else [],
        "message": message,
        "duration_ms": 1,
        "frames": frames or [],
        "frame_owner": None,
        "captured_tail": "",
    }


def frame(path, function="test_sum", line=4):
    return {"file": path, "line": line, "function": function}


def execution_from(report_dict, rc=0, nonce="n", timed_out=False):
    result = proc.RunResult(["python"], rc, b"", b"", timed_out, 1, False)
    execution = model.Execution(result)
    execution.report = report_dict
    execution.nonce = nonce
    execution.nonce_source = "fd"
    return execution


class RepoTestCase(unittest.TestCase):
    """Temp directory + cleanup helpers."""

    def temp_dir(self, prefix="ec-test-"):
        path = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def standard_repo(self, base=None, source=BUG, test=TEST, extra=None, init=INIT):
        base = base or self.temp_dir("ec-repo-")
        repo = os.path.join(base, "repo")
        os.makedirs(repo, exist_ok=True)
        write(repo, "src/shop/__init__.py", init)
        write(repo, "src/shop/orders.py", source)
        write(repo, "tests/test_orders.py", test)
        for rel, text in (extra or {}).items():
            write(repo, rel, text)
        init_repo(repo)
        return base, repo
