"""circuit-guard 개선 회귀 테스트.

`json.load`는 `NaN`/`Infinity`를 받아들인다. 예전 `_is_number`는 이를 유한 수로 봐서
`"timeout": NaN` 같은 설정이 검증을 통과했고, 그 순간 타임아웃·개방 시간이 전부 무력화됐다.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from circuit_guard import policy


def _issues(config):
    return policy.validate_config(config)


class NonFiniteConfigTests(unittest.TestCase):
    def test_nan_timeout_is_rejected(self):
        config, parse_issues = policy.from_dict({"breakers": {"x": {"timeout": float("nan")}}})
        keys = {issue.key for issue in parse_issues + _issues(config)}
        self.assertIn("breakers.x.timeout", keys)

    def test_infinite_open_duration_is_rejected(self):
        config, parse_issues = policy.from_dict({"breakers": {"x": {"open_duration": float("inf")}}})
        keys = {issue.key for issue in parse_issues + _issues(config)}
        self.assertIn("breakers.x.open_duration", keys)

    def test_nan_in_json_file_is_rejected_on_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guard.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('{"breakers": {"x": {"timeout": NaN, "max_elapsed": 30}}}')
            config, issues = policy.load(path)
        codes = {issue.code for issue in issues}
        self.assertIn("CG-E102", codes)
        self.assertTrue(any("timeout" in issue.key for issue in issues))

    def test_finite_values_still_pass(self):
        config, issues = policy.from_dict({"breakers": {"x": {"timeout": 5.0, "slow_after": 2.0, "max_elapsed": 30.0}}})
        self.assertEqual([], issues)
        self.assertEqual([], _issues(config))

    def test_is_number_rejects_bool_and_huge_int(self):
        self.assertFalse(policy._is_number(True))
        self.assertFalse(policy._is_number(float("nan")))
        self.assertFalse(policy._is_number(float("inf")))
        self.assertFalse(policy._is_number(10 ** 400))
        self.assertTrue(policy._is_number(3))
        self.assertTrue(policy._is_number(0.5))


if __name__ == "__main__":
    unittest.main()
