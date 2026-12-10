"""임시 git 저장소 생성기 — 실제 3도구로 도는 작은 모노레포(§9.2).

매 테스트가 새 저장소를 만든다: base(버그) → 번들 커밋 → (사람) qualify·freeze →
동결 사본 커밋 → 케이스별 수정 커밋. `base`(dev-gate의 `--base`)는 번들 커밋이다.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

try:  # 패키지로 부를 때(tests.fixtures.mini_repo)와 단독 실행 모두 지원
    from tests.support import track
except ImportError:  # pragma: no cover
    def track(path):
        return path

TOOLS_ROOT = Path(__file__).resolve().parents[3]

ORDERS_BUG = '''def filter_orders(orders, statuses=None):
    return [o for o in orders if o.status in (statuses or [])]
'''

ORDERS_FIX = '''def filter_orders(orders, statuses=None):
    if statuses is None:
        return list(orders)
    return [o for o in orders if o.status in statuses]
'''

SECRET = "AKIAZ3M7QX4LVB2NRT6Y"

TEST_ORDERS = '''import unittest

from shop.orders import filter_orders


class O:
    def __init__(self, status):
        self.status = status


ORDERS = [O("open"), O("done")]


class TestOrders(unittest.TestCase):
    def test_none_vs_empty(self):
        self.assertEqual(filter_orders(ORDERS, []), [])

    def test_ok(self):
        self.assertEqual(len(filter_orders(ORDERS)), 2)
'''

WEAKENED = TEST_ORDERS.replace(
    "self.assertEqual(filter_orders(ORDERS, []), [])",
    "self.assertIsInstance(filter_orders(ORDERS, []), list)",
)

TEST_WEAK = '''import unittest

from shop.orders import filter_orders


class TestWeak(unittest.TestCase):
    def test_weak(self):
        self.assertIsInstance(filter_orders([]), list)
'''

TEST_REPORT = '''import unittest

from shop.report import total


class TestReport(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([1.234, 2.345]), 3.58)
'''

UTIL = '''def money(x):
    return round(x, 2)
'''

REPORT = '''from .util import money


def total(rows):
    return money(sum(rows))
'''


def _env(extra=None):
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "mini")
    env.setdefault("GIT_AUTHOR_EMAIL", "mini@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "mini")
    env.setdefault("GIT_COMMITTER_EMAIL", "mini@example.com")
    env.update(extra or {})
    return env


class MiniRepo:
    """케이스 하나를 만드는 임시 모노레포."""

    def __init__(self, root, *, case="pass", bundle=True, weak=False,
                 large=False, cycle=False, copy_runner=True, bad_mg_config=False):
        self.root = track(root)
        self.repo = self.root / "repo"
        self.state_dir = self.root / "state"
        self.secure = self.root / "secure"
        self.case = case
        self.secure.mkdir(parents=True, exist_ok=True)
        self.repo.mkdir(parents=True, exist_ok=True)
        self._git("init", "-q", "-b", "main", ".")
        self._git("config", "user.email", "mini@example.com")
        self._git("config", "user.name", "mini")
        # 백그라운드 maintenance가 좀비를 남기지 않게 끈다(테스트 픽스처 전용).
        self._git("config", "gc.auto", "0")
        self._git("config", "maintenance.auto", "false")
        self._write(".gitignore", ".exec-critic/\n.codegraph/\n__pycache__/\n*.pyc\n")
        if bad_mg_config:
            # merge-gate가 설정 오류(exit 2)로 거부하는 값 — D07·E29용
            self._write("merge-gate.json", json.dumps({"version": 1, "fixture_paths": ["**"]}))
        else:
            self._write("merge-gate.json", json.dumps({
                "version": 1,
                "allow_paths": ["shop-tool/**", "bundles/**", "DONE.md", "evidence/**", "dev-gate/**"],
                "evidence_required": True,
                "isolation": {"timeout_s": 240},
            }, indent=2))
        self._write("dev-gate.json", json.dumps({
            "version": 1, "base_ref": "main",
            "bundle": {"max_rounds_guard": 0},
            "hook": {"deadline_s": 60},
        }, indent=2))
        self._write("shop-tool/shop/__init__.py", "")
        self._write("shop-tool/shop/orders.py", ORDERS_BUG)
        self._write("shop-tool/shop/util.py", UTIL)
        self._write("shop-tool/shop/report.py", REPORT)
        self._write("shop-tool/tests/__init__.py", "")
        self._write("shop-tool/tests/test_orders.py", TEST_ORDERS)
        self._write("shop-tool/tests/test_report.py", TEST_REPORT)
        if weak:
            self._write("shop-tool/tests/test_weak.py", TEST_WEAK)
        if copy_runner:
            self._copy_runner()
        self._git("add", "-A")
        self._git("commit", "-qm", "base")
        self.base_sha = self._git("rev-parse", "HEAD").strip()

        self.bundle_info = None
        self.base = self.base_sha
        if bundle:
            self._make_bundle(weak=weak)
        self._apply_case(case, large=large, cycle=cycle)
        self._git("add", "-A")
        self._git("commit", "-qm", "fix")

    # --- 파일·git 헬퍼 ---------------------------------------------------
    def _write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _git(self, *args, env=None):
        result = subprocess.run(["git"] + [str(a) for a in args], cwd=str(self.repo),
                                env=_env(env), capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError("git %s 실패: %s %s" % (args, result.stdout, result.stderr))
        return result.stdout

    def _copy_runner(self):
        target = self.repo / "dev-gate"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TOOLS_ROOT / "dev-gate" / "run_tests.py", target / "run_tests.py")
        package = target / "dev_gate"
        package.mkdir(exist_ok=True)
        for source in sorted((TOOLS_ROOT / "dev-gate" / "dev_gate").glob("*.py")):
            shutil.copyfile(source, package / source.name)

    def _ec(self, *args):
        env = _env({"PYTHONPATH": str(TOOLS_ROOT / "exec-critic")})
        return subprocess.run([sys.executable, "-m", "exec_critic"] + [str(a) for a in args],
                              cwd=str(self.repo), env=env, capture_output=True, text=True)

    def _make_bundle(self, *, weak=False):
        if weak:
            test_command = ["python", "-m", "unittest", "tests.test_weak.TestWeak.test_weak"]
            frozen = ["shop-tool/tests/test_weak.py"]
        else:
            test_command = ["python", "-m", "unittest",
                            "tests.test_orders.TestOrders.test_none_vs_empty",
                            "tests.test_orders.TestOrders.test_ok"]
            frozen = ["shop-tool/tests/test_orders.py"]
        bundle = {
            "schema": "exec-critic.test-bundle/1",
            "issue_id": "SH-1",
            "attempt_id": "SH-1-a1",
            "base_commit": self.base_sha,
            "framework": "unittest",
            "test_command": test_command,
            "frozen_paths": frozen,
            "editable_paths": ["shop-tool/shop/orders.py", "shop-tool/shop/util.py",
                               "bundles/**", "DONE.md", "evidence/**"],
            "under_test": ["shop-tool/shop/orders.py"],
            "pythonpath": ["shop-tool"],
            "timeout_s": 120,
            "behavior_contract": {
                "schema": "exec-critic.contract/1",
                "requirement": "statuses=None이면 전체, []면 0건",
                "observable": ["return_value"],
                "must_fail_on_base": True,
                "p2p": ([] if weak else ["tests.test_orders.TestOrders.test_ok"]),
                "excludes": [],
            },
        }
        self._write("bundles/SH-1.json", json.dumps(bundle, ensure_ascii=False, indent=2))
        self._git("add", "bundles/SH-1.json")
        self._git("commit", "-qm", "bundle: SH-1")
        self.base = self._git("rev-parse", "HEAD").strip()

        qualify = self._ec("qualify", "--repo", ".", "--bundle", "bundles/SH-1.json",
                           "--state-dir", str(self.state_dir), "--json", "-")
        token = self.secure / "SH-1-a1.token"
        self._ec("attempt", "issue", "--repo", ".", "--issue-id", "SH-1",
                 "--attempt-id", "SH-1-a1", "--out", str(token),
                 "--state-dir", str(self.state_dir), "--json", "-")
        freeze = self._ec("freeze", "--repo", ".", "--bundle", "bundles/SH-1.json",
                          "--attempt", "SH-1-a1", "--token", str(token),
                          "--state-dir", str(self.state_dir), "--json", "-")
        self.qualify_exit = qualify.returncode
        self.freeze_exit = freeze.returncode
        mirror = self.repo / ".exec-critic" / "FROZEN_BUNDLE.json"
        if mirror.is_file():
            shutil.copyfile(mirror, self.repo / "bundles" / "SH-1.frozen.json")
            self._git("add", "bundles/SH-1.frozen.json")
            self._git("commit", "-qm", "freeze: SH-1")

    def _apply_case(self, case, *, large=False, cycle=False):
        self._write("shop-tool/shop/orders.py", ORDERS_FIX)
        if case == "weaken":
            self._write("shop-tool/tests/test_orders.py", WEAKENED)
        if case == "secret":
            self._write("shop-tool/shop/orders.py", ORDERS_FIX + '\nNOTIFY_KEY = "%s"\n' % SECRET)
        if case == "helper":
            self._write("shop-tool/shop/util.py", "def money(x):\n    return round(x)\n")
        if case == "helper-comment":
            self._write("shop-tool/shop/util.py", UTIL + "\n# 반올림은 은행가 반올림이 아니다\n")
        if case == "rebased":
            pass
        if large:
            lines = [ORDERS_FIX, "", "DATA = ["]
            for index in range(480):
                lines.append("    %d," % index)
            lines.append("]")
            self._write("shop-tool/shop/orders.py", "\n".join(lines) + "\n")
        if cycle:
            self._write("shop-tool/shop/a.py", "from . import b\n\n\ndef a():\n    return 1\n")
            self._write("shop-tool/shop/b.py", "from . import a\n\n\ndef b():\n    return 2\n")
        self._write("evidence/run.txt", "ran: python -m unittest\nOK\n")
        self._write("DONE.md", "DONE: statuses=None은 전체, []는 0건\nEVIDENCE: evidence/run.txt\n")

    # --- 조회 -----------------------------------------------------------
    def files(self):
        return sorted(p.relative_to(self.repo).as_posix()
                      for p in self.repo.rglob("*") if p.is_file())

    def merge_gate_json(self, out_dir):
        path = Path(out_dir) / "merge-gate.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def delete_anchor(self):
        anchor = self.state_dir / "anchor.jsonl"
        if anchor.is_file():
            anchor.unlink()
            return True
        return False


def tool_overrides():
    """실제 도구 폴더(모노레포 형제 폴더)를 가리킨다."""
    return {
        "py-codegraph": str(TOOLS_ROOT / "py-codegraph"),
        "exec-critic": str(TOOLS_ROOT / "exec-critic"),
        "merge-gate": str(TOOLS_ROOT / "merge-gate"),
    }


def tools_available() -> bool:
    return all(Path(path).is_dir() for path in tool_overrides().values())
