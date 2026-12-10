"""test_gate_q3 — 출처 검증 (22)."""
from __future__ import annotations

import unittest

from tests.support import default_policy, make_root, parse, write

from mem_intake import drift, gate
from mem_intake.models import Severity, add_days, add_hours

NOW = "2026-12-11T00:00:00Z"
TEXT = ("배포 전에는 반드시 테스트를 실행한다\n"
        "deploy every Tuesday at noon\n"
        "첫 줄\n"
        "둘째 줄에 인용이 있다\n")


class TestGateQ3(unittest.TestCase):
    def setUp(self):
        self.root = make_root(self)
        self.policy = default_policy(self.root)
        write(self.root, "s.md", TEXT)

    def _reader(self, rel):
        return drift.read_source(self.root, rel,
                                 max_bytes=self.policy.drift.max_file_bytes)

    def _q3(self, obj, *, policy=None, now=NOW):
        pol = policy or self.policy
        c = parse(obj, policy=pol, now=now)
        return gate.check_q3(c, pol, now=now, reader=self._reader)

    def _rule(self, **kw):
        obj = {"subject": "deploy.rule.release", "claim": "배포는 화요일에 한다",
               "kind": "rule", "layer": "L3",
               "verified_at": "2026-12-10T00:00:00Z"}
        obj.update(kw)
        return obj

    def test_T_Q3_01_rule_no_source(self):
        found = self._q3(self._rule())
        self.assertEqual([f.code for f in found], ["Q301"])
        self.assertEqual(found[0].severity, Severity.BLOCK)

    def test_T_Q3_02_rule_path_only(self):
        found = self._q3(self._rule(source={"path": "s.md"}))
        self.assertEqual([f.code for f in found], ["Q301"])
        self.assertEqual(found[0].field, "source.quote")

    def test_T_Q3_03_rule_complete(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"}))
        self.assertEqual(found, [])

    def test_T_Q3_04_fact_no_source(self):
        found = self._q3({"subject": "deploy.fact.day", "claim": "배포는 화요일이다",
                          "kind": "fact", "verified_at": "2026-12-10T00:00:00Z"})
        self.assertEqual([f.code for f in found], ["Q301"])

    def test_T_Q3_05_state_no_source(self):
        found = self._q3({"subject": "deploy.state.result", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-10T00:00:00Z"})
        self.assertEqual(found, [])

    def test_T_Q3_06_state_quote_not_found(self):
        found = self._q3({"subject": "deploy.state.result", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-10T00:00:00Z",
                          "source": {"path": "s.md", "quote": "존재하지 않는 문장"}})
        self.assertEqual([f.code for f in found], ["Q302"])

    def test_T_Q3_07_quote_missing_detail(self):
        found = self._q3(self._rule(source={"path": "s.md", "quote": "원문에 없는 인용"}))
        self.assertEqual([f.code for f in found], ["Q302"])
        self.assertIn("일치 구간 없음", found[0].detail)

    def test_T_Q3_08_whitespace_only(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포  전에는  반드시 테스트를 실행한다"}))
        self.assertEqual(found, [])

    def test_T_Q3_09_case_only(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "DEPLOY EVERY TUESDAY AT NOON"}))
        self.assertEqual(found, [])

    def test_T_Q3_10_across_newline(self):
        found = self._q3({"subject": "deploy.state.result", "claim": "배포가 성공했다",
                          "kind": "state", "verified_at": "2026-12-10T00:00:00Z",
                          "source": {"path": "s.md", "quote": "첫 줄 둘째 줄에 인용이"}})
        self.assertEqual(found, [])

    def test_T_Q3_11_quote_too_short(self):
        found = self._q3(self._rule(source={"path": "s.md", "quote": "가나다라마바사"}))
        self.assertEqual([f.code for f in found], ["Q301"])
        self.assertIn("7자", found[0].detail)

    def test_T_Q3_12_escape_path(self):
        found = self._q3(self._rule(source={"path": "../x.md", "quote": "아무 관련 없는 문장이다"}))
        self.assertEqual([f.code for f in found], ["Q303"])

    def test_T_Q3_13_missing_file(self):
        found = self._q3(self._rule(source={"path": "nope.md", "quote": "아무 관련 없는 문장이다"}))
        self.assertEqual([f.code for f in found], ["Q303"])

    def test_T_Q3_14_directory(self):
        write(self.root, "dir/keep.txt", "x")
        found = self._q3(self._rule(source={"path": "dir", "quote": "아무 관련 없는 문장이다"}))
        self.assertEqual([f.code for f in found], ["Q303"])

    def test_T_Q3_15_too_large(self):
        (self.root / "big.md").write_bytes(b"a" * (8 * 1024 * 1024 + 1))
        found = self._q3(self._rule(source={"path": "big.md", "quote": "아무 관련 없는 문장이다"}))
        self.assertEqual([f.code for f in found], ["Q303"])
        self.assertIn("too_large", found[0].hint + found[0].detail
                      + str(getattr(found[0], "detail", "")))

    def test_T_Q3_16_sha_mismatch(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다",
            "sha256": "0" * 64}))
        self.assertEqual([f.code for f in found], ["Q304"])

    def test_T_Q3_17_sha_match(self):
        sha = drift.read_source(self.root, "s.md",
                                max_bytes=self.policy.drift.max_file_bytes).sha256
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다",
            "sha256": sha}))
        self.assertEqual(found, [])

    def test_T_Q3_18_future_verified(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"},
            verified_at=add_hours(NOW, 25)))
        self.assertEqual([f.code for f in found], ["Q306"])

    def test_T_Q3_19_within_tolerance(self):
        found = self._q3(self._rule(source={
            "path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"},
            verified_at=add_hours(NOW, 20)))
        self.assertEqual(found, [])

    def test_T_Q3_20_stale_verified_caps_ttl(self):
        obj = self._rule(source={"path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"},
                         verified_at=add_days(NOW, -366))
        c = parse(obj, policy=self.policy, now=NOW)
        findings = gate.check_q3(c, self.policy, now=NOW, reader=self._reader)
        self.assertEqual([f.code for f in findings], ["Q307"])
        ttl = gate.resolve_ttl(parse({"subject": "deploy.fact.day",
                                      "claim": "배포는 화요일이다", "kind": "fact",
                                      "verified_at": add_days(NOW, -366)},
                                     policy=self.policy, now=NOW),
                               self.policy, findings)
        self.assertLessEqual(int(ttl), 14)

    def test_T_Q3_21_rule_inferred(self):
        found = self._q3(self._rule(
            confidence="inferred",
            source={"path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"}))
        self.assertEqual([f.code for f in found], ["Q305"])

    def test_T_Q3_22_preference_inferred_allowed(self):
        obj = {"subject": "team.preference.review", "claim": "리뷰는 작은 단위로 자주 한다",
               "kind": "preference", "confidence": "inferred",
               "verified_at": "2026-12-10T00:00:00Z",
               "source": {"path": "s.md", "quote": "배포 전에는 반드시 테스트를 실행한다"}}
        c = parse(obj, policy=self.policy, now=NOW)
        self.assertEqual(gate.check_q3(c, self.policy, now=NOW, reader=self._reader), [])
        self.assertIn("W806", [f.code for f in gate.check_structure(c, self.policy)])


if __name__ == "__main__":
    unittest.main()
