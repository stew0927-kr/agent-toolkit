"""bundler.py — plan·build·verify·교체 규칙 (§15.9 BN01~BN15)."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from duet_skill_sync import bundler, exporter, parser
from duet_skill_sync.errors import DssError
from duet_skill_sync.models import Target

NOW = support.NOW


class BundlerTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        support.cleanup()

    def _good(self):
        root = support.good_root()
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        return surf, lint, root

    def _build(self, surf, lint, root, name="bundle"):
        out = root / name
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        result = bundler.build_bundle(surf, out, plan=plan, lint=lint,
                                      policy=support.policy(), now=NOW)
        return plan, result, out

    def test_bn01_keep(self):
        surf, lint, _root = self._good()
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertEqual([name for name, _ in plan.keep], ["ops-status", "weekly-digest"])

    def test_bn02_merge(self):
        body = " ".join(f"자료 {i}를 모아 표로 정리한다." for i in range(12))
        files = {".claude/skills/long-one/SKILL.md": support.skill_md("long-one", "## 하는 일\n" + body),
                 ".claude/skills/long-two/SKILL.md": support.skill_md("long-two", "## 하는 일\n" + body + " 마지막 한 줄만 다르다.")}
        root = support.case_root("bn02", dict(files, **{
            "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}), False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertTrue(plan.merge, plan)
        self.assertEqual(plan.merge[0][1], "long-two")

    def test_bn03_drop_local_only(self):
        files = {".claude/skills/loc/SKILL.md": support.skill_md(
            "loc", "## 하는 일\n- 정리한다.\n", extra="local-only: true"),
            "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("bn03", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertEqual(plan.drop[0][0], "loc")
        self.assertIn("local-only", plan.drop[0][1])

    def test_bn04_drop_empty(self):
        files = {".claude/skills/empty/SKILL.md": "---\nname: empty\ndescription: 빈 스킬\n---\n\n",
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("bn04", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertEqual(plan.drop[0][0], "empty")
        self.assertIn("0줄", plan.drop[0][1])

    def test_bn05_drop_duplicate(self):
        body = "## 하는 일\n" + "같은 내용을 정리해서 표로 만든다. " * 10
        files = {".claude/skills/aaa/SKILL.md": support.skill_md("aaa", body),
                 ".claude/skills/bbb/SKILL.md": support.skill_md("bbb", body),
                 "rules/refusals.md": support.BASE_REFUSALS, "CLAUDE.md": support.BASE_CLAUDE}
        root = support.case_root("bn05", files, False)
        surf = parser.parse_surface(root, policy=support.policy())
        lint = support.lint_of(root)[1]
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertEqual([name for name, _ in plan.keep], ["aaa"])
        self.assertEqual([name for name, _ in plan.drop], ["bbb"])

    def test_bn06_file_list(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        rels = {e.rel_path for e in result.files}
        self.assertIn("bundle.json", rels)
        self.assertIn("lint.json", rels)
        self.assertIn("REPORT.md", rels)
        self.assertIn("memory-block.md", rels)
        self.assertIn("skills/ops-status/SKILL.md", rels)
        self.assertIn("channels/관제.md", rels)

    def test_bn07_manifest(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        raw = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], "dss-bundle/1")
        self.assertEqual(raw["tool"], "duet-skill-sync")
        self.assertIn("generated_at", raw)
        from duet_skill_sync import text as t
        self.assertEqual(result.manifest_sha256,
                         t.sha256_hex((out / "bundle.json").read_bytes()))
        self.assertEqual({f["path"] for f in raw["files"]}, {e.rel_path for e in result.files
                                                             if e.rel_path != "bundle.json"})

    def test_bn08_plan_no_write(self):
        surf, lint, root = self._good()
        out = root / "plan-only"
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        self.assertTrue(plan.keep)
        self.assertFalse(out.exists())

    def test_bn09_foreign_dir_p006(self):
        surf, lint, root = self._good()
        out = root / "foreign"
        out.mkdir()
        (out / "mine.txt").write_text("사람 파일", encoding="utf-8")
        plan = bundler.plan_bundle(surf, policy=support.policy(), lint=lint)
        with self.assertRaises(DssError) as ctx:
            bundler.build_bundle(surf, out, plan=plan, lint=lint, policy=support.policy(),
                                 now=NOW, force=True)
        self.assertEqual(ctx.exception.code, "DSS-P006")
        self.assertTrue((out / "mine.txt").is_file())

    def test_bn10_previous_only_deleted(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        stale = out / "skills" / "old-skill"
        stale.mkdir(parents=True)
        (stale / "SKILL.md").write_text("stale", encoding="utf-8")
        raw = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
        raw["files"].append({"path": "skills/old-skill/SKILL.md", "sha256": "0" * 64,
                             "bytes": 5})
        (out / "bundle.json").write_text(json.dumps(raw), encoding="utf-8")
        (out / "human-note.md").write_text("사람 메모", encoding="utf-8")
        _plan2, _result2, _out = self._build(surf, lint, root)
        self.assertFalse((out / "skills" / "old-skill" / "SKILL.md").exists())
        self.assertTrue((out / "human-note.md").is_file())

    def test_bn11_verify_ok(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        verified = bundler.verify_bundle(out)
        self.assertTrue(verified.ok)
        self.assertEqual(verified.changed, ())
        self.assertEqual(verified.missing, ())

    def test_bn12_verify_tamper(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        target = out / "skills" / "ops-status" / "SKILL.md"
        target.write_text(target.read_text(encoding="utf-8") + "x\n", encoding="utf-8")
        verified = bundler.verify_bundle(out)
        self.assertFalse(verified.ok)
        self.assertIn("skills/ops-status/SKILL.md", verified.changed)

    def test_bn13_verify_extra(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        (out / "notes.md").write_text("extra", encoding="utf-8")
        verified = bundler.verify_bundle(out)
        self.assertTrue(verified.ok)
        self.assertIn("notes.md", verified.extra)

    def test_bn14_manifest_last(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        self.assertEqual(result.files[-1].rel_path, "bundle.json")

    def test_bn15_manifest_not_extra(self):
        surf, lint, root = self._good()
        _plan, result, out = self._build(surf, lint, root)
        verified = bundler.verify_bundle(out)
        self.assertNotIn("bundle.json", verified.extra)


if __name__ == "__main__":
    unittest.main()
