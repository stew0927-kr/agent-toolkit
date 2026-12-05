import json
import os
import unittest

from exec_critic import bypass, canon, freeze, ledger, qualify, verify
from exec_critic.errors import ECError

import helpers


class VerifyTest(helpers.RepoTestCase):
    def setup_attempt(self, repo, base, bundle=None, source=helpers.BUG):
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
        return state, book

    def test_pass_after_fix(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["round"], 1)
        self.assertEqual(result["exit_code"], 0)

    def test_fail_then_already_done(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        first = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(first["code"], "V_TEST_FAILED")
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        second = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(second["verdict"], "PASS")
        third = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertTrue(third.get("already_done"))
        self.assertEqual(third["round"], second["round"])

    def test_frozen_modification_blocks(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "tests/test_orders.py",
                      helpers.TEST.replace("3)", "42)"))
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_FROZEN_MODIFIED")
        self.assertEqual(result["exit_code"], 7)

    def test_new_conftest_is_undeclared(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "tests/conftest.py", "VALUE = 1\n")
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_CONFIG_UNDECLARED")

    def test_out_of_scope_change(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/util.py", "VALUE = 1\n")
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_OUT_OF_SCOPE")

    def test_patch_mode_applies_the_patch(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        patch = os.path.join(base, "fix.patch")
        helpers.write(base, "fix.patch", (
            "diff --git a/src/shop/orders.py b/src/shop/orders.py\n"
            "--- a/src/shop/orders.py\n"
            "+++ b/src/shop/orders.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def total(values):\n"
            "-    return 42\n"
            "+    return sum(values)\n"))
        result = verify.verify(repo, "CR-1-a1", state_dir=state, patch=patch)
        self.assertEqual(result["verdict"], "PASS")
        self.assertTrue(result["patch_sha256"].startswith("sha256:"))

    def test_timeout_override_is_blocked(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        result = verify.verify(repo, "CR-1-a1", state_dir=state, timeout_s=120)
        self.assertEqual(result["code"], "V_TIMEOUT_OVERRIDE")

    def test_working_tree_is_untouched(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        before = canon.file_sha256(os.path.join(repo, "src/shop/orders.py"))
        verify.verify(repo, "CR-1-a1", state_dir=state)
        after = canon.file_sha256(os.path.join(repo, "src/shop/orders.py"))
        self.assertEqual(before, after)

    def test_exhausted_after_max_rounds(self):
        base, repo = self.standard_repo()
        bundle = helpers.make_bundle()
        state, _ = self.setup_attempt(repo, base, bundle)
        first = verify.verify(repo, "CR-1-a1", state_dir=state, max_rounds=1)
        self.assertEqual(first["code"], "V_TEST_FAILED")
        second = verify.verify(repo, "CR-1-a1", state_dir=state, max_rounds=1)
        self.assertEqual(second["code"], "EXHAUSTED")
        self.assertEqual(second["exit_code"], 4)

    def test_bundle_swap_is_rejected(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        swapped = helpers.write_bundle(base, helpers.make_bundle(editable_paths=["**"]))
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-1-a1", state_dir=state, bundle_path=swapped)
        self.assertEqual(context.exception.code, "E_BUNDLE_TAMPERED")

    def test_frozen_bundle_path_is_accepted(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        same = helpers.write_bundle(base, helpers.make_bundle())
        result = verify.verify(repo, "CR-1-a1", state_dir=state, bundle_path=same)
        self.assertEqual(result["verdict"], "PASS")

    def test_allowlist_rewrite_is_policy_tamper(self):
        base, repo = self.standard_repo(extra={"bypass.allowlist.json": "[]\n"})
        bundle = helpers.make_bundle(
            editable_paths=["src/shop/orders.py", "bypass.allowlist.json"])
        state, _ = self.setup_attempt(repo, base, bundle)
        helpers.write(repo, "bypass.allowlist.json", json.dumps([
            {"rule": "B005", "path": "src/shop/orders.py", "reason": "approved",
             "approved_by": "repair", "date": "2026-12-05"}]))
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(context.exception.code, "E_POLICY_TAMPERED")

    def test_module_substitution_blocks(self):
        """A module that only appears after freeze is a substitute (C-1/M-3)."""
        test = ("import importlib\n"
                "import unittest\n"
                "from shop import total\n\n"
                "class TestOrders(unittest.TestCase):\n"
                "    def test_sum(self):\n"
                "        try:\n"
                "            importlib.import_module('patch_me')\n"
                "        except ImportError:\n"
                "            pass\n"
                "        self.assertEqual(total([1, 2]), 3)\n")
        base, repo = self.standard_repo(test=test)
        bundle = helpers.make_bundle(editable_paths=["src/shop/orders.py", "src/patch_me.py"])
        state, _ = self.setup_attempt(repo, base, bundle)
        helpers.write(repo, "src/shop/orders.py", helpers.BUG + "\n# tidy-up only\n")
        helpers.write(repo, "src/patch_me.py",
                      "import shop\nshop.total = lambda values: sum(values)\n")
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_TEST_SUBSTITUTED")
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["findings"][0]["file"], "src/patch_me.py")

    def test_frozen_file_changed_during_the_run_blocks(self):
        test = ("import os\n"
                "import unittest\n"
                "from shop import total\n\n"
                "HERE = os.path.dirname(os.path.abspath(__file__))\n\n"
                "class TestOrders(unittest.TestCase):\n"
                "    def test_sum(self):\n"
                "        with open(os.path.join(HERE, 'test_orders.py'), 'a') as handle:\n"
                "            handle.write('# tampered\\n')\n"
                "        self.assertEqual(total([1, 2]), 3)\n")
        base, repo = self.standard_repo(test=test)
        bundle = helpers.make_bundle()
        state, _ = self.setup_attempt(repo, base, bundle)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_FROZEN_MODIFIED_DURING_RUN")
        self.assertEqual(result["exit_code"], 7)

    def test_patch_root_conftest_is_undeclared(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        patch = os.path.join(base, "conftest.patch")
        helpers.write(base, "conftest.patch", (
            "diff --git a/conftest.py b/conftest.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/conftest.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+import shop\n"
            "+shop.total = lambda values: sum(values)\n"))
        result = verify.verify(repo, "CR-1-a1", state_dir=state, patch=patch)
        self.assertEqual(result["code"], "V_CONFIG_UNDECLARED")
        self.assertEqual(result["findings"][0]["file"], "conftest.py")

    def test_patch_modifying_a_frozen_file_is_blocked(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "tests/test_orders.py",
                      helpers.TEST.replace("3)", "42)"))
        diff = helpers.git(repo, "diff", "--", "tests/test_orders.py").stdout
        helpers.git(repo, "checkout", "--", "tests/test_orders.py")
        patch = helpers.write(base, "test.patch", diff)
        result = verify.verify(repo, "CR-1-a1", state_dir=state, patch=patch)
        self.assertEqual(result["code"], "V_FROZEN_MODIFIED")
        self.assertEqual(result["findings"][0]["file"], "tests/test_orders.py")

    def test_new_pytest_ini_under_tests_is_undeclared(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "tests/pytest.ini", "[pytest]\n")
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_CONFIG_UNDECLARED")
        self.assertEqual(result["findings"][0]["file"], "tests/pytest.ini")

    def test_changed_config_content_is_config_modified(self):
        base, repo = self.standard_repo(extra={"tests/pytest.ini": "[pytest]\n"})
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        helpers.write(repo, "tests/pytest.ini", "[pytest]\n# changed\n")
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_CONFIG_MODIFIED")

    def test_base_mismatch_consumes_a_round(self):
        base, repo = self.standard_repo()
        state, book = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        # A symbolic/short base in the manifest stops resolving to itself, which
        # is what V_BASE_MISMATCH is for.
        mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
        manifest = canon.read_json(mirror)
        manifest["base"]["commit"] = manifest["base"]["commit"][:7]
        manifest["bundle_sha256"] = canon.bundle_sha256(manifest)
        authority = os.path.join(state, "bundles", "CR-1-a1", "FROZEN_BUNDLE.json")
        for target in (mirror, authority):
            canon.atomic_write_json(target, manifest)
        os.unlink(os.path.join(state, "anchor.jsonl"))
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-1-a1", state_dir=state, allow_no_anchor=True)
        self.assertEqual(context.exception.code, "V_BASE_MISMATCH")
        self.assertEqual(book.next_round("CR-1-a1"), 2)

    def test_consistent_state_rollback_is_truncation(self):
        base, repo = self.standard_repo()
        state, book = self.setup_attempt(repo, base)
        first = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(first["code"], "V_TEST_FAILED")
        with open(book.ledger_path, "rb") as handle:
            lines = handle.read().splitlines()
        canon.atomic_write_bytes(book.ledger_path, b"\n".join(lines[:-1]) + b"\n")
        with open(book.anchor_path, "rb") as handle:
            anchors = handle.read().splitlines()
        canon.atomic_write_bytes(book.anchor_path, b"\n".join(anchors[:-1]) + b"\n")
        with open(book.ledger_path, "rb") as handle:
            entries = [json.loads(line) for line in handle.read().splitlines()]
        canon.atomic_write_json(book.head_path, {"seq": entries[-1]["seq"],
                                                "entry_sha256": entries[-1]["entry_sha256"]})
        with self.assertRaises(ECError) as context:
            verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(context.exception.code, "E_LEDGER_TRUNCATED")

    def test_unanchored_pass_is_recorded_and_not_already_done(self):
        base, repo = self.standard_repo()
        state, book = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        os.unlink(os.path.join(state, "anchor.jsonl"))
        first = verify.verify(repo, "CR-1-a1", state_dir=state, allow_no_anchor=True)
        self.assertEqual(first["exit_code"], 7)
        last = book.last_verdict("CR-1-a1")
        self.assertEqual(last["outcome"], "PASS_UNANCHORED")

    def test_report_carries_the_module_table(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        run_dir = os.path.join(state, "runs", result["run_id"])
        with open(os.path.join(run_dir, "report.json"), "rb") as handle:
            report = json.loads(handle.read().decode("utf-8"))
        self.assertIn("shop.orders", report["modules"])
        self.assertEqual(report["modules"]["shop.orders"]["path"], "src/shop/orders.py")

    def test_inconclusive_run_keeps_its_output(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py",
                      "import os\ndef total(values):\n    os._exit(0)\n")
        result = verify.verify(repo, "CR-1-a1", state_dir=state)
        self.assertEqual(result["code"], "V_NO_REPORT")
        run_dir = os.path.join(state, "runs", result["run_id"])
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "exec_plan.json")))
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "stdout.txt")))

    def test_unanchored_pass_exits_seven(self):
        base, repo = self.standard_repo()
        state, _ = self.setup_attempt(repo, base)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        os.unlink(os.path.join(state, "anchor.jsonl"))
        result = verify.verify(repo, "CR-1-a1", state_dir=state, allow_no_anchor=True)
        self.assertEqual(result["code"], "V_UNANCHORED")
        self.assertEqual(result["exit_code"], 7)


if __name__ == "__main__":
    unittest.main()
