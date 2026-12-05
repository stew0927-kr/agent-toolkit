import json
import os
import unittest

from exec_critic import canon, freeze, ledger, model, objects, qualify
from exec_critic.errors import ECError

import helpers


class FreezeTest(helpers.RepoTestCase):
    def prepare(self, repo, base, bundle=None):
        path = helpers.write_bundle(base, bundle or helpers.make_bundle())
        result = qualify.run(repo, path, state_dir=os.path.join(base, "state"))
        self.assertEqual(result["verdict"], "QUALIFIED")
        book = ledger.Ledger(os.path.join(base, "state"))
        token = book.issue_token("CR-1", "CR-1-a1", approve_new=True)
        token_path = os.path.join(base, "token.json")
        canon.atomic_write_json(token_path, token)
        return path, token_path, result

    def test_freeze_writes_manifest_objects_and_mirror(self):
        base, repo = self.standard_repo()
        path, token, result = self.prepare(repo, base)
        frozen = freeze.freeze(repo, path, "CR-1-a1", token,
                               state_dir=os.path.join(base, "state"),
                               no_run=True, qualification_path=result["verdict_path"])
        self.assertEqual(frozen["verdict"], "FROZEN")
        mirror = os.path.join(repo, ".exec-critic", "FROZEN_BUNDLE.json")
        manifest = canon.read_json(mirror)
        self.assertEqual(manifest["bundle_sha256"], frozen["bundle_sha256"])
        store = objects.ObjectStore(os.path.join(base, "state"))
        for entry in manifest["frozen_paths"]:
            self.assertTrue(store.exists(entry["object"]))

    def test_closure_covers_helper_outside_tests(self):
        base, repo = self.standard_repo(
            extra={"helpers/expected.py": "EXPECTED = 3\n"},
            test=("import unittest\nfrom shop import total\n"
                  "from expected import EXPECTED\n\n"
                  "class TestOrders(unittest.TestCase):\n"
                  "    def test_sum(self):\n"
                  "        self.assertEqual(total([1, 2]), EXPECTED)\n"))
        bundle = helpers.make_bundle(pythonpath=["src", "tests", "helpers"])
        path, token, result = self.prepare(repo, base, bundle)
        freeze.freeze(repo, path, "CR-1-a1", token,
                      state_dir=os.path.join(base, "state"), no_run=True,
                      qualification_path=result["verdict_path"])
        manifest = canon.read_json(os.path.join(repo, ".exec-critic",
                                                "FROZEN_BUNDLE.json"))
        closure = {entry["path"]: entry for entry in manifest["config_closure"]}
        self.assertIn("helpers/expected.py", closure)

    def test_inventory_records_conftest(self):
        base, repo = self.standard_repo(extra={"tests/conftest.py": "VALUE = 1\n"})
        path, token, result = self.prepare(repo, base)
        freeze.freeze(repo, path, "CR-1-a1", token,
                      state_dir=os.path.join(base, "state"), no_run=True,
                      qualification_path=result["verdict_path"])
        manifest = canon.read_json(os.path.join(repo, ".exec-critic",
                                                "FROZEN_BUNDLE.json"))
        self.assertIn("tests/conftest.py", manifest["config_inventory"]["present"])
        closure = {entry["path"] for entry in manifest["config_closure"]}
        self.assertIn("tests/conftest.py", closure)

    def test_runtime_dependency_is_frozen(self):
        """A dynamically imported oracle is frozen even though no AST sees it (M-3)."""
        test = ("import importlib\n"
                "import unittest\n"
                "from shop import total\n\n"
                "oracle = importlib.import_module('helpers.oracle')\n\n"
                "class TestOrders(unittest.TestCase):\n"
                "    def test_sum(self):\n"
                "        self.assertEqual(total([1, 2]), oracle.expected())\n")
        base, repo = self.standard_repo(
            test=test, extra={"helpers/oracle.py": "def expected():\n    return 3\n"},
            init="from .orders import total\n")
        bundle = helpers.make_bundle(pythonpath=["src", "tests"])
        path, token, result = self.prepare(repo, base, bundle)
        freeze.freeze(repo, path, "CR-1-a1", token,
                      state_dir=os.path.join(base, "state"), no_run=True,
                      qualification_path=result["verdict_path"])
        manifest = canon.read_json(os.path.join(repo, ".exec-critic",
                                                "FROZEN_BUNDLE.json"))
        closure = {entry["path"]: entry for entry in manifest["config_closure"]}
        self.assertIn("helpers/oracle.py", closure)
        self.assertEqual(closure["helpers/oracle.py"]["reason"], "runtime_module")

    def test_manifest_records_the_bundle_digest(self):
        base, repo = self.standard_repo()
        path, token, result = self.prepare(repo, base)
        freeze.freeze(repo, path, "CR-1-a1", token,
                      state_dir=os.path.join(base, "state"), no_run=True,
                      qualification_path=result["verdict_path"])
        manifest = canon.read_json(os.path.join(repo, ".exec-critic",
                                                "FROZEN_BUNDLE.json"))
        self.assertEqual(manifest["bundle_digest"],
                         qualify.bundle_digest(model.Bundle.load(path)))

    def test_inventory_records_hashes(self):
        base, repo = self.standard_repo(extra={"tests/pytest.ini": "[pytest]\n"})
        path, token, result = self.prepare(repo, base)
        freeze.freeze(repo, path, "CR-1-a1", token,
                      state_dir=os.path.join(base, "state"), no_run=True,
                      qualification_path=result["verdict_path"])
        manifest = canon.read_json(os.path.join(repo, ".exec-critic",
                                                "FROZEN_BUNDLE.json"))
        hashes = manifest["config_inventory"]["hashes"]
        self.assertIn("tests/pytest.ini", hashes)

    def test_freeze_is_idempotent(self):
        base, repo = self.standard_repo()
        path, token, result = self.prepare(repo, base)
        state = os.path.join(base, "state")
        first = freeze.freeze(repo, path, "CR-1-a1", token, state_dir=state,
                              no_run=True, qualification_path=result["verdict_path"])
        second = freeze.freeze(repo, path, "CR-1-a1", token, state_dir=state,
                               no_run=True, qualification_path=result["verdict_path"])
        self.assertTrue(second.get("idempotent"))
        self.assertEqual(first["bundle_sha256"], second["bundle_sha256"])

    def test_token_is_required(self):
        base, repo = self.standard_repo()
        path = helpers.write_bundle(base, helpers.make_bundle())
        with self.assertRaises(ECError) as context:
            freeze.freeze(repo, path, "CR-1-a1", None,
                          state_dir=os.path.join(base, "state"))
        self.assertEqual(context.exception.code, "E_ATTEMPT_REQUIRES_TOKEN")

    def test_forged_qualification_is_rejected(self):
        base, repo = self.standard_repo()
        path, token, result = self.prepare(repo, base)
        with open(result["verdict_path"], "rb") as handle:
            verdict = json.loads(handle.read().decode("utf-8"))
        verdict.pop("qualification_hmac")
        forged_dir = os.path.join(base, "state", "runs", "forged")
        os.makedirs(forged_dir, exist_ok=True)
        canon.atomic_write_json(os.path.join(forged_dir, "verdict.json"), verdict)
        with self.assertRaises(ECError) as context:
            freeze.freeze(repo, path, "CR-1-a1", token,
                          state_dir=os.path.join(base, "state"), no_run=True,
                          qualification_path=os.path.join(forged_dir, "verdict.json"))
        self.assertEqual(context.exception.code, "E_QUALIFICATION_INVALID")


if __name__ == "__main__":
    unittest.main()
