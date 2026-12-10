"""config.py 테스트 — 병합·검증·탐색."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from agent_hooks.config import (
    DEFAULTS,
    PROFILES,
    Config,
    build,
    config_candidates,
    deep_merge,
    find_config,
    unknown_keys,
    validate,
)
from agent_hooks.errors import ConfigError


class MergeCase(unittest.TestCase):
    def test_deep_merge_keeps_nested_defaults(self):
        merged = deep_merge(DEFAULTS, {"read_first": {"allow_new_files": False}})
        self.assertFalse(merged["read_first"]["allow_new_files"])
        self.assertTrue(merged["read_first"]["enabled"])
        self.assertEqual(DEFAULTS["read_first"]["allow_new_files"], True)

    def test_lists_replace_not_append(self):
        merged = deep_merge(DEFAULTS, {"paths": {"deny": ["x"]}})
        self.assertEqual(merged["paths"]["deny"], ["x"])

    def test_base_not_mutated(self):
        before = json.dumps(DEFAULTS, sort_keys=True)
        deep_merge(DEFAULTS, {"paths": {"deny": []}})
        self.assertEqual(before, json.dumps(DEFAULTS, sort_keys=True))


class BuildCase(unittest.TestCase):
    def test_strict_dev_defaults(self):
        data = build("strict-dev", project_root="/tmp/p")
        self.assertEqual(data["profile"], "strict-dev")
        self.assertEqual(data["edits"], "allow")
        self.assertTrue(data["read_first"]["enabled"])
        self.assertEqual(data["project_root"], os.path.abspath("/tmp/p"))

    def test_readonly_eval_overrides(self):
        data = build("readonly-eval")
        self.assertEqual(data["edits"], "deny")
        self.assertEqual(data["bash"]["mode"], "allowlist")
        self.assertFalse(data["stop_gate"]["enabled"])
        self.assertTrue(data["read_first"]["enabled"] is False)

    def test_overrides_win(self):
        data = build("strict-dev", {"bash": {"mode": "allowlist"}, "profile": "strict-dev"})
        self.assertEqual(data["bash"]["mode"], "allowlist")
        self.assertEqual(data["bash"]["shell_allowlist"], DEFAULTS["bash"]["shell_allowlist"])

    def test_unknown_profile(self):
        with self.assertRaises(ConfigError):
            build("nope")

    def test_profiles_exist(self):
        self.assertEqual(set(PROFILES), {"strict-dev", "readonly-eval"})


class ValidateCase(unittest.TestCase):
    def test_defaults_valid(self):
        self.assertEqual(validate(build("strict-dev")), [])
        self.assertEqual(validate(build("readonly-eval")), [])

    def test_bad_values(self):
        data = build("strict-dev")
        data["edits"] = "maybe"
        data["fail_closed"] = "yes"
        data["bash"]["mode"] = "sometimes"
        data["content"]["bom"] = "loud"
        problems = validate(data)
        self.assertTrue(any("edits" in p for p in problems))
        self.assertTrue(any("fail_closed" in p for p in problems))
        self.assertTrue(any("bash.mode" in p for p in problems))
        self.assertTrue(any("content.bom" in p for p in problems))

    def test_bad_check(self):
        data = build("strict-dev")
        data["stop_gate"]["checks"] = [{"name": "no-command"}]
        self.assertTrue(any("command" in p for p in validate(data)))

    def test_bad_glob_pattern_is_reported(self):
        # 매칭 시점이 아니라 로드 시점에 잡아야 훅이 internal-error로 전원 차단되지 않는다.
        for key, group in (("deny", "paths"), ("allow", "paths"), ("exempt", "read_first")):
            with self.subTest(key=key):
                data = build("strict-dev")
                data[group][key] = ["**/[z-a]/**"]
                problems = validate(data)
                self.assertTrue(any(key in p and "글로브" in p for p in problems), problems)

    def test_unknown_keys(self):
        self.assertEqual(unknown_keys({"read_first": {"nope": 1}, "zzz": 2}), ["read_first.nope", "zzz"])


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg_path = self.root / ".claude" / "agent-hooks.json"
        self.cfg_path.parent.mkdir(parents=True)

    def write(self, data):
        self.cfg_path.write_text(json.dumps(data), encoding="utf-8")

    def test_get_and_severity(self):
        cfg = Config.default("strict-dev", project_root=str(self.root))
        self.assertTrue(cfg.get("read_first.enabled"))
        self.assertEqual(cfg.get("missing.key", "fallback"), "fallback")
        self.assertEqual(cfg.severity("content.nul"), "deny")

    def test_resolve_relative(self):
        cfg = Config.default("strict-dev", project_root=str(self.root))
        self.assertEqual(
            cfg.resolve("state_dir"),
            os.path.join(str(self.root), ".claude", "agent-hooks", "state"),
        )

    def test_resolve_absolute(self):
        cfg = Config.from_dict({"state_dir": "/var/tmp/state"}, project_root=str(self.root))
        self.assertEqual(cfg.resolve("state_dir"), os.path.normpath("/var/tmp/state"))

    def test_from_file_merges(self):
        self.write({"profile": "readonly-eval", "read_first": {"enabled": False}})
        cfg = Config.from_file(self.cfg_path)
        self.assertEqual(cfg.data["edits"], "deny")
        self.assertFalse(cfg.get("read_first.enabled"))

    def test_from_file_unknown_key_warns(self):
        self.write({"profile": "strict-dev", "future_key": {"x": 1}})
        cfg = Config.from_file(self.cfg_path)
        self.assertTrue(any("future_key" in w for w in cfg.warnings))

    def test_from_file_missing(self):
        with self.assertRaises(ConfigError):
            Config.from_file(self.root / "nope.json")

    def test_from_file_broken_json(self):
        self.cfg_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            Config.from_file(self.cfg_path)
        self.assertIn("문법", str(ctx.exception))

    def test_from_file_invalid_values(self):
        self.write({"profile": "nope"})
        with self.assertRaises(ConfigError):
            Config.from_file(self.cfg_path)

    def test_from_file_list_not_object(self):
        self.cfg_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(ConfigError):
            Config.from_file(self.cfg_path)


class FindCase(unittest.TestCase):
    def test_env_explicit_wins(self):
        path = find_config(os.getcwd(), env={"AGENT_HOOKS_CONFIG": "/x/agent-hooks.json"})
        self.assertEqual(path, "/x/agent-hooks.json")

    def test_claude_project_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".claude" / "agent-hooks.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("{}", encoding="utf-8")
            found = find_config(tmp, env={"CLAUDE_PROJECT_DIR": tmp})
            self.assertEqual(found, str(cfg))

    def test_walk_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".claude" / "agent-hooks.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("{}", encoding="utf-8")
            deep = Path(tmp) / "a" / "b" / "c"
            deep.mkdir(parents=True)
            # Windows는 임시 경로가 8.3 단축명(RUNNER~1)로 보일 수 있어 실제 경로로 비교한다.
            self.assertEqual(os.path.realpath(find_config(str(deep), env={})), os.path.realpath(str(cfg)))

    def test_none_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(find_config(tmp, env={}))

    def test_candidates_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            deep = os.path.join(tmp, *(["d"] * 10))
            os.makedirs(deep)
            self.assertLessEqual(len(config_candidates(deep)), 6)


if __name__ == "__main__":
    unittest.main()
