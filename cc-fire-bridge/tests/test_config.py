import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge.config import Config, find_config_path, load_config
from cc_fire_bridge.errors import CfbError


class ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def make(self, name="cfg", **overrides):
        repo = support.make_root(self.tmp, name=f"repo-{name}")
        return support.write_config(repo, **overrides)

    def test_cf01_full_example(self):
        path = self.make("cf01", **{
            "executor.cloud.routine_id": "r-1",
            "budget.enabled": True,
        })
        config = load_config(path)
        self.assertEqual(config.bridge.version, 1)
        self.assertEqual(config.repo.allow_dirty, True)
        self.assertEqual(config.ledger.db, "ledger.db")
        self.assertEqual(config.local.timeout_sec, 60)
        self.assertEqual(config.limits.per_task_per_hour, 30)
        self.assertEqual(config.budget.model, "free-local")
        self.assertEqual(config.journal.timeout_sec, 20)
        self.assertEqual(config.redaction.max_capture_bytes, 1048576)

    def test_cf02_missing_file(self):
        with self.assertRaises(CfbError) as ctx:
            load_config(self.tmp / "nope" / "bridge.toml")
        self.assertEqual(ctx.exception.code, "CFB-E101")

    def test_cf03_unknown_key(self):
        path = self.make("cf03", **{"bridge.unknown": 1})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E103")

    def test_cf04_bad_type(self):
        path = self.make("cf04", **{"executor.local.timeout_sec": "abc"})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E104")

    def test_cf05_missing_repo(self):
        path = self.make("cf05", omit=["repo.path"])
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E105")

    def test_cf06_bad_default_mode(self):
        path = self.make("cf06", **{"bridge.default_mode": "remote"})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf07_plain_http_remote(self):
        path = self.make("cf07", **{"executor.cloud.base_url": "http://api.example.com"})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf08_loopback_http_allowed(self):
        path = self.make("cf08", **{
            "executor.cloud.base_url": "http://127.0.0.1:9",
            "executor.cloud.allow_insecure_loopback": True,
        })
        self.assertEqual(load_config(path).cloud.base_url, "http://127.0.0.1:9")

    def test_cf09_secret_in_config(self):
        path = self.make("cf09", **{"executor.cloud.token_env": "sk-" + "z" * 24})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf10_ledger_inside_repo(self):
        repo = support.make_root(self.tmp, name="repo-cf10")
        path = support.write_config(repo, ledger_dir=repo / "inner")
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf11_body_extra_array(self):
        path = self.make("cf11", **{"executor.cloud.body_extra_json": "[1]"})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E104")

    def test_cf12_bad_extra_pattern(self):
        path = self.make("cf12", **{"redaction.extra_patterns": ["("]})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf13_defaults(self):
        path = self.make("cf13", omit=["bridge.actor", "budget.enabled"])
        config = load_config(path)
        self.assertEqual(config.bridge.reconcile_after_min, 20)
        self.assertEqual(config.cloud.token_env, "CFB_CLOUD_TOKEN")
        self.assertEqual(config.journal.db, "")
        self.assertEqual(config.local.args, ("-p", "--output-format", "json"))

    def test_cf14_config_sha256(self):
        path = self.make("cf14")
        first = load_config(path).sha256
        second = load_config(path).sha256
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_cf15_config_precedence(self):
        explicit = self.make("cf15a")
        env_cfg = self.make("cf15b")
        cwd = Path(explicit).parent
        (cwd / "bridge.toml").write_text(Path(explicit).read_text(encoding="utf-8"),
                                         encoding="utf-8")
        found = find_config_path(str(explicit),
                                 env={"CFB_CONFIG": str(env_cfg)})
        self.assertEqual(os.path.realpath(found), os.path.realpath(explicit))

    def test_cf16_actor_precedence(self):
        path = self.make("cf16", **{"bridge.actor": "from-config"})
        config = load_config(path)
        self.assertEqual(config.actor({"CFB_ACTOR": "from-env"}), "from-env")
        self.assertEqual(config.actor({}), "from-config")
        config2 = load_config(self.make("cf16b", **{"bridge.actor": ""}))
        self.assertEqual(config2.actor({}), "local-user")

    def test_cf17_journal_settings(self):
        path = self.make("cf17")
        config = load_config(path)
        self.assertEqual(config.journal.db, "")
        self.assertEqual(config.journal.timeout_sec, 20)
        bad = self.make("cf17b", **{"journal.timeout_sec": 3})
        with self.assertRaises(CfbError) as ctx:
            load_config(bad)
        self.assertEqual(ctx.exception.code, "CFB-E109")

    def test_cf18_base_url_userinfo(self):
        path = self.make("cf18", **{
            "executor.cloud.base_url": "https://user:pass@api.example.com"})
        with self.assertRaises(CfbError) as ctx:
            load_config(path)
        self.assertEqual(ctx.exception.code, "CFB-E109")


if __name__ == "__main__":
    unittest.main()
