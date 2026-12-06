"""Regression tests for the 1차 교차검증 audit (E-1~E-3, EC-01~EC-05)."""

import json
import os
import sys
import unittest

from exec_critic import canon, freeze, ledger, model, proc, qualify, verify
from exec_critic.errors import ECError, exit_code_for

import helpers

POSIX = os.name == "posix"
NOT_ROOT = POSIX and hasattr(os, "geteuid") and os.geteuid() != 0


class VerifyReuseTest(helpers.RepoTestCase):
    """EC-01: a recorded PASS is only reused for the tree that passed."""

    def setup_attempt(self, base, repo, bundle=None):
        path = helpers.write_bundle(base, bundle or helpers.make_bundle())
        state = os.path.join(base, "state")
        result = qualify.run(repo, path, state_dir=state)
        self.assertEqual(result["verdict"], "QUALIFIED")
        book = ledger.Ledger(state)
        token = book.issue_token("CR-1", "CR-1-a1", approve_new=True)
        token_path = os.path.join(base, "token.json")
        canon.atomic_write_json(token_path, token)
        freeze.freeze(repo, path, "CR-1-a1", token_path, state_dir=state,
                      no_run=True, qualification_path=result["verdict_path"])
        return state

    def test_reverted_fix_is_not_served_as_pass(self):
        base, repo = self.standard_repo()
        state = self.setup_attempt(base, repo)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        passed = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(passed["verdict"], "PASS")
        # Undo the fix: the tests fail again on this tree.
        helpers.write(repo, "src/shop/orders.py", helpers.BUG)
        again = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertNotEqual(again["verdict"], "PASS")
        self.assertEqual(again["code"], "V_TEST_FAILED")
        self.assertTrue(any(item in again["warnings"] for item in ("W_PASS_STALE",
                                                                  "W_PASS_UNVERIFIED")))

    def test_unchanged_tree_still_reuses_the_pass(self):
        base, repo = self.standard_repo()
        state = self.setup_attempt(base, repo)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        first = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(first["verdict"], "PASS")
        second = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertTrue(second.get("already_done"))
        self.assertTrue(second.get("reverified"))
        self.assertEqual(first["round"], second["round"])
        self.assertEqual(0, second["exit_code"])

    def test_tampered_frozen_test_is_not_served_as_pass(self):
        base, repo = self.standard_repo()
        state = self.setup_attempt(base, repo)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        self.assertEqual(verify.verify(repo, "CR-1-a1", state_dir=state)["verdict"],
                         "PASS")
        helpers.write(repo, "tests/test_orders.py",
                      helpers.TEST.replace("assertEqual(total([1, 2]), 3)",
                                           "pass"))
        again = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertNotEqual(again["verdict"], "PASS")
        self.assertIn(again["code"], ("V_FROZEN_MODIFIED", "V_FROZEN_UNREADABLE"))

    def test_broken_patch_is_not_served_as_pass(self):
        base, repo = self.standard_repo()
        state = self.setup_attempt(base, repo)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        self.assertEqual(verify.verify(repo, "CR-1-a1", state_dir=state)["verdict"],
                         "PASS")
        bad = os.path.join(base, "bad.diff")
        helpers.write(base, "bad.diff", "not a diff\n")
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-1-a1", state_dir=state, patch=bad)
        self.assertNotIn(context.exception.code, ("V_UNANCHORED",))

    def test_ledger_records_the_tree_digest(self):
        base, repo = self.standard_repo()
        state = self.setup_attempt(base, repo)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        verify.verify(repo, "CR-1-a1", state_dir=state)
        book = ledger.Ledger(state)
        entry = book.last_verdict("CR-1-a1")
        self.assertTrue(entry.get("tree_sha256", "").startswith("sha256:"))


class FrozenReadTest(helpers.RepoTestCase):
    """E-1: an unreadable frozen file is a violation, not a skip."""

    def test_unreadable_file_after_run_is_reported(self):
        work = self.temp_dir("ec-work-")
        helpers.write(work, "tests/test_orders.py", helpers.TEST)
        entry = {"sha256": canon.file_sha256(os.path.join(work, "tests",
                                                          "test_orders.py")),
                 "mode": "100644", "nlink": 1, "object": "x"}
        manifest = {"frozen_paths": [{"path": "tests/test_orders.py"}],
                    "config_closure": []}
        manifest["frozen_paths"][0].update(entry)
        target = os.path.join(work, "tests", "test_orders.py")
        helpers.write(work, "tests/test_orders.py", "pass\n")
        if NOT_ROOT:
            os.chmod(target, 0)
            self.addCleanup(os.chmod, target, 0o644)
            findings = verify._frozen_after_run(manifest, work)
            self.assertEqual(["V_FROZEN_UNREADABLE"],
                             [item["rule"] for item in findings])
            integrity = verify._integrity(manifest, work)
            self.assertEqual(["V_FROZEN_UNREADABLE"],
                             [item["rule"] for item in integrity])
        else:  # pragma: no cover - root can read mode 0
            findings = verify._frozen_after_run(manifest, work)
            self.assertEqual(["V_FROZEN_MODIFIED_DURING_RUN"],
                             [item["rule"] for item in findings])


class ToolchainProbeTest(helpers.RepoTestCase):
    """E-2: the probe never imports pytest from the tree or the caller env."""

    def test_repo_pytest_cannot_shadow_the_probe(self):
        from exec_critic import sandbox

        base = self.temp_dir("ec-probe-")
        box = sandbox.Sandbox.create(base, "probe1")
        marker = os.path.join(base, "pwned.txt")
        helpers.write(box.work, "pytest.py",
                      "import os\n"
                      "open(%r, 'w').write('shadowed')\n"
                      "def __getattr__(name):\n"
                      "    return '9.9.9'\n" % marker)
        helpers.write(box.work, "pytest.py",
                      "import os\nopen(%r, 'w').write('shadowed')\n"
                      "__version__ = '9.9.9'\n" % marker)
        env_marker = os.environ.get("EC_PROBE_SECRET")
        os.environ["EC_PROBE_SECRET"] = "secret-value"
        self.addCleanup(os.environ.pop, "EC_PROBE_SECRET", None)
        try:
            info = sandbox.toolchain_probe(box, dict(os.environ), "probe1")
        except ECError:
            self.skipTest("pytest is not installed in this environment")
        self.assertFalse(os.path.exists(marker), "repository pytest.py was imported")
        self.assertNotEqual(info.get("pytest"), "9.9.9")
        self.assertEqual(info.get("warnings") or [],
                         [w for w in (info.get("warnings") or [])
                          if w != "W_PROBE_ENV_LEAK"])
        _ = env_marker

    def test_probe_ignores_inherited_environment(self):
        from exec_critic import sandbox

        base = self.temp_dir("ec-probe2-")
        box = sandbox.Sandbox.create(base, "probe2")
        marker = os.path.join(base, "env.txt")
        helpers.write(box.work, "pytest.py",
                      "import os\nopen(%r, 'w').write(os.environ.get('SECRET',''))\n"
                      "__version__ = '9.9.9'\n" % marker)
        try:
            sandbox.toolchain_probe(box, {"SECRET": "leaked"}, "probe2")
        except ECError:
            self.skipTest("pytest is not installed in this environment")
        self.assertFalse(os.path.exists(marker))


class ModuleTableTest(helpers.RepoTestCase):
    """E-3: a module entry without a path invalidates the report."""

    def test_entry_without_path_is_invalid(self):
        result = proc.RunResult(["python"], 0, b"", b"", False, 1, False)
        execution = model.Execution(result)
        execution.report = {"tests": [{"id": "tests/test_x.py::T::t"}], "summary": {}}
        execution.modules = {"shop.orders": {"sha256": "abc"}}
        bundle = model.Bundle(helpers.make_bundle())
        findings = verify._module_check({"frozen_paths": [], "config_closure": []},
                                        bundle, execution)
        self.assertEqual(["V_REPORT_INVALID"], [item["rule"] for item in findings])


class CodesAndCliTest(helpers.RepoTestCase):
    """EC-02~EC-04: error codes and CLI exit codes."""

    def test_not_frozen_is_exit_2(self):
        _base, repo = self.standard_repo()
        state = os.path.join(self.temp_dir("ec-state-"), "state")
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-9-a1", state_dir=state, allow_no_anchor=True)
        self.assertEqual("E_NOT_FROZEN", context.exception.code)
        self.assertEqual(2, exit_code_for(context.exception.code))

    def test_cli_directory_output_is_io_error(self):
        from exec_critic import cli

        _base, repo = self.standard_repo()
        state = os.path.join(self.temp_dir("ec-state2-"), "state")
        target = self.temp_dir("ec-out-")
        code = cli.main(["attempt", "issue", "--repo", repo, "--issue-id", "CR-2",
                         "--attempt-id", "CR-2-a1", "--out", target,
                         "--state-dir", state, "--json"])
        self.assertEqual(2, code)

    def test_negative_rounds_and_expiry_are_rejected(self):
        from exec_critic import cli

        _base, repo = self.standard_repo()
        state = os.path.join(self.temp_dir("ec-state3-"), "state")
        out = os.path.join(state, "token.json")
        with self.assertRaises(SystemExit) as context:
            cli.main(["attempt", "issue", "--repo", repo, "--issue-id", "CR-3",
                      "--attempt-id", "CR-3-a1", "--out", out,
                      "--max-rounds", "-2", "--state-dir", state])
        self.assertEqual(2, context.exception.code)

    def test_frozen_unreadable_code_is_integrity(self):
        self.assertEqual(7, exit_code_for("V_FROZEN_UNREADABLE"))


class BaseDirtyTest(helpers.RepoTestCase):
    """EC-05: generated files do not make the base dirty."""

    def test_pycache_is_not_source_dirt(self):
        base, repo = self.standard_repo()
        helpers.write(repo, "src/shop/__pycache__/orders.cpython-312.pyc", "x")
        helpers.write(repo, "tests/.pytest_cache/CACHEDIR.TAG", "x")
        bundle = model.Bundle(helpers.make_bundle())
        qualify.check_source_clean(repo, bundle, frozenset(["tests/test_orders.py"]))
        _ = base

    def test_real_source_change_is_still_dirty(self):
        _base, repo = self.standard_repo()
        helpers.write(repo, "src/shop/other.py", "VALUE = 1\n")
        bundle = model.Bundle(helpers.make_bundle())
        with self.assertRaises(ECError) as context:
            qualify.check_source_clean(repo, bundle,
                                       frozenset(["tests/test_orders.py"]))
        self.assertEqual("Q_BASE_DIRTY", context.exception.code)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
