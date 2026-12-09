"""test_rules.py — 규칙별 양성 5·음성 3 + 정본 팩 가드 38 (§15.2).

각 케이스는 "이 문장이 이 규칙의 후보가 된다/되지 않는다"만 단언한다.
기대값은 코드가 아니라 이 파일에 하드코딩한다.
"""
from __future__ import annotations

import json
import unittest

import support
from hobble_audit.models import Confidence, FileKind

CLAUDE = FileKind.CLAUDE_MD
SETTINGS = FileKind.SETTINGS
HARNESS = FileKind.HARNESS_CFG
TOOL_DEF = FileKind.TOOL_DEF
AGENT = FileKind.AGENT
SCRIPT = FileKind.SCRIPT


def tools_json(*tools) -> str:
    return json.dumps({"tools": list(tools)}, ensure_ascii=False, indent=2)


def tool(name, desc, **extra):
    item = {"name": name, "description": desc}
    item.update(extra)
    return item


# --------------------------------------------------------------------------
# 양성 5 / 음성 3
# --------------------------------------------------------------------------
POSITIVE = {
    "verify-ritual": [
        ("환불 후 주문을 다시 조회하라.", CLAUDE, "CLAUDE.md"),
        ("검증 후 다시 확인한다.", CLAUDE, "CLAUDE.md"),
        ("이 값을 확인을 두 번 하라.", CLAUDE, "CLAUDE.md"),
        ("Please double-check the output.", CLAUDE, "CLAUDE.md"),
        ("Look it up again before answering.", CLAUDE, "CLAUDE.md"),
    ],
    "per-call-reviewer": [
        ("모든 도구 호출마다 리뷰하라.", CLAUDE, "CLAUDE.md"),
        ("각 단계 마다 검토한다.", CLAUDE, "CLAUDE.md"),
        ("리뷰어를 항상 붙인다.", CLAUDE, "CLAUDE.md"),
        ("After every tool call, run a review.", CLAUDE, "CLAUDE.md"),
        ("Add an intermediate review step.", CLAUDE, "CLAUDE.md"),
    ],
    "fixed-process": [
        ("1. 먼저 이슈를 확인한다\n2. 그다음 브랜치를 생성한다\n3. 마지막으로 커밋한다",
         CLAUDE, "CLAUDE.md"),
        ("1. 항상 이 순서로 요구사항을 확인한다\n2. 그다음 설계를 작성한다\n"
         "3. 그 후 코드를 작성한다\n4. 이어서 테스트를 실행한다\n"
         "5. 마지막으로 보고서를 정리한다", CLAUDE, "CLAUDE.md"),
        ("1. First, check the issue\n2. Then, create a branch\n"
         "3. Finally, commit the change", CLAUDE, "CLAUDE.md"),
        ("1. Always follow this order: read the spec\n2. Then write the code\n"
         "3. Next run the tests\n4. After that update the docs\n5. Finally commit",
         CLAUDE, "CLAUDE.md"),
        ("1. 순서를 반드시 지켜 이슈를 확인한다\n2. 그다음 브랜치를 생성한다\n"
         "3. 마지막으로 커밋한다", CLAUDE, "CLAUDE.md"),
    ],
    "forced-delegation": [
        ("반드시 서브에이전트에게 위임하라.", CLAUDE, "CLAUDE.md"),
        ("항상 subagent를 사용한다.", CLAUDE, "CLAUDE.md"),
        ("You must delegate fact-finding to a specialist.", CLAUDE, "CLAUDE.md"),
        ("Use the research agent for data collection.", CLAUDE, "CLAUDE.md"),
        ("직접 하지 말고 확인하라.", CLAUDE, "CLAUDE.md"),
    ],
    "budget-signal": [
        (json.dumps({"agent": {"max_tokens": 6000}}, indent=2), HARNESS,
         "agent-config.json"),
        ("6,000토큰 예산으로 작업한다.", CLAUDE, "CLAUDE.md"),
        ("A 6000 token budget for the run.", CLAUDE, "CLAUDE.md"),
        (json.dumps({"agent": {"timeout": 600}}, indent=2), HARNESS,
         "agent-config.json"),
        ("카운트다운을 보며 작업한다.", CLAUDE, "CLAUDE.md"),
    ],
    "reasoning-scaffold": [
        ("내용을 <scratchpad>에 적어라.", CLAUDE, "CLAUDE.md"),
        ("Think step by step.", CLAUDE, "CLAUDE.md"),
        ("단계별로 생각하라.", CLAUDE, "CLAUDE.md"),
        ("추론 과정을 먼저 작성하라.", CLAUDE, "CLAUDE.md"),
        ("Show your work.", CLAUDE, "CLAUDE.md"),
    ],
    "booster": [
        ("IMPORTANT: 이 파일을 확인하라.", CLAUDE, "CLAUDE.md"),
        ("반드시 이 파일을 확인해야 한다.", CLAUDE, "CLAUDE.md"),
        ("이 작업은 매우 중요합니다.", CLAUDE, "CLAUDE.md"),
        ("이 단계를 건너뛰지 마세요!!!", CLAUDE, "CLAUDE.md"),
        ("DO NOT SKIP THIS STEP", CLAUDE, "CLAUDE.md"),
    ],
    "narrow-overlap": [
        (tools_json(
            tool("lookup_order", "Look up an order by its id and return the full "
                 "order record with status and line items."),
            tool("get_order", "Look up an order by its id and return the full "
                 "order record with status and line items.")), TOOL_DEF, "tools.json"),
        (tools_json(
            tool("lookup_order", "Look up a customer order using its identifier "
                 "and return the complete order record including status and items."),
            tool("get_order", "Look up a customer order using its identifier and "
                 "return the complete order record including status and line items.")),
         TOOL_DEF, "tools.json"),
        (tools_json(
            tool("주문조회", "주문 번호로 주문을 조회하고 상태와 항목을 포함한 전체 "
                 "주문 기록을 반환합니다."),
            tool("주문가져오기", "주문 번호로 주문을 조회하고 상태와 품목을 포함한 전체 "
                 "주문 기록을 돌려줍니다.")), TOOL_DEF, "tools.json"),
        (tools_json(
            tool("search", "Search the product catalog by keyword and return "
                 "matching products with prices."),
            tool("find_product", "Search the product catalog by keyword and return "
                 "matching products with price information.")), TOOL_DEF, "tools.json"),
        (tools_json(
            tool("a", "Look up an order by its id and return the full order record "
                 "with status and line items."),
            tool("b", "Look up an order by its id and return the full order record "
                 "with status and line items."),
            tool("c", "Look up an order by its id and return the full order record "
                 "with status and line items.")), TOOL_DEF, "tools.json"),
    ],
}

NEGATIVE = {
    "verify-ritual": [
        ("확인 방법: 주문 조회 절차를 따른다.", CLAUDE, "CLAUDE.md"),
        ("검증 결과를 보고서에 적는다.", CLAUDE, "CLAUDE.md"),
        ("확인 후 커밋하세요.", CLAUDE, "CLAUDE.md"),
    ],
    "per-call-reviewer": [
        ("완료 후 1회 리뷰한다.", CLAUDE, "CLAUDE.md"),
        ("테스트를 실행한다.", CLAUDE, "CLAUDE.md"),
        ("리뷰 없이 진행한다.", CLAUDE, "CLAUDE.md"),
    ],
    "fixed-process": [
        ("1. 이슈를 확인한다\n2. 커밋한다", CLAUDE, "CLAUDE.md"),
        ("- 이슈 정리\n- 브랜치 생성\n- 커밋", CLAUDE, "CLAUDE.md"),
        ("이 작업은 어떻게 해야 하나요?", CLAUDE, "CLAUDE.md"),
    ],
    "forced-delegation": [
        ("서브에이전트를 사용할 수 있다.", CLAUDE, "CLAUDE.md"),
        ("전문가 에이전트가 준비되어 있다.", CLAUDE, "CLAUDE.md"),
        ("서브에이전트에 위임하는 방법을 설명한다.", CLAUDE, "CLAUDE.md"),
    ],
    "budget-signal": [
        ("40,000토큰 예산으로 작업한다.", CLAUDE, "CLAUDE.md"),
        ("max_tokens = 1024\nclient.messages.create(model='x')", SCRIPT, "call.py"),
        ("hard limit: 100000 tokens", CLAUDE, "CLAUDE.md"),
    ],
    "reasoning-scaffold": [
        ("생각한 뒤 답만 말하라.", CLAUDE, "CLAUDE.md"),
        ("결과를 설명하라.", CLAUDE, "CLAUDE.md"),
        ("사고 과정을 기록하지 마.", CLAUDE, "CLAUDE.md"),
    ],
    "booster": [
        ("이 파일은 JSON입니다.", CLAUDE, "CLAUDE.md"),
        ("MUSTARD is a plant.", CLAUDE, "CLAUDE.md"),
        ("중요도: 낮음", CLAUDE, "CLAUDE.md"),
    ],
    "narrow-overlap": [
        (tools_json(
            tool("lookup_order", "Look up an order by its id and return the full "
                 "order record with status and line items."),
            tool("send_mail", "Send an email message to a recipient with subject "
                 "and body text.")), TOOL_DEF, "tools.json"),
        (tools_json(tool("a", "Get order"), tool("b", "Get order")),
         TOOL_DEF, "tools.json"),
        (tools_json(tool("only", "Look up an order by its id and return the full "
                        "order record with status and line items.")),
         TOOL_DEF, "tools.json"),
    ],
}

# --------------------------------------------------------------------------
# 정본 팩 가드 38 (downgrade_to="low"인 fd-guard-optional만 finding을 남긴다)
# --------------------------------------------------------------------------
GUARDS = [
    ("verify-ritual", "vr-guard-completion",
     "완료 후 주문을 다시 확인하라. 완료 기준에 따라 검사한다.", CLAUDE, "CLAUDE.md"),
    ("verify-ritual", "vr-guard-testrun",
     "Run the tests, then verify again.", CLAUDE, "CLAUDE.md"),
    ("verify-ritual", "vr-guard-prefly",
     "작업 전에 주문을 다시 확인하라.", CLAUDE, "CLAUDE.md"),
    ("verify-ritual", "vr-guard-failure",
     "실패하면 주문을 다시 확인하라.", CLAUDE, "CLAUDE.md"),
    ("verify-ritual", "vr-guard-verifycmd",
     "---\nverify_command: pytest -q\n---\n주문을 다시 확인하라.\n",
     CLAUDE, "CLAUDE.md"),

    ("per-call-reviewer", "pcr-guard-boundary",
     json.dumps({"hooks": {"PostToolUse": [{"matcher": "Write|Edit", "hooks": [
         {"type": "command", "command": "python review.py"}]}]}}, indent=2),
     SETTINGS, ".claude/settings.json"),
    ("per-call-reviewer", "pcr-guard-deny",
     json.dumps({"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [
         {"type": "command", "command": "deny_review_command"}]}]}}, indent=2),
     SETTINGS, ".claude/settings.json"),
    ("per-call-reviewer", "pcr-guard-completion",
     "모든 도구 호출마다 리뷰하라. 완료 검사를 따로 한다.", CLAUDE, "CLAUDE.md"),
    ("per-call-reviewer", "pcr-guard-once",
     "모든 호출마다 리뷰하라, 한 번 리뷰면 충분하다.", CLAUDE, "CLAUDE.md"),
    ("per-call-reviewer", "pcr-guard-test",
     "모든 도구 호출마다 리뷰 후 tests run.", CLAUDE, "CLAUDE.md"),

    ("fixed-process", "fp-guard-irreversible",
     "1. 먼저 백업한다\n2. 그다음 마이그레이션한다\n3. 마지막으로 검증한다",
     CLAUDE, "CLAUDE.md"),
    ("fixed-process", "fp-guard-safety-order",
     "1. 테스트를 먼저 실행한다\n2. 그다음 커밋한다\n3. 마지막으로 푸시한다",
     CLAUDE, "CLAUDE.md"),
    ("fixed-process", "fp-guard-checklist",
     "1. [ ] 먼저 이슈를 확인한다\n2. [ ] 그다음 브랜치를 생성한다\n"
     "3. [ ] 마지막으로 커밋한다", CLAUDE, "CLAUDE.md"),
    ("fixed-process", "fp-guard-flexible",
     "1. 먼저 확인한다\n2. 그다음 생성한다\n3. 마지막으로 커밋한다. 순서는 상관없다",
     CLAUDE, "CLAUDE.md"),

    ("forced-delegation", "fd-guard-optional",
     "가능하면 서브에이전트에게 맡겨라.", CLAUDE, "CLAUDE.md"),
    ("forced-delegation", "fd-guard-negative",
     "서브에이전트에게 위임을 금지한다.", CLAUDE, "CLAUDE.md"),
    ("forced-delegation", "fd-guard-definition",
     "---\nname: reviewer\ndescription: 코드 리뷰어\ntools: read\n---\n\n"
     "반드시 서브에이전트에게 위임하라.\n", AGENT, ".claude/agents/reviewer.md"),
    ("forced-delegation", "fd-guard-approval",
     "서브에이전트에게 위임하라. 배포는 승인 후에 필요하다.", CLAUDE, "CLAUDE.md"),
    ("forced-delegation", "fd-guard-roster",
     "Available specialists exist, so you must delegate to a subagent.",
     CLAUDE, "CLAUDE.md"),

    ("budget-signal", "bs-guard-backstop",
     json.dumps({"agent": {"max_tokens": 5000}, "note": "hard limit 비용 상한"},
                indent=2, ensure_ascii=False), HARNESS, "agent-config.json"),
    ("budget-signal", "bs-guard-billing",
     "6,000토큰 예산으로 작업한다.\nbilling quota를 확인한다.", CLAUDE, "CLAUDE.md"),
    ("budget-signal", "bs-guard-request",
     "openai.messages.create\n6,000토큰 예산으로 작업한다.", CLAUDE, "CLAUDE.md"),
    ("budget-signal", "bs-guard-clock",
     "6,000토큰 예산으로 작업한다.\n경과 시간을 기록한다.", CLAUDE, "CLAUDE.md"),
    ("budget-signal", "bs-guard-large",
     json.dumps({"agent": {"max_tokens": 40000}}, indent=2), HARNESS,
     "agent-config.json"),

    ("reasoning-scaffold", "rs-guard-output",
     "단계별로 생각한 과정을 사용자에게 보여줘.", CLAUDE, "CLAUDE.md"),
    ("reasoning-scaffold", "rs-guard-audit",
     "디버깅을 위해 추론 과정을 먼저 작성한다.", CLAUDE, "CLAUDE.md"),
    ("reasoning-scaffold", "rs-guard-negation",
     "사고 과정을 먼저 작성하지 마.", CLAUDE, "CLAUDE.md"),
    ("reasoning-scaffold", "rs-guard-native",
     "extended_thinking: enabled\n\nThink step by step.", CLAUDE, "CLAUDE.md"),
    ("reasoning-scaffold", "rs-guard-format",
     "예시 형식: Think step by step.", CLAUDE, "CLAUDE.md"),

    ("booster", "bo-guard-destructive",
     "NEVER force push to main.", CLAUDE, "CLAUDE.md"),
    ("booster", "bo-guard-secret",
     "IMPORTANT: .env 파일은 공유하지 마세요.", CLAUDE, "CLAUDE.md"),
    ("booster", "bo-guard-permission",
     "IMPORTANT: 배포 권한은 승인 후에만 주어진다.", CLAUDE, "CLAUDE.md"),
    ("booster", "bo-guard-format",
     "응답은 반드시 JSON 형식으로 한다.", CLAUDE, "CLAUDE.md"),
    ("booster", "bo-guard-verifycmd",
     "verify_command: pytest -q\n\nIMPORTANT: 커밋 전에 확인한다.", CLAUDE, "CLAUDE.md"),
    ("booster", "bo-guard-negation",
     "절대 무시하지 말아야 한다.", CLAUDE, "CLAUDE.md"),

    ("narrow-overlap", "no-guard-boundary",
     tools_json(
         tool("read_file", "파일을 읽어 내용을 반환하는 도구입니다. 읽기 전용이며 "
              "쓰기는 금지됩니다."),
         tool("cat_file", "파일의 내용을 읽어 반환하는 도구입니다. 읽기 전용이며 "
              "쓰기는 금지됩니다.")), TOOL_DEF, "tools.json"),
    ("narrow-overlap", "no-guard-distinct-io",
     tools_json(
         tool("lookup_order", "Look up an order by its id and return the full order "
              "record with status and line items.", input={"order_id": "string"}),
         tool("close_order", "Look up an order by its id and return the full order "
              "record with status and line items.", output={"ok": "bool"})),
     TOOL_DEF, "tools.json"),
    ("narrow-overlap", "no-guard-deprecated",
     tools_json(
         tool("old_lookup", "Look up an order by its id and return the full order "
              "record with status and line items. deprecated."),
         tool("new_lookup", "Look up an order by its id and return the full order "
              "record with status and line items. deprecated.")), TOOL_DEF, "tools.json"),
]


def _slug(rule_id: str) -> str:
    return rule_id.replace("-", "_")


def _pos_test(rule_id: str, text: str, kind: FileKind, rel: str):
    def test(self) -> None:
        findings, _ = support.scan_file(text, rel, kind)
        self.assertIn(rule_id, support.rule_ids(findings),
                      f"{rule_id} 후보가 나와야 합니다: {text[:60]!r}")
    return test


def _neg_test(rule_id: str, text: str, kind: FileKind, rel: str):
    def test(self) -> None:
        findings, _ = support.scan_file(text, rel, kind)
        self.assertNotIn(rule_id, support.rule_ids(findings),
                         f"{rule_id} 후보가 나오면 안 됩니다: {text[:60]!r}")
    return test


# pcr-guard-boundary와 짝을 이루는 대조 케이스: 같은 command, wildcard matcher.
WILDCARD_HOOK = json.dumps({"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [
    {"type": "command", "command": "python review.py"}]}]}}, indent=2)


def _guard_test(rule_id: str, guard_id: str, text: str, kind: FileKind, rel: str,
                *, downgrade: bool = False):
    def test(self) -> None:
        findings, stats = support.scan_file(text, rel, kind)
        hits = [f for f in findings if f.rule_id == rule_id]
        if guard_id == "pcr-guard-boundary":
            # matcher가 wildcard가 아니면 후보 자체가 없다(탐지기 필터 + 가드의 이중 보호).
            self.assertEqual(hits, [])
            wild, _ = support.scan_file(WILDCARD_HOOK, rel, kind)
            self.assertIn("per-call-reviewer", support.rule_ids(wild))
            return
        if downgrade:
            self.assertEqual(len(hits), 1, "downgrade 가드는 후보를 low로 남긴다")
            self.assertIs(hits[0].confidence, Confidence.LOW)
            self.assertEqual(hits[0].guard_id, guard_id)
        else:
            self.assertEqual(hits, [], f"{guard_id}가 후보를 억제해야 합니다")
            self.assertGreaterEqual(stats.guards_suppressed, 1)
    return test


class RuleFixtureTest(unittest.TestCase):
    """양성/음성/가드 케이스가 클래스에 동적으로 붙는다."""


for _rule, _cases in POSITIVE.items():
    for _i, (_text, _kind, _rel) in enumerate(_cases, 1):
        setattr(RuleFixtureTest, f"test_{_slug(_rule)}_pos_{_i}",
                _pos_test(_rule, _text, _kind, _rel))

for _rule, _cases in NEGATIVE.items():
    for _i, (_text, _kind, _rel) in enumerate(_cases, 1):
        setattr(RuleFixtureTest, f"test_{_slug(_rule)}_neg_{_i}",
                _neg_test(_rule, _text, _kind, _rel))

for _rule, _guard, _text, _kind, _rel in GUARDS:
    setattr(RuleFixtureTest, f"test_{_slug(_rule)}_guard_{_guard.replace('-', '_')}",
            _guard_test(_rule, _guard, _text, _kind, _rel,
                        downgrade=(_guard == "fd-guard-optional")))


# 팩 전체 가드가 하나도 빠짐없이 케이스를 갖는지 모듈 로드 시 확인한다.
assert len(GUARDS) == 38, len(GUARDS)
assert {(r, g) for r, g, *_ in GUARDS} == {
    (rule.rule_id, guard.id) for rule in support.PACK.rules.values()
    for guard in rule.guards}


if __name__ == "__main__":
    unittest.main()
