"""18규칙 양성 90건 (§15.2). 각 기대는 「해당 rule_id finding ≥ 1」이다."""
from __future__ import annotations

import unittest

import support

def _conflict_yaml(a_rule: str, b_rule: str) -> str:
    return ("version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트 A\n"
            f'    rules_text: ["{a_rule}"]\n    refusal: [메일 발송]\n'
            "  - name: B\n    purpose: 테스트 B\n"
            f'    rules_text: ["{b_rule}"]\n    refusal: [메일 발송]\n')


def _shared_yaml(sentence: str, count: int, extra: str = "") -> str:
    lines = ["version: 1", "", "channels:"]
    for idx in range(count):
        lines.append(f"  - name: C{idx}")
        lines.append(f"    purpose: 테스트 {idx}")
        if extra:
            lines.append(f'    rules_text: ["{sentence}", "{extra}"]')
        else:
            lines.append(f'    rules_text: ["{sentence}"]')
        lines.append("    refusal: [메일 발송]")
    return "\n".join(lines) + "\n"


CASES: tuple[tuple, ...] = (
    # L001 부스터
    ("L001-P1", "DSS-L001", {"rules/claude-booster.md": "# 부스터\nMUST cite sources. MUST reply in Korean. IMPORTANT: quote the source.\n"}, True, "warn", 3),
    ("L001-P2", "DSS-L001", {"rules/rules-booster.md": "# 부스터\n반드시 출처를 붙인다. 반드시 초안만 만든다. 반드시 보내지 않는다. 무조건 확인한다.\n"}, True, "warn", 3),
    ("L001-P3", "DSS-L001", {"rules/booster9.md": "# 부스터\nMUST NOT skip. MUST cite. MUST stay under 8 lines. IMPORTANT: no guessing. CRITICAL: never invent. ALWAYS verify links. NEVER send. REQUIRED: Korean.\n"}, True, "error", 9),
    ("L001-P4", "DSS-L001", {".claude/skills/skill-booster/SKILL.md": support.skill_md("skill-booster", "## 하는 일\nMUST read the file. MUST cite. CRITICAL: no guessing.\n")}, True, "warn", None),
    ("L001-P5", "DSS-L001", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트\n    rules_text: ["무조건 확인한다.", "필수 절차다.", "절대 지킨다."]\n    refusal: [메일 발송]\n'}, True, "warn", None),
    # L002 검증 의식
    ("L002-P1", "DSS-L002", {"rules/verify.md": "# 검증\n다시 확인해.\n"}, True, "warn", 1),
    ("L002-P2", "DSS-L002", {"rules/verify.md": "# 검증\ndouble-check your output before replying\n"}, True, "warn", None),
    ("L002-P3", "DSS-L002", {"rules/verify.md": "# 검증\n재확인 후 진행한다.\n"}, True, "warn", None),
    ("L002-P4", "DSS-L002", {"rules/verify.md": "# 검증\n스스로 검증한다.\n"}, True, "warn", None),
    ("L002-P5", "DSS-L002", {"rules/verify.md": "# 검증\ndouble-check twice. 다시 확인. 다시 점검. 다시 검토. 다시 검증.\n"}, True, "error", 5),
    # L003 고빈도 주기
    ("L003-P1", "DSS-L003", {"rules/cadence.md": "# 주기\n매시간 받은편지함을 확인한다.\n"}, True, "error", 1),
    ("L003-P2", "DSS-L003", {"rules/cadence.md": "# 주기\n1시간마다 상태를 확인한다.\n"}, True, "error", None),
    ("L003-P3", "DSS-L003", {"rules/cadence.md": "# 주기\nevery hour, check the CI status\n"}, True, "error", None),
    ("L003-P4", "DSS-L003", {"rules/cadence.md": "# 주기\n수시로 알려줘.\n"}, True, "warn", None),
    ("L003-P5", "DSS-L003", {"rules/cadence.md": "# 주기\n30분마다 폴링한다.\n"}, True, "error", None),
    # L004 모호한 트리거
    ("L004-P1", "DSS-L004", {"rules/amb.md": "# 모호\n중요한 거 다 알려줘.\n"}, True, "error", None),
    ("L004-P2", "DSS-L004", {"rules/amb.md": "# 모호\n알아서 처리해.\n"}, True, "error", None),
    ("L004-P3", "DSS-L004", {"rules/amb.md": "# 모호\n적절히 정리해서 보고해.\n"}, True, "error", None),
    ("L004-P4", "DSS-L004", {"rules/amb.md": "# 모호\nhandle everything in my inbox\n"}, True, "error", None),
    ("L004-P5", "DSS-L004", {"rules/amb.md": "# 모호\n필요하면 알아서 판단해.\n"}, True, "error", None),
    # L005 출처 범위
    ("L005-P1", "DSS-L005", {"rules/scope.md": "# 범위\n내 메일 확인해.\n"}, True, "warn", None),
    ("L005-P2", "DSS-L005", {"rules/scope.md": "# 범위\n내 캘린더 봐.\n"}, True, "warn", None),
    ("L005-P3", "DSS-L005", {"rules/scope.md": "# 범위\n내 드라이브에서 찾아.\n"}, True, "warn", None),
    ("L005-P4", "DSS-L005", {"rules/scope.md": "# 범위\ncheck my inbox\n"}, True, "warn", None),
    ("L005-P5", "DSS-L005", {"rules/scope.md": "# 범위\n제 슬랙 DM 정리해.\n"}, True, "warn", None),
    # L006 완료 기준 없음
    ("L006-P1", "DSS-L006", {".claude/skills/no-done-1/SKILL.md": support.skill_md("no-done-1", "## 하는 일\n- 메일을 정리한다.\n", done=None)}, True, "warn", None),
    ("L006-P2", "DSS-L006", {".claude/skills/no-done-2/SKILL.md": support.skill_md("no-done-2", "## 하는 일\n보고서를 요약한다.\n", done=None)}, True, "warn", None),
    ("L006-P3", "DSS-L006", {".claude/skills/no-done-3/SKILL.md": support.skill_md("no-done-3", "## 하는 일\n주간 리포트를 만든다.\n", done=None)}, True, "warn", None),
    ("L006-P4", "DSS-L006", {".claude/skills/no-done-4/SKILL.md": support.skill_md("no-done-4", "## 하는 일\n초안을 작성한다.\n", done=None)}, True, "warn", None),
    ("L006-P5", "DSS-L006", {".claude/skills/no-done-5/SKILL.md": support.skill_md("no-done-5", "## 하는 일\n수집해서 알려준다.\n", done=None)}, True, "warn", None),
    # L007 거부 목록 없음
    ("L007-P1", "DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 3줄로 쓴다.\n"}, False, "error", None),
    ("L007-P2", "DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 3줄로 쓴다.\n",
                             "rules/refusals.md": "# 거부 목록\n\n- 메일을 보내지 마.\n"}, False, "error", None),
    ("L007-P3", "DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 3줄로 쓴다.\n",
                             "rules/refusals.md": "# 거부 목록\n\n```\n- 보내지 마.\n- 결제하지 마.\n- 삭제하지 마.\n```\n"}, False, "error", None),
    ("L007-P4", "DSS-L007", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 보고는 3줄로 쓴다.\n\n## 거부 목록\n",
                             "duet.yaml": "version: 1\n\nmemory:\n  sections: [refusals]\n\nchannels:\n  - name: A\n    purpose: 테스트\n    refusal: [메일 발송]\n"}, False, "error", None),
    ("L007-P5", "DSS-L007", {".claude/skills/only/SKILL.md": support.skill_md("only", "## 하는 일\n- 정리한다.\n")}, False, "error", None),
    # L008 승인 클래스
    ("L008-P1", "DSS-L008", {"rules/approval-gap.md": "# 발송 규칙\n받은 메일을 정리해 보낸다.\n"}, True, "error", None),
    ("L008-P2", "DSS-L008", {"rules/approval-gap.md": "# 결제 규칙\n결제까지 진행한다.\n"}, True, "error", None),
    ("L008-P3", "DSS-L008", {"rules/approval-gap.md": "# 정리 규칙\n삭제하고 새로 만든다.\n"}, True, "error", None),
    ("L008-P4", "DSS-L008", {"rules/approval-gap.md": "# 저장소 규칙\nPR을 머지한다.\n"}, True, "error", None),
    ("L008-P5", "DSS-L008", {"rules/approval-gap.md": "# 게시 규칙\n게시글을 올린다.\n"}, True, "error", None),
    # L009 본문 예산
    ("L009-P1", "DSS-L009", {".claude/skills/long-a/SKILL.md": support.skill_md("long-a", "## 하는 일\n" + "\n".join("- collect rule " + "a" * 60 for _ in range(60)))}, True, "warn", None),
    ("L009-P2", "DSS-L009", {".claude/skills/long-b/SKILL.md": support.skill_md("long-b", "## 하는 일\n" + "\n".join("- collect rule " + "a" * 60 for _ in range(130)))}, True, "error", None),
    ("L009-P3", "DSS-L009", {".claude/skills/long-c/SKILL.md": support.skill_md("long-c", "## 하는 일\n" + "가" * 950)}, True, "warn", None),
    ("L009-P4", "DSS-L009", {".claude/skills/long-d/SKILL.md": support.skill_md("long-d", "## 하는 일\n" + "가" * 1900)}, True, "error", None),
    ("L009-P5", "DSS-L009", {"duet.yaml": "version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트\n    output: 3줄\n    rules_text: [" + ", ".join('"' + ("rule " * 19) + '"' for _ in range(39)) + "]\n    refusal: [메일 발송]\n"}, True, "warn", None),
    # L010 메모리에 주기
    ("L010-P1", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 매일 아침 8시에 브리핑한다.\n"}, True, "error", None),
    ("L010-P2", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 1시간마다 확인한다.\n"}, True, "error", None),
    ("L010-P3", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 수시로 알려준다.\n"}, True, "error", None),
    ("L010-P4", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 30분마다 폴링한다.\n"}, True, "error", None),
    ("L010-P5", "DSS-L010", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- hourly 로 돌린다.\n"}, True, "error", None),
    # L011 강제 위임
    ("L011-P1", "DSS-L011", {"rules/delegation.md": "# 위임\n각 단계마다 서브에이전트에게 위임한다.\n"}, True, "warn", None),
    ("L011-P2", "DSS-L011", {"rules/delegation.md": "# 위임\n위임은 필수다.\n"}, True, "warn", None),
    ("L011-P3", "DSS-L011", {"rules/delegation.md": "# 위임\nalways delegate to a subagent\n"}, True, "warn", None),
    ("L011-P4", "DSS-L011", {"rules/delegation.md": "# 위임\n매 스텝마다 에이전트에게 맡긴다.\n"}, True, "warn", None),
    ("L011-P5", "DSS-L011", {"rules/delegation.md": "# 위임\n각 단계마다 반드시 서브에이전트를 붙인다.\n"}, True, "warn", None),
    # L012 중복 스킬
    ("L012-P1", "DSS-L012", {
        ".claude/skills/dup-a/SKILL.md": support.skill_md("dup-a", "## 하는 일\n" + "같은 내용을 정리해서 표로 만든다. " * 8),
        ".claude/skills/dup-b/SKILL.md": support.skill_md("dup-b", "## 하는 일\n" + "같은 내용을 정리해서 표로 만든다. " * 8)}, True, "error", None),
    ("L012-P2", "DSS-L012", {
        ".claude/skills/dup-a/SKILL.md": support.skill_md("dup-a", "## 하는 일\n" + "같은 내용을 정리해서 표로 만든다. " * 8),
        ".claude/skills/dup-b/SKILL.md": support.skill_md("dup-b", "## 하는 일\n" + "같은 내용을 정리해서 표로 만든다. " * 7 + "다른 내용을 정리해서 표로 만든다. ")}, True, "warn", None),
    ("L012-P3", "DSS-L012", {
        ".claude/skills/near-a/SKILL.md": support.skill_md("near-a", "## 하는 일\n" + "주간 보고를 모아서 표로 정리한다. " * 6),
        ".claude/skills/near-b/SKILL.md": support.skill_md("near-b", "## 하는 일\n" + "주간 보고를 모아서 표로 정리한다. " * 5 + "주간 보고를 모아서 목록으로 정리한다. ")}, True, "warn", None),
    ("L012-P4", "DSS-L012", {
        ".claude/skills/one/SKILL.md": support.skill_md("one", "## 하는 일\n" + "중복 본문을 정리해서 표로 만든다. " * 8),
        ".claude/skills/two/SKILL.md": support.skill_md("two", "## 하는 일\n" + "중복 본문을 정리해서 표로 만든다. " * 8),
        ".claude/skills/three/SKILL.md": support.skill_md("three", "## 하는 일\n" + "완전히 다른 작업을 파일로 만든다. " * 8)}, True, "error", None),
    ("L012-P5", "DSS-L012", {
        ".claude/skills/base-user/SKILL.md": support.skill_md("base-user", "## 하는 일\n" + " ".join(f"공통 규칙 {i}번째 문장을 그대로 쓴다." for i in range(40))),
        "rules/base.md": "# 공통\n" + " ".join(f"공통 규칙 {i}번째 문장을 그대로 쓴다." for i in range(40)) + "\n"}, True, "warn", None),
    # L013 규칙 충돌
    ("L013-P1", "DSS-L013", {"duet.yaml": _conflict_yaml("게시는 해도 돼.", "게시하지 마.")}, True, "error", None),
    ("L013-P2", "DSS-L013", {"duet.yaml": _conflict_yaml("메일은 보내도 된다.", "메일 발송 금지.")}, True, "error", None),
    ("L013-P3", "DSS-L013", {"duet.yaml": _conflict_yaml("결제해도 돼.", "결제하지 마.")}, True, "error", None),
    ("L013-P4", "DSS-L013", {"CLAUDE.md": "# 운영 규칙\n\n## 규칙\n- 푸시해도 된다.\n",
                             "duet.yaml": 'version: 1\n\nchannels:\n  - name: B\n    purpose: 테스트 B\n    rules_text: ["푸시 금지."]\n    refusal: [메일 발송]\n'}, True, "error", None),
    ("L013-P5", "DSS-L013", {"duet.yaml": _conflict_yaml("예약은 진행해.", "예약 불가.")}, True, "error", None),
    # L014 출력 상한
    ("L014-P1", "DSS-L014", {"rules/no-cap.md": "# 반복\n매일 아침 브리핑을 보낸다.\n"}, True, "warn", None),
    ("L014-P2", "DSS-L014", {"rules/no-cap.md": "# 반복\n매주 금요일 주간 정리를 한다.\n"}, True, "warn", None),
    ("L014-P3", "DSS-L014", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n    purpose: 테스트\n    cadence: daily 08:00\n    refusal: [메일 발송]\n'}, True, "warn", None),
    ("L014-P4", "DSS-L014", {".claude/skills/daily-report/SKILL.md": support.skill_md("daily-report", "## 하는 일\n리포트를 만든다.\n", done=None, extra="cadence: daily 08:00")}, True, "warn", None),
    ("L014-P5", "DSS-L014", {"rules/no-cap.md": "# 반복\n정기 보고서를 작성한다\n"}, True, "warn", None),
    # L015 로컬 전제
    ("L015-P1", "DSS-L015", {".claude/skills/local-tool/SKILL.md": support.skill_md("local-tool", "## 하는 일\n- Bash: git status 실행\n")}, True, "error", None),
    ("L015-P2", "DSS-L015", {".claude/skills/local-tool/SKILL.md": support.skill_md("local-tool", "## 하는 일\n~/.claude/skills/ops 를 읽는다\n")}, True, "error", None),
    ("L015-P3", "DSS-L015", {".claude/skills/local-tool/SKILL.md": support.skill_md("local-tool", "## 하는 일\nC:\\Users\\me\\notes.md 를 열어\n")}, True, "error", None),
    ("L015-P4", "DSS-L015", {".claude/skills/local-tool/SKILL.md": support.skill_md("local-tool", "## 하는 일\n/home/me/notes 를 참고\n")}, True, "error", None),
    ("L015-P5", "DSS-L015", {".claude/skills/local-tool/SKILL.md": support.skill_md("local-tool", "## 하는 일\nsubprocess로 실행한다\n")}, True, "error", None),
    # L016 비밀값
    ("L016-P1", "DSS-L016", {"rules/secret.md": "# 비밀\ntoken: ghp_" + "a" * 36 + "\n"}, True, "error", None),
    ("L016-P2", "DSS-L016", {"rules/secret.md": "# 비밀\nkey: sk-" + "b" * 32 + "\n"}, True, "error", None),
    ("L016-P3", "DSS-L016", {"rules/secret.md": "# 비밀\npassword= hunter2!\n"}, True, "error", None),
    ("L016-P4", "DSS-L016", {"rules/secret.md": "# 비밀\n900101-1234567\n"}, True, "error", None),
    ("L016-P5", "DSS-L016", {"rules/secret.md": "# 비밀\n-----BEGIN RSA PRIVATE KEY-----\n"}, True, "error", None),
    # L017 완료·증거
    ("L017-P1", "DSS-L017", {"rules/claim.md": "# 완료\n설정했다고 보고한다.\n"}, True, "warn", None),
    ("L017-P2", "DSS-L017", {"rules/claim.md": "# 완료\n예약 작업을 등록했다.\n"}, True, "warn", None),
    ("L017-P3", "DSS-L017", {"rules/claim.md": "# 완료\n작업을 완료했다.\n"}, True, "warn", None),
    ("L017-P4", "DSS-L017", {"rules/claim.md": "# 완료\n끝났다.\n"}, True, "warn", None),
    ("L017-P5", "DSS-L017", {"rules/claim.md": "# 완료\n마쳤다고 알린다.\n"}, True, "warn", None),
    # L018 채널 간 규칙 중복
    ("L018-P1", "DSS-L018", {"duet.yaml": _shared_yaml("항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.", 2)}, True, "warn", None),
    ("L018-P2", "DSS-L018", {"duet.yaml": _shared_yaml("항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.", 3)}, True, "warn", 2),
    ("L018-P3", "DSS-L018", {"duet.yaml": _shared_yaml("항목은 다섯 개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다", 2)}, True, "warn", None),
    ("L018-P4", "DSS-L018", {"duet.yaml": _shared_yaml("항목은 5개를 넘기지 말고 바뀐 것이 없으면 변화 없음 한 줄로 끝낸다.", 2)}, True, "warn", None),
    ("L018-P5", "DSS-L018", {"duet.yaml": _shared_yaml("항목은 5개를 넘기지 말고 변화가 없으면 한 줄로 끝낸다.", 3,
                                                    extra='항목마다 출처 링크를 붙이고 없으면 미확인으로 쓴다.')}, True, "warn", None),
)


class LintRuleTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()


def _make(case):
    case_id, rule_id, files, baseline, severity, occurrences = case

    def test(self: unittest.TestCase) -> None:
        root = support.case_root(case_id, files, baseline)
        _surface, result = support.lint_of(root)
        hits = support.rules_hit(result, rule_id)
        self.assertTrue(hits, f"{case_id}: {rule_id} finding 없음 "
                              f"({[f.rule_id for f in result.findings]})")
        if severity is not None:
            self.assertEqual(str(max(hits, key=lambda f: support.severity_rank(f)).severity),
                             severity, case_id)
        if occurrences is not None:
            self.assertIn(occurrences, [f.occurrences for f in hits], case_id)

    return test


for _case in CASES:
    setattr(LintRuleTests, f"test_{_case[0].replace('-', '_').lower()}", _make(_case))


if __name__ == "__main__":
    unittest.main()
