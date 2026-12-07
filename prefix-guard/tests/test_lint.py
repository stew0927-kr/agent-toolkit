"""정적 린트 (§8) 테스트."""
from __future__ import annotations

import unittest
from dataclasses import replace

from prefix_guard.lint import (PAIR_RULES, RECORD_RULES, RULES, RuleConfig, apply_rules,
                               filter_for_display, lint_pair, lint_snapshot)
from prefix_guard.models import Policy, Severity, Snapshot
from support import (GREP, MSGS4, READ_FILE, SYS_STATIC, TS1, TS2, WRITE_FILE, pair,
                     parse_record, record, snapshot, usage_record)

POLICY = Policy()


def lint(data, *, config=None, include_snippets=False):
    snap = parse_record(data) if isinstance(data, dict) else data
    snap = replace(snap, seq=1)
    return lint_snapshot(snap, policy=POLICY, config=config,
                         include_snippets=include_snippets)


def ids(findings):
    return [f.rule_id for f in findings]


def first(findings, rule_id):
    for item in findings:
        if item.rule_id == rule_id:
            return item
    raise AssertionError("%s not found in %s" % (rule_id, ids(findings)))


class TestLint(unittest.TestCase):
    def test_l101_below(self) -> None:
        found = lint(record(system="짧음", tools=[]))
        item = first(found, "PG-L101")
        self.assertIs(item.severity, Severity.ERROR)
        self.assertEqual(item.evidence["state"], "below")

    def test_l101_indeterminate(self) -> None:
        found = lint(record(system="가" * 1500, tools=[]))
        item = first(found, "PG-L101")
        self.assertIs(item.severity, Severity.WARNING)
        self.assertEqual(item.evidence["state"], "indeterminate")

    def test_l102_error_when_early(self) -> None:
        system = "2026-12-08T02:27:57Z\n" + SYS_STATIC
        found = lint(record(system=system))
        item = first(found, "PG-L102")
        self.assertIs(item.severity, Severity.ERROR)
        self.assertEqual(item.evidence["pattern_id"], "P01")
        self.assertEqual(item.block, "system")

    def test_l102_info_when_late(self) -> None:
        system = SYS_STATIC + "\n마지막 갱신: 2026-12-08"
        found = lint(record(system=system, messages=[]))
        item = first(found, "PG-L102")
        self.assertIs(item.severity, Severity.INFO)

    def test_l102_pattern_cap(self) -> None:
        system = SYS_STATIC + "\n" + "\n".join("2026-12-0%dT02:27:57Z" % (index % 9 + 1)
                                               for index in range(20))
        found = [f for f in lint(record(system=system)) if f.rule_id == "PG-L102"]
        self.assertLessEqual(len([f for f in found if f.evidence["pattern_id"] == "P01"]), 3)

    def test_l103_tool_definition(self) -> None:
        tools = [READ_FILE, dict(GREP, description="검색 v2.1.0"), WRITE_FILE]
        found = lint(record(tools=tools))
        item = first(found, "PG-L103")
        self.assertEqual(item.evidence["pattern_id"], "P12")
        self.assertIs(item.severity, Severity.INFO)

    def test_l103_severity_uses_aligned(self) -> None:
        uuid = "123e4567-e89b-12d3-a456-426614174000"
        tools = [dict(READ_FILE, description="파일 읽기 " + uuid), GREP]
        found = lint(record(tools=tools))
        item = first(found, "PG-L103")
        self.assertIs(item.severity, Severity.ERROR)
        self.assertEqual(item.evidence["tool_index"], 0)

    def test_l104_unsorted(self) -> None:
        found = lint(record(tools=[dict(GREP, name="b"), dict(READ_FILE, name="a")]))
        item = first(found, "PG-L104")
        self.assertEqual(item.evidence["first_inversion"], 0)
        self.assertIs(item.severity, Severity.WARNING)

    def test_l105_duplicate(self) -> None:
        found = lint(record(tools=[dict(READ_FILE, name="a"),
                                   dict(GREP, name="A")]))
        item = first(found, "PG-L105")
        self.assertIs(item.severity, Severity.ERROR)
        self.assertEqual(item.evidence["count"], 2)

    def test_l106_required_missing(self) -> None:
        tool = {"name": "a", "input_schema": {"type": "object", "properties": {},
                                              "required": ["x"]}}
        item = first(lint(record(tools=[tool])), "PG-L106")
        self.assertEqual(item.evidence["problem"], "required_not_in_properties")
        self.assertIs(item.severity, Severity.ERROR)

    def test_l106_root_type(self) -> None:
        tool = {"name": "a", "input_schema": {"type": "array"}}
        item = first(lint(record(tools=[tool])), "PG-L106")
        self.assertEqual(item.evidence["problem"], "root_type")

    def test_l106_unstable_key(self) -> None:
        tool = {"name": "a", "input_schema": {"type": "object",
                                              "properties": {"а": {"type": "string"}}}}
        item = first(lint(record(tools=[tool])), "PG-L106")
        self.assertEqual(item.evidence["problem"], "unstable_key")
        self.assertIs(item.severity, Severity.WARNING)

    def test_l107_unknown_tool(self) -> None:
        found = lint(record(settings={"tool_choice": "web"}))
        item = first(found, "PG-L107")
        self.assertIs(item.severity, Severity.ERROR)
        self.assertEqual(item.evidence["tool_choice"], "web")
        ok = lint(record(settings={"tool_choice": "auto"}))
        self.assertNotIn("PG-L107", ids(ok))

    def test_l108_request_setting(self) -> None:
        item = first(lint(record(settings={"seed": 42})), "PG-L108")
        self.assertIs(item.severity, Severity.INFO)
        self.assertEqual(item.evidence["keys"], ["seed"])

    def test_l109_no_breakpoint(self) -> None:
        item = first(lint(record()), "PG-L109")
        self.assertIs(item.severity, Severity.INFO)
        with_bp = record(messages=[{"role": "user", "content": "u1",
                                    "cache_control": {"type": "ephemeral"}}])
        self.assertNotIn("PG-L109", ids(lint(with_bp)))

    def test_l110_mid_instruction(self) -> None:
        messages = [{"role": "user", "content": "추가 지시: 짧게"}, MSGS4[0]]
        item = first(lint(record(messages=messages)), "PG-L110")
        self.assertEqual(item.evidence["msg_index"], 0)
        tail = [MSGS4[0], {"role": "user", "content": "추가 지시: 짧게"}]
        self.assertNotIn("PG-L110", ids(lint(record(messages=tail))))

    def test_l201_tools_removed(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, tools=[READ_FILE, GREP]))
        item = first(lint_pair(verdict), "PG-L201")
        self.assertEqual(item.evidence["removed"], ["write_file"])

    def test_l203_compaction(self) -> None:
        verdict, *_ = pair(record(ts=TS1, messages=MSGS4),
                           record(ts=TS2, messages=MSGS4[:2]))
        item = first(lint_pair(verdict), "PG-L203")
        self.assertEqual(item.evidence["kind"], "truncate")

    def test_l204_mid_insert(self) -> None:
        messages = [MSGS4[0], {"role": "system", "content": "추가"}, MSGS4[1], MSGS4[2],
                    MSGS4[3]]
        verdict, *_ = pair(record(ts=TS1, messages=MSGS4),
                           record(ts=TS2, messages=messages))
        item = first(lint_pair(verdict), "PG-L204")
        self.assertEqual(item.evidence["msg_index"], 1)

    def test_l205_settings(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, settings={"effort": "low"}))
        item = first(lint_pair(verdict), "PG-L205")
        self.assertEqual(item.evidence["settings_keys"], ["effort"])

    def test_l206_ttl(self) -> None:
        prev = record(ts="2026-12-08T02:20:00Z", usage=usage_record(500, base_tokens=10))
        cur = record(ts="2026-12-08T02:26:40Z", usage=usage_record(0, base_tokens=10))
        verdict, *_ = pair(prev, cur, ttl_sec=300)
        item = first(lint_pair(verdict), "PG-L206")
        self.assertEqual(item.evidence["ttl_sec"], 300)

    def test_l207_below_break(self) -> None:
        verdict, *_ = pair(record(ts=TS1, system="짧음", tools=[]),
                           record(ts=TS2, system="짧음\n추가", tools=[]))
        item = first(lint_pair(verdict), "PG-L207")
        self.assertEqual(item.evidence["prior_cause"], "system-edit")

    def test_l208_unexplained(self) -> None:
        prev = record(ts=TS1, usage=usage_record(500, base_tokens=10))
        cur = record(ts=TS2, usage=usage_record(0, base_tokens=10))
        verdict, *_ = pair(prev, cur)
        item = first(lint_pair(verdict), "PG-L208")
        self.assertEqual(item.evidence["observed_read"], 0)

    def test_l209_partial(self) -> None:
        prev = record(ts=TS1, messages=MSGS4, usage=usage_record(0, base_tokens=10))
        cur = record(ts=TS2, messages=[MSGS4[0], {"role": "system", "content": "추가"}]
                     + MSGS4[1:], usage=usage_record(1, base_tokens=10))
        verdict, *_ = pair(prev, cur)
        self.assertGreater(verdict.matched_tokens, 2)
        item = first(lint_pair(verdict), "PG-L209")
        self.assertEqual(item.evidence["observed_read"], 1)

    def test_l210_model_switch(self) -> None:
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, model="claude-opus-4-6"))
        item = first(lint_pair(verdict), "PG-L210")
        self.assertIs(item.severity, Severity.INFO)
        self.assertEqual(item.evidence["cur_model"], "claude-opus-4-6")

    def test_disable_and_suppress(self) -> None:
        data = record(tools=[dict(GREP, name="b"), dict(READ_FILE, name="a")])
        config = RuleConfig(disabled=frozenset({"PG-L104"}))
        self.assertNotIn("PG-L104", ids(lint(data, config=config)))
        many = lint(data) * 100
        kept, suppressed = apply_rules(many, RuleConfig(max_per_rule=1))
        self.assertEqual(len(kept), len({f.rule_id for f in many}))
        self.assertEqual(suppressed, len(many) - len(kept))
        displayed, hidden = filter_for_display(kept, RuleConfig(min_severity=Severity.ERROR))
        self.assertEqual(hidden, len([f for f in kept if f.severity is not Severity.ERROR]))
        self.assertTrue(all(f.severity is Severity.ERROR for f in displayed))

    def test_rule_catalog(self) -> None:
        self.assertEqual(len(RULES), 20)
        self.assertEqual(len(RECORD_RULES), 10)
        self.assertEqual(len(PAIR_RULES), 10)
        self.assertEqual(len(set(RULES) & set(RECORD_RULES)), 10)
        sample = lint(record(tools=[dict(GREP, name="b"), dict(READ_FILE, name="a")]))
        verdict, *_ = pair(record(ts=TS1), record(ts=TS2, settings={"effort": "low"}))
        sample += lint_pair(verdict)
        for item in sample:
            self.assertIn(item.rule_id, RULES)
            self.assertIsInstance(item.severity, Severity)
            self.assertTrue(item.message)
        self.assertEqual(RULES["PG-L101"].scope, "record")
        self.assertEqual(RULES["PG-L201"].scope, "pair")


if __name__ == "__main__":
    unittest.main()
