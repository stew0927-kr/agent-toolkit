"""설정 로드·검증(§5.1)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from dev_gate.config import (
    check_hook_deadline,
    load_config,
    parse_config,
)
from dev_gate.errors import DGError


def write_config(payload) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    handle.write(json.dumps(payload))
    handle.close()
    return handle.name


class Defaults(unittest.TestCase):
    def test_defaults_when_no_file(self):
        root = tempfile.mkdtemp()
        cfg = load_config(None, root)
        self.assertEqual(cfg.version, 1)
        self.assertEqual(cfg.base_ref, "origin/main")
        self.assertEqual(cfg.bundle.dir, "bundles")
        self.assertEqual(cfg.bundle.frozen_copy_suffix, ".frozen.json")
        self.assertEqual(cfg.bundle.max_rounds_guard, 1)
        self.assertEqual(cfg.policy.max_lines, 400)
        self.assertEqual(cfg.policy.cycles_preexisting, "warn")
        self.assertEqual(cfg.hook.deadline_s, 100)
        self.assertEqual(cfg.timeouts.tool_call_s, 120)
        self.assertIn("**/.codegraph/**", cfg.changed.exclude)

    def test_repo_file_is_used(self):
        root = tempfile.mkdtemp()
        (Path(root) / "dev-gate.json").write_text(json.dumps({"version": 1, "base_ref": "main"}))
        cfg = load_config(None, root)
        self.assertEqual(cfg.base_ref, "main")


class UnknownKeys(unittest.TestCase):
    def test_unknown_top_level(self):
        with self.assertRaises(DGError) as ctx:
            parse_config({"version": 1, "policyy": {}})
        self.assertEqual(ctx.exception.code, "DG-E103")

    def test_unknown_section_key(self):
        with self.assertRaises(DGError) as ctx:
            parse_config({"version": 1, "policy": {"max_line": 400}})
        self.assertEqual(ctx.exception.code, "DG-E103")

    def test_unknown_bundle_key(self):
        with self.assertRaises(DGError):
            parse_config({"version": 1, "bundle": {"frozen_suffix": ".x"}})

    def test_unknown_tool_name(self):
        with self.assertRaises(DGError):
            parse_config({"version": 1, "tools": {"pylint": "/x"}})


class Ranges(unittest.TestCase):
    def test_deadline_too_large(self):
        with self.assertRaises(DGError) as ctx:
            parse_config({"version": 1, "hook": {"deadline_s": 300}})
        self.assertEqual(ctx.exception.code, "DG-E103")

    def test_deadline_too_small(self):
        with self.assertRaises(DGError):
            parse_config({"version": 1, "hook": {"deadline_s": 5}})

    def test_max_lines_must_be_positive(self):
        with self.assertRaises(DGError):
            parse_config({"version": 1, "policy": {"max_lines": 0}})

    def test_version_must_be_one(self):
        with self.assertRaises(DGError) as ctx:
            parse_config({"version": 2})
        self.assertEqual(ctx.exception.code, "DG-E101")

    def test_cycles_preexisting_values(self):
        parse_config({"version": 1, "policy": {"cycles_preexisting": "ignore"}})
        with self.assertRaises(DGError):
            parse_config({"version": 1, "policy": {"cycles_preexisting": "block"}})

    def test_nonpy_change_tests_values(self):
        parse_config({"version": 1, "units": {"nonpy_change_tests": "none"}})
        with self.assertRaises(DGError):
            parse_config({"version": 1, "units": {"nonpy_change_tests": "some"}})

    def test_max_rounds_guard_zero_allowed(self):
        cfg = parse_config({"version": 1, "bundle": {"max_rounds_guard": 0}})
        self.assertEqual(cfg.bundle.max_rounds_guard, 0)

    def test_negative_rounds_guard_rejected(self):
        with self.assertRaises(DGError):
            parse_config({"version": 1, "bundle": {"max_rounds_guard": -1}})


class BrokenFiles(unittest.TestCase):
    def test_missing_explicit_file(self):
        with self.assertRaises(DGError):
            load_config("/nonexistent/dev-gate.json", ".")

    def test_broken_json(self):
        path = tempfile.mktemp(suffix=".json")
        Path(path).write_text("{not json")
        with self.assertRaises(DGError) as ctx:
            load_config(path, ".")
        self.assertEqual(ctx.exception.code, "DG-E101")

    def test_nan_rejected(self):
        path = tempfile.mktemp(suffix=".json")
        Path(path).write_text('{"version": 1, "policy": {"max_lines": NaN}}')
        with self.assertRaises(DGError):
            load_config(path, ".")

    def test_too_large_rejected(self):
        path = tempfile.mktemp(suffix=".json")
        Path(path).write_text('{"version": 1, "base_ref": "' + "x" * (1024 * 1024 + 10) + '"}')
        with self.assertRaises(DGError):
            load_config(path, ".")

    def test_top_level_must_be_object(self):
        path = tempfile.mktemp(suffix=".json")
        Path(path).write_text("[]")
        with self.assertRaises(DGError):
            load_config(path, ".")


class HookDeadline(unittest.TestCase):
    def test_matches_agent_hooks_timeout(self):
        root = Path(tempfile.mkdtemp())
        (root / ".claude").mkdir()
        (root / ".claude" / "agent-hooks.json").write_text(json.dumps({
            "stop_gate": {"check_timeout_seconds": 120,
                          "checks": [{"name": "dev-gate", "command": "x", "timeout_seconds": 120}]}
        }))
        cfg = parse_config({"version": 1, "hook": {"deadline_s": 100}}, repo=str(root))
        check_hook_deadline(cfg)

    def test_too_close_to_hook_timeout(self):
        root = Path(tempfile.mkdtemp())
        (root / ".claude").mkdir()
        (root / ".claude" / "agent-hooks.json").write_text(json.dumps({
            "stop_gate": {"check_timeout_seconds": 60}
        }))
        cfg = parse_config({"version": 1, "hook": {"deadline_s": 100}}, repo=str(root))
        with self.assertRaises(DGError) as ctx:
            check_hook_deadline(cfg)
        self.assertEqual(ctx.exception.code, "DG-E110")

    def test_default_when_no_hook_config(self):
        root = Path(tempfile.mkdtemp())
        cfg = parse_config({"version": 1, "hook": {"deadline_s": 100}}, repo=str(root))
        check_hook_deadline(cfg)


class FixturePaths(unittest.TestCase):
    def test_merge_gate_fixture_paths_are_read(self):
        root = Path(tempfile.mkdtemp())
        (root / "merge-gate.json").write_text(json.dumps({"version": 1, "fixture_paths": ["evals/**"]}))
        cfg = parse_config({"version": 1}, repo=str(root))
        self.assertEqual(cfg.merge_gate_fixture_paths(), ("evals/**",))

    def test_broken_merge_gate_json_is_ignored(self):
        root = Path(tempfile.mkdtemp())
        (root / "merge-gate.json").write_text("{broken")
        cfg = parse_config({"version": 1}, repo=str(root))
        self.assertEqual(cfg.merge_gate_fixture_paths(), ())


if __name__ == "__main__":
    unittest.main()
