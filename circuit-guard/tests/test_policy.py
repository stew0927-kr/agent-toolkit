"""T20~T24 — 정책·설정 검증."""

from __future__ import annotations

import json
import os
import unittest

from tests.helpers import TempDirMixin, make_guard

from circuit_guard.errors import ConfigError, ConfigIssue
from circuit_guard.policy import (BreakerPolicy, RetryPolicy, from_dict, validate_policy,
                                  validate_retry)


class PolicyTests(unittest.TestCase):
    def test_t20_slow_after_ge_timeout(self) -> None:
        issues = validate_policy(BreakerPolicy(slow_after=10.0, timeout=10.0))
        self.assertEqual([i.code for i in issues], ["CG-E103"])

    def test_t21_retry_without_idempotent(self) -> None:
        issues = validate_retry(RetryPolicy(max_attempts=2, idempotent=False))
        self.assertEqual([i.code for i in issues], ["CG-E109"])

    def test_t22_allow_unsafe_retry_warns(self) -> None:
        guard = make_guard(BreakerPolicy(minimum_calls=100))
        policy = RetryPolicy(max_attempts=2, idempotent=False, allow_unsafe_retry=True,
                             base_delay=0.001, jitter="none")
        result = guard.invoke(lambda: 1, name="s", retry=policy)
        self.assertIn("CG-W012", result.warnings)
        self.assertIs(result.outcome, result.outcome.SUCCESS)
        guard.close(wait=False)

    def test_t23_probe_ttl_not_above_max_elapsed(self) -> None:
        issues = validate_policy(BreakerPolicy(probe_ttl=20.0, max_elapsed=30.0))
        self.assertIn("CG-E104", [i.code for i in issues])

    def test_t24_config_collects_all_issues(self) -> None:
        raw = {
            "version": 1,
            "breakers": {
                "a": {"failure_rate": 2.0, "unknown_key": 1, "window": {"kind": "weird"}},
            },
            "retry_overrides": {"b": {"max_attempts": 0}},
        }
        config, issues = from_dict(raw)
        codes = {i.code for i in issues}
        self.assertIn("CG-E101", codes)
        self.assertIn("CG-E102", codes)
        self.assertIn("CG-E108", codes)
        self.assertIn("CG-E106", codes)
        self.assertGreaterEqual(len(issues), 4)


class ConfigLoadTests(TempDirMixin, unittest.TestCase):
    def test_t24b_bad_json_reports_e107(self) -> None:
        path = os.path.join(self.tmpdir, "bad.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        from circuit_guard.policy import load
        _config, issues = load(path)
        self.assertTrue(issues)
        self.assertIn(issues[0].code, ("CG-E102", "CG-E107"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
