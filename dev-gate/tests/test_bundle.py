"""번들 탐색·동결 커밋 규칙·미러·exec-critic 인자(§6.4, E06·E08)."""

from __future__ import annotations

import json
import tempfile
import unittest

from dev_gate import bundle as bundle_mod
from dev_gate.config import parse_config
from dev_gate.errors import DGError
from dev_gate.units import Change

from tests import support
from tests.support import FakeRepo


def cfg_for(repo):
    return parse_config({"version": 1}, repo=str(repo))


class Discovery(support.TempCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.repo = FakeRepo(self.root)
        self.cfg = cfg_for(self.repo.repo)
        self.changes = [Change("tool-a/tool_a/mod.py", "M")]

    def test_finds_bundle_from_changes(self):
        info, checks = bundle_mod.discover(self.repo.repo, self.cfg, self.changes,
                                           bundle_arg="bundles/S-1.json",
                                           mb=self.repo.base_sha, mode="ci")
        self.assertIsNotNone(info)
        self.assertEqual(info.issue, "S-1")
        self.assertTrue(any(c.id == "DG-C20" and c.status == "pass" for c in checks))

    def test_no_bundle_caps_warn(self):
        repo = FakeRepo(tempfile.mkdtemp(), bundle=False)
        info, checks = bundle_mod.discover(repo.repo, cfg_for(repo.repo), self.changes,
                                          bundle_arg=None, mb=repo.base_sha, mode="ci")
        self.assertIsNone(info)
        self.assertEqual(checks[0].status, "warn")
        self.assertEqual(checks[0].cap, "warn")

    def test_two_bundles_is_error(self):
        (self.repo.repo / "bundles" / "S-2.json").write_text(json.dumps({"issue_id": "S-2"}))
        changes = [Change("bundles/S-1.json", "M"), Change("bundles/S-2.json", "A")]
        with self.assertRaises(DGError) as ctx:
            bundle_mod.discover(self.repo.repo, self.cfg, changes, bundle_arg=None,
                                mb=self.repo.base_sha, mode="ci")
        self.assertEqual(ctx.exception.code, "DG-U020")

    def test_explicit_missing_bundle_is_usage_error(self):
        with self.assertRaises(DGError) as ctx:
            bundle_mod.discover(self.repo.repo, self.cfg, self.changes,
                                bundle_arg="bundles/none.json", mb=self.repo.base_sha, mode="ci")
        self.assertEqual(ctx.exception.code, "DG-U030")

    def test_mirror_is_used_when_no_committed_bundle(self):
        repo = FakeRepo(tempfile.mkdtemp(), bundle=False)
        mirror = repo.repo / ".exec-critic" / "FROZEN_BUNDLE.json"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_text(json.dumps({"issue_id": "M-1", "attempt_id": "M-1-a1",
                                      "base": {"commit": repo.base_sha}}))
        info, checks = bundle_mod.discover(repo.repo, cfg_for(repo.repo), self.changes,
                                          bundle_arg=None, mb=repo.base_sha, mode="full")
        self.assertIsNotNone(info)
        self.assertEqual(info.issue, "M-1")


class FreezeRules(support.TempCase):
    def test_e06_bundle_changed_after_fix_needs_human(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root, bundle_second_commit=True)
        info, checks = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                           [Change("tool-a/tool_a/mod.py", "M")],
                                           bundle_arg="bundles/S-1.json",
                                           mb=repo.base_sha, mode="ci")
        rule = [c for c in checks if c.id == "DG-C21"][0]
        self.assertEqual(rule.status, "human")
        self.assertIn("규칙1", rule.detail)
        self.assertFalse(info.rule_ok)

    def test_clean_freeze_commit_passes(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        info, checks = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                           [Change("tool-a/tool_a/mod.py", "M")],
                                           bundle_arg="bundles/S-1.json",
                                           mb=repo.base_sha, mode="ci")
        rule = [c for c in checks if c.id == "DG-C21"][0]
        self.assertEqual(rule.status, "pass")

    def test_e08_rebased_base_needs_requalify(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        info, _ = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                      [Change("tool-a/tool_a/mod.py", "M")],
                                      bundle_arg="bundles/S-1.json",
                                      mb=repo.base_sha, mode="ci")
        stale = bundle_mod.BundleInfo(
            issue=info.issue, attempt=info.attempt, path=info.path,
            frozen_copy=info.frozen_copy, base_commit="0" * 40,
            test_ids=info.test_ids, p2p=info.p2p,
            frozen_paths=info.frozen_paths, target_paths=info.target_paths,
            paths=info.paths, from_changes=True,
        )
        updated, check = bundle_mod._check_freeze_commit(repo.repo, stale, repo.base_sha)
        self.assertEqual(check.status, "human")
        self.assertIn("규칙4", check.detail)
        self.assertFalse(updated.rule_ok)

    def test_rule5_two_tool_folders(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        info, _ = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                      [Change("tool-a/tool_a/mod.py", "M")],
                                      bundle_arg="bundles/S-1.json",
                                      mb=repo.base_sha, mode="ci")
        split = bundle_mod.BundleInfo(
            issue=info.issue, attempt=info.attempt, path=info.path,
            frozen_copy=info.frozen_copy, base_commit=info.base_commit,
            test_ids=info.test_ids, p2p=info.p2p,
            frozen_paths=("tool-a/tests/test_a.py",),
            target_paths=("tool-b/tool_b/other.py",),
            paths=info.paths, from_changes=True,
        )
        _, check = bundle_mod._check_freeze_commit(repo.repo, split, repo.base_sha)
        self.assertEqual(check.status, "human")
        self.assertIn("규칙5", check.detail)


class Mirror(support.TempCase):
    def test_restore_and_match(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        info, _ = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                      [Change("tool-a/tool_a/mod.py", "M")],
                                      bundle_arg="bundles/S-1.json",
                                      mb=repo.base_sha, mode="ci")
        check = bundle_mod.restore_mirror(repo.repo, info)
        self.assertIsNone(check)
        self.assertTrue(bundle_mod.mirror_matches(repo.repo, info))

    def test_no_copy_is_warn(self):
        root = tempfile.mkdtemp()
        repo = FakeRepo(root)
        info, _ = bundle_mod.discover(repo.repo, cfg_for(repo.repo),
                                      [Change("tool-a/tool_a/mod.py", "M")],
                                      bundle_arg="bundles/S-1.json",
                                      mb=repo.base_sha, mode="ci")
        info = bundle_mod.BundleInfo(issue="S-1", attempt="S-1-a1", path=info.path,
                                     frozen_copy=None, base_commit=info.base_commit)
        check = bundle_mod.restore_mirror(repo.repo, info)
        self.assertEqual(check.status, "warn")
        self.assertEqual(check.cap, "warn")


class Args(unittest.TestCase):
    def _info(self):
        return bundle_mod.BundleInfo(issue="S-1", attempt="S-1-a1", path="bundles/S-1.json",
                                     frozen_copy="bundles/S-1.frozen.json", base_commit="abc")

    def test_verify_args(self):
        args = bundle_mod.ec_args("verify", self._info(), state_dir="/tmp/state")
        self.assertEqual(args[0], "verify")
        self.assertIn("--attempt", args)
        self.assertIn("/tmp/state", args)
        self.assertNotIn("--token", args)

    def test_qualify_args(self):
        args = bundle_mod.ec_args("qualify", self._info(), state_dir=None)
        self.assertIn("--bundle", args)
        self.assertNotIn("--state-dir", args)

    def test_audit_args(self):
        args = bundle_mod.ec_args("audit", self._info(), state_dir="/tmp/state")
        self.assertEqual(args[0], "audit")
        self.assertNotIn("--state-dir", args)

    def test_never_passes_tokens(self):
        for command in ("verify", "qualify", "audit", "status"):
            args = bundle_mod.ec_args(command, self._info(), state_dir="/tmp/x")
            self.assertNotIn("--token", args)


if __name__ == "__main__":
    unittest.main()
