"""config.py 테스트 — 기본값, 검증, 상대 경로 해석, 환경변수."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cron_guard.config import Config, load_config
from cron_guard.errors import ConfigError


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, self._old_cwd)

    def write(self, data) -> Path:
        path = self.dir / "cron-guard.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_defaults_without_file(self) -> None:
        config = load_config()
        self.assertEqual(config.default_grace_sec, 300)
        self.assertEqual(config.display_tz, "Asia/Seoul")
        self.assertTrue(config.db_path.endswith(os.path.join("data", "cron-guard.db")))
        self.assertIsNone(config.source_path)
        self.assertEqual(config.policy().failure_threshold, 3)

    def test_full_file(self) -> None:
        self.write(
            {
                "version": 1,
                "db_path": "state/x.db",
                "display_tz": "UTC",
                "busy_timeout_ms": 1000,
                "default_grace_sec": 60,
                "failure_threshold": 2,
                "critical_failure_threshold": 4,
                "stale_critical_multiplier": 2.5,
                "stdout_tail_bytes": 100,
                "stderr_tail_bytes": 200,
                "outbox": {
                    "max_attempts": 3,
                    "base_backoff_sec": 10,
                    "max_backoff_sec": 600,
                    "claim_ttl_sec": 60,
                    "timeout_sec": 2.5,
                    "webhook_url": "https://example.com/hook",
                },
                "board": {"recent_runs": 7},
            }
        )
        config = load_config()
        self.assertEqual(config.db_path, str((self.dir / "state/x.db").resolve()))
        self.assertEqual(config.board_recent_runs, 7)
        self.assertEqual(config.outbox.webhook_url, "https://example.com/hook")
        self.assertEqual(config.policy().stale_critical_multiplier, 2.5)
        self.assertEqual(config.tz().utcoffset(None).total_seconds(), 0)

    def test_unknown_keys(self) -> None:
        self.write({"nope": 1})
        with self.assertRaises(ConfigError):
            load_config()
        self.write({"outbox": {"nope": 1}})
        with self.assertRaises(ConfigError):
            load_config()
        self.write({"board": {"nope": 1}})
        with self.assertRaises(ConfigError):
            load_config()

    def test_type_validation(self) -> None:
        for payload in (
            {"busy_timeout_ms": "fast"},
            {"busy_timeout_ms": 0},
            {"failure_threshold": 0},
            {"stale_critical_multiplier": 0.5},
            {"critical_failure_threshold": 1, "failure_threshold": 3},
            {"version": 2},
            {"db_path": ""},
            {"outbox": {"max_attempts": 0}},
            {"outbox": {"timeout_sec": 0}},
        ):
            self.write(payload)
            with self.assertRaises(ConfigError):
                load_config()

    def test_db_override(self) -> None:
        self.write({"db_path": "a.db"})
        config = load_config(db_override="other.db")
        self.assertEqual(config.db_path, str((self.dir / "other.db").resolve()))

    def test_env_config_and_db(self) -> None:
        path = self.dir / "env.json"
        path.write_text('{"db_path": "env.db"}', encoding="utf-8")
        with mock.patch.dict(os.environ, {"CRON_GUARD_CONFIG": str(path)}):
            self.assertEqual(load_config().db_path, str((self.dir / "env.db").resolve()))
        with mock.patch.dict(os.environ, {"CRON_GUARD_DB": str(self.dir / "direct.db")}):
            self.assertTrue(load_config().db_path.endswith("direct.db"))

    def test_explicit_missing(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(str(self.dir / "missing.json"))

    def test_as_dict(self) -> None:
        self.write({"default_grace_sec": 10})
        data = load_config().as_dict()
        self.assertEqual(data["default_grace_sec"], 10)
        self.assertIn("outbox", data)

    def test_policy_defaults(self) -> None:
        policy = Config().policy()
        self.assertEqual(policy.failure_threshold, 3)
        self.assertEqual(policy.critical_failure_threshold, 5)


if __name__ == "__main__":
    unittest.main()
