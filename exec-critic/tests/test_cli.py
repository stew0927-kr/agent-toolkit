import json
import os
import subprocess
import sys
import unittest

import helpers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin", "exec-critic")


class CliTest(helpers.RepoTestCase):
    def invoke(self, args, env_extra=None):
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        env.update(env_extra or {})
        result = subprocess.run([sys.executable, BIN] + list(args),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env)
        return result

    def attempt(self, base, repo, bundle_path, max_rounds=5):
        state = os.path.join(base, "state")
        token = os.path.join(base, "token.json")
        issued = self.invoke(["attempt", "issue", "--repo", repo, "--issue-id", "CR-1",
                              "--attempt-id", "CR-1-a1", "--out", token,
                              "--state-dir", state])
        self.assertEqual(issued.returncode, 0, issued.stderr)
        frozen = self.invoke(["freeze", "--repo", repo, "--bundle", bundle_path,
                              "--attempt", "CR-1-a1", "--token", token,
                              "--state-dir", state])
        return state, frozen

    def test_version(self):
        result = self.invoke(["version"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("exec-critic", result.stdout)

    def test_usage_error_exit_two(self):
        result = self.invoke(["qualify"])
        self.assertEqual(result.returncode, 2)

    def test_qualify_json_is_pure(self):
        base, repo = self.standard_repo()
        bundle = helpers.write_bundle(base, helpers.make_bundle())
        result = self.invoke(["qualify", "--repo", repo, "--bundle", bundle, "--json",
                              "--state-dir", os.path.join(base, "state")])
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["verdict"], "QUALIFIED")

    def test_full_flow_exit_codes(self):
        base, repo = self.standard_repo()
        bundle = helpers.write_bundle(base, helpers.make_bundle())
        state, frozen = self.attempt(base, repo, bundle)
        self.assertEqual(frozen.returncode, 0, frozen.stderr)
        failing = self.invoke(["verify", "--repo", repo, "--attempt", "CR-1-a1",
                               "--state-dir", state])
        self.assertEqual(failing.returncode, 1)
        helpers.write(repo, "src/shop/orders.py", helpers.FIX)
        passing = self.invoke(["verify", "--repo", repo, "--attempt", "CR-1-a1",
                               "--state-dir", state])
        self.assertEqual(passing.returncode, 0, passing.stdout + passing.stderr)
        status = self.invoke(["status", "--repo", repo, "--state-dir", state, "--json"])
        self.assertEqual(status.returncode, 0)
        self.assertEqual(json.loads(status.stdout)["last"]["outcome"], "PASS")
        audit = self.invoke(["audit", "--repo", repo])
        self.assertEqual(audit.returncode, 0, audit.stdout)

    def test_audit_block_exits_one(self):
        base, repo = self.standard_repo()
        bundle = helpers.write_bundle(base, helpers.make_bundle())
        state, frozen = self.attempt(base, repo, bundle)
        helpers.write(repo, "tests/test_orders.py", helpers.TEST.replace("3)", "42)"))
        result = self.invoke(["audit", "--repo", repo])
        self.assertEqual(result.returncode, 1)

    def test_tampered_ledger_exits_eight(self):
        base, repo = self.standard_repo()
        bundle = helpers.write_bundle(base, helpers.make_bundle())
        state, frozen = self.attempt(base, repo, bundle)
        ledger_path = os.path.join(state, "ledger.jsonl")
        with open(ledger_path, "rb") as handle:
            data = handle.read().splitlines()
        with open(ledger_path, "wb") as handle:
            handle.write(b"\n".join(data[:-1]) + b"\n")
        result = self.invoke(["verify", "--repo", repo, "--attempt", "CR-1-a1",
                              "--state-dir", state])
        self.assertEqual(result.returncode, 8)

    def test_plan_only_writes_no_state(self):
        base, repo = self.standard_repo()
        bundle = helpers.write_bundle(base, helpers.make_bundle())
        state = os.path.join(base, "state")
        result = self.invoke(["qualify", "--repo", repo, "--bundle", bundle,
                              "--plan-only", "--state-dir", state])
        self.assertEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(state))

    def test_selftest_list(self):
        result = self.invoke(["selftest", "--list"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("00_base_pass", result.stdout)


if __name__ == "__main__":
    unittest.main()
