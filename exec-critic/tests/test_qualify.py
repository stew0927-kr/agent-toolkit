import os
import unittest

from exec_critic import qualify
from exec_critic.errors import ECError

import helpers


class QualifyTest(helpers.RepoTestCase):
    def run_qualify(self, base, repo, bundle=None, **kwargs):
        path = helpers.write_bundle(base, bundle or helpers.make_bundle())
        return qualify.run(repo, path, state_dir=os.path.join(base, "state"), **kwargs)

    def test_base_pass_is_rejected(self):
        base, repo = self.standard_repo(source=helpers.FIX)
        result = self.run_qualify(base, repo)
        self.assertEqual(result["code"], "Q_BASE_PASS")
        self.assertEqual(result["exit_code"], 5)

    def test_clean_failure_qualifies(self):
        base, repo = self.standard_repo()
        result = self.run_qualify(base, repo)
        self.assertEqual(result["verdict"], "QUALIFIED")
        self.assertEqual(result["tier"], "assertion")
        self.assertTrue(result["evidence_ids"])

    def test_dirty_source_is_rejected(self):
        base, repo = self.standard_repo()
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo)
        self.assertEqual(context.exception.code, "Q_BASE_DIRTY")

    def test_untracked_test_file_is_allowed_overlay(self):
        base, repo = self.standard_repo()
        helpers.write(repo, "tests/test_orders.py", helpers.TEST + "\n# comment\n")
        result = self.run_qualify(base, repo)
        self.assertEqual(result["verdict"], "QUALIFIED")

    def test_plan_only_writes_nothing(self):
        from exec_critic import sandbox

        base, repo = self.standard_repo()
        before = sandbox.tree_digest(repo, exclude_prefixes=(".git",))
        result = self.run_qualify(base, repo, plan_only=True)
        self.assertEqual(result["verdict"], "PLANNED")
        self.assertFalse(os.path.exists(os.path.join(base, "state")))
        after = sandbox.tree_digest(repo, exclude_prefixes=(".git",))
        self.assertEqual(before, after)

    def test_scope_conflict(self):
        base, repo = self.standard_repo(
            extra={"src/shop/helpers.py": "def expected():\n    return 3\n"},
            test=("import unittest\nfrom shop import total\n"
                  "from shop.helpers import expected\n\n"
                  "class TestOrders(unittest.TestCase):\n"
                  "    def test_sum(self):\n"
                  "        self.assertEqual(total([1, 2]), expected())\n"))
        bundle = helpers.make_bundle(editable_paths=["src/shop/**"])
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo, bundle)
        self.assertEqual(context.exception.code, "Q_SCOPE_CONFLICT")

    def test_under_test_outside_editable(self):
        base, repo = self.standard_repo(
            extra={"src/shop/other.py": "VALUE = 1\n"})
        bundle = helpers.make_bundle(under_test=["tests/test_orders.py"],
                                     editable_paths=["src/shop/other.py"])
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo, bundle)
        self.assertEqual(context.exception.code, "Q_CONTRACT_INVALID")

    def test_contract_must_fail_on_base(self):
        base, repo = self.standard_repo()
        contract = dict(helpers.CONTRACT)
        contract["must_fail_on_base"] = False
        bundle = helpers.make_bundle(behavior_contract=contract)
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo, bundle)
        self.assertEqual(context.exception.code, "Q_CONTRACT_INVALID")

    def test_frozen_path_must_be_a_test(self):
        base, repo = self.standard_repo()
        bundle = helpers.make_bundle(frozen_paths=["src/shop/orders.py"])
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo, bundle)
        self.assertEqual(context.exception.code, "Q_FROZEN_NOT_TEST")

    def test_runtime_dependency_in_editable_is_a_scope_conflict(self):
        """A dynamically imported oracle inside editable_paths is refused (M-3)."""
        test = ("import importlib\n"
                "import unittest\n"
                "from shop import total\n\n"
                "oracle = importlib.import_module('helpers.oracle')\n\n"
                "class TestOrders(unittest.TestCase):\n"
                "    def test_sum(self):\n"
                "        self.assertEqual(total([1, 2]), oracle.expected())\n")
        base, repo = self.standard_repo(
            test=test, extra={"helpers/oracle.py": "def expected():\n    return 3\n"})
        bundle = helpers.make_bundle(
            pythonpath=["src", "tests"],
            editable_paths=["src/shop/orders.py", "helpers/oracle.py"])
        with self.assertRaises(ECError) as context:
            self.run_qualify(base, repo, bundle)
        self.assertEqual(context.exception.code, "Q_SCOPE_CONFLICT")
        self.assertIn("helpers/oracle.py", context.exception.details.get("files", []))

    def test_rejected_run_keeps_its_output(self):
        base, repo = self.standard_repo()
        bundle = helpers.make_bundle(timeout_s=1)
        helpers.write(repo, "tests/test_orders.py",
                      "import time\nimport unittest\nfrom shop import total\n\n"
                      "class TestOrders(unittest.TestCase):\n"
                      "    def test_sum(self):\n"
                      "        time.sleep(5)\n"
                      "        self.assertEqual(total([1, 2]), 3)\n")
        helpers.git(repo, "add", "-A")
        helpers.git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "slow")
        path = helpers.write_bundle(base, bundle)
        state = os.path.join(base, "state")
        result = qualify.run(repo, path, state_dir=state)
        self.assertEqual(result["code"], "Q_TIMEOUT")
        run_dir = os.path.join(state, "runs", result["run_id"])
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "stdout.txt")))
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "exec_plan.json")))

    def test_writes_qualification_verdict(self):
        base, repo = self.standard_repo()
        result = self.run_qualify(base, repo)
        self.assertTrue(os.path.exists(result["verdict_path"]))
        with open(result["verdict_path"], "rb") as handle:
            self.assertIn(b"qualification_hmac", handle.read())


if __name__ == "__main__":
    unittest.main()
