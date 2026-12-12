"""parser.py — frontmatter·YAML 부분집합·문장·실패 표 (§15.5 PS01~PS31)."""
from __future__ import annotations

import unittest
from pathlib import Path

import support
from duet_skill_sync import parser
from duet_skill_sync.errors import DssError


def _code(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except DssError as exc:
        return exc.code
    return None


class ParserTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def test_ps01_claude_md(self):
        surf = support.surface_of(support.case_root("ps01", {"CLAUDE.md": "# c\n"}, False))
        self.assertEqual([d.rel_path for d in surf.main_files], ["CLAUDE.md"])

    def test_ps02_agents_md(self):
        surf = support.surface_of(support.case_root("ps02", {"AGENTS.md": "# a\n"}, False))
        self.assertEqual([d.rel_path for d in surf.main_files], ["AGENTS.md"])

    def test_ps03_both(self):
        surf = support.surface_of(support.case_root(
            "ps03", {"CLAUDE.md": "# c\n", "AGENTS.md": "# a\n"}, False))
        self.assertEqual(sorted(d.rel_path for d in surf.main_files), ["AGENTS.md", "CLAUDE.md"])

    def test_ps04_all_frontmatter(self):
        fm = ("---\nname: full\ndescription: 설명\nallowed-tools: [Read]\nversion: 3\n"
              "local-only: false\ndone_when: \"3줄\"\nbrief_length: 3\n"
              "cadence: daily 08:00\nrequires_approval: send\ncite_sources: true\n"
              "default_action: draft\nmetadata:\n  owner: me\n---\n\n# t\n")
        surf = support.surface_of(support.case_root(
            "ps04", {".claude/skills/full/SKILL.md": fm}, False))
        skill = surf.skills[0]
        self.assertEqual(skill.name, "full")
        self.assertEqual(skill.frontmatter["brief_length"], 3)
        self.assertEqual(skill.frontmatter["metadata"], {"owner": "me"})

    def test_ps05_name_missing(self):
        body = "---\ndescription: 설명\n---\n\n# t\n"
        surf = support.surface_of(support.case_root(
            "ps05", {".claude/skills/inferred/SKILL.md": body}, False))
        self.assertEqual(surf.skills[0].name, "inferred")

    def test_ps06_description_missing(self):
        body = "---\nname: nodesc\n---\n\n# t\n\n첫 문단 첫 문장이다. 두 번째.\n"
        surf = support.surface_of(support.case_root(
            "ps06", {".claude/skills/nodesc/SKILL.md": body}, False))
        self.assertIn("첫 문단", surf.skills[0].description)

    def test_ps07_unterminated(self):
        body = "---\nname: broken\n\n# t\n"
        code = _code(support.surface_of, support.case_root(
            "ps07", {".claude/skills/broken/SKILL.md": body}, False))
        self.assertEqual(code, "DSS-E007")

    def test_ps08_leading_blank(self):
        body = "\n---\nname: notfm\n---\n\n# t\n"
        surf = support.surface_of(support.case_root(
            "ps08", {".claude/skills/noblank/SKILL.md": body}, False))
        self.assertEqual(surf.skills[0].name, "noblank")
        self.assertNotIn("name", surf.skills[0].frontmatter)

    def test_ps09_unknown_key_info(self):
        body = "---\nname: unk\nsomething-else: 1\n---\n\n# t\n"
        surf = support.surface_of(support.case_root(
            "ps09", {".claude/skills/unk/SKILL.md": body}, False))
        self.assertEqual(surf.skills[0].frontmatter["something-else"], 1)

    def test_ps10_name_format(self):
        body = "---\nname: Bad_Name\n---\n\n# t\n"
        code = _code(support.surface_of, support.case_root(
            "ps10", {".claude/skills/bad/SKILL.md": body}, False))
        self.assertEqual(code, "DSS-E007")

    def test_ps11_duplicate_name(self):
        body = "---\nname: same\n---\n\n# t\n"
        code = _code(support.surface_of, support.case_root("ps11", {
            ".claude/skills/a/SKILL.md": body, ".claude/skills/b/SKILL.md": body}, False))
        self.assertEqual(code, "DSS-E014")

    def test_ps12_depth3(self):
        body = "---\nname: deep\n---\n\n# t\n"
        surf = support.surface_of(support.case_root(
            "ps12", {".claude/skills/a/b/SKILL.md": body}, False))
        self.assertEqual([s.name for s in surf.skills], ["deep"])

    def test_ps13_too_many_skills(self):
        files = {f".claude/skills/s{i:03d}/SKILL.md": f"---\nname: s{i:03d}\n---\n\n# t\n"
                 for i in range(201)}
        root = support.case_root("ps13", files, False)
        surf = support.surface_of(root)
        self.assertTrue(surf.partial)
        self.assertLessEqual(len(surf.skills), 200)

    def test_ps14_two_sentences_cols(self):
        doc = parser.parse_text_doc("x.md", "# t\n정리한다. 보고한다.\n".encode(),
                                    allow_cp949=False)
        parsed = parser.parse_doc(doc)
        self.assertEqual([s.text for s in parsed.sentences], ["정리한다.", "보고한다."])
        self.assertNotEqual(parsed.sentences[0].col_start, parsed.sentences[1].col_start)

    def test_ps15_abbreviation(self):
        doc = parser.parse_text_doc("x.md", "# t\nv1.2 를 쓴다. 다음 문장이다.\n".encode(),
                                    allow_cp949=False)
        parsed = parser.parse_doc(doc)
        self.assertEqual(len(parsed.sentences), 2)

    def test_ps16_bullet(self):
        doc = parser.parse_text_doc("x.md", "# t\n- 첫 항목\n- 둘째 항목\n".encode(),
                                    allow_cp949=False)
        parsed = parser.parse_doc(doc)
        self.assertEqual([s.text for s in parsed.sentences], ["첫 항목", "둘째 항목"])

    def test_ps17_long_sentence(self):
        long_line = ("가" * 200) + ", " + ("나" * 300)
        doc = parser.parse_text_doc("x.md", ("# t\n" + long_line + "\n").encode(),
                                    allow_cp949=False)
        parsed = parser.parse_doc(doc)
        self.assertTrue(all(len(s.text) <= 400 for s in parsed.sentences))
        self.assertGreaterEqual(len(parsed.sentences), 2)

    def test_ps18_fence_excluded(self):
        doc = parser.parse_text_doc("x.md", "# t\n```\n코드 문장.\n```\n바깥 문장.\n".encode(),
                                    allow_cp949=False)
        parsed = parser.parse_doc(doc)
        self.assertEqual([s.text for s in parsed.sentences], ["바깥 문장."])
        self.assertEqual(len(parsed.fences), 1)

    def test_ps19_heading_path(self):
        doc = parser.parse_text_doc(
            "x.md", "# t\n\n## 거부\n\n### 세부\n- 보내지 마.\n".encode(), allow_cp949=False)
        parsed = parser.parse_doc(doc)
        path = parser.heading_path(parsed.sections, 6)
        self.assertEqual(path, ("t", "거부", "세부"))

    def test_ps20_minimal_duet(self):
        cfg = parser.parse_duet_config(parser.parse_text_doc(
            "duet.yaml", "version: 1\n".encode(), allow_cp949=False))
        self.assertEqual(cfg.version, 1)
        self.assertEqual(cfg.channels, ())
        fixture = Path(__file__).resolve().parent / "fixtures" / "yaml" / "ok.yaml"
        full = parser.parse_duet_config(parser.parse_text_doc(
            "duet.yaml", fixture.read_bytes(), allow_cp949=False))
        self.assertEqual(len(full.channels), 4)
        self.assertEqual(full.channels[0].raw_rules,
                         ("CI 실패만 보여줘.", "항목은 5개를 넘기지 마."))

    def test_ps21_tab(self):
        code = _code(parser.parse_yaml_subset, "version: 1\n\tchannels: []\n",
                     where="d.yaml")
        self.assertEqual(code, "DSS-E005")

    def test_ps22_anchor(self):
        code = _code(parser.parse_yaml_subset, "version: 1\nchannels: &a []\n",
                     where="d.yaml")
        self.assertEqual(code, "DSS-E005")

    def test_ps23_block_scalar(self):
        code = _code(parser.parse_yaml_subset, "version: 1\nrules: |\n  a\n", where="d.yaml")
        self.assertEqual(code, "DSS-E005")

    def test_ps24_unknown_key(self):
        code = _code(parser.parse_yaml_subset, "version: 1\nbogus: 1\n", where="d.yaml",
                     allowed_keys=parser.DUET_TOP_KEYS)
        self.assertEqual(code, "DSS-E006")

    def test_ps25_duplicate_key(self):
        code = _code(parser.parse_yaml_subset, "version: 1\nversion: 2\n", where="d.yaml")
        self.assertEqual(code, "DSS-E006")

    def test_ps26_decimal(self):
        code = _code(parser.parse_yaml_subset, "version: 1\nx: 12.5\n", where="d.yaml")
        self.assertEqual(code, "DSS-E006")

    def test_ps27_flow(self):
        value = parser.parse_yaml_subset("version: 1\nempty: []\nlist: [a, b, c]\n",
                                         where="d.yaml")
        self.assertEqual(value["empty"], [])
        self.assertEqual(value["list"], ["a", "b", "c"])
        cfg = parser.parse_duet_config(parser.parse_text_doc(
            "duet.yaml",
            'version: 1\n\nchannels:\n  - name: A\n    purpose: p\n'
            '    rules_text: ["하나", "둘", "셋"]\n'.encode(), allow_cp949=False))
        self.assertEqual(cfg.channels[0].raw_rules, ("하나", "둘", "셋"))

    def test_ps28_hash_name(self):
        cfg = parser.parse_duet_config(parser.parse_text_doc(
            "duet.yaml", "version: 1\n\nchannels:\n  - name: #관제\n    purpose: p\n".encode(),
            allow_cp949=False))
        self.assertEqual(cfg.channels[0].name, "#관제")

    def test_ps29_missing_skill(self):
        root = support.case_root("ps29", {"duet.yaml": 'version: 1\n\nchannels:\n  - name: A\n'
                                                        '    purpose: p\n    skills: [nope]\n'}, False)
        self.assertEqual(_code(support.surface_of, root), "DSS-E015")

    def test_ps30_no_sources(self):
        root = support.temp_root() / "ps30"
        root.mkdir()
        self.assertEqual(_code(support.surface_of, root), "DSS-E012")

    def test_ps31_memory_section_mapping(self):
        files = {"CLAUDE.md": "# 운영 규칙\n\n## 거부 목록\n- 보내지 마.\n- 결제하지 마.\n",
                 "duet.yaml": "version: 1\n\nmemory:\n  sections: [refusals]\n"}
        surf = support.surface_of(support.case_root("ps31", files, False))
        pairs = parser.memory_section_pairs(surf)
        self.assertEqual(pairs, (("refusals", "거부 목록"),))


if __name__ == "__main__":
    unittest.main()
