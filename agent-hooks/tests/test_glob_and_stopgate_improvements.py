"""agent-hooks 개선 회귀 테스트.

- 설정의 glob 오타(빈 문자 클래스 등)가 정규식 컴파일 예외로 훅을 실패시키지 않는다.
- `stop_gate`의 사용자 정규식이 깨졌을 때 "내부 오류"가 아니라 설정 오류로 알린다.
"""

from __future__ import annotations

import unittest

from agent_hooks.config import Config
from agent_hooks.globs import any_match, match_glob
from agent_hooks.guards import Decision, stop_gate


class GlobRobustnessTests(unittest.TestCase):
    def test_empty_character_class_does_not_raise(self) -> None:
        # re는 "^a[]b$"를 컴파일하지 못한다 — 매칭은 예외 없이 답을 내야 한다.
        self.assertFalse(match_glob("a[]b", "/tmp/other"))
        self.assertFalse(match_glob("[!]", "/tmp/x"))

    def test_reversed_range_does_not_raise(self) -> None:
        self.assertFalse(match_glob("[z-a].txt", "/tmp/x.txt"))

    def test_literal_fallback_still_matches_literal_name(self) -> None:
        self.assertTrue(match_glob("a[]b", "/tmp/a[]b"))

    def test_normal_patterns_unchanged(self) -> None:
        self.assertTrue(match_glob("**/.devstream", "/home/u/proj/sub/.devstream"))
        self.assertTrue(match_glob("*.py", "/home/u/proj/app.py"))
        self.assertFalse(match_glob("*.py", "/home/u/proj/app.pyc"))

    def test_any_match_survives_bad_pattern_and_keeps_looking(self) -> None:
        self.assertEqual(any_match(["a[]b", "*.secret"], "/x/y.secret"), "*.secret")


class StopGatePatternTests(unittest.TestCase):
    def _config(self, **overrides) -> Config:
        return Config.from_dict({"stop_gate": overrides})

    message = "DONE: ok\nEVIDENCE: pytest -q"

    def test_broken_done_pattern_reports_configuration_not_internal_error(self) -> None:
        config = self._config(done_pattern="DONE: (")
        decision = stop_gate({"last_assistant_message": self.message}, config)
        self.assertEqual(decision.action, "deny")
        self.assertEqual(decision.rule, "stop-missing-evidence")
        self.assertIn("설정 정규식", " ".join(decision.reasons))
        self.assertNotIn("내부 오류", " ".join(decision.reasons))

    def test_valid_patterns_still_pass(self) -> None:
        config = self._config()
        decision = stop_gate({"last_assistant_message": self.message}, config)
        self.assertEqual(decision.action, "allow")


if __name__ == "__main__":
    unittest.main()
