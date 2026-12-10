import json
import math
import tempfile
import unittest
from pathlib import Path

from guarded_step.config import load_config
from guarded_step.errors import ConfigError


def write(tmp: Path, payload) -> str:
    path = tmp / "cfg.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload),
                    encoding="utf-8")
    return str(path)


BASE_STEP = {"breaker": "b1"}


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, payload, **kwargs):
        return load_config(write(self.dir, payload), **kwargs)

    def test_defaults(self):
        cfg = self.load({"version": 1, "steps": {"s1": dict(BASE_STEP)}})
        step = cfg.step("s1")
        self.assertEqual(step.kind, "cmd")
        self.assertFalse(step.pure)
        self.assertEqual(step.retry, 1)
        self.assertEqual(step.max_attempts, 3)
        self.assertEqual(step.lease_ttl_s, 30.0 + 60)
        self.assertEqual(step.budget_ttl_s, 150)
        self.assertIsNone(step.budget)
        self.assertIsNotNone(step.cooldown)

    def test_step_overrides_defaults(self):
        cfg = self.load({"version": 1,
                         "defaults": {"timeout": 5},
                         "steps": {"s1": {"breaker": "b1", "timeout": 20,
                                          "max_elapsed": 60}}})
        self.assertEqual(cfg.step("s1").timeout, 20)

    def test_version_must_be_1(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 2, "steps": {}})
        self.assertEqual(ctx.exception.code, "GS-E101")

    def test_unknown_key_is_error(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {"breaker": "b1", "timout": 3}}})
        self.assertEqual(ctx.exception.code, "GS-E102")
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {}, "extra": 1})
        self.assertEqual(ctx.exception.code, "GS-E102")

    def test_nan_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load('{"version": 1, "defaults": {"timeout": NaN}, "steps": {}}')
        self.assertEqual(ctx.exception.code, "GS-E103")

    def test_float_est_usd_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1",
                "budget": {"job": "J", "model": "m", "est_usd": 0.02}}}})
        self.assertEqual(ctx.exception.code, "GS-E130")
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1",
                "budget": {"job": "J", "model": "m", "est_usd": "1e3"}}}})
        self.assertEqual(ctx.exception.code, "GS-E131")

    def test_e23_cross_validation_errors(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1", "retry": 2, "idempotent": False}}})
        self.assertEqual(ctx.exception.code, "GS-E110")
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1", "kind": "sse", "pure": False,
                "sse": {"url": "https://example.invalid/x"}}}})
        self.assertEqual(ctx.exception.code, "GS-E120")
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "B1"}}})
        self.assertEqual(ctx.exception.code, "GS-E111")

    def test_sse_requires_url_and_env_names(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1", "kind": "sse", "pure": True,
                "sse": {"url": "ftp://x"}}}})
        self.assertEqual(ctx.exception.code, "GS-E122")
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1", "kind": "sse", "pure": True,
                "sse": {"url": "https://x.invalid", "headers_env": {"x-api-key": "sk-123"}}}}})
        self.assertEqual(ctx.exception.code, "GS-E121")

    def test_retry_requires_idempotent(self):
        cfg = self.load({"version": 1, "steps": {"s1": {
            "breaker": "b1", "retry": 2, "idempotent": True}}})
        self.assertEqual(cfg.step("s1").retry, 2)

    def test_budget_ttl_clamped(self):
        cfg = self.load({"version": 1, "steps": {"s1": {
            "breaker": "b1", "max_elapsed": 100000,
            "budget": {"job": "J", "model": "m", "est_usd": "1"}}}})
        self.assertEqual(cfg.step("s1").budget_ttl_s, 86400)

    def test_max_attempts_range(self):
        with self.assertRaises(ConfigError) as ctx:
            self.load({"version": 1, "steps": {"s1": {
                "breaker": "b1", "max_attempts": 21}}})
        self.assertEqual(ctx.exception.code, "GS-E105")

    def test_missing_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config(str(self.dir / "nope.json"))
        self.assertEqual(ctx.exception.code, "GS-E100")

    def test_relative_home_is_config_relative(self):
        cfg = self.load({"version": 1, "home": "state", "steps": {"s1": dict(BASE_STEP)}})
        self.assertEqual(Path(cfg.home), self.dir.resolve() / "state")

    def test_status_thresholds(self):
        cfg = self.load({"version": 1, "steps": {}, "status": {
            "alert_needs_human_per_step": 5, "alert_needs_human_ratio": 0.5,
            "alert_held_streak": 3}})
        self.assertEqual(cfg.status.alert_needs_human_per_step, 5)
        self.assertEqual(cfg.status.alert_held_streak, 3)


if __name__ == "__main__":
    unittest.main()
