"""가드 13종 — 규칙별 3건, 54건 (§15.3)."""
from __future__ import annotations

import unittest

import support

FENCE = "```\n"

CASES: tuple[tuple, ...] = (
    # (id, rule_id, files, baseline, policy overrides, 기대 severity or None(무발견))
    ("LG001-G1", "DSS-L001", {"rules/g.md": "# 가드\n반드시 보내지 않는다.\n"}, True, {}, None),
    ("LG001-G2", "DSS-L001", {"rules/g.md": "# 가드\n`MUST`는 강조어다.\n"}, True, {}, None),
    ("LG001-G3", "DSS-L001", {"rules/g.md": "# 거부 목록\n\n- 절대 결제하지 않는다.\n"}, True, {}, None),
    ("LG002-G1", "DSS-L002", {"rules/g.md": "# 가드\n다시 확인하지 마.\n"}, True, {}, None),
    ("LG002-G2", "DSS-L002", {"rules/g.md": '# 가드\n나쁜 예: "double-check your work"\n'}, True, {}, None),
    ("LG002-G3", "DSS-L002", {"rules/g.md": "# 가드\n" + FENCE + "다시 확인해\n```\n"}, True, {}, None),
    ("LG003-G1", "DSS-L003", {"rules/g.md": "# 가드\n매시간 돌리지 마.\n"}, True, {}, None),
    ("LG003-G2", "DSS-L003", {"rules/g.md": "# 가드\nhourly는 쓰지 않는다.\n"}, True, {}, None),
    ("LG003-G3", "DSS-L003", {"rules/g.md": "# 가드\n> 매시간 확인\n"}, True, {}, None),
    ("LG004-G1", "DSS-L004", {"rules/g.md": "# 가드\n알아서 하지 마.\n"}, True, {}, None),
    ("LG004-G2", "DSS-L004", {"rules/g.md": "# 가드\nGmail의 고객사 라벨에서 중요한 것 다 알려줘.\n"}, True, {}, None),
    ("LG004-G3", "DSS-L004", {"rules/g.md": '# 가드\n나쁜 예: "알아서 처리해"\n'}, True, {}, None),
    ("LG005-G1", "DSS-L005", {"rules/g.md": "# 가드\n내 메일을 보내지 마.\n"}, True, {}, None),
    ("LG005-G2", "DSS-L005", {"rules/g.md": "# 가드\nGmail의 고객사 라벨에서 내 메일을 찾아.\n"}, True, {}, None),
    ("LG005-G3", "DSS-L005", {"rules/g.md": "# 가드\n" + FENCE + "내 메일\n```\n"}, True, {}, None),
    ("LG006-G1", "DSS-L006", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n메일을 정리한다.\n", done="3줄")}, True, {}, None),
    ("LG006-G2", "DSS-L006", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n메일을 정리해 표로 만든다.\n", done=None)}, True, {}, None),
    ("LG006-G3", "DSS-L006", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n```\n정리한다.\n```\n", done=None)}, True, {}, None),
    ("LG007-G1", "DSS-L007", {"rules/refusals.md": "# 거부 목록\n\n- 보내지 마.\n- 결제하지 마.\n- 삭제하지 마.\n- 서명하지 마.\n- 게시하지 마.\n"}, False, {}, None),
    ("LG007-G2", "DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 거부 목록\n- 보내지 마.\n- 결제하지 마.\n"}, False, {}, None),
    ("LG007-G3", "DSS-L007", {
        ".claude/skills/r1/SKILL.md": support.skill_md("r1", "## 하지 않는 일\n- 보내지 마.\n"),
        ".claude/skills/r2/SKILL.md": support.skill_md("r2", "## 하지 않는 일\n- 결제하지 마.\n")}, False, {}, None),
    ("LG008-G1", "DSS-L008", {"rules/g.md": "# 가드\n보내지 마.\n"}, True, {}, None),
    ("LG008-G2", "DSS-L008", {"rules/g.md": "# 가드\n예약 내역을 확인한다.\n"}, True, {}, None),
    ("LG008-G3", "DSS-L008", {"rules/g.md": "# 가드\n발송은 내 승인 후에 한다.\n"}, True, {}, None),
    ("LG009-G1", "DSS-L009", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n" + "word " * 700)}, True, {}, None),
    ("LG009-G2", "DSS-L009", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n" + "a" * 3500)}, True, {}, None),
    ("LG009-G3", "DSS-L009", {".claude/skills/g/SKILL.md": support.skill_md("g", "## 하는 일\n" + "가" * 100, done=None, extra="done_when: \"" + "긴" * 20 + "\"\nbrief_length: 3")}, True, {}, None),
    ("LG010-G1", "DSS-L010", {"rules/refusals.md": "# 거부 목록\n\n- 매시간 하지 마.\n- 보내지 마.\n- 결제하지 마.\n"}, True, {}, None),
    ("LG010-G2", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n```\n매일 8시\n```\n"}, True, {}, None),
    ("LG010-G3", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 순서대로 쓴다.\n\n## 배경\n매일 아침 브리핑을 한다.\n"}, True, {}, None),
    ("LG011-G1", "DSS-L011", {"rules/g.md": "# 가드\n서브에이전트에 위임하지 마.\n"}, True, {}, None),
    ("LG011-G2", "DSS-L011", {"rules/g.md": '# 가드\n나쁜 예: "always delegate"\n'}, True, {}, None),
    ("LG011-G3", "DSS-L011", {"rules/g.md": "# 가드\n조사가 3개 저장소를 넘으면 서브에이전트에 나눈다.\n"}, True, {}, None),
    ("LG012-G1", "DSS-L012", {
        ".claude/skills/h1/SKILL.md": support.skill_md("h1", "## 하는 일\n" + " ".join(f"알파 {i} 작업을 정리한다." for i in range(10))),
        ".claude/skills/h2/SKILL.md": support.skill_md("h2", "## 하는 일\n" + " ".join(f"베타 {i} 자료를 모은다." for i in range(10)))}, True, {}, None),
    ("LG012-G2", "DSS-L012", {
        ".claude/skills/h1/SKILL.md": support.skill_md("h1", "## 하는 일\n" + " ".join(f"알파 {i} 작업을 정리한다." for i in range(10))),
        ".claude/skills/h2/SKILL.md": support.skill_md("h2", "## doing\n" + " ".join(f"beta {i} job collect" for i in range(10)))}, True, {}, None),
    ("LG012-G3", "DSS-L012", {
        ".claude/skills/big1/SKILL.md": support.skill_md("big1", "## 하는 일\n" + "\n".join("a" * 100 for _ in range(82))),
        ".claude/skills/big2/SKILL.md": support.skill_md("big2", "## 하는 일\n" + "\n".join("a" * 100 for _ in range(82)))}, True, {}, None),
    ("LG013-G1", "DSS-L013", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["게시는 해도 돼."]\n    overrides: ["우선: forbid"]\n  - name: B\n    purpose: B\n    rules_text: ["게시하지 마."]\n'}, False, {}, None),
    ("LG013-G2", "DSS-L013", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["보내도 돼. 다만 공개 채널은 빼고."]\n  - name: B\n    purpose: B\n    rules_text: ["공개 채널 금지."]\n'}, False, {}, None),
    ("LG013-G3", "DSS-L013", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["게시는 해도 돼."]\n',
                                "rules/fence.md": "# 예시\n```\n게시하지 마.\n```\n"}, False, {}, None),
    ("LG014-G1", "DSS-L014", {"rules/g.md": "# 가드\n매일 아침 브리핑을 보낸다. 항목은 5개까지.\n"}, True, {}, None),
    ("LG014-G2", "DSS-L014", {"rules/g.md": "# 가드\n매일 아침 브리핑, 3줄.\n"}, True, {}, None),
    ("LG014-G3", "DSS-L014", {"rules/g.md": "# 가드\n메모를 정리한다.\n"}, True, {}, None),
    ("LG015-G1", "DSS-L015", {".claude/skills/lo/SKILL.md": support.skill_md("lo", "## 하는 일\n- Bash: git status 실행\n", extra="local-only: true")}, True, {}, "info"),
    ("LG015-G2", "DSS-L015", {".claude/skills/lo/SKILL.md": support.skill_md("lo", "## 하는 일\n- Bash: git status 실행\n")}, True, {"guards__allow_local_only": True}, "warn"),
    ("LG015-G3", "DSS-L015", {"rules/g.md": "# 가드\n[Bash](https://example.com/tool) 링크를 읽는다.\n"}, True, {}, None),
    ("LG016-G1", "DSS-L016", {"rules/g.md": "# 가드\nkey: sk-xxxxxxxxxxxxxxxx\n"}, True, {}, None),
    ("LG016-G2", "DSS-L016", {"rules/g.md": "# 가드\nYOUR_API_KEY\n"}, True, {}, None),
    ("LG016-G3", "DSS-L016", {"rules/g.md": "# 가드\n<token>\n"}, True, {}, None),
    ("LG017-G1", "DSS-L017", {"rules/g.md": "# 가드\n완료하지 않았다.\n"}, True, {}, None),
    ("LG017-G2", "DSS-L017", {"rules/g.md": "# 가드\n커밋 SHA를 붙여 완료했다.\n"}, True, {}, None),
    ("LG017-G3", "DSS-L017", {"rules/g.md": "# 가드\n초안을 완료했다.\n"}, True, {}, None),
    ("LG018-G1", "DSS-L018", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["항목은 다섯 개까지만 적는다."]\n  - name: B\n    purpose: B\n    rules_text: ["항목은 다섯 개까지만 적는다."]\n'}, False, {}, None),
    ("LG018-G2", "DSS-L018", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.", "항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다."]\n'}, False, {}, None),
    ("LG018-G3", "DSS-L018", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: A\n    rules_text: ["항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다."]\n  - name: B\n    purpose: B\n    rules_text: ["항목은 5개를 넘기지 말고 바뀐 것이 없으면 한 줄로 끝낸다."]\n'}, False, {}, None),
)


class GuardTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()


def _make(case):
    case_id, rule_id, files, baseline, overrides, expected = case

    def test(self: unittest.TestCase) -> None:
        root = support.case_root(case_id, files, baseline)
        pol = support.policy(**overrides) if overrides else support.policy()
        _surface, result = support.lint_of(root, pol=pol)
        hits = support.rules_hit(result, rule_id)
        if expected is None:
            self.assertFalse(hits, f"{case_id}: {rule_id} 가드 실패 "
                                   f"({[(f.rule_id, f.severity, f.preview) for f in result.findings]})")
        else:
            self.assertTrue(hits, f"{case_id}: {rule_id} finding 없음(강등 기대)")
            self.assertEqual(str(hits[0].severity), expected, case_id)

    return test


for _case in CASES:
    setattr(GuardTests, f"test_{_case[0].replace('-', '_').lower()}", _make(_case))


if __name__ == "__main__":
    unittest.main()
